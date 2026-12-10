"""Client HTTP de l'API de la base d'opportunités.

- Seule voie de lecture/écriture de la base (règle 1).
- Chaque objet est revalidé par Pydantic juste avant l'envoi : rien de mal formé ne part.
- Les réponses sont validées elles aussi : un format inattendu est une erreur explicite.
- Nouvel essai avec backoff exponentiel sur erreurs réseau, 429 et 5xx uniquement.
- Écritures idempotentes : un 409 (clé déjà connue) est un succès « duplicate ».
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, TypeVar

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from veilleur import __version__
from veilleur.api_client.errors import (
    ApiRequestError,
    ApiResponseError,
    ApiUnavailableError,
)
from veilleur.config.settings import Settings
from veilleur.domain.models import (
    Entity,
    EntityCreate,
    EntityUpdate,
    Opportunity,
    OpportunityCreate,
    Question,
    QuestionCreate,
    Theme,
    ThemeCreate,
    ThemeUpdate,
)
from veilleur.llm.schemas import LlmCall

T = TypeVar("T")

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


@dataclass(frozen=True, slots=True)
class WriteResult:
    id: int
    status: Literal["created", "duplicate", "updated"]

    @property
    def created(self) -> bool:
        return self.status == "created"


class ApiClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_s: float = 10.0,
        max_retries: int = 3,
        user_agent: str = f"AgentVeilleur/{__version__}",
        backoff_base_s: float = 0.5,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._headers = {
            "X-API-Key": api_key,
            "User-Agent": user_agent,
            "Accept": "application/json",
        }
        self._client = http_client or httpx.Client(base_url=base_url, timeout=timeout_s)
        self._owns_client = http_client is None
        self._max_retries = max_retries
        self._backoff_base_s = backoff_base_s
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings: Settings) -> ApiClient:
        return cls(
            settings.api_base_url,
            settings.api_key.get_secret_value(),
            timeout_s=settings.api_timeout_s,
            max_retries=settings.api_max_retries,
            user_agent=settings.user_agent,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> ApiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ─── Transport ────────────────────────────────────────────────

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if attempt:
                self._sleep(self._backoff_base_s * 2 ** (attempt - 1))
            try:
                response = self._client.request(method, path, headers=self._headers, **kwargs)
            except httpx.TransportError as exc:
                last_error = exc
                continue
            if response.status_code in _RETRYABLE_STATUS:
                last_error = ApiUnavailableError(f"HTTP {response.status_code} sur {path}")
                continue
            return response
        raise ApiUnavailableError(
            f"{method} {path} en échec après {self._max_retries + 1} tentatives : {last_error}"
        ) from last_error

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.is_success:
            return
        try:
            detail = response.json().get("detail", response.text)
        except ValueError:
            detail = response.text
        raise ApiRequestError(response.status_code, str(detail))

    @staticmethod
    def _parse(response: httpx.Response, adapter: TypeAdapter[T]) -> T:
        try:
            return adapter.validate_python(response.json())
        except (ValueError, ValidationError) as exc:
            raise ApiResponseError(f"réponse inattendue : {exc}") from exc

    def _get(self, path: str, adapter: TypeAdapter[T], **params: Any) -> T:
        clean = {k: v for k, v in params.items() if v is not None}
        response = self._request("GET", path, params=clean)
        self._raise_for_status(response)
        return self._parse(response, adapter)

    def _write(self, path: str, payload: BaseModel, exclude: set[str] | None = None) -> WriteResult:
        validated = _revalidate(payload)
        body = validated.model_dump(mode="json", exclude=exclude)
        response = self._request("POST", path, json=body)
        if response.status_code == 409:
            body = self._parse(response, TypeAdapter(dict[str, Any]))
            if "id" in body:
                return WriteResult(id=int(body["id"]), status="duplicate")
        self._raise_for_status(response)
        body = self._parse(response, TypeAdapter(dict[str, Any]))
        try:
            return WriteResult(id=int(body["id"]), status="created")
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiResponseError(f"accusé d'écriture invalide : {body!r}") from exc

    # ─── Lecture ──────────────────────────────────────────────────

    def health(self) -> bool:
        try:
            response = self._request("GET", "/health")
        except ApiUnavailableError:
            return False
        return response.is_success

    def list_themes(self, *, active_only: bool = True) -> list[Theme]:
        return self._get("/themes", _THEMES, active=True if active_only else None)

    def list_entities(
        self, theme_id: int | None = None, *, active_only: bool = True
    ) -> list[Entity]:
        return self._get(
            "/entities", _ENTITIES, theme_id=theme_id, active=True if active_only else None
        )

    def list_opportunities(
        self, theme_id: int | None = None, since: datetime | None = None, limit: int = 100
    ) -> list[Opportunity]:
        return self._get(
            "/opportunities",
            _OPPORTUNITIES,
            theme_id=theme_id,
            since=since.isoformat() if since else None,
            limit=limit,
        )

    def list_questions(self, status: str | None = None) -> list[Question]:
        return self._get("/questions", _QUESTIONS, status=status)

    # ─── Écriture ─────────────────────────────────────────────────

    def create_opportunity(self, opportunity: OpportunityCreate) -> WriteResult:
        return self._write("/opportunities", opportunity)

    def create_question(self, question: QuestionCreate) -> WriteResult:
        return self._write("/questions", question, exclude={"subject"})

    def set_cycle(self, run_id: str) -> None:
        """Sans effet : notre imitation n'a pas de logs côté base."""

    def record_run(
        self,
        run_id: str,
        summary: dict[str, Any],
        failed: str | None = None,
        llm_calls: Sequence[LlmCall] = (),
    ) -> None:
        """Sans effet : le journal local (JSONL) reste la trace de référence."""

    # ─── Administration (actions humaines depuis le dashboard) ────

    def _send(self, method: str, path: str, payload: BaseModel, adapter: TypeAdapter[T]) -> T:
        validated = _revalidate(payload)
        body = validated.model_dump(mode="json", exclude_unset=method == "PATCH")
        response = self._request(method, path, json=body)
        self._raise_for_status(response)
        return self._parse(response, adapter)

    def create_theme(self, theme: ThemeCreate) -> Theme:
        return self._send("POST", "/themes", theme, _THEME)

    def update_theme(self, theme_id: int, changes: ThemeUpdate) -> Theme:
        return self._send("PATCH", f"/themes/{theme_id}", changes, _THEME)

    def create_entity(self, entity: EntityCreate) -> Entity:
        return self._send("POST", "/entities", entity, _ENTITY)

    def update_entity(self, entity_id: int, changes: EntityUpdate) -> Entity:
        return self._send("PATCH", f"/entities/{entity_id}", changes, _ENTITY)


def _revalidate[M: BaseModel](payload: M) -> M:
    """Revalide un modèle (il a pu être muté ou construit sans validation)."""
    return type(payload).model_validate(payload.model_dump())


_THEMES = TypeAdapter(list[Theme])
_THEME = TypeAdapter(Theme)
_ENTITY = TypeAdapter(Entity)
_ENTITIES = TypeAdapter(list[Entity])
_OPPORTUNITIES = TypeAdapter(list[Opportunity])
_QUESTIONS = TypeAdapter(list[Question])
