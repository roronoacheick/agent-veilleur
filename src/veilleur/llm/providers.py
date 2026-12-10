"""Fournisseurs LLM interchangeables (variable ``VEILLEUR_LLM_PROVIDER``).

- ``anthropic`` : Claude via le SDK officiel, sortie JSON structurée validée par Pydantic,
  prompt système mis en cache.
- ``groq`` : modèles ouverts (gpt-oss…) servis par Groq, API compatible OpenAI, offre
  gratuite avec limites de débit. Sortie JSON contrainte par schéma strict ; le préfixe
  (prompt système) est mis en cache automatiquement par Groq.
- ``fake`` : déterministe et gratuit, pour les tests, la CI et les démos sans clé.
"""

from __future__ import annotations

import copy
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any, ClassVar

import httpx
from pydantic import ValidationError

from veilleur.llm.prompts import SystemPrompt, estimate_tokens
from veilleur.llm.schemas import (
    AssessmentOut,
    Attempt,
    BatchOutput,
    LlmItem,
    ProviderResponse,
    Usage,
)


class LlmError(Exception):
    """Échec d'appel au LLM : le lot passe en repli heuristique.

    ``attempts`` garde les requêtes envoyées : un échec peut avoir été facturé.
    ``retryable`` : erreur de format ponctuelle (JSON hors schéma), qu'un nouvel essai du
    même lot corrige souvent. Une limite de débit ou une réponse tronquée ne l'est pas :
    renvoyer le même lot donnerait le même échec.
    """

    def __init__(
        self, message: str, attempts: list[Attempt] | None = None, *, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.attempts = attempts or []
        self.retryable = retryable


class LlmProvider(ABC):
    name: str
    model: str

    @abstractmethod
    def assess(self, system: SystemPrompt, user: str, items: list[LlmItem]) -> ProviderResponse:
        """Évalue un lot. Lève ``LlmError`` en cas d'échec."""


class AnthropicProvider(LlmProvider):
    name = "anthropic"

    def __init__(
        self,
        model: str,
        *,
        effort: str,
        max_tokens: int,
        api_key: str | None = None,
        client: Any | None = None,
    ) -> None:
        import anthropic  # import local : le fournisseur fake ne dépend pas du SDK

        self.model = model
        self._effort = effort
        self._max_tokens = max_tokens
        # Clé lue dans .env par Settings ; sinon le SDK retombe sur ANTHROPIC_API_KEY.
        self._client = client or anthropic.Anthropic(api_key=api_key, max_retries=2)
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
            message = f"{type(exc).__name__} : {exc}"
            raise LlmError(message, [Attempt(Usage(), "echec", message)]) from exc

        u = response.usage
        usage = Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
        )
        failure = {
            "refusal": "le modèle a refusé de traiter ce lot (stop_reason=refusal)",
            "max_tokens": "réponse tronquée (max_tokens atteint) : réduire batch_size",
        }.get(str(response.stop_reason))
        if failure:  # réponse facturée mais inutilisable : ses tokens comptent quand même
            raise LlmError(failure, [Attempt(usage, "echec", failure)])
        return ProviderResponse(
            output=response.parsed_output,
            usage=usage,
            stop_reason=str(response.stop_reason),
            model=response.model,
            attempts=[Attempt(usage)],
        )


