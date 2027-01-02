"""Langue des réponses de l'API : français ou anglais.

La langue vient de l'en-tête Accept-Language de la requête (« en », « en-US »…
donnent l'anglais ; tout le reste, ou rien, donne le français). Un middleware
la place dans une variable de contexte ; tr() choisit le texte au moment où
l'erreur est construite.
"""

from __future__ import annotations

from contextvars import ContextVar

LANGUAGES = ("fr", "en")
DEFAULT = "fr"

current_language: ContextVar[str] = ContextVar("maillon_language", default=DEFAULT)


def negotiate(header: str | None) -> str:
    """Choisit fr ou en d'après Accept-Language, en respectant les poids q."""
    best, best_weight = DEFAULT, -1.0
    for part in (header or "").split(","):
        pieces = part.strip().split(";")
        tag = pieces[0].strip().lower()
        if not tag:
            continue
        weight = 1.0
        for param in pieces[1:]:
            name, _, value = param.strip().partition("=")
            if name == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        language = tag.split("-")[0]
        if language in LANGUAGES and weight > best_weight:
            best, best_weight = language, weight
    return best


def tr(fr: str, en: str) -> str:
    return en if current_language.get() == "en" else fr


class LanguageMiddleware:
    """Middleware ASGI : fixe la langue de la requête d'après Accept-Language.

    La réponse porte Content-Language, pour que le client sache ce qu'il a reçu.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        header = dict(scope.get("headers") or []).get(b"accept-language", b"").decode("latin-1")
        language = negotiate(header)
        current_language.set(language)

        async def send_with_language(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append((b"content-language", language.encode()))
                headers.append((b"vary", b"Accept-Language"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_language if scope["type"] == "http" else send)
