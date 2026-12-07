"""Évaluation des candidats par le LLM : cache d'abord, lots ensuite, budget toujours.

Ordre de sobriété : (1) cache — un article déjà évalué n'est jamais renvoyé ;
(2) regroupement en lots — le prompt système n'est payé qu'une fois puis lu en cache ;
(3) budget de tokens par run — au-delà, repli heuristique explicite dans les logs.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from pydantic import ValidationError

from veilleur.config.pipeline import LlmConfig
from veilleur.llm.cache import AssessmentCache
from veilleur.llm.prompts import SystemPrompt, estimate_tokens, load_system_prompt, render_batch
from veilleur.llm.providers import LlmError, LlmProvider
from veilleur.llm.schemas import Assessment, LlmItem, LlmStats, Usage

_EST_OUTPUT_PER_ITEM = 150  # tokens de sortie estimés par article (réflexion comprise)


class LlmScorer:
    def __init__(
        self,
        provider: LlmProvider,
        config: LlmConfig,
        cache: AssessmentCache,
        system_prompt: SystemPrompt | None = None,
    ) -> None:
        self.provider = provider
        self.config = config
        self.cache = cache
        self.system = system_prompt or load_system_prompt(config.prompt_version)

    def new_stats(self) -> LlmStats:
        return LlmStats(
            provider=self.provider.name,
            model=self.provider.model,
            prompt_version=self.system.version,
            prompt_sha=self.system.sha,
        )

    @property
    def system_tokens(self) -> int:
        return estimate_tokens(self.system.text)

    def assess(
        self, items: list[LlmItem], now: datetime, stats: LlmStats
    ) -> tuple[dict[str, Assessment], set[str]]:
        """Renvoie les évaluations valides (par ``cache_key``) et les clés servies par le cache."""
        results: dict[str, Assessment] = {}
        from_cache: set[str] = set()
        pending: list[LlmItem] = []
        for item in items:
            cached = self.cache.get(item.cache_key, now)
            if cached is not None:
                results[item.cache_key] = cached
                from_cache.add(item.cache_key)
                stats.items_from_cache += 1
            else:
                pending.append(item)

        size = self.config.batch_size
        for start in range(0, len(pending), size):
            batch = [
                replace(it, id=f"a{i + 1}") for i, it in enumerate(pending[start : start + size])
            ]
            user = render_batch(batch)
            estimate = (
                estimate_tokens(user) + self.system_tokens + _EST_OUTPUT_PER_ITEM * len(batch)
            )
            if stats.usage.total + estimate > self.config.run_token_budget:
                stats.budget_exhausted = True
                stats.items_fallback += len(pending) - start
                break

            try:
                response = self.provider.assess(self.system, user, batch)
            except LlmError as exc:
                stats.failures.append(str(exc))
                stats.items_fallback += len(batch)
                continue
            stats.calls += 1
            stats.items_sent += len(batch)
            self._account(stats, response.usage)

            by_id = {a.id: a for a in (response.output.assessments if response.output else [])}
            for item in batch:
                out = by_id.get(item.id)
                if out is None:
                    stats.items_invalid += 1
                    continue
                try:
                    assessment = Assessment.from_output(out)
                except ValidationError:
                    stats.items_invalid += 1
                    continue
                results[item.cache_key] = assessment
                self.cache.put(item.cache_key, assessment, now)
        return results, from_cache

    def _account(self, stats: LlmStats, usage: Usage) -> None:
        stats.usage += usage
        pricing = self.config.pricing_usd_per_mtok.get(self.provider.model)
        if pricing is None:
            return
        stats.cost_usd += (
            usage.input_tokens * pricing.input
            + usage.output_tokens * pricing.output
            + usage.cache_read_tokens * pricing.cache_read
            + usage.cache_write_tokens * pricing.cache_write
        ) / 1_000_000
