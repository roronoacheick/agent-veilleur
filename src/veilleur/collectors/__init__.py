"""Collectors : un par type de source, tous derrière la même interface."""

from veilleur.collectors.base import CollectContext, Collector, CollectResult
from veilleur.collectors.http import FetchDeniedError, FetchError, PoliteFetcher
from veilleur.collectors.registry import CollectorRegistry
from veilleur.collectors.rss import RssCollector

__all__ = [
    "CollectContext",
    "CollectResult",
    "Collector",
    "CollectorRegistry",
    "FetchDeniedError",
    "FetchError",
    "PoliteFetcher",
    "RssCollector",
]
