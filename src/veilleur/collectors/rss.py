"""Collector RSS / Atom.

- ``rss``        : flux à URL fixe.
- ``rss_search`` : flux de recherche paramétré par ``{query}``, interrogé pour chaque
  entité suivie des thématiques couvertes (une nouvelle thématique est donc couverte
  sans configuration supplémentaire).
"""

from __future__ import annotations

import calendar
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote_plus

import feedparser

from veilleur.collectors.base import CollectContext, Collector, CollectResult
from veilleur.collectors.http import FetchDeniedError, FetchError, PoliteFetcher
from veilleur.config.sources import SourceConfig
from veilleur.domain.articles import RawItem
from veilleur.domain.models import Entity


class RssCollector(Collector):
    kinds = frozenset({"rss", "rss_search"})

    def __init__(self, fetcher: PoliteFetcher, *, max_items: int = 50, max_queries: int = 10):
        self._fetcher = fetcher
        self._max_items = max_items
        self._max_queries = max_queries

    def collect(self, source: SourceConfig, ctx: CollectContext) -> CollectResult:
        result = CollectResult()
        if source.kind == "rss" and source.url is not None:
            self._collect_feed(str(source.url), source, None, result)
        elif source.kind == "rss_search" and source.url_template is not None:
            for entity in ctx.entities_for(source)[: self._max_queries]:
                url = source.url_template.replace("{query}", quote_plus(f'"{entity.name}"'))
                self._collect_feed(url, source, entity, result)
                if result.denied:  # même domaine : inutile d'insister
                    break
        else:
            result.errors.append(f"source {source.id} : 'url' ou 'url_template' manquant")
        return result

    def _collect_feed(
        self, url: str, source: SourceConfig, entity: Entity | None, result: CollectResult
    ) -> None:
        try:
            fetched = self._fetcher.get(url, per_minute=source.rate_limit_per_min)
        except FetchDeniedError as exc:
            result.denied.append((exc.url, exc.reason))
            return
        except FetchError as exc:
            result.errors.append(str(exc))
            return
        result.requests += 1
        if fetched.not_modified:
            result.not_modified += 1
            return

        feed = feedparser.parse(fetched.content)
        if feed.bozo and not feed.entries:
            result.errors.append(f"flux illisible : {url} ({feed.get('bozo_exception')})")
            return
        for entry in feed.entries[: self._max_items]:
            item = _to_raw_item(entry, source, entity)
            if item is not None:
                result.items.append(item)


def _to_raw_item(entry: Any, source: SourceConfig, entity: Entity | None) -> RawItem | None:
    link = entry.get("link") or entry.get("id")
    title = entry.get("title")
    if not link or not title:
        return None

    publisher = source.name
    origin = entry.get("source")
    if isinstance(origin, dict) and origin.get("title"):
        # Agrégateurs : l'éditeur d'origine est indiqué par <source>.
        publisher = str(origin["title"])
        suffix = f" - {publisher}"
        if title.endswith(suffix):
            title = title[: -len(suffix)]

    return RawItem(
        source_id=source.id,
        publisher=publisher,
        url=str(link),
        title=str(title),
        summary=str(entry.get("summary", "")),
        published_at=_entry_datetime(entry),
        language=source.language,
        reliability=source.reliability,
        theme_slugs=source.themes,
        categories=tuple(str(tag.get("term")) for tag in entry.get("tags", []) if tag.get("term")),
        query_entity_id=entity.id if entity else None,
    )


def _entry_datetime(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        parsed = entry.get(key)
        if parsed:
            return datetime.fromtimestamp(calendar.timegm(parsed), tz=UTC)
    return None