def strict_json_schema(model: type[BatchOutput]) -> dict[str, Any]:
    """Schéma JSON « strict » (décodage contraint) : références inlinées, tous les champs
    requis, aucun champ en plus. Les champs facultatifs restent nullables."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(copy.deepcopy(defs[node["$ref"].rsplit("/", 1)[-1]]))
            out = {k: walk(v) for k, v in node.items() if k not in ("title", "default")}
            if out.get("type") == "object":
                out["additionalProperties"] = False
                out["required"] = list(out.get("properties", {}))
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


class GroqProvider(LlmProvider):
    """Groq (API compatible OpenAI). Appel HTTP direct via httpx : aucun SDK en plus."""

    name = "groq"
    BASE_URL = "https://api.groq.com/openai/v1"
    MAX_WAIT_S = 65.0  # une fenêtre de débit Groq dure une minute ; au-delà : repli
    MAX_ATTEMPTS = 3
    REASONING: ClassVar[dict[str, str]] = {
        "low": "low",
        "medium": "medium",
        "high": "high",
        "xhigh": "high",
        "max": "high",
    }

    def __init__(
        self,
        model: str,
        *,
        max_tokens: int,
        api_key: str | None,
        effort: str = "low",
        client: httpx.Client | None = None,
        timeout_s: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key and client is None:
            raise LlmError("GROQ_API_KEY manquante : renseignez-la dans .env")
        self.model = model
        self._max_tokens = max_tokens
        # gpt-oss « réfléchit » avant de répondre : ces jetons comptent dans la limite par
        # minute. Un classement court n'a besoin que d'une réflexion légère.
        self._reasoning = self.REASONING.get(effort, "low")
        self._sleep = sleep
        self._client = client or httpx.Client(
            base_url=self.BASE_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_s,
        )
        self._schema = strict_json_schema(BatchOutput)
        # Dernier état de la limite de jetons par minute, lu dans les en-têtes de Groq.
        self._tokens_left: int | None = None
        self._tokens_reset_s = 0.0
        self._seen_at = 0.0

    @staticmethod
    def _duration_s(value: str | None) -> float:
        """« 46.98s », « 4m19.2s », « 120ms » ou « 7 » → secondes."""
        if not value:
            return 0.0
        total, found = 0.0, False
        for amount, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)?", value):
            found = True
            total += float(amount) * {"ms": 0.001, "h": 3600, "m": 60}.get(unit, 1)
        return total if found else 0.0

    def _remember_limits(self, response: httpx.Response) -> None:
        left = response.headers.get("x-ratelimit-remaining-tokens")
        if left is not None and left.isdigit():
            self._tokens_left = int(left)
            self._tokens_reset_s = self._duration_s(
                response.headers.get("x-ratelimit-reset-tokens")
            )
            self._seen_at = time.monotonic()

    def _pace(self, needed: int) -> None:
        """Attend la remise à zéro de la fenêtre si le lot suivant n'y tient pas."""
        if self._tokens_left is None or self._tokens_left >= needed:
            return
        wait = self._tokens_reset_s - (time.monotonic() - self._seen_at)
        if 0 < wait <= self.MAX_WAIT_S:
            self._sleep(wait + 0.5)
            self._tokens_left = None

    def _post(
        self, payload: dict[str, Any], needed: int, attempts: list[Attempt]
    ) -> httpx.Response:
        """Envoie le lot ; chaque 429 réessayé est ajouté à ``attempts`` (0 token facturé)."""
        self._pace(needed)
        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            try:
                response = self._client.post("/chat/completions", json=payload)
            except httpx.HTTPError as exc:
                message = f"{type(exc).__name__} : {exc}"
                attempts.append(Attempt(Usage(), "echec", message))
                raise LlmError(message, attempts) from exc
            self._remember_limits(response)
            if response.status_code != 429 or attempt == self.MAX_ATTEMPTS:
                return response
            # Limite de débit de l'offre gratuite : on attend la fenêtre suivante, si courte.
            wait = self._duration_s(response.headers.get("retry-after")) or self._tokens_reset_s
            if not 0 < wait <= self.MAX_WAIT_S:
                return response
            attempts.append(Attempt(Usage(), "echec", "limite de débit Groq (429), nouvel essai"))
            self._sleep(wait + 0.5)
        return response

    def assess(self, system: SystemPrompt, user: str, items: list[LlmItem]) -> ProviderResponse:
        payload = {
            "model": self.model,
            # Prompt système en premier et identique d'un appel à l'autre : préfixe mis en cache.
            "messages": [
                {"role": "system", "content": system.text},
                {"role": "user", "content": user},
            ],
            "max_completion_tokens": self._max_tokens,
            "reasoning_effort": self._reasoning,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "batch_output", "strict": True, "schema": self._schema},
            },
        }
        needed = estimate_tokens(system.text) + estimate_tokens(user) + 300 * len(items)
        attempts: list[Attempt] = []

        def fail(message: str, usage: Usage | None = None, *, retryable: bool = False) -> LlmError:
            attempts.append(Attempt(usage or Usage(), "echec", message))
            return LlmError(message, attempts, retryable=retryable)

        response = self._post(payload, needed, attempts)
        if response.status_code == 429:
            raise fail("limite de débit Groq atteinte (429) : le lot passe en repli")
        if response.status_code >= 400:
            # 400 : la génération n'a pas respecté le schéma JSON (json_validate_failed).
            raise fail(
                f"Groq HTTP {response.status_code} : {response.text[:200]}",
                retryable=response.status_code == 400,
            )
        try:
            body = response.json()
            choice = body["choices"][0]
            u = body.get("usage") or {}
        except (ValueError, KeyError, IndexError) as exc:
            raise fail(f"réponse Groq illisible : {exc}") from exc

        # Chiffres déclarés par Groq, pas une estimation : c'est ce qui est facturé.
        prompt = int(u.get("prompt_tokens") or 0)
        cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        usage = Usage(
            input_tokens=max(0, prompt - cached),
            output_tokens=int(u.get("completion_tokens") or 0),
            cache_read_tokens=cached,
        )
        finish = str(choice.get("finish_reason") or "")
        if finish == "length":
            raise fail("réponse tronquée (max_tokens atteint) : réduire batch_size", usage)
        content = (choice.get("message") or {}).get("content") or ""
        try:
            output = BatchOutput.model_validate_json(content)
        except ValidationError as exc:
            raise fail(
                f"JSON Groq non conforme au schéma : {exc.error_count()} erreur(s)",
                usage,
                retryable=True,
            ) from exc
        attempts.append(Attempt(usage))
        return ProviderResponse(
            output=output,
            usage=usage,
            stop_reason=finish,
            model=str(body.get("model") or self.model),
            raw_text=content,
            attempts=attempts,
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
        return ProviderResponse(
            output=output, usage=usage, model=self.model, attempts=[Attempt(usage)]
        )


def build_provider(
    name: str, *, model: str, effort: str, max_tokens: int, api_key: str | None = None
) -> LlmProvider:
    if name == "anthropic":
        return AnthropicProvider(model, effort=effort, max_tokens=max_tokens, api_key=api_key)
    if name == "groq":
        return GroqProvider(model, max_tokens=max_tokens, api_key=api_key, effort=effort)
    if name == "fake":
        return FakeProvider()
    raise ValueError(f"fournisseur LLM inconnu : {name!r} (attendu : anthropic, groq ou fake)")
