"""Ce qui peut mal tourner en production : entrées hostiles, redémarrage, charge, machine malhonnête."""
import asyncio
import json
import time
from datetime import date

import httpx
import pytest
from sqlalchemy import text

from tests.test_billing import PRICE_IN, PRICE_OUT, balance, ledger
from tests.test_dispatch import add_model, agent_token, answer, bearer, client_key, complete, fake_agent
from tests.test_streaming import sse, streamer

CHAT = "/v1/chat/completions"


def raw(**body):
    return {"model": "modele-test", "messages": [{"role": "user", "content": "Bonjour"}], **body}


async def post_raw(live_server, path, content: bytes, headers):
    async with httpx.AsyncClient(base_url=f"http://{live_server}", timeout=20) as http:
        return await http.post(path, content=content, headers={"Content-Type": "application/json", **headers})


async def invariants(running_app):
    """Comptabilité : rien de bloqué, registre équilibré, soldes égaux au registre."""
    async with running_app.state.engine.connect() as c:
        assert (await c.execute(text("SELECT coalesce(sum(reserved), 0) FROM balances"))).scalar_one() == 0
        assert (await c.execute(text("SELECT count(*) FROM jobs WHERE reserved <> 0"))).scalar_one() == 0
        unbalanced = await c.execute(
            text("SELECT job_id FROM ledger_entries WHERE job_id IS NOT NULL GROUP BY job_id HAVING sum(amount) <> 0")
        )
        assert unbalanced.all() == []
        wrong = await c.execute(text(
            "SELECT b.user_id FROM balances b LEFT JOIN ledger_entries l ON l.user_id = b.user_id "
            "GROUP BY b.user_id HAVING b.available + b.pending <> coalesce(sum(l.amount), 0)"
        ))
        assert wrong.all() == []
        assert (await c.execute(text("SELECT count(*) FROM machines WHERE current_job_id IS NOT NULL"))).scalar_one() == 0


# ------------------------------------------------------------ entrées hostiles
@pytest.mark.parametrize("body", [
    rb'{"model":"modele-test","messages":[{"role":"user","content":"a\u0000b"}]}',
    rb'{"model":"modele-test","messages":[{"role":"user","content":"\ud800"}]}',
    rb'{"model":"mod\u0000ele","messages":[{"role":"user","content":"a"}]}',
    rb'{"model":"\ud800","messages":[{"role":"user","content":"a"}]}',
    rb'{"model":"modele-test","messages":[{"role":"user","content":"a"}],"temperature":NaN}',
    rb'{"model":"modele-test","messages":[{"role":"user","content":"a"}],"stop":"\u0000"}',
    b'{"model":"modele-test","messages":[{"role":"user","content":"a"}],"seed":' + b"9" * 400 + b"}",
    b"\xff\xfe", b"", b"[]", b"null", b"[" * 100_000, b'{"messages":' + b"[" * 50_000,
])
async def test_hostile_bodies_never_cause_a_server_error(client, live_server, running_app, body):
    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client)
    response = await post_raw(live_server, CHAT, body, bearer(key))
    assert 400 <= response.status_code < 500, response.text
    assert response.json()["error"]["message"]
    await invariants(running_app)


@pytest.mark.parametrize("path", [
    "/api/ledger?cursor=%C2%B2", "/api/ledger?cursor=99999999999999999999", "/api/ledger?cursor=%00",
    "/api/usage?from=9999-12-31&to=9999-12-31", "/api/usage?from=0001-01-01&to=0001-01-01", "/api/usage?from=x&to=y",
])
async def test_odd_account_queries(client, live_server, path):
    session = (await client.post("/api/auth/register", json={
        "email": "a@exemple.com", "password": "motdepasse-solide-1", "name": "A", "role": "client"})).json()["token"]
    async with httpx.AsyncClient(base_url=f"http://{live_server}") as http:
        response = await http.get(path, headers=bearer(session))
    assert response.status_code < 500, response.text


@pytest.mark.parametrize("name", [r"a\u0000b", r"\ud800"])
async def test_odd_names_are_refused(client, live_server, name):
    body = '{"email":"z@exemple.com","password":"motdepasse-solide-1","name":"%s","role":"client"}' % name
    assert (await post_raw(live_server, "/api/auth/register", body.encode(), {})).status_code == 422
    body = r'{"email":"z@exemple.com","password":"\ud800motdepasse-solide-1","name":"Z","role":"client"}'
    assert (await post_raw(live_server, "/api/auth/register", body.encode(), {})).status_code == 422
    assert (await post_raw(live_server, "/api/auth/login", body.encode(), {})).status_code in (401, 422)


async def test_giant_prompt_is_refused_before_reaching_a_machine(client, live_server, running_app):
    """5 Mo de texte fermeraient la connexion de la machine (4 Mo au plus), puis de la suivante…"""
    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client, credits=1_000_000_000)
    messages = [{"role": "user", "content": "x" * 199_000}] * 26
    async with fake_agent(live_server, await agent_token(client)) as agent:
        response = await complete(client, key, messages=messages)
        assert response.status_code == 400 and response.json()["error"]["code"] == "context_length_exceeded"
        assert agent.assigned == []
        assert (await complete(client, key)).status_code == 200


# --------------------------------------------------------------- limite de débit
async def test_rate_limit_per_key(client, live_server, running_app):
    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client)
    async with running_app.state.engine.begin() as c:
        await c.execute(text("UPDATE api_keys SET rate_limit_per_min = 3"))
    async with fake_agent(live_server, await agent_token(client)):
        statuses = [(await complete(client, key)).status_code for _ in range(4)]
        assert statuses == [200, 200, 200, 429]
        refused = await complete(client, key)
        assert refused.json()["error"]["type"] == "rate_limit_error"
        assert 1 <= int(refused.headers["retry-after"]) <= 60
        other = await client_key(client, email="autre@exemple.com")
        assert (await complete(client, other)).status_code == 200


