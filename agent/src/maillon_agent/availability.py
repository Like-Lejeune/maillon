"""Quand la machine accepte du travail : le propriétaire reste maître de sa machine.

Deux réglages, cumulables :

- MAILLON_HOURS : plages horaires où la machine travaille, à l'heure locale.
  Exemples : « 18-08 » (le soir et la nuit), « 12:30-14:00,20-07 ».
  Vide : à toute heure.
- MAILLON_IDLE_ONLY=1 : seulement quand le propriétaire n'utilise pas sa machine.
  La machine est jugée occupée quand le processeur dépasse
  MAILLON_IDLE_CPU_PERCENT (30 % par défaut) en dehors des tâches Maillon ;
  elle redevient disponible après MAILLON_IDLE_MINUTES (2 par défaut) de calme.

Hors de ces conditions, l'agent annonce « accepting: false » au serveur, qui ne
lui confie plus rien, et décharge le modèle pour rendre la mémoire vive.
Une tâche déjà commencée va toujours à son terme.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime

_RANGE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*-\s*(\d{1,2})(?::(\d{2}))?\s*$")


class AvailabilityError(ValueError):
    pass


def parse_hours(spec: str) -> list[tuple[int, int]]:
    """« 18-08,12:30-14 » → [(1080, 480), (750, 840)], en minutes depuis minuit."""
    ranges = []
    for part in filter(None, (piece.strip() for piece in (spec or "").split(","))):
        match = _RANGE.match(part)
        if not match:
            raise AvailabilityError(f"Plage horaire invalide : « {part} » (attendu par exemple 18-08 ou 18:30-07:00).")
        h1, m1, h2, m2 = (int(group or 0) for group in match.groups())
        if h1 > 24 or h2 > 24 or m1 > 59 or m2 > 59:
            raise AvailabilityError(f"Heure invalide dans « {part} ».")
        start, end = (h1 * 60 + m1) % 1440, (h2 * 60 + m2) % 1440
        if start == end:
            raise AvailabilityError(f"Plage vide : « {part} ».")
        ranges.append((start, end))
    return ranges


def within(ranges: list[tuple[int, int]], now: datetime) -> bool:
    if not ranges:
        return True
    minute = now.hour * 60 + now.minute
    for start, end in ranges:
        if start < end and start <= minute < end:
            return True
        if start > end and (minute >= start or minute < end):  # passe minuit
            return True
    return False


@dataclass
class Availability:
    hours: list[tuple[int, int]] = field(default_factory=list)
    idle_only: bool = False
    idle_cpu_percent: float = 30.0
    idle_seconds: float = 120.0
    # État du mode « machine inoccupée »
    _owner_active: bool = field(default=False, init=False)
    _calm_since: float | None = field(default=None, init=False)

    @classmethod
    def from_env(cls) -> "Availability":
        def number(name: str, default: float) -> float:
            raw = os.environ.get(name, "").strip()
            if not raw:
                return default
            try:
                return float(raw)
            except ValueError:
                raise AvailabilityError(f"{name} invalide : {raw}") from None

        return cls(
            hours=parse_hours(os.environ.get("MAILLON_HOURS", "")),
            idle_only=os.environ.get("MAILLON_IDLE_ONLY", "").strip().lower() in ("1", "true", "oui", "yes"),
            idle_cpu_percent=number("MAILLON_IDLE_CPU_PERCENT", 30.0),
            idle_seconds=number("MAILLON_IDLE_MINUTES", 2.0) * 60,
        )

    def describe(self) -> str:
        parts = []
        if self.hours:
            parts.append("heures " + ", ".join(f"{s // 60:02d}:{s % 60:02d}-{e // 60:02d}:{e % 60:02d}" for s, e in self.hours))
        if self.idle_only:
            parts.append(f"machine inoccupée (processeur < {self.idle_cpu_percent:.0f} %)")
        return " ; ".join(parts) or "à toute heure"

    def observe(self, owner_cpu_percent: float | None, monotonic: float) -> None:
        """Enregistre la charge du processeur hors Maillon (None : mesure non fiable, ignorée)."""
        if not self.idle_only or owner_cpu_percent is None:
            return
        if owner_cpu_percent >= self.idle_cpu_percent:
            self._owner_active = True
            self._calm_since = None
        elif self._owner_active:
            if self._calm_since is None:
                self._calm_since = monotonic
            elif monotonic - self._calm_since >= self.idle_seconds:
                self._owner_active = False
                self._calm_since = None

    def status(self, now: datetime) -> tuple[bool, str | None]:
        """(accepte du travail, raison sinon)."""
        if not within(self.hours, now):
            return False, "hors des heures choisies"
        if self.idle_only and self._owner_active:
            return False, "le propriétaire utilise la machine"
        return True, None


class CpuSampler:
    """Charge du processeur depuis la mesure précédente, en pour cent."""

    def __init__(self) -> None:
        import psutil

        self._psutil = psutil
        psutil.cpu_percent(interval=None)  # première mesure : sert de point de départ

    def __call__(self) -> float:
        return float(self._psutil.cpu_percent(interval=None))
