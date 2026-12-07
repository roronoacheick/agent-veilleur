"""Assemblage de l'agent à partir de la configuration (point de composition unique)."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from veilleur.api_client import ApiClient
from veilleur.collectors import CollectorRegistry, PoliteFetcher, RssCollector
from veilleur.config import Settings, load_pipeline_config, load_sources
from veilleur.llm import AssessmentCache, FakeProvider, LlmProvider, LlmScorer, build_provider
from veilleur.pipeline import Pipeline
from veilleur.security import InjectionDetector, load_security_config


@dataclass
class Agent:
    pipeline: Pipeline
    api: ApiClient
    fetcher: PoliteFetcher
    llm_cache: AssessmentCache

    def close(self) -> None:
        self.fetcher.close()
        self.api.close()
        self.llm_cache.close()


def build_agent(
    settings: Settings,
    *,
    api: ApiClient | None = None,
    web_client: httpx.Client | None = None,
    llm_provider: LlmProvider | None = None,
) -> Agent:
    config = load_pipeline_config(settings.pipeline_file)
    sources = load_sources(settings.sources_file)
    detector = InjectionDetector(load_security_config(settings.security_file))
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

    model = settings.llm_model or config.llm.model
    if llm_provider is None:
        llm_provider = (
            FakeProvider(model=model)  # même modèle déclaré : coût simulé réaliste
            if settings.llm_provider == "fake"
            else build_provider(
                settings.llm_provider,
                model=model,
                effort=config.llm.effort,
                max_tokens=config.llm.max_output_tokens,
            )
        )
    cache = AssessmentCache(settings.data_dir / "llm_cache.sqlite3", config.llm.cache_ttl_hours)
    scorer = LlmScorer(llm_provider, config.llm, cache)
    pipeline = Pipeline(api, sources, config, registry, detector=detector, llm=scorer)
    return Agent(pipeline, api, fetcher, cache)
