"""Réponses en flux (stream: true), au format OpenAI, à travers un vrai serveur HTTP."""
import asyncio
import json

import httpx
from sqlalchemy import text

from tests.test_billing import PRICE_IN, PRICE_OUT, balance
from tests.test_dispatch import add_model, agent_token, bearer, client_key, fake_agent, job_row

WORDS = ["Écho", " :", " un", " deux", " trois"]


async def streamer(agent, job, pause=0.05):
    await agent.send("job.accepted", {"job_id": job["job_id"]})
    for word in WORDS:
        await asyncio.sleep(pause)
        await agent.send("job.delta", {"job_id": job["job_id"], "content": word})
    await agent.send("job.result", {"job_id": job["job_id"], "content": "".join(WORDS), "finish_reason": "stop",
                                    "prompt_tokens": 12, "completion_tokens": 5})


async def sse(live_server, key, **extra):
    """Envoie une requête en flux ; renvoie (statut, événements JSON, a vu [DONE], corps brut si erreur)."""
    body = {"model": "modele-test", "messages": [{"role": "user", "content": "Bonjour"}], "stream": True, **extra}
    events, done = [], False
    async with httpx.AsyncClient(base_url=f"http://{live_server}", timeout=20) as http:
        async with http.stream("POST", "/v1/chat/completions", json=body, headers=bearer(key)) as response:
            if response.headers.get("content-type", "").startswith("application/json"):
                return response.status_code, [], False, json.loads(await response.aread())
            async for line in response.aiter_lines():
                if line == "data: [DONE]":
                    done = True
                elif line.startswith("data: "):
                    events.append(json.loads(line[6:]))
            return response.status_code, events, done, None


def text_of(events):
    return "".join(e["choices"][0]["delta"].get("content", "") for e in events if e.get("choices"))


async def priced(running_app):
    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)


async def test_tokens_arrive_one_by_one_in_openai_format(client, live_server, running_app):
    await priced(running_app)
    key = await client_key(client, credits=1_000_000)
    async with fake_agent(live_server, await agent_token(client), streamer) as agent:
        status, events, done, _ = await sse(live_server, key)
        assert agent.assigned[0]["request"]["stream"] is True
    assert status == 200 and done
    assert events[0]["object"] == "chat.completion.chunk"
    assert events[0]["choices"][0]["delta"] == {"role": "assistant", "content": ""}
    assert [e["choices"][0]["delta"].get("content") for e in events[1:6]] == WORDS
    assert events[-1]["choices"][0] == {"index": 0, "delta": {}, "finish_reason": "stop"}
    assert len({e["id"] for e in events}) == 1
    job = await job_row(running_app)
    assert job["stream"] is True and job["status"] == "succeeded" and job["cost"] == 22  # facturé comme sans flux
    assert (await balance(running_app, "c@exemple.com"))["available"] == 1_000_000 - 22


async def test_usage_chunk_when_requested(client, live_server, running_app):
    await priced(running_app)
    key = await client_key(client)
    async with fake_agent(live_server, await agent_token(client), streamer):
        _, events, done, _ = await sse(live_server, key, stream_options={"include_usage": True})
    assert done and events[-1]["choices"] == []
    assert events[-1]["usage"] == {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}


async def test_errors_before_the_first_token_keep_their_http_status(client, live_server, running_app):
    await priced(running_app)
    key = await client_key(client)
    status, _, _, body = await sse(live_server, key)  # aucune machine
    assert status == 503 and body["error"]["code"] == "no_capacity"
    poor = await client_key(client, credits=0, email="pauvre@exemple.com")
    status, _, _, body = await sse(live_server, poor)
    assert status == 402 and body["error"]["code"] == "insufficient_credits"


async def test_failure_before_output_moves_to_another_machine(client, live_server, running_app):
    async def fails(agent, job):
        await agent.send("job.accepted", {"job_id": job["job_id"]})
        await agent.send("job.error", {"job_id": job["job_id"], "code": "runtime_error", "message": "x", "retryable": True})

    await priced(running_app)
    key = await client_key(client)
    async with fake_agent(live_server, await agent_token(client), fails) as bad:
        # La machine défaillante est seule au départ ; la seconde arrive avant le nouvel essai.
        async with fake_agent(live_server, await agent_token(client), streamer) as good:
            status, events, done, _ = await sse(live_server, key)
    assert status == 200 and done and text_of(events) == "".join(WORDS)
    assert len(bad.assigned) + len(good.assigned) >= 1 and good.assigned


