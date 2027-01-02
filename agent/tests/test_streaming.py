"""Réponses en flux : l'agent lit llama-server en SSE et relaie des job.delta."""

import asyncio
import json

from websockets.asyncio.server import serve

from maillon_agent import connection, hardware
from maillon_agent.engine import LlamaEngine
from maillon_agent.store import ModelStore
from test_inference import fake_engine, free_port, put_model  # noqa: F401 (fixture)


async def test_engine_stream_yields_pieces_and_counts_tokens(fake_engine, tmp_path):
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")
    engine = LlamaEngine(store.directory)
    pieces = []

    async def on_delta(piece):
        pieces.append(piece)

    try:
        await engine.ensure("alpha")
        result = await engine.stream({"messages": [{"role": "user", "content": "un deux trois"}]}, 10, on_delta)
    finally:
        await engine.stop()
    assert "".join(pieces) == result.content == "[alpha] Réponse à : un deux trois"
    assert len(pieces) == len(result.content.split(" "))
    assert result.finish_reason == "stop"
    assert result.prompt_tokens == 13 and result.completion_tokens == len(pieces)  # depuis « timings »


async def test_runner_relays_deltas_then_the_result(fake_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_TOKEN_SECONDS", "0.03")
    store = ModelStore(tmp_path / "models")
    put_model(store, "alpha")
    received = []
    finished = asyncio.Event()

    async def server(ws):
        await ws.recv()
        await ws.send(json.dumps({"type": "welcome", "data": {"heartbeat_interval_seconds": 5}}))
        await asyncio.sleep(0.8)
        await ws.send(json.dumps({"type": "job.assign", "data": {
            "job_id": "j-1", "model": "alpha", "timeout_seconds": 20,
            "request": {"stream": True, "messages": [{"role": "user", "content": "un deux trois quatre cinq six"}]}}}))
        async for raw in ws:
            msg = json.loads(raw)
            received.append(msg)
            if msg["type"] in ("job.result", "job.error"):
                finished.set()

    port = free_port()
    agent = connection.AgentRunner(
        websocket_url=f"ws://127.0.0.1:{port}", agent_token="ma_jeton", models_dir=store.directory,
        detect_hardware=lambda: hardware.Hardware("Linux", None, 0, 8, 16000, 200), gpu_usage=lambda: (None, None),
    )
    async with serve(server, "127.0.0.1", port):
        task = asyncio.create_task(agent.run_forever())
        try:
            await asyncio.wait_for(finished.wait(), 20)
        finally:
            task.cancel()
            await agent.engine.stop()

    kinds = [m["type"] for m in received if m["type"].startswith("job.")]
    assert kinds[0] == "job.accepted" and kinds[-1] == "job.result"
    deltas = [m["data"]["content"] for m in received if m["type"] == "job.delta"]
    result = next(m["data"] for m in received if m["type"] == "job.result")
    # Plusieurs paquets (le flux est vraiment progressif), mais moins que de mots (ils sont regroupés).
    assert 2 <= len(deltas) <= len(result["content"].split(" "))
    assert "".join(deltas) == result["content"] == "[alpha] Réponse à : un deux trois quatre cinq six"
    assert result["completion_tokens"] == 10 and result["prompt_tokens"] == 16
