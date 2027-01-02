"""Routes compatibles OpenAI, authentifiées par clé API.

/v1/chat/completions, réponse complète ou en flux (stream: true) :
- en flux, la réponse est un text/event-stream au format OpenAI
  (chat.completion.chunk), terminé par « data: [DONE] » ;
- tant que rien n'est parti, une erreur garde son vrai statut HTTP (402, 503…) :
  le flux ne s'ouvre qu'au premier morceau de réponse ;
- une erreur après le premier morceau arrive comme un événement « error » ;
- client parti en cours de route : la machine est libérée et rien n'est facturé.
"""

import asyncio
import contextlib
import json
import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import billing
from app.i18n import tr
from app.deps import get_api_key_user, get_db, get_redis
from app.dispatch import JobFailed
from app.errors import ApiError
from app.models import Model
from app.ratelimit import check_rate_limit
from app.schemas import Text

# Au-delà, le texte ne peut pas tenir dans le contexte du modèle (un token fait
# rarement plus de quelques octets). La borne absolue protège aussi le canal des
# machines, qui refuse les messages de plus de 4 Mo.
MAX_BYTES_PER_TOKEN = 20
MAX_PROMPT_BYTES = 2_000_000

router = APIRouter(prefix="/v1", tags=["Inférence"])


@router.get("/models")
async def list_models(
    _auth=Depends(get_api_key_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await db.execute(select(Model).where(Model.is_active.is_(True)).order_by(Model.slug))
    return {
        "object": "list",
        "data": [
            {
                "id": model.slug,
                "object": "model",
                "created": int(model.created_at.timestamp()),
                "owned_by": "maillon",
                "context_length": model.context_length,
                "pricing": {
                    "input": model.price_input_per_mtok,
                    "output": model.price_output_per_mtok,
                },
            }
            for model in result.scalars()
        ],
    }


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: Text = Field(max_length=200_000)


class StreamOptions(BaseModel):
    model_config = ConfigDict(extra="ignore")
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    # Les clients OpenAI envoient parfois d'autres paramètres : ils sont ignorés.
    model_config = ConfigDict(extra="ignore")

    model: Text = Field(min_length=1, max_length=120)
    messages: list[ChatMessage] = Field(min_length=1, max_length=500)
    stream: bool = False
    stream_options: StreamOptions | None = None
    max_tokens: int | None = Field(default=None, ge=1, le=32_768)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    stop: Text | list[Text] | None = None
    seed: int | None = Field(default=None, ge=-(2**63), le=2**63 - 1)

    @field_validator("stop")
    @classmethod
    def _stop_limit(cls, value):
        if isinstance(value, list) and len(value) > 4:
            raise ValueError("4 séquences d'arrêt au plus")
        return value


@router.post("/chat/completions", response_model=None)
async def create_chat_completion(
    payload: ChatCompletionRequest,
    request: Request,
    auth=Depends(get_api_key_user),
    db: AsyncSession = Depends(get_db),
    redis=Depends(get_redis),
) -> dict | StreamingResponse:
    user, api_key = auth
    await check_rate_limit(redis, api_key.id, api_key.rate_limit_per_min)
    model = (
        await db.execute(select(Model).where(Model.slug == payload.model, Model.is_active.is_(True)))
    ).scalar_one_or_none()
    if model is None:
        raise ApiError(
            404,
            "not_found_error",
            tr(
                f"Modèle inconnu : {payload.model}. La liste est sur GET /v1/models.",
                f"Unknown model: {payload.model}. See GET /v1/models for the list.",
            ),
            code="model_not_found",
            param="model",
        )

    size = sum(len(message.content.encode()) for message in payload.messages)
    if size > min(model.context_length * MAX_BYTES_PER_TOKEN, MAX_PROMPT_BYTES):
        raise ApiError(
            400,
            "invalid_request_error",
            tr(
                f"Texte trop long pour ce modèle, limité à {model.context_length} tokens. Découpez-le en plusieurs requêtes.",
                f"Text too long for this model, limited to {model.context_length} tokens. Split it into several requests.",
            ),
            code="context_length_exceeded",
            param="messages",
        )

    forwarded = payload.model_dump(exclude_none=True, exclude={"stream", "stream_options"})
    forwarded["stream"] = payload.stream
    # Sortie bornée : c'est ce qui permet de réserver le pire cas.
    forwarded["max_tokens"] = min(payload.max_tokens or billing.DEFAULT_MAX_TOKENS, model.context_length)
    hold = billing.reserve_amount(
        forwarded["messages"], forwarded["max_tokens"], model.price_input_per_mtok, model.price_output_per_mtok
    )
    job_id = (
        await db.execute(
            text(
                "INSERT INTO jobs (client_id, api_key_id, model_id, request, stream) "
                "VALUES (:client, :key, :model, CAST(:request AS jsonb), :stream) RETURNING id"
            ),
            {"client": user.id, "key": api_key.id, "model": model.id, "request": json.dumps(forwarded),
             "stream": payload.stream},
        )
    ).scalar_one()
    await db.commit()
    try:
        await billing.reserve(db, user.id, job_id, hold)
    except billing.InsufficientCredits as short:
        await db.execute(
            text(
                "UPDATE jobs SET status = 'failed', error_code = 'insufficient_credits', finished_at = now() "
                "WHERE id = :job"
            ),
            {"job": job_id},
        )
        await db.commit()
        raise ApiError(
            402,
            "insufficient_credits",
            tr(
                f"Crédits insuffisants : cette requête peut coûter jusqu'à {_credits(short.needed)} crédit(s), "
                f"il en reste {_credits(short.spendable)} de disponible(s). Rechargez votre compte "
                "ou baissez max_tokens.",
                f"Insufficient credits: this request may cost up to {_credits(short.needed)} credit(s), "
                f"{_credits(short.spendable)} available. Top up your account or lower max_tokens.",
            ),
            code="insufficient_credits",
        )

    dispatcher = request.app.state.dispatcher
    session_factory = request.app.state.session_factory
    if payload.stream:
        include_usage = bool(payload.stream_options and payload.stream_options.include_usage)
        return await _stream(dispatcher, session_factory, job_id, model.slug, forwarded, include_usage)
    try:
        outcome = await dispatcher.run(job_id, model.slug, forwarded)
    except JobFailed as failure:
        await billing.release(session_factory, job_id)
        raise ApiError(failure.status, failure.error_type, tr(failure.message, failure.message_en), code=failure.code)
    except BaseException:
        # Client parti, arrêt du serveur… : la réserve ne doit pas rester bloquée.
        await billing.release(session_factory, job_id)
        raise
    await billing.settle(session_factory, job_id)

    return {
        "id": f"chatcmpl-{job_id.hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model.slug,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": outcome.content},
                "finish_reason": outcome.finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": outcome.prompt_tokens,
            "completion_tokens": outcome.completion_tokens,
            "total_tokens": outcome.prompt_tokens + outcome.completion_tokens,
        },
    }


