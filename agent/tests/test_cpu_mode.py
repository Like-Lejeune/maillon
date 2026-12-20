"""Machines sans GPU puissant : moteur sur processeur, horaires et machine inoccupée."""

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest
from websockets.asyncio.server import serve

from maillon_agent import connection, hardware
from maillon_agent.availability import Availability, AvailabilityError, parse_hours, within
from maillon_agent.engine import LlamaEngine
from maillon_agent.store import ModelStore
from test_inference import fake_engine, fast_backoff, free_port, put_model  # noqa: F401 (fixtures)

LAPTOP = hardware.Hardware("Windows 11", None, 0, 8, 16000, 120)
NOON = datetime(2026, 11, 30, 12, 0)
NIGHT = datetime(2026, 11, 30, 23, 0)


# ================================================================ moteur
async def loaded_log(store: ModelStore, **engine_args) -> tuple[LlamaEngine, str]:
    engine = LlamaEngine(store.directory, **engine_args)
    try:
        await engine.ensure("alpha")
    finally:
        await engine.stop()
    return engine, engine.log_path.read_text().splitlines()[-1]


async def test_no_gpu_runs_on_cpu_with_half_the_cores(fake_engine, tmp_path):
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")
    engine, line = await loaded_log(store, vram_mb=0, cpu_cores=8)
    assert "ngl 0" in line and "'-t', '4'" in line


async def test_gpu_used_when_the_model_fits(fake_engine, tmp_path):
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")
    _, line = await loaded_log(store, vram_mb=12282, cpu_cores=8)
    assert "ngl 999" in line and "'-t'" not in line


async def test_small_gpu_falls_back_to_cpu(fake_engine, tmp_path):
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")  # ~1 Mo + marge de 1 Go : ne tient pas dans 1 000 Mio
    _, line = await loaded_log(store, vram_mb=1000, cpu_cores=4)
    assert "ngl 0" in line


async def test_device_and_threads_can_be_forced(fake_engine, tmp_path, monkeypatch):
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")
    monkeypatch.setenv("MAILLON_DEVICE", "cpu")
    monkeypatch.setenv("MAILLON_MAX_THREADS", "2")
    _, line = await loaded_log(store, vram_mb=24564, cpu_cores=16)
    assert "ngl 0" in line and "'-t', '2'" in line


def test_docker_command_without_gpu_uses_the_cpu_image(tmp_path):
    engine = LlamaEngine(tmp_path, cpu_cores=4)
    engine._port = 12345
    cpu = engine.build_command("docker", "docker", tmp_path / "alpha.gguf", gpu=False)
    assert "--gpus" not in cpu and "ghcr.io/ggml-org/llama.cpp:server" in cpu
    assert cpu[cpu.index("-ngl") + 1] == "0" and cpu[cpu.index("-t") + 1] == "2"
    assert "127.0.0.1:12345:8080" in cpu
    gpu = engine.build_command("docker", "docker", tmp_path / "alpha.gguf", gpu=True)
    assert gpu[gpu.index("--gpus") + 1] == "all" and "ghcr.io/ggml-org/llama.cpp:server-cuda" in gpu


# ========================================================== disponibilité
def test_hours_parsing_and_midnight():
    assert parse_hours("18-08") == [(1080, 480)]
    assert parse_hours(" 12:30-14 , 20-7 ") == [(750, 840), (1200, 420)]
    assert parse_hours("") == []
    night = parse_hours("18-08")
    assert within(night, NIGHT) and within(night, datetime(2026, 11, 30, 7, 59))
    assert not within(night, NOON) and not within(night, datetime(2026, 11, 30, 8, 0))
    assert within(parse_hours("12-14"), NOON)
    assert within([], NOON)
    for bad in ("18", "25-08", "8-8", "18h-08h", "10:75-11"):
        with pytest.raises(AvailabilityError):
            parse_hours(bad)


def test_idle_only_needs_a_calm_period_before_coming_back():
    availability = Availability(idle_only=True, idle_cpu_percent=30, idle_seconds=60)
    assert availability.status(NOON) == (True, None)
    availability.observe(85, 0)
    assert availability.status(NOON)[0] is False
    availability.observe(5, 10)
    availability.observe(5, 40)
    assert availability.status(NOON)[0] is False  # 30 s de calme seulement
    availability.observe(50, 45)  # le propriétaire reprend la main : on recompte
    availability.observe(5, 50)
    availability.observe(5, 100)
    assert availability.status(NOON)[0] is False
    availability.observe(5, 111)
    assert availability.status(NOON) == (True, None)
    availability.observe(None, 120)  # mesure ignorée (tâche Maillon en cours)
    assert availability.status(NOON)[0] is True


