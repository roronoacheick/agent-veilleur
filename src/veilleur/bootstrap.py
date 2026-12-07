"""Assemblage de l'agent à partir de la configuration (point de composition unique)."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from veilleur.api_client import ApiClient
from veilleur.collectors import CollectorRegistry, PoliteFetcher, RssCollector
from veilleur.config import Settings, load_pipeline_config, load_sources
from veilleur.pipeline import Pipeline


@dataclass
class Agent:
    pipeline: Pipeline
    api: ApiClient
    fetcher: PoliteFetcher

    def close(self) -> None:
        self.fetcher.close()
        self.api.close()


def build_agent(
    settings: Settings,
    *,
    api: ApiClient | None = None,
    web_client: httpx.Client | None = None,
) -> Agent:
    config = load_pipeline_config(settings.pipeline_file)
    sources = load_sources(settings.sources_file)
    api = api or ApiClient.from_settings(settings)
    fetcher = PoliteFetcher(settings.user_agent, config.collection, client=web_client)
    registry = CollectorRegistry(
        [
            RssCollector(
                fetcher,
                max_items=config.collection.max_items_per_source,
                max_queries=config.collection.max_queries_per_source,
            )
        ]
    )
    return Agent(Pipeline(api, sources, config, registry), api, fetcher)
