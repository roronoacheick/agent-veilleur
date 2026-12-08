"""Assemblage de l'agent à partir de la configuration (point de composition unique)."""

from __future__ import annotations

import os
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from veilleur.api_client import OpportunityStore, make_api
from veilleur.collectors import (
    CalendarCollector,
    CollectorRegistry,
    EntityAnniversaryCollector,
    FootballDataCollector,
    PoliteFetcher,
    RssCollector,
    TheSportsDbCollector,
    WikipediaTopCollector,
)
from veilleur.config import Settings, load_pipeline_config, load_sources
from veilleur.llm import AssessmentCache, FakeProvider, LlmProvider, LlmScorer, build_provider
from veilleur.pipeline import Pipeline
from veilleur.runtime import FileJournal, Journal, RunLock, StateStore
from veilleur.security import InjectionDetector, load_security_config


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value is not None else None


@dataclass
class Agent:
    pipeline: Pipeline
    api: OpportunityStore
    fetcher: PoliteFetcher
    llm_cache: AssessmentCache
    journal: Journal
    state: StateStore
    run_lock: RunLock

    def close(self) -> None:
        self.fetcher.close()
        self.api.close()
        self.llm_cache.close()
        self.journal.close()
        self.state.close()


def build_agent(
    settings: Settings,
    *,
    api: OpportunityStore | None = None,
    web_client: httpx.Client | None = None,
    llm_provider: LlmProvider | None = None,
    journal: Journal | None = None,
    state: StateStore | None = None,
    mirror_journal_to_log: bool = False,
) -> Agent:
    config = load_pipeline_config(settings.pipeline_file)
    sources = load_sources(settings.sources_file)
    detector = InjectionDetector(load_security_config(settings.security_file))
    api = api or make_api(settings)
    fetcher = PoliteFetcher(settings.user_agent, config.collection, client=web_client)
    registry = CollectorRegistry(
        [
            RssCollector(
                fetcher,
                max_items=config.collection.max_items_per_source,
                max_queries=config.collection.max_queries_per_source,
            ),
            CalendarCollector(settings.config_dir),
            EntityAnniversaryCollector(),
            TheSportsDbCollector(fetcher, _secret(settings.thesportsdb_api_key)),
            FootballDataCollector(fetcher, _secret(settings.football_data_api_key)),
            WikipediaTopCollector(fetcher),
        ]
    )

    model = settings.llm_model or config.llm.model_for(settings.llm_provider)
    if llm_provider is None:
        llm_provider = (
            FakeProvider(model=model)  # même modèle déclaré : coût simulé réaliste
            if settings.llm_provider == "fake"
            else build_provider(
                settings.llm_provider,
                model=model,
                effort=config.llm.effort,
                max_tokens=config.llm.max_output_tokens,
                api_key=settings.llm_api_key,
            )
        )
    cache = AssessmentCache(settings.data_dir / "llm_cache.sqlite3", config.llm.cache_ttl_hours)
    scorer = LlmScorer(llm_provider, config.llm, cache)

    # Règle 7 : journal de confiance ; les clés connues sont masquées par précaution.
    env_keys = [os.getenv(name, "") for name in ("ANTHROPIC_API_KEY", "GROQ_API_KEY")]
    secrets = [*settings.secret_values(), *env_keys]
    journal = journal or FileJournal(
        settings.logs_dir, secrets=secrets, mirror_to_log=mirror_journal_to_log
    )
    state = state or StateStore(settings.state_file)  # règle 9 : point de reprise
    pipeline = Pipeline(
        api,
        sources,
        config,
        registry,
        detector=detector,
        llm=scorer,
        journal=journal,
        state=state,
    )
    return Agent(pipeline, api, fetcher, cache, journal, state, RunLock(settings.run_lock_file))
