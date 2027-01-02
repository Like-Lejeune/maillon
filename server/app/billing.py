"""Facturation des tâches : réserve, règlement, remboursement.

Le client paie d'avance (crédits). Pour chaque requête :

1. **Réserve.** Avant d'envoyer la tâche, on bloque le pire cas : les tokens
   d'entrée estimés largement et le maximum de tokens de sortie. Le solde
   disponible n'est pas débité, seulement bloqué (balances.reserved). Deux
   requêtes simultanées ne peuvent donc pas dépenser le même crédit.
2. **Règlement.** Si la tâche réussit, on débite le coût réel, calculé sur les
   tokens comptés par le moteur et plafonné à la réserve, et on libère la
   réserve. Dans la même
   transaction, trois lignes de registre dont la somme est nulle :
   job_debit (client, négatif), provider_earning (fournisseur, en attente)
   et commission (plateforme).
3. **Remboursement.** Si la tâche échoue, la réserve est libérée : le client
   ne paie rien.

Tous les montants sont en micro-crédits (1 crédit = 1 000 000). Les prix du
catalogue sont en micro-crédits par million de tokens.
"""

from __future__ import annotations

import json
import logging
import math
import uuid
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from sqlalchemy import text

logger = logging.getLogger("maillon.billing")

# Sortie maximale quand le client ne fixe pas max_tokens : elle borne la réserve.
DEFAULT_MAX_TOKENS = 1024
# Estimation prudente des tokens d'entrée : 1 token pour 2 caractères
# (en pratique plutôt 3 à 4 en français et en anglais), plus une marge fixe
# pour le gabarit de conversation.
CHARS_PER_TOKEN = 2
TEMPLATE_TOKENS = 32
# Verrou du compte plateforme, pour que son solde courant reste juste.
PLATFORM_LOCK = 4_242_001


class InsufficientCredits(Exception):
    def __init__(self, needed: int, spendable: int) -> None:
        super().__init__(f"besoin de {needed}, disponible {spendable}")
        self.needed = needed
        self.spendable = spendable


@dataclass
class Charge:
    cost: int
    provider_earning: int
    commission: int


def price(tokens: int, per_million: int) -> Decimal:
    return Decimal(tokens) * Decimal(per_million) / Decimal(1_000_000)


def job_cost(prompt_tokens: int, completion_tokens: int, price_input: int, price_output: int) -> int:
    """Coût d'une tâche en micro-crédits, arrondi au micro-crédit supérieur."""
    total = price(prompt_tokens, price_input) + price(completion_tokens, price_output)
    return int(math.ceil(total))


def estimate_input_tokens(messages: list[dict]) -> int:
    characters = sum(len(json.dumps(message, ensure_ascii=False)) for message in messages)
    return math.ceil(characters / CHARS_PER_TOKEN) + TEMPLATE_TOKENS


def reserve_amount(messages: list[dict], max_tokens: int, price_input: int, price_output: int) -> int:
    return job_cost(estimate_input_tokens(messages), max_tokens, price_input, price_output)


def split(cost: int, commission_rate: Decimal) -> Charge:
    """Part du fournisseur arrondie à l'inférieur ; le reste va à la plateforme."""
    earning = int((Decimal(cost) * (1 - commission_rate)).to_integral_value(rounding=ROUND_FLOOR))
    return Charge(cost=cost, provider_earning=earning, commission=cost - earning)


async def reserve(db, user_id: uuid.UUID, job_id: uuid.UUID, amount: int) -> None:
    """Bloque `amount` sur le solde du client, ou lève InsufficientCredits."""
    if amount <= 0:
        return
    row = (
        await db.execute(
            text(
                """
                UPDATE balances SET reserved = reserved + :amount, updated_at = now()
                WHERE user_id = :user AND available - reserved >= :amount
                RETURNING reserved
                """
            ),
            {"user": user_id, "amount": amount},
        )
    ).first()
    if row is None:
        spendable = (
            await db.execute(
                text("SELECT available - reserved FROM balances WHERE user_id = :user"), {"user": user_id}
            )
        ).scalar_one_or_none()
        await db.rollback()
        raise InsufficientCredits(amount, max(spendable or 0, 0))
    await db.execute(text("UPDATE jobs SET reserved = :amount WHERE id = :job"), {"job": job_id, "amount": amount})
    await db.commit()


async def release(session_factory, job_id: uuid.UUID) -> None:
    """Rend la réserve d'une tâche qui n'a pas abouti. Sans effet si déjà fait."""
    async with session_factory() as db:
        job = (
            await db.execute(
                text("SELECT client_id, reserved FROM jobs WHERE id = :job FOR UPDATE"), {"job": job_id}
            )
        ).first()
        if job is None or not job.reserved:
            await db.rollback()
            return
        await db.execute(text("UPDATE jobs SET reserved = 0 WHERE id = :job"), {"job": job_id})
        await db.execute(
            text("UPDATE balances SET reserved = reserved - :amount, updated_at = now() WHERE user_id = :u"),
            {"amount": job.reserved, "u": job.client_id},
        )
        await db.commit()