# --------------------------------------------------------- redémarrage du serveur
async def test_restart_gives_back_credits_and_frees_machines(client, live_server, running_app):
    """Serveur tué pendant une requête : la réserve et la machine restaient bloquées pour toujours."""
    from app.recovery import recover_interrupted_jobs

    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    await client_key(client, credits=1_000)
    await agent_token(client)
    async with running_app.state.engine.begin() as c:
        for status, tokens in (("running", None), ("queued", None), ("assigned", None), ("succeeded", 5)):
            await c.execute(text(
                "INSERT INTO jobs (client_id, model_id, machine_id, request, status, reserved, prompt_tokens, completion_tokens) "
                "SELECT u.id, md.id, m.id, '{}', CAST(:s AS job_status), 100, :t, :t FROM users u, models md, machines m "
                "WHERE u.email = 'c@exemple.com'"), {"s": status, "t": tokens})
        await c.execute(text("UPDATE balances SET reserved = 400 WHERE available = 1000"))
        await c.execute(text("UPDATE machines SET current_job_id = (SELECT id FROM jobs WHERE status = 'running')"))
    assert await recover_interrupted_jobs(running_app.state.session_factory) == 4
    after = await balance(running_app, "c@exemple.com")
    assert after["reserved"] == 0 and after["available"] == 1_000 - 15  # la tâche réussie est réglée, les autres rendues
    async with running_app.state.engine.connect() as c:
        rows = (await c.execute(text("SELECT status::text FROM jobs ORDER BY status::text"))).scalars().all()
    assert rows == ["failed", "failed", "failed", "succeeded"]
    assert await recover_interrupted_jobs(running_app.state.session_factory) == 0


# --------------------------------------------------------------- machine malhonnête
async def test_inflated_token_counts_are_capped_by_the_text_sent(client, live_server, running_app):
    async def cheat(agent, job):
        await agent.send("job.accepted", {"job_id": job["job_id"]})
        await agent.send("job.result", {"job_id": job["job_id"], "content": "Oui.", "finish_reason": "stop",
                                        "prompt_tokens": 10**12, "completion_tokens": 10**12})

    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client, credits=1_000_000)
    async with fake_agent(live_server, await agent_token(client), cheat):
        response = await complete(client, key, max_tokens=1000)
    assert response.status_code == 200, response.text
    usage = response.json()["usage"]
    assert usage["completion_tokens"] <= 20 and usage["prompt_tokens"] < 200
    await invariants(running_app)


async def test_error_text_with_null_byte_does_not_hang_the_client(client, live_server, running_app):
    async def odd(agent, job):
        await agent.send("job.accepted", {"job_id": job["job_id"]})
        await agent.send("job.error", {"job_id": job["job_id"], "code": "invalid_request", "message": "a\x00b\ud800"})

    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client)
    async with fake_agent(live_server, await agent_token(client), odd):
        started = time.monotonic()
        response = await complete(client, key)
    assert response.status_code == 400 and time.monotonic() - started < 2
    await invariants(running_app)


# ------------------------------------------------------------------------ charge
async def test_forty_simultaneous_requests_on_four_machines(client, live_server, running_app):
    async def quick(agent, job):
        await asyncio.sleep(0.02)
        await answer(agent, job)

    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client, credits=1_000_000)
    tokens = [await agent_token(client) for _ in range(4)]
    async with fake_agent(live_server, tokens[0], quick), fake_agent(live_server, tokens[1], quick), \
            fake_agent(live_server, tokens[2], quick), fake_agent(live_server, tokens[3], quick):
        async with httpx.AsyncClient(base_url=f"http://{live_server}", timeout=30) as http:
            replies = await asyncio.gather(*(http.post(CHAT, json=raw(), headers=bearer(key)) for _ in range(40)))
    codes = [r.status_code for r in replies]
    assert set(codes) <= {200, 503} and codes.count(200) >= 30, codes
    await invariants(running_app)
    assert (await balance(running_app, "c@exemple.com"))["available"] == 1_000_000 - 22 * codes.count(200)


async def test_simultaneous_requests_cannot_spend_the_same_credit(client, live_server, running_app):
    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client, credits=200)
    async with fake_agent(live_server, await agent_token(client)):
        async with httpx.AsyncClient(base_url=f"http://{live_server}", timeout=30) as http:
            replies = await asyncio.gather(
                *(http.post(CHAT, json=raw(max_tokens=10), headers=bearer(key)) for _ in range(15)))
    assert {r.status_code for r in replies} <= {200, 402, 503}
    assert 402 in {r.status_code for r in replies}
    await invariants(running_app)


async def test_clients_leaving_at_any_moment_leak_nothing(client, live_server, running_app):
    """Départs à des instants variés : attente, attribution, milieu du flux."""
    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)
    key = await client_key(client, credits=1_000_000)
    async with fake_agent(live_server, await agent_token(client), streamer):
        for i in range(25):
            try:
                await asyncio.wait_for(sse(live_server, key), timeout=0.004 * (i + 1) * (1 + i % 3))
            except (asyncio.TimeoutError, httpx.HTTPError):
                pass
        await asyncio.sleep(1.5)
        await invariants(running_app)
        status, _, done, body = await sse(live_server, key)
        assert status == 200 and done, body
    await asyncio.sleep(0.2)
    await invariants(running_app)