def _credits(micro: int) -> str:
    return f"{micro / 1_000_000:.6f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- flux (SSE)
async def _next(queue: asyncio.Queue, task: asyncio.Task) -> str | None:
    """Prochain morceau de réponse, ou None quand la tâche est finie et la file vide."""
    if not queue.empty():
        return queue.get_nowait()
    if task.done():
        return None
    getter = asyncio.ensure_future(queue.get())
    try:
        done, _ = await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        getter.cancel()
        raise
    if getter in done:
        return getter.result()
    getter.cancel()
    return queue.get_nowait() if not queue.empty() else None


def _sse(body: dict) -> str:
    return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"


async def _stream(dispatcher, session_factory, job_id, model_slug: str, forwarded: dict, include_usage: bool):
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(dispatcher.run(job_id, model_slug, forwarded, sink=queue))

    async def abandon() -> None:
        if not task.done():
            task.cancel()
        with contextlib.suppress(BaseException):
            await task
        await billing.release(session_factory, job_id)

    # On attend le premier morceau avant d'ouvrir le flux : une erreur qui survient
    # avant (aucune machine, machine en échec…) garde ainsi son vrai statut HTTP.
    try:
        first = await _next(queue, task)
    except BaseException:
        await asyncio.shield(abandon())
        raise
    if first is None and task.exception() is not None:
        failure = task.exception()
        await billing.release(session_factory, job_id)
        if isinstance(failure, JobFailed):
            raise ApiError(failure.status, failure.error_type, tr(failure.message, failure.message_en), code=failure.code)
        raise failure

    chunk_id, created = f"chatcmpl-{job_id.hex}", int(time.time())

    def chunk(delta: dict, finish: str | None = None) -> str:
        return _sse({
            "id": chunk_id, "object": "chat.completion.chunk", "created": created, "model": model_slug,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        })

    async def events():
        try:
            yield chunk({"role": "assistant", "content": ""})
            piece, streamed = first, False
            while piece is not None:
                streamed = True
                yield chunk({"content": piece})
                piece = await _next(queue, task)
            try:
                outcome = task.result()
            except JobFailed as failure:
                await billing.release(session_factory, job_id)
                yield _sse({"error": {"message": tr(failure.message, failure.message_en),
                                      "type": failure.error_type, "code": failure.code}})
                return
            await billing.settle(session_factory, job_id)
            if not streamed and outcome.content:
                # Agent d'avant le flux (0.4) : la réponse arrive d'un bloc, on l'envoie en un morceau.
                yield chunk({"content": outcome.content})
            yield chunk({}, outcome.finish_reason)
            if include_usage:
                yield _sse({
                    "id": chunk_id, "object": "chat.completion.chunk", "created": created, "model": model_slug,
                    "choices": [],
                    "usage": {"prompt_tokens": outcome.prompt_tokens, "completion_tokens": outcome.completion_tokens,
                              "total_tokens": outcome.prompt_tokens + outcome.completion_tokens},
                })
            yield "data: [DONE]\n\n"
        except BaseException:
            # Client parti : on arrête la machine, la réserve est rendue.
            await asyncio.shield(abandon())
            raise

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