async def settle(session_factory, job_id: uuid.UUID) -> Charge | None:
    """Débite le coût réel d'une tâche réussie et répartit l'argent.

    Une seule transaction : réserve libérée, client débité, fournisseur crédité
    en attente, commission enregistrée. L'index ledger_job_once_idx empêche de
    facturer deux fois la même tâche.
    """
    async with session_factory() as db:
        job = (
            await db.execute(
                text(
                    """
                    SELECT j.client_id, j.reserved, j.prompt_tokens, j.completion_tokens, j.cost,
                           md.price_input_per_mtok, md.price_output_per_mtok, m.provider_id
                    FROM jobs j
                    JOIN models md ON md.id = j.model_id
                    LEFT JOIN machines m ON m.id = j.machine_id
                    WHERE j.id = :job AND j.status = 'succeeded'
                    FOR UPDATE OF j
                    """
                ),
                {"job": job_id},
            )
        ).mappings().first()
        if job is None or job["cost"] is not None:
            await db.rollback()
            return None

        cost = job_cost(
            job["prompt_tokens"] or 0,
            job["completion_tokens"] or 0,
            job["price_input_per_mtok"],
            job["price_output_per_mtok"],
        )
        balance = (
            await db.execute(
                text("SELECT available, reserved FROM balances WHERE user_id = :u FOR UPDATE"),
                {"u": job["client_id"]},
            )
        ).mappings().one()
        reserved = job["reserved"] or 0
        if cost > reserved:
            # Les tokens sont comptés par la machine : on ne facture jamais plus
            # que la réserve, calculée par le serveur avec une estimation large.
            # Un agent qui gonflerait ses chiffres ne peut donc pas vider un compte.
            logger.warning("Tâche %s : coût %s plafonné à la réserve %s.", job_id, cost, reserved)
            cost = reserved

        rate = Decimal(
            str(
                (
                    await db.execute(text("SELECT value FROM settings WHERE key = 'commission_rate'"))
                ).scalar_one_or_none()
                or "0.20"
            )
        )
        charge = split(cost, rate)
        client_after = balance["available"] - cost

        await db.execute(
            text(
                "UPDATE balances SET available = :after, reserved = reserved - :reserved, updated_at = now() "
                "WHERE user_id = :u"
            ),
            {"after": client_after, "reserved": reserved, "u": job["client_id"]},
        )
        await db.execute(
            text("UPDATE jobs SET cost = :cost, reserved = 0 WHERE id = :job"), {"cost": cost, "job": job_id}
        )
        if cost > 0:
            await _entry(db, "user", job["client_id"], "job_debit", -cost, client_after, job_id)
        if charge.provider_earning > 0 and job["provider_id"] is not None:
            pending = (
                await db.execute(
                    text(
                        """
                        INSERT INTO balances (user_id, pending) VALUES (:u, :amount)
                        ON CONFLICT (user_id) DO UPDATE
                            SET pending = balances.pending + EXCLUDED.pending, updated_at = now()
                        RETURNING available + pending
                        """
                    ),
                    {"u": job["provider_id"], "amount": charge.provider_earning},
                )
            ).scalar_one()
            await _entry(db, "user", job["provider_id"], "provider_earning", charge.provider_earning, pending, job_id)
        elif charge.provider_earning > 0:
            # Pas de machine connue (ne devrait pas arriver) : tout va à la plateforme.
            charge = Charge(cost=cost, provider_earning=0, commission=cost)
        if charge.commission > 0:
            await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PLATFORM_LOCK})
            platform = (
                await db.execute(
                    text(
                        "SELECT balance_after FROM ledger_entries WHERE account = 'platform' "
                        "ORDER BY id DESC LIMIT 1"
                    )
                )
            ).scalar_one_or_none() or 0
            await _entry(db, "platform", None, "commission", charge.commission, platform + charge.commission, job_id)
        await db.commit()
        return charge


async def topup(db, user_id: uuid.UUID, amount: int, note: str | None, created_by: uuid.UUID | None = None) -> int:
    """Ajoute des crédits (paiement reçu hors plateforme, saisi par un admin)."""
    if amount <= 0:
        raise ValueError("Le montant doit être positif.")
    after = (
        await db.execute(
            text(
                """
                INSERT INTO balances (user_id, available) VALUES (:u, :amount)
                ON CONFLICT (user_id) DO UPDATE
                    SET available = balances.available + EXCLUDED.available, updated_at = now()
                RETURNING available
                """
            ),
            {"u": user_id, "amount": amount},
        )
    ).scalar_one()
    await db.execute(
        text(
            "INSERT INTO ledger_entries (account, user_id, type, amount, balance_after, note, created_by) "
            "VALUES ('user', :u, 'topup', :amount, :after, :note, :by)"
        ),
        {"u": user_id, "amount": amount, "after": after, "note": note, "by": created_by},
    )
    return after


async def _entry(db, account, user_id, kind, amount, balance_after, job_id) -> None:
    await db.execute(
        text(
            "INSERT INTO ledger_entries (account, user_id, type, amount, balance_after, job_id) "
            "VALUES (CAST(:account AS ledger_account), :u, CAST(:kind AS ledger_type), :amount, :after, :job)"
        ),
        {"account": account, "u": user_id, "kind": kind, "amount": amount, "after": balance_after, "job": job_id},
    )
