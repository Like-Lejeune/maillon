"""API bilingue : la langue suit Accept-Language, le français reste la langue par défaut."""
import pytest

from app.i18n import negotiate
from tests.test_dispatch import bearer, client_key, complete


@pytest.mark.parametrize(
    "header, expected",
    [
        (None, "fr"),
        ("", "fr"),
        ("en", "en"),
        ("en-US,en;q=0.9", "en"),
        ("fr-FR,fr;q=0.9,en;q=0.8", "fr"),
        ("en;q=0.5,fr;q=0.9", "fr"),
        ("de-DE,en;q=0.7", "en"),
        ("de-DE", "fr"),
        ("en;q=abc", "en"),
    ],
)
def test_negotiation(header, expected):
    assert negotiate(header) == expected


async def test_errors_follow_accept_language(client):
    french = await client.post("/api/auth/login", json={"email": "x@exemple.com", "password": "motdepasse-solide-1"})
    english = await client.post(
        "/api/auth/login",
        json={"email": "x@exemple.com", "password": "motdepasse-solide-1"},
        headers={"Accept-Language": "en-GB,en;q=0.9"},
    )
    assert french.json()["error"]["message"] == "Adresse e-mail ou mot de passe incorrect."
    assert english.json()["error"]["message"] == "Incorrect email address or password."
    assert french.json()["error"]["code"] == english.json()["error"]["code"] == "invalid_credentials"
    assert french.headers["content-language"] == "fr" and english.headers["content-language"] == "en"


async def test_inference_errors_in_english(client, running_app):
    key = await client_key(client)
    headers = {**bearer(key), "Accept-Language": "en"}
    unknown = await client.post(
        "/v1/chat/completions", json={"model": "absent", "messages": [{"role": "user", "content": "x"}]}, headers=headers
    )
    assert unknown.json()["error"]["message"].startswith("Unknown model: absent.")
    missing_key = await client.get("/v1/models", headers={"Accept-Language": "en"})
    assert missing_key.json()["error"]["message"] == "API key missing, invalid or revoked."


async def test_dispatcher_failures_are_translated(client, running_app):
    from tests.test_dispatch import add_model

    await add_model(running_app)
    key = await client_key(client)
    no_machine = await client.post(
        "/v1/chat/completions",
        json={"model": "modele-test", "messages": [{"role": "user", "content": "x"}]},
        headers={**bearer(key), "Accept-Language": "en"},
    )
    assert no_machine.status_code == 503
    assert no_machine.json()["error"]["message"].startswith("No machine is available")
    assert (await complete(client, key)).json()["error"]["message"].startswith("Aucune machine disponible")
