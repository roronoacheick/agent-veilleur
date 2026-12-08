"""Collectors : un par type de source, tous derrière la même interface."""

from veilleur.collectors.anniversaries import EntityAnniversaryCollector
from veilleur.collectors.base import CollectContext, Collector, CollectResult
from veilleur.collectors.calendar import CalendarCollector
from veilleur.collectors.http import FetchDeniedError, FetchError, PoliteFetcher
from veilleur.collectors.registry import CollectorRegistry
from veilleur.collectors.rss import RssCollector
from veilleur.collectors.sports_api import FootballDataCollector, TheSportsDbCollector
from veilleur.collectors.trends import WikipediaTopCollector

__all__ = [
    "CalendarCollector",
    "CollectContext",
    "CollectResult",
    "Collector",
    "CollectorRegistry",
    "EntityAnniversaryCollector",
    "FetchDeniedError",
    "FetchError",
    "FootballDataCollector",
    "PoliteFetcher",
    "RssCollector",
    "TheSportsDbCollector",
    "WikipediaTopCollector",
]
