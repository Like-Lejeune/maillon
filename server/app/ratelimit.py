"""Limite de requêtes par minute et par clé API (api_keys.rate_limit_per_min)."""

import time

from redis.asyncio import Redis

from app.errors import ApiError
from app.i18n import tr


async def check_rate_limit(redis: Redis, key_id, limit: int) -> None:
    now = time.time()
    bucket = f"rate:{key_id}:{int(now // 60)}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(bucket)
        pipe.expire(bucket, 120)
        count, _ = await pipe.execute()
    if count > limit:
        raise ApiError(
            429,
            "rate_limit_error",
            tr(
                f"Limite de {limit} requêtes par minute atteinte pour cette clé. Réessayez dans un instant.",
                f"Limit of {limit} requests per minute reached for this key. Try again shortly.",
            ),
            code="rate_limit_exceeded",
            headers={"Retry-After": str(60 - int(now % 60))},
        )
