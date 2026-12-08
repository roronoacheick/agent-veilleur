"""Dates anniversaires : fondation d'un club, naissance d'un joueur, match historique.

Deux origines, aucune codée en dur :
- les **entités suivies** en base : une date exacte dans leurs métadonnées
  (``founded`` pour un club, ``born`` pour un joueur, au format AAAA-MM-JJ) et la page
  qui la prouve (``source_url``). Ajouter un club avec ces champs suffit : son
  anniversaire sera détecté, sans toucher au code ;
- le **calendrier éditorial** (``calendar.yaml``) : un champ ``since`` donne la date de
  l'événement d'origine (finale, titre...), voir ``collectors/calendar.py``.

Règle 4 : pas de date exacte ou pas de source, pas d'anniversaire. Une année seule
(« fondé en 1906 ») ne suffit pas : on ne devine pas le jour.

Les anniversaires « ronds » (10, 25, 50, 100 ans...) sont les meilleures accroches :
ils reçoivent un poids de popularité plus fort.
"""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime, time
from typing import ClassVar
from urllib.parse import urlsplit

from pydantic import Field

from veilleur.collectors.base import CollectContext, Collector, CollectResult
from veilleur.collectors.structured import Params, load_params
from veilleur.config.sources import SourceConfig
from veilleur.domain.articles import RawItem
from veilleur.domain.models import Entity, OpportunityType

# Clé de métadonnée → nature de la date. Un club a une date de fondation, un joueur
# une date de naissance ; d'autres types d'entités peuvent utiliser l'une ou l'autre.
DATE_KEYS = ("founded", "born")


def next_anniversary(origin: dt.date, today: dt.date) -> tuple[dt.date, int] | None:
    """Prochaine date anniversaire (aujourd'hui compris) et nombre d'années fêtées."""
    for year in (today.year, today.year + 1):
        try:
            candidate = origin.replace(year=year)
        except ValueError:  # 29 février : fêté le 28 les années non bissextiles
            candidate = dt.date(year, 2, 28)
        years = year - origin.year
        if candidate >= today and years >= 1:
            return candidate, years
    return None


def roundness(years: int) -> float:
    """Poids d'accroche d'un anniversaire : un centenaire vaut plus qu'un 37e."""
    if years % 25 == 0:
        return 1.0
    if years % 10 == 0:
        return 0.85
    if years % 5 == 0:
        return 0.7
    return 0.45


def ordinal(years: int) -> str:
    return "1er" if years == 1 else f"{years}e"


def parse_date(value: object) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _publisher(url: str) -> str:
    host = urlsplit(url).hostname or "source"
    return "Wikipédia" if host.endswith("wikipedia.org") else host.removeprefix("www.")


def _title(entity: Entity, key: str, years: int) -> str:
    if key == "born":
        return f"{entity.name} fête ses {years} ans"
    return f"{entity.name} fête ses {years} ans d'existence"


def _summary(entity: Entity, key: str, origin: dt.date, occurrence: dt.date, years: int) -> str:
    what = "naissance" if key == "born" else "fondation"
    return (
        f"Le {occurrence:%d/%m/%Y} : {ordinal(years)} anniversaire de la {what} de "
        f"{entity.name} ({origin:%d/%m/%Y})."
    )


class EntityAnniversaryParams(Params):
    lookahead_days: int = Field(default=14, ge=0, le=365)


class EntityAnniversaryCollector(Collector):
    """Anniversaires des entités suivies, calculés depuis leurs métadonnées en base."""

    kinds: ClassVar[frozenset[str]] = frozenset({"entity_anniversaries"})

    def collect(self, source: SourceConfig, ctx: CollectContext) -> CollectResult:
        result = CollectResult()
        params = load_params(EntityAnniversaryParams, source, result)
        if params is None:
            return result
        today = ctx.now.date()
        for theme in ctx.themes_for(source):
            for entity in ctx.entities_by_theme.get(theme.id, []):
                item = self._item(entity, theme.slug, source, today, params.lookahead_days)
                if item is not None:
                    result.items.append(item)
        return result

    def _item(
        self, entity: Entity, theme: str, source: SourceConfig, today: dt.date, lookahead: int
    ) -> RawItem | None:
        url = entity.metadata.get("source_url")
        if not isinstance(url, str) or not url.startswith("https://"):
            return None  # règle 4 : pas de source, pas d'anniversaire
        for key in DATE_KEYS:
            origin = parse_date(entity.metadata.get(key))
            if origin is None:
                continue
            found = next_anniversary(origin, today)
            if found is None or (found[0] - today).days > lookahead:
                continue
            occurrence, years = found
            return RawItem(
                source_id=source.id,
                publisher=_publisher(url),
                url=url,
                title=_title(entity, key, years),
                summary=_summary(entity, key, origin, occurrence, years),
                published_at=datetime.combine(today, time(0, 0), tzinfo=UTC),
                language=source.language,
                reliability=source.reliability,
                theme_slugs=(theme,),
                event_date=occurrence,
                type_hint=OpportunityType.ANNIVERSARY,
                popularity=roundness(years),
            )
        return None
