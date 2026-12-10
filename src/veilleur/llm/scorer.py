"""Évaluation des candidats par le LLM : cache d'abord, lots ensuite, budget toujours.

Ordre de sobriété : (1) cache — un article déjà évalué n'est jamais renvoyé ;
(2) regroupement en lots — le prompt système n'est payé qu'une fois puis lu en cache ;
(3) budget de tokens par run et par nuit — au-delà, repli heuristique explicite dans les logs ;
(4) une erreur de format n'est réessayée qu'une fois, sur le même lot.
"""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime

from pydantic import ValidationError

from veilleur.config.pipeline import LlmConfig
from veilleur.domain.charter import Charter
from veilleur.llm.cache import AssessmentCache
from veilleur.llm.prompts import SystemPrompt, estimate_tokens, load_system_prompt, render_batch
from veilleur.llm.providers import LlmError, LlmProvider
from veilleur.llm.schemas import (
    Assessment,
    Attempt,
    LlmCall,
    LlmItem,
    LlmStats,
    ProviderResponse,
    Usage,
)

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
        self.last_error: LlmError | None = None  # échec du dernier appel (None s'il a réussi)
        self._base = self.system

    def use_charter(self, charter: Charter | None) -> None:
        """Ajoute la charte lue dans l'app au prompt système ; sa version entre dans le cache."""
        if charter is None:
            self.system = self._base
            return
        self.system = SystemPrompt(
            f"{self._base.version}+charte-{charter.fingerprint}",
            f"{self._base.text}\n\n{charter.prompt_section()}",
        )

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
        self,
        items: list[LlmItem],
        now: datetime,
        stats: LlmStats,
        budget: int | None = None,
    ) -> tuple[dict[str, Assessment], set[str]]:
        """Renvoie les évaluations valides (par ``cache_key``) et les clés servies par le cache.

        ``budget`` : tokens encore permis à ce cycle (plafond de la nuit déjà entamé) ; le
        plus petit de ``budget`` et ``run_token_budget`` s'applique.
        """
        limit = self.config.run_token_budget
        if budget is not None:
            limit = min(limit, max(0, budget))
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
            if stats.usage.total + estimate > limit:
                stats.budget_exhausted = True
                stats.items_fallback += len(pending) - start
                break

            calls_before = len(stats.call_log)
            response = self.call_llm(user, batch, stats)
            retries = 0
            while (
                response is None
                and self.last_error is not None
                and self.last_error.retryable
                and retries < self.config.max_batch_retries
                and stats.usage.total + estimate <= limit
            ):
                # Erreur de format ponctuelle : un seul nouvel essai du même lot, compté.
                retries += 1
                done = len(stats.call_log) - calls_before
                response = self.call_llm(user, batch, stats, first_attempt=done + 1)
            if response is None:
                stats.items_fallback += len(batch)
                continue
            stats.calls += 1
            stats.items_sent += len(batch)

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

    def call_llm(
        self,
        user: str,
        batch: list[LlmItem],
        stats: LlmStats,
        action: str = "appel_llm",
        first_attempt: int = 1,
    ) -> ProviderResponse | None:
        """Seul point d'appel au LLM : c'est ici que tout est compté.

        Chaque requête envoyée au fournisseur (réussie, échouée ou réessayée) devient une
        ligne de ``stats.call_log``, avec les tokens que le fournisseur a déclarés. Les
        échecs facturés entrent dans le coût et le budget du run. Renvoie ``None`` en cas
        d'échec : le lot passe alors en repli heuristique.
        """
        started = time.monotonic()
        response: ProviderResponse | None = None
        self.last_error = None
        try:
            response = self.provider.assess(self.system, user, batch)
            attempts = response.attempts or [Attempt(response.usage)]
            model = response.model or self.provider.model
        except LlmError as exc:
            self.last_error = exc
            stats.failures.append(str(exc))
            attempts = exc.attempts or [Attempt(Usage(), "echec", str(exc))]
            model = self.provider.model
        duration_ms = round((time.monotonic() - started) * 1000)
        at = datetime.now(UTC)
        last = first_attempt + len(attempts) - 1
        for number, attempt in enumerate(attempts, start=first_attempt):
            self._account(stats, attempt.usage)
            stats.call_log.append(
                LlmCall(
                    at=at,
                    action=action,
                    model=model,
                    usage=attempt.usage,
                    status=attempt.status,
                    items=len(batch),
                    attempt=number,
                    error=attempt.error,
                    duration_ms=duration_ms if number == last else 0,
                )
            )
        return response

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
