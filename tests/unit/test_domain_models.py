"""Validation stricte du format avant tout envoi à l'API (règle 1)."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from pydantic import ValidationError

from tests.conftest import opportunity_payload
from veilleur.domain import Entity, OpportunityCreate
from veilleur.domain.keys import idempotency_key


def test_valid_opportunity_is_accepted(make_opportunity: Callable[..., OpportunityCreate]) -> None:
    opportunity = make_opportunity()
    assert opportunity.sources[0].published_at.tzinfo is not None
    assert opportunity.score.total == 87


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"sources": []}, "une opportunité doit toujours être sourcée"),
        ({"type": "rumeur"}, "type hors des 6 familles"),
        ({"idempotency_key": "abc"}, "clé d'idempotence mal formée"),
        ({"title": "PSG"}, "titre trop court"),
        ({"detected_at": "2026-12-07T09:00:00"}, "date sans fuseau horaire"),
        ({"sensitive": True}, "sensible sans raison"),
        ({"sensitive_reason": "décès"}, "raison sans flag sensible"),
        ({"unknown_field": 1}, "champ inconnu"),
    ],
)
def test_invalid_opportunity_is_rejected(overrides: dict[str, object], reason: str) -> None:
    with pytest.raises(ValidationError):
        OpportunityCreate.model_validate(opportunity_payload(**overrides))


def test_score_bounds_are_enforced() -> None:
    payload = opportunity_payload()
    payload["score"] = {**payload["score"], "virality": 150}
    with pytest.raises(ValidationError):
        OpportunityCreate.model_validate(payload)


def test_source_without_date_is_rejected() -> None:
    payload = opportunity_payload()
    del payload["sources"][0]["published_at"]
    with pytest.raises(ValidationError):
        OpportunityCreate.model_validate(payload)


def test_sensitive_with_reason_is_accepted() -> None:
    opportunity = OpportunityCreate.model_validate(
        opportunity_payload(sensitive=True, sensitive_reason="blessure grave d'un joueur")
    )
    assert opportunity.sensitive


def test_entity_search_terms_are_deduplicated() -> None:
    entity = Entity(
        id=1, theme_id=1, type="club", name="Paris Saint-Germain", aliases=["PSG", "psg", " "]
    )
    assert entity.search_terms == ["Paris Saint-Germain", "PSG"]


def test_idempotency_key_is_stable_and_normalized() -> None:
    a = idempotency_key("football", "hot_news", "Mbappé  signe")
    b = idempotency_key("FOOTBALL", "hot_news", "mbappé signe")
    assert a == b
    assert len(a) == 64
    assert a != idempotency_key("football", "hot_news", "Mbappé prolonge")
