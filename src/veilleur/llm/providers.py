"""Fournisseurs LLM interchangeables (variable ``VEILLEUR_LLM_PROVIDER``).

- ``anthropic`` : Claude via le SDK officiel, sortie JSON structurée validée par Pydantic,
  prompt système mis en cache.
- ``fake`` : déterministe et gratuit, pour les tests, la CI et les démos sans clé.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from veilleur.llm.prompts import SystemPrompt, estimate_tokens
from veilleur.llm.schemas import AssessmentOut, BatchOutput, LlmItem, ProviderResponse, Usage


class LlmError(Exception):
    """Échec d'appel au LLM : le lot passe en repli heuristique."""


class LlmProvider(ABC):
    name: str
    model: str

    @abstractmethod
    def assess(self, system: SystemPrompt, user: str, items: list[LlmItem]) -> ProviderResponse:
        """Évalue un lot. Lève ``LlmError`` en cas d'échec."""


class AnthropicProvider(LlmProvider):
    name = "anthropic"

    def __init__(
        self, model: str, *, effort: str, max_tokens: int, client: Any | None = None
    ) -> None:
        import anthropic  # import local : le fournisseur fake ne dépend pas du SDK

        self.model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self._client = client or anthropic.Anthropic(max_retries=2)
        self._errors: tuple[type[Exception], ...] = (anthropic.APIError,)

    def assess(self, system: SystemPrompt, user: str, items: list[LlmItem]) -> ProviderResponse:
        try:
            response = self._client.messages.parse(
                model=self.model,
                max_tokens=self._max_tokens,
                system=[
                    {"type": "text", "text": system.text, "cache_control": {"type": "ephemeral"}}
                ],
                output_config={"effort": self._effort},
                output_format=BatchOutput,
                messages=[{"role": "user", "content": user}],
            )
        except self._errors as exc:
            raise LlmError(f"{type(exc).__name__} : {exc}") from exc

        u = response.usage
        usage = Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
        )
        if response.stop_reason == "refusal":
            raise LlmError("le modèle a refusé de traiter ce lot (stop_reason=refusal)")
        if response.stop_reason == "max_tokens":
            raise LlmError("réponse tronquée (max_tokens atteint) : réduire batch_size")
        return ProviderResponse(
            output=response.parsed_output,
            usage=usage,
            stop_reason=str(response.stop_reason),
            model=response.model,
        )


AssessFn = Callable[[LlmItem], AssessmentOut]


def _default_fake(item: LlmItem) -> AssessmentOut:
    sensitive = item.hint_sensitive_reason is not None
    return AssessmentOut(
        id=item.id,
        is_opportunity=True,
        type=item.hint_type,  # type: ignore[arg-type]
        summary=(item.excerpt if len(item.excerpt) >= 20 else f"{item.title} ({item.publisher})")[
            :400
        ],
        relevance=min(100, 50 + 15 * len(item.entities)),
        virality=min(100, 40 + 20 * len(item.other_publishers)),
        explanation=f"Évaluation simulée : {len(item.entities)} entité(s) suivie(s) citée(s).",
        sensitive=sensitive,
        sensitive_reason=item.hint_sensitive_reason,
        needs_human=False,
        question=None,
        manipulation_suspected=False,
    )


class FakeProvider(LlmProvider):
    """Simule Claude : mêmes entrées, mêmes compteurs (tokens estimés), coût nul réel."""

    name = "fake"

    def __init__(self, model: str = "fake-model", assess_fn: AssessFn | None = None) -> None:
        self.model = model
        self._assess_fn = assess_fn or _default_fake
        self._warm = False
        self.calls: list[str] = []

    def assess(self, system: SystemPrompt, user: str, items: list[LlmItem]) -> ProviderResponse:
        self.calls.append(user)
        system_tokens = estimate_tokens(system.text)
        usage = Usage(
            input_tokens=estimate_tokens(user),
            output_tokens=60 * len(items),
            cache_read_tokens=system_tokens if self._warm else 0,
            cache_write_tokens=0 if self._warm else system_tokens,
        )
        self._warm = True
        output = BatchOutput(assessments=[self._assess_fn(item) for item in items])
        return ProviderResponse(output=output, usage=usage, model=self.model)


def build_provider(name: str, *, model: str, effort: str, max_tokens: int) -> LlmProvider:
    if name == "anthropic":
        return AnthropicProvider(model, effort=effort, max_tokens=max_tokens)
    if name == "fake":
        return FakeProvider()
    raise ValueError(f"fournisseur LLM inconnu : {name!r} (attendu : anthropic ou fake)")
