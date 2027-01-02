"""Remise en ordre au démarrage.

L'ordonnanceur garde les tâches en cours en mémoire. Si le serveur s'arrête
pendant une requête (mise à jour, panne), la base garde une tâche « en cours »,
des crédits bloqués et une machine occupée que plus personne ne libérera. Il n'y
a qu'un processus serveur : au démarrage, tout ce qui est « en cours » est orphelin.
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from app import billing

logger = logging.getLogger("maillon.recovery")


async def recover_interrupted_jobs(session_factory) -> int:
    """Clôt les tâches interrompues, rend les crédits et libère les machines."""
    async with session_factory() as db:
        interrupted = set(
            (
                await db.execute(
                    text(
                        "UPDATE jobs SET status = 'failed', finished_at = now(), error_code = 'server_restart', "
                        "error_message = 'Serveur redémarré pendant la tâche.' "
                        "WHERE status IN ('queued', 'assigned', 'running') RETURNING id"
                    )
                )
            ).scalars()
        )
        await db.execute(
            text(
                "UPDATE job_attempts SET status = 'failed', finished_at = now(), "
                "error_message = 'Serveur redémarré.' WHERE finished_at IS NULL"
            )
        )
        await db.execute(text("UPDATE machines SET current_job_id = NULL WHERE current_job_id IS NOT NULL"))
        held = (
            await db.execute(text("SELECT id, status::text AS status FROM jobs WHERE reserved <> 0"))
        ).all()
        await db.commit()
    for job in held:
        # Réponse obtenue juste avant l'arrêt : elle est due. Sinon, tout est rendu.
        if job.status == "succeeded":
            await billing.settle(session_factory, job.id)
        else:
            await billing.release(session_factory, job.id)
    total = len(interrupted | {job.id for job in held})
    if total:
        logger.warning("%d tâche(s) interrompue(s) par un redémarrage : crédits et machines libérés.", total)
    return total