def test_availability_from_environment(monkeypatch):
    monkeypatch.setenv("MAILLON_HOURS", "18-08")
    monkeypatch.setenv("MAILLON_IDLE_ONLY", "1")
    monkeypatch.setenv("MAILLON_IDLE_MINUTES", "5")
    availability = Availability.from_env()
    assert availability.hours == [(1080, 480)] and availability.idle_only and availability.idle_seconds == 300
    assert "18:00-08:00" in availability.describe() and "inoccupée" in availability.describe()
    monkeypatch.setenv("MAILLON_IDLE_CPU_PERCENT", "beaucoup")
    with pytest.raises(AvailabilityError):
        Availability.from_env()


# ================================================================ agent
def assign(job_id: str) -> str:
    return json.dumps({"type": "job.assign", "data": {"job_id": job_id, "model": "alpha", "timeout_seconds": 20,
                      "request": {"messages": [{"role": "user", "content": job_id}]}}})


async def test_outside_hours_the_agent_announces_a_pause_and_refuses_work(fake_engine, tmp_path):
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")
    received = []
    done = asyncio.Event()

    async def server(ws):
        received.append(json.loads(await ws.recv()))
        await ws.send(json.dumps({"type": "welcome", "data": {"heartbeat_interval_seconds": 0.1}}))
        await asyncio.sleep(0.4)
        await ws.send(assign("j-1"))
        async for raw in ws:
            received.append(json.loads(raw))
            if received[-1]["type"] == "job.error":
                await asyncio.sleep(0.2)
                done.set()

    port = free_port()
    agent = connection.AgentRunner(
        websocket_url=f"ws://127.0.0.1:{port}", agent_token="ma_jeton", models_dir=store.directory,
        detect_hardware=lambda: LAPTOP, gpu_usage=lambda: (None, None),
        availability=Availability(hours=parse_hours("18-08")), clock=lambda: NOON,
    )
    async with serve(server, "127.0.0.1", port):
        task = asyncio.create_task(agent.run_forever())
        try:
            await asyncio.wait_for(done.wait(), 10)
        finally:
            task.cancel()
            await agent.engine.stop()

    assert received[0]["data"]["accepting"] is False
    refused = next(m["data"] for m in received if m["type"] == "job.error")
    assert refused["code"] == "busy" and "heures" in refused["message"]
    assert all(m["data"]["accepting"] is False for m in received if m["type"] == "heartbeat")
    assert not any(m["type"] == "job.accepted" for m in received)
    assert agent.engine.model is None  # pas de préchargement pendant la pause


async def test_owner_activity_pauses_then_resumes_the_machine(fake_engine, tmp_path):
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")
    owner = {"working": True}
    beats: list[dict] = []
    unloaded_during_pause = asyncio.Event()
    result = asyncio.Event()

    async def server(ws):
        await ws.recv()
        await ws.send(json.dumps({"type": "welcome", "data": {"heartbeat_interval_seconds": 0.1}}))
        sent = False
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "heartbeat":
                beats.append(msg["data"])
                if not msg["data"]["accepting"] and agent.engine.model is None:
                    unloaded_during_pause.set()
                    owner["working"] = False  # le propriétaire quitte son poste
                # Machine revenue et modèle rechargé : on lui confie une tâche.
                if unloaded_during_pause.is_set() and msg["data"]["accepting"] and agent.engine.model and not sent:
                    sent = True
                    await ws.send(assign("j-1"))
            elif msg["type"] == "job.result":
                result.set()

    port = free_port()
    agent = connection.AgentRunner(
        websocket_url=f"ws://127.0.0.1:{port}", agent_token="ma_jeton", models_dir=store.directory,
        detect_hardware=lambda: LAPTOP, gpu_usage=lambda: (None, None),
        availability=Availability(idle_only=True, idle_cpu_percent=30, idle_seconds=0.3),
        cpu_sampler=lambda: 90.0 if owner["working"] else 5.0,
    )
    async with serve(server, "127.0.0.1", port):
        task = asyncio.create_task(agent.run_forever())
        try:
            await asyncio.wait_for(result.wait(), 15)
        finally:
            task.cancel()
            await agent.engine.stop()

    accepting = [b["accepting"] for b in beats]
    first_pause = accepting.index(False)
    assert True in accepting[first_pause:]  # revenue après le calme
