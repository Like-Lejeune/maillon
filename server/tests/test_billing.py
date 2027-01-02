"""Débit des crédits : réserve, règlement, remboursement, partage avec le fournisseur."""
import asyncio

from sqlalchemy import text

from app import billing
from tests.test_dispatch import (
    add_model,
    agent_token,
    answer,
    bearer,
    client_key,
    complete,
    fake_agent,
    job_row,
)

# 1 crédit par million de tokens en entrée, 2 en sortie : la réponse type de
# fake_agent (12 tokens d'entrée, 5 de sortie) coûte 12 + 10 = 22 micro-crédits.
PRICE_IN, PRICE_OUT = 1_000_000, 2_000_000
EXPECTED_COST = 22


async def priced_model(running_app):
    await add_model(running_app, price_in=PRICE_IN, price_out=PRICE_OUT)


async def balance(running_app, email):
    async with running_app.state.engine.connect() as c:
        return (
            await c.execute(
                text(
                    "SELECT b.available, b.pending, b.reserved FROM balances b "
                    "JOIN users u ON u.id = b.user_id WHERE u.email = :e"
                ),
                {"e": email},
            )
        ).mappings().one()


async def ledger(running_app):
    async with running_app.state.engine.connect() as c:
        return (
            await c.execute(text("SELECT account::text, type::text, amount, user_id FROM ledger_entries ORDER BY id"))
        ).mappings().all()


# ------------------------------------------------------------------ calculs
def test_cost_and_split_rounding():
    assert billing.job_cost(12, 5, PRICE_IN, PRICE_OUT) == 22
    assert billing.job_cost(1, 0, 100, 0) == 1  # toute fraction de micro-crédit est due
    assert billing.job_cost(0, 0, 100, 200) == 0
    charge = billing.split(22, billing.Decimal("0.20"))
    assert (charge.provider_earning, charge.commission) == (17, 5)
    assert charge.provider_earning + charge.commission == charge.cost


# ------------------------------------------------------------------ parcours
async def test_successful_request_debits_client_and_pays_provider(client, live_server, running_app):
    await priced_model(running_app)
    key = await client_key(client, credits=1_000_000)
    async with fake_agent(live_server, await agent_token(client)):
        response = await complete(client, key)
        assert response.status_code == 200, response.text

    job = await job_row(running_app)
    assert job["cost"] == EXPECTED_COST and job["reserved"] == 0
    client_balance = await balance(running_app, "c@exemple.com")
    assert client_balance["available"] == 1_000_000 - EXPECTED_COST and client_balance["reserved"] == 0

    entries = [e for e in await ledger(running_app) if e["type"] != "topup"]
    kinds = {e["type"]: e for e in entries}
    assert kinds["job_debit"]["amount"] == -EXPECTED_COST
    assert kinds["provider_earning"]["amount"] == 17
    assert kinds["commission"]["amount"] == 5 and kinds["commission"]["account"] == "platform"
    assert sum(e["amount"] for e in entries) == 0  # l'argent ne se crée ni ne se perd

    async with running_app.state.engine.connect() as c:
        provider = (
            await c.execute(
                text("SELECT b.available, b.pending FROM balances b WHERE b.user_id = :u"),
                {"u": kinds["provider_earning"]["user_id"]},
            )
        ).mappings().one()
    assert provider["pending"] == 17 and provider["available"] == 0  # en attente de vérification


async def test_client_sees_balance_and_ledger(client, live_server, running_app):
    await priced_model(running_app)
    await client_key(client, credits=1_000_000)
    session = (
        await client.post("/api/auth/login", json={"email": "c@exemple.com", "password": "motdepasse-solide-1"})
    ).json()["token"]
    key = (await client.post("/api/api-keys", json={"name": "k2"}, headers=bearer(session))).json()["key"]
    async with fake_agent(live_server, await agent_token(client)):
        assert (await complete(client, key)).status_code == 200
    shown = (await client.get("/api/balance", headers=bearer(session))).json()
    assert shown == {"available": 1_000_000 - EXPECTED_COST, "pending": 0, "reserved": 0}
    types = [e["type"] for e in (await client.get("/api/ledger", headers=bearer(session))).json()["data"]]
    assert types == ["job_debit", "topup"]


async def test_without_credits_the_request_is_refused_before_any_machine_works(client, live_server, running_app):
    await priced_model(running_app)
    key = await client_key(client, credits=0)
    async with fake_agent(live_server, await agent_token(client)) as agent:
        response = await complete(client, key)
        assert response.status_code == 402
        assert response.json()["error"]["code"] == "insufficient_credits"
        assert agent.assigned == []
    job = await job_row(running_app)
    assert job["status"] == "failed" and job["error_code"] == "insufficient_credits"


