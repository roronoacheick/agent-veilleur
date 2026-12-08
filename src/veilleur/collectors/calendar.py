"""Calendrier éditorial (``config/calendar.yaml``) : journées thématiques, anniversaires,
temps forts connus à l'avance.

Chaque entrée DOIT citer une source (règle 4 : rien d'inventé). L'événement n'est
proposé que lorsqu'il approche (``lookahead_days``), pour laisser le temps de
préparer un contenu sans inonder la base.

Un anniversaire se déclare avec ``since`` (date de l'événement d'origine) : l'agent
calcule lui-même le nombre d'années (« 33e anniversaire ») et privilégie les
anniversaires ronds.
"""

from __future__ import annotations

import datetime as dt
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import ClassVar, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, model_validator

from veilleur.collectors.anniversaries import next_anniversary, ordinal, roundness
from veilleur.collectors.base import CollectContext, Collector, CollectResult
from veilleur.collectors.structured import Params, load_params
from veilleur.config.sources import SourceConfig
from veilleur.domain.articles import RawItem
from veilleur.domain.models import OpportunityType


class CalendarEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: str = Field(min_length=5, max_length=200)
    description: str = Field(default="", max_length=1000)
    date: dt.date | None = None  # événement ponctuel
    month_day: str | None = Field(default=None, pattern=r"^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
    since: dt.date | None = None  # anniversaire : date de l'événement d'origine
    type: OpportunityType = OpportunityType.HIGHLIGHT_DAY
    themes: tuple[str, ...] = Field(min_length=1)
    source_url: HttpUrl  # obligatoire : pas de source, pas d'événement
    publisher: str = Field(min_length=2, max_length=120)

    @model_validator(mode="after")
    def _one_date(self) -> Self:
        given = [x for x in (self.date, self.month_day, self.since) if x is not None]
        if len(given) != 1:
            raise ValueError(
                "un événement définit 'date' (ponctuel), 'month_day' (annuel) "
                "ou 'since' (anniversaire)"
            )
        if self.since is not None and self.type != OpportunityType.ANNIVERSARY:
            raise ValueError("'since' est réservé au type 'anniversary'")
        return self

    def years_at(self, occurrence: dt.date) -> int | None:
        return occurrence.year - self.since.year if self.since is not None else None

    def next_occurrence(self, today: dt.date) -> dt.date | None:
        if self.since is not None:
            found = next_anniversary(self.since, today)
            return found[0] if found else None
        if self.date is not None:
            return self.date if self.date >= today else None
        assert self.month_day is not None
        month, day = (int(x) for x in self.month_day.split("-"))
        for year in (today.year, today.year + 1):
            try:
                candidate = dt.date(year, month, day)
            except ValueError:  # 29 février d'une année non bissextile
                continue
            if candidate >= today:
                return candidate
        return None


class CalendarFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    events: list[CalendarEvent] = []


class CalendarParams(Params):
    path: str = "calendar.yaml"  # relatif au dossier de configuration
    lookahead_days: int = Field(default=14, ge=0, le=365)


class CalendarCollector(Collector):
    kinds: ClassVar[frozenset[str]] = frozenset({"calendar"})

    def __init__(self, config_dir: Path) -> None:
        self._config_dir = config_dir

    def collect(self, source: SourceConfig, ctx: CollectContext) -> CollectResult:
        result = CollectResult()
        params = load_params(CalendarParams, source, result)
        if params is None:
            return result
        path = self._config_dir / params.path
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            calendar = CalendarFile.model_validate(raw)
        except (OSError, yaml.YAMLError, ValidationError) as exc:
            result.errors.append(f"calendrier illisible ({path}) : {type(exc).__name__}")
            return result

        today = ctx.now.date()
        wanted = {t.slug for t in ctx.themes_for(source)}
        for event in calendar.events:
            themes = tuple(t for t in event.themes if t in wanted)
            occurrence = event.next_occurrence(today)
            if not themes or occurrence is None:
                continue
            if (occurrence - today).days > params.lookahead_days:
                continue
            years = event.years_at(occurrence)
            result.items.append(
                RawItem(
                    source_id=source.id,
                    publisher=event.publisher,
                    url=str(event.source_url),
                    title=event.title if years is None else f"{years} ans : {event.title}",
                    summary=_summary(event, occurrence),
                    # Date de collecte : le calendrier n'a pas de date de publication.
                    published_at=datetime.combine(today, time(0, 0), tzinfo=UTC),
                    language=source.language,
                    reliability=source.reliability,
                    theme_slugs=themes,
                    event_date=occurrence,
                    type_hint=event.type,
                    popularity=None if years is None else roundness(years),
                )
            )
        return result


def _summary(event: CalendarEvent, occurrence: date) -> str:
    when = f"Le {occurrence:%d/%m/%Y}"
    years = event.years_at(occurrence)
    if years is not None and event.since is not None:
        when += f", {ordinal(years)} anniversaire ({event.since:%d/%m/%Y})"
    return f"{when} : {event.description or event.title}"[:1000]