async def test_failure_after_output_is_an_error_event_and_costs_nothing(client, live_server, running_app):
    sent_first_piece = asyncio.Event()

    async def breaks(agent, job):
        await agent.send("job.accepted", {"job_id": job["job_id"]})
        await agent.send("job.delta", {"job_id": job["job_id"], "content": "Début"})
        sent_first_piece.set()
        await asyncio.sleep(0.6)
        await agent.send("job.error", {"job_id": job["job_id"], "code": "runtime_error", "message": "x", "retryable": True})

    await priced(running_app)
    key = await client_key(client, credits=1_000_000)
    second_token = await agent_token(client)
    async with fake_agent(live_server, await agent_token(client), breaks) as first:
        request = asyncio.create_task(sse(live_server, key))
        await asyncio.wait_for(sent_first_piece.wait(), 5)
        # Une machine libre arrive pendant la panne : elle ne doit pas reprendre la tâche.
        async with fake_agent(live_server, second_token, streamer) as second:
            status, events, done, _ = await request
    assert status == 200 and not done
    assert text_of(events) == "Début" and events[-1]["error"]["code"] == "runtime_error"
    assert len(first.assigned) == 1 and second.assigned == []
    assert dict(await balance(running_app, "c@exemple.com")) == {"available": 1_000_000, "pending": 0, "reserved": 0}


async def test_client_leaving_frees_the_machine_and_costs_nothing(client, live_server, running_app):
    async def slow(agent, job):
        await streamer(agent, job, pause=0.4)

    await priced(running_app)
    key = await client_key(client, credits=1_000_000)
    async with fake_agent(live_server, await agent_token(client), slow) as agent:
        body = {"model": "modele-test", "messages": [{"role": "user", "content": "Bonjour"}], "stream": True}
        async with httpx.AsyncClient(base_url=f"http://{live_server}", timeout=20) as http:
            async with http.stream("POST", "/v1/chat/completions", json=body, headers=bearer(key)) as response:
                async for line in response.aiter_lines():
                    if '"content": "Écho"' in line:
                        break  # le client s'en va après le premier mot
        for _ in range(40):
            if any(m["type"] == "job.cancel" for m in agent.received):
                break
            await asyncio.sleep(0.1)
        assert any(m["type"] == "job.cancel" and m["data"]["reason"] == "client_gone" for m in agent.received)
    async with running_app.state.engine.connect() as c:
        busy = (await c.execute(text("SELECT count(*) FROM machines WHERE current_job_id IS NOT NULL"))).scalar_one()
    assert busy == 0
    job = await job_row(running_app)
    assert job["status"] == "failed" and job["error_code"] == "client_disconnected"
    assert dict(await balance(running_app, "c@exemple.com")) == {"available": 1_000_000, "pending": 0, "reserved": 0}


async def test_openai_sdk_streams(client, live_server, running_app):
    from openai import AsyncOpenAI

    await priced(running_app)
    key = await client_key(client)
    sdk = AsyncOpenAI(base_url=f"http://{live_server}/v1", api_key=key, max_retries=0)
    async with fake_agent(live_server, await agent_token(client), streamer):
        stream = await sdk.chat.completions.create(
            model="modele-test", messages=[{"role": "user", "content": "Bonjour"}], stream=True
        )
        pieces = [chunk.choices[0].delta.content async for chunk in stream if chunk.choices and chunk.choices[0].delta.content]
    assert pieces == WORDS


async def test_older_agent_without_deltas_still_streams_the_answer(client, live_server, running_app):
    from tests.test_dispatch import answer

    await priced(running_app)
    key = await client_key(client)
    async with fake_agent(live_server, await agent_token(client), answer):
        status, events, done, _ = await sse(live_server, key)
    assert status == 200 and done and text_of(events) == "Écho : Bonjour"