async def test_lower_max_tokens_fits_a_small_balance(client, live_server, running_app):
    await priced_model(running_app)
    # Réserve avec 1024 tokens de sortie : ~2 100 micro-crédits ; avec 20 : ~100.
    key = await client_key(client, credits=500)
    async with fake_agent(live_server, await agent_token(client)):
        assert (await complete(client, key)).status_code == 402
        assert (await complete(client, key, max_tokens=20)).status_code == 200
    assert (await balance(running_app, "c@exemple.com"))["available"] == 500 - EXPECTED_COST


async def test_failed_request_costs_nothing(client, live_server, running_app):
    async def fails(agent, job):
        await agent.send("job.accepted", {"job_id": job["job_id"]})
        await agent.send("job.error", {"job_id": job["job_id"], "code": "out_of_memory", "message": "x", "retryable": True})

    await priced_model(running_app)
    key = await client_key(client, credits=1_000_000)
    async with fake_agent(live_server, await agent_token(client), fails):
        assert (await complete(client, key)).status_code == 502
    assert dict(await balance(running_app, "c@exemple.com")) == {"available": 1_000_000, "pending": 0, "reserved": 0}
    assert [e["type"] for e in await ledger(running_app)] == ["topup"]
    assert (await job_row(running_app))["reserved"] == 0


async def test_no_machine_costs_nothing(client, running_app):
    await priced_model(running_app)
    key = await client_key(client, credits=1_000_000)
    assert (await complete(client, key)).status_code == 503
    assert dict(await balance(running_app, "c@exemple.com"))["reserved"] == 0


async def test_inflated_token_counts_are_capped_at_the_reserve(client, live_server, running_app):
    async def greedy(agent, job):
        await agent.send("job.accepted", {"job_id": job["job_id"]})
        await agent.send(
            "job.result",
            {"job_id": job["job_id"], "content": "x", "finish_reason": "stop",
             "prompt_tokens": 50_000_000, "completion_tokens": 50_000_000},
        )

    await priced_model(running_app)
    key = await client_key(client, credits=1_000_000)
    async with fake_agent(live_server, await agent_token(client), greedy):
        assert (await complete(client, key, max_tokens=10)).status_code == 200
    job = await job_row(running_app)
    reserve = billing.reserve_amount([{"role": "user", "content": "Bonjour"}], 10, PRICE_IN, PRICE_OUT)
    assert job["cost"] == reserve < 200
    assert (await balance(running_app, "c@exemple.com"))["available"] == 1_000_000 - reserve


async def test_concurrent_requests_cannot_spend_the_same_credits(client, live_server, running_app):
    async def slow(agent, job):
        await answer(agent, job, delay=0.5)

    await priced_model(running_app)
    one_reserve = billing.reserve_amount([{"role": "user", "content": "un"}], 50, PRICE_IN, PRICE_OUT)
    key = await client_key(client, credits=one_reserve + one_reserve // 2)
    gpu_a, gpu_b = await agent_token(client), await agent_token(client)
    async with fake_agent(live_server, gpu_a, slow), fake_agent(live_server, gpu_b, slow):
        results = await asyncio.gather(
            complete(client, key, "un", max_tokens=50), complete(client, key, "un", max_tokens=50)
        )
    assert sorted(r.status_code for r in results) == [200, 402]
    after = await balance(running_app, "c@exemple.com")
    assert after["reserved"] == 0 and after["available"] == one_reserve + one_reserve // 2 - EXPECTED_COST


async def test_max_tokens_defaults_and_is_capped_by_the_context(client, live_server, running_app):
    await priced_model(running_app)
    key = await client_key(client)
    async with fake_agent(live_server, await agent_token(client)) as agent:
        assert (await complete(client, key)).status_code == 200
        assert (await complete(client, key, max_tokens=30_000)).status_code == 200
    assert agent.assigned[0]["request"]["max_tokens"] == billing.DEFAULT_MAX_TOKENS
    assert agent.assigned[1]["request"]["max_tokens"] == 8192  # contexte du modèle


async def test_topup_command(running_app, capsys):
    from argparse import Namespace

    from app import cli

    async with running_app.state.engine.begin() as c:
        await c.execute(
            text(
                "INSERT INTO users (email, password_hash, name, role) "
                "VALUES ('awa@exemple.com', 'x', 'Awa', 'client')"
            )
        )
    assert await cli._topup(Namespace(email="Awa@exemple.com", credits="2.5", note="MoMo 123")) == 0
    assert "Solde : 2.5" in capsys.readouterr().out
    assert (await balance(running_app, "awa@exemple.com"))["available"] == 2_500_000
    assert await cli._topup(Namespace(email="inconnu@exemple.com", credits="1", note=None)) == 1
    assert await cli._topup(Namespace(email="awa@exemple.com", credits="-3", note=None)) == 1
