"""Client API : validation avant envoi, idempotence, nouvels essais, contrat avec le mock."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from veilleur.api_client import (
    ApiClient,
    ApiRequestError,
    ApiResponseError,
    ApiUnavailableError,
)
from veilleur.domain import OpportunityCreate, QuestionCreate


def test_reads_themes_and_entities(api: ApiClient, football_id: int) -> None:
    entities = api.list_entities(football_id)
    assert any(e.name == "Paris Saint-Germain" and "PSG" in e.aliases for e in entities)
    assert {e.type for e in entities} >= {"club", "competition", "player"}


def test_create_opportunity_then_duplicate(
    api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    opportunity = make_opportunity()
    first = api.create_opportunity(opportunity)
    second = api.create_opportunity(opportunity)
    assert first.created
    assert second.status == "duplicate"
    assert second.id == first.id

    stored = api.list_opportunities()
    assert len(stored) == 1
    assert stored[0].idempotency_key == opportunity.idempotency_key
    assert str(stored[0].sources[0].url) == str(opportunity.sources[0].url)


def test_list_opportunities_since_filter(
    api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    api.create_opportunity(make_opportunity())
    assert api.list_opportunities(since=datetime(2000, 1, 1, tzinfo=UTC))
    assert api.list_opportunities(since=datetime(2100, 1, 1, tzinfo=UTC)) == []


def test_create_question(api: ApiClient, make_question: Callable[..., QuestionCreate]) -> None:
    result = api.create_question(make_question())
    assert result.created
    questions = api.list_questions(status="open")
    assert questions[0].reason == "contradictory"


def test_mutated_payload_is_revalidated_before_sending(
    api: ApiClient, make_opportunity: Callable[..., OpportunityCreate]
) -> None:
    """Un objet devenu invalide après sa création n'est jamais envoyé."""
    opportunity = make_opportunity()
    opportunity.sensitive = True  # sans raison : incohérent
    with pytest.raises(ValueError, match="sensitive_reason"):
        api.create_opportunity(opportunity)
    assert api.list_opportunities() == []


def test_unconstructed_payload_is_revalidated(api: ApiClient) -> None:
    bogus = OpportunityCreate.model_construct(title="x")
    with pytest.raises(ValueError, match="validation error"):
        api.create_opportunity(bogus)


def test_wrong_key_raises_request_error(http: TestClient) -> None:
    client = ApiClient("http://testserver", "wrong", http_client=http)
    with pytest.raises(ApiRequestError) as info:
        client.list_themes()
    assert info.value.status_code == 401


Handler = Callable[[httpx.Request], httpx.Response]


def _client_with(handler: Handler) -> tuple[ApiClient, list[float]]:
    sleeps: list[float] = []
    http = httpx.Client(base_url="http://api.test", transport=httpx.MockTransport(handler))
    client = ApiClient("http://api.test", "k", http_client=http, max_retries=3, sleep=sleeps.append)
    return client, sleeps


def test_retries_on_server_errors_with_backoff() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json=[])

    client, sleeps = _client_with(handler)
    assert client.list_themes() == []
    assert calls["n"] == 3
    assert sleeps == [0.5, 1.0]


def test_gives_up_after_max_retries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client, sleeps = _client_with(handler)
    with pytest.raises(ApiUnavailableError):
        client.list_themes()
    assert len(sleeps) == 3
    assert client.health() is False


def test_client_errors_are_not_retried() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(422, json={"detail": "format invalide"})

    client, _ = _client_with(handler)
    with pytest.raises(ApiRequestError, match="format invalide"):
        client.list_themes()
    assert calls["n"] == 1


def test_unexpected_response_format_is_detected() -> None:
    client, _ = _client_with(lambda r: httpx.Response(200, json=[{"slug": "foot"}]))
    with pytest.raises(ApiResponseError):
        client.list_themes()


def test_client_sends_identifiable_user_agent() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json=[])

    client, _ = _client_with(handler)
    client.list_themes()
    assert seen["user-agent"].startswith("AgentVeilleur/")
    assert seen["x-api-key"] == "k"
