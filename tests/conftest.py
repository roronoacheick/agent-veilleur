from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mock_api import create_app
from veilleur.api_client import ApiClient
from veilleur.domain import OpportunityCreate, QuestionCreate
from veilleur.domain.keys import idempotency_key

API_KEY = "test-key"


@pytest.fixture
def mock_app() -> FastAPI:
    return create_app(db_path=":memory:", api_key=API_KEY, seed=True)


@pytest.fixture
def http(mock_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(mock_app) as client:
        yield client


@pytest.fixture
def auth_headers() -> dict[str, str]:
    return {"X-API-Key": API_KEY}


@pytest.fixture
def api(http: TestClient) -> ApiClient:
    return ApiClient("http://testserver", API_KEY, http_client=http, sleep=lambda _: None)


@pytest.fixture
def football_id(api: ApiClient) -> int:
    return next(t.id for t in api.list_themes() if t.slug == "football")


def opportunity_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "idempotency_key": idempotency_key("test", overrides.get("title", "default")),
        "theme_id": 1,
        "type": "scheduled_event",
        "title": "Classique PSG – OM dimanche soir",
        "summary": "Le Classique de Ligue 1 se joue dimanche au Parc des Princes.",
        "entity_ids": [7, 8],
        "event_date": "2026-12-13",
        "sources": [
            {
                "url": "https://www.example.org/football/psg-om",
                "title": "PSG – OM : le programme",
                "publisher": "Example Sport",
                "published_at": "2026-12-07T08:00:00+00:00",
                "reliability": 0.9,
            }
        ],
        "score": {
            "relevance": 90,
            "freshness": 80,
            "virality": 85,
            "reliability": 90,
            "total": 87,
            "explanation": "Affiche la plus suivie du championnat, à J-6.",
        },
        "sensitive": False,
        "sensitive_reason": None,
        "detected_at": "2026-12-07T09:00:00+00:00",
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def make_opportunity() -> Callable[..., OpportunityCreate]:
    def _make(**overrides: Any) -> OpportunityCreate:
        return OpportunityCreate.model_validate(opportunity_payload(**overrides))

    return _make


@pytest.fixture
def make_question() -> Callable[..., QuestionCreate]:
    def _make(**overrides: Any) -> QuestionCreate:
        data: dict[str, Any] = {
            "idempotency_key": idempotency_key("question", overrides.get("question", "q")),
            "theme_id": 1,
            "reason": "contradictory",
            "question": "Deux sources donnent des montants de transfert différents : "
            "lequel retenir ?",
            "context": "L'Équipe annonce 60 M€, un compte non vérifié annonce 90 M€.",
            "source_urls": ["https://www.example.org/a", "https://www.example.org/b"],
            "created_at": datetime(2026, 12, 7, 9, tzinfo=UTC).isoformat(),
        }
        data.update(overrides)
        return QuestionCreate.model_validate(data)

    return _make
