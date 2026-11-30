"""Machines sans GPU : niveau CPU, modèles légers, disponibilité annoncée par l'agent."""
import asyncio

from tests.test_dispatch import (
    HARDWARE,
    SHA,
    add_model,
    agent_token,
    answer,
    bearer,
    client_key,
    complete,
    fake_agent,
)

# Un ordinateur de bureau ordinaire : pas de GPU NVIDIA, 8 cœurs, 16 Go.
LAPTOP = {
    "os": "Windows 11", "gpu_model": None, "vram_mb": 0,
    "cpu_cores": 8, "ram_mb": 16000, "disk_free_gb": 120,
}


async def light_and_heavy(running_app):
    await add_model(running_app, slug="modele-test", min_vram=2000, cpu_ok=True, min_ram=3000)
    await add_model(running_app, slug="gros", min_vram=20000)


async def test_laptop_is_enrolled_in_cpu_tier(client):
    token = await agent_token(client, LAPTOP)
    me = (await client.get("/agent/me", headers=bearer(token))).json()
    assert me["tier"] == "CPU"


async def test_cpu_machine_prepares_and_downloads_only_light_models(client, live_server, running_app):
    await light_and_heavy(running_app)
    await add_model(running_app, slug="trop-de-ram", min_vram=2000, cpu_ok=True, min_ram=32000)
    token = await agent_token(client, LAPTOP)
    async with fake_agent(live_server, token, cached=(), hardware=LAPTOP) as agent:
        await asyncio.sleep(0.2)
        prepared = [m["data"]["model"] for m in agent.received if m["type"] == "model.prepare"]
        assert prepared == ["modele-test"]
    ok = await client.get("/agent/models/modele-test/download", headers=bearer(token))
    assert ok.status_code == 200 and ok.json()["sha256"] == SHA
    for slug in ("gros", "trop-de-ram"):
        assert (await client.get(f"/agent/models/{slug}/download", headers=bearer(token))).status_code == 403


async def test_light_model_is_served_by_a_cpu_machine(client, live_server, running_app):
    await light_and_heavy(running_app)
    key = await client_key(client)
    async with fake_agent(live_server, await agent_token(client, LAPTOP), hardware=LAPTOP) as agent:
        response = await complete(client, key, "Bonjour Douala")
        assert response.status_code == 200, response.text
        assert response.json()["choices"][0]["message"]["content"] == "Écho : Bonjour Douala"
        assert len(agent.assigned) == 1


async def test_heavy_model_never_goes_to_a_cpu_machine(client, live_server, running_app):
    await light_and_heavy(running_app)
    key = await client_key(client)
    token = await agent_token(client, LAPTOP)
    async with fake_agent(live_server, token, cached=("gros",), hardware=LAPTOP) as agent:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "gros", "messages": [{"role": "user", "content": "x"}]},
            headers=bearer(key),
        )
        assert response.status_code == 503
        assert agent.assigned == []


async def test_gpu_machine_is_preferred_when_both_are_free(client, live_server, running_app):
    await light_and_heavy(running_app)
    key = await client_key(client)
    laptop_token = await agent_token(client, LAPTOP)
    gpu_token = await agent_token(client, HARDWARE)
    async with fake_agent(live_server, laptop_token, hardware=LAPTOP) as laptop:
        async with fake_agent(live_server, gpu_token, hardware=HARDWARE) as gpu:
            for _ in range(3):
                assert (await complete(client, key)).status_code == 200
            assert len(gpu.assigned) == 3 and laptop.assigned == []


async def test_cpu_machine_takes_over_when_the_gpu_is_busy(client, live_server, running_app):
    async def slow(agent, job):
        await answer(agent, job, delay=0.6)

    await light_and_heavy(running_app)
    key = await client_key(client)
    laptop_token = await agent_token(client, LAPTOP)
    gpu_token = await agent_token(client, HARDWARE)
    async with fake_agent(live_server, laptop_token, hardware=LAPTOP) as laptop:
        async with fake_agent(live_server, gpu_token, slow, hardware=HARDWARE) as gpu:
            first, second = await asyncio.gather(complete(client, key, "un"), complete(client, key, "deux"))
            assert first.status_code == second.status_code == 200
            assert len(gpu.assigned) == 1 and len(laptop.assigned) == 1


async def test_machine_not_accepting_work_is_skipped(client, live_server, running_app):
    """Hors des heures choisies, ou quand le propriétaire utilise sa machine."""
    await light_and_heavy(running_app)
    key = await client_key(client)
    token = await agent_token(client, LAPTOP)
    async with fake_agent(live_server, token, hardware=LAPTOP, accepting=False) as agent:
        assert (await complete(client, key)).status_code == 503
        assert agent.assigned == []

        # Le propriétaire a fini : le prochain signe de vie rouvre la machine,
        # et une requête en attente est servie aussitôt.
        pending = asyncio.create_task(complete(client, key, "après"))
        await asyncio.sleep(0.3)
        await agent.send("heartbeat", {"busy": False, "accepting": True})
        response = await pending
        assert response.status_code == 200
        assert response.json()["choices"][0]["message"]["content"] == "Écho : après"

        await agent.send("heartbeat", {"busy": False, "accepting": False})
        await asyncio.sleep(0.2)
        assert (await complete(client, key)).status_code == 503


async def test_provider_sees_tier_and_availability(client, live_server, running_app):
    from tests.test_keys_and_machines import declare, enroll, session_for

    provider = await session_for(client, "provider", "fournisseur@exemple.com")
    declared = await declare(client, provider, "Portable du bureau")
    token = (await enroll(client, declared["enrollment_token"], LAPTOP)).json()["agent_token"]
    async with fake_agent(live_server, token, cached=(), hardware=LAPTOP, accepting=False):
        await asyncio.sleep(0.2)
        machines = (await client.get("/api/machines", headers=bearer(provider))).json()
    assert machines[0]["tier"] == "CPU" and machines[0]["accepting"] is False
