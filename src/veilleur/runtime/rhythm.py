"""Rythme des cycles : souvent quand c'est utile, peu quand rien ne bouge.

Une règle fixe, jamais le LLM : à la fin de chaque cycle, l'intervalle jusqu'au suivant
dépend de l'heure (jour ou nuit, heure de Paris) et des échéances connues (une
opportunité dont l'événement a lieu aujourd'hui ou demain).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from veilleur.config.pipeline import SchedulerConfig

PARIS = ZoneInfo("Europe/Paris")


@dataclass(frozen=True)
class Pace:
    minutes: int
    reason: str


def next_pace(now: datetime, event_dates: Iterable[date], config: SchedulerConfig) -> Pace:
    local = now.astimezone(PARIS)
    today = local.date()
    soon = sorted(d for d in set(event_dates) if today <= d <= today + timedelta(days=1))
    night = config.night_start_hour <= local.hour < config.night_end_hour
    if soon:
        minutes = config.interval_minutes if night else config.soon_interval_minutes
        when = "aujourd'hui" if soon[0] == today else "demain"
        return Pace(minutes, f"événement suivi {when} ({len(soon)} au total)")
    if night:
        return Pace(config.night_interval_minutes, "nuit sans échéance proche")
    return Pace(config.interval_minutes, "journée sans échéance proche")
