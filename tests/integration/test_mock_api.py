"""Le mock se comporte comme une API externe stricte."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import opportunity_payload


def test_health_needs_no_key(http: TestClient) -> None:
    assert http.get("/health").json() == {"status": "ok"}


def test_requests_without_valid_key_are_refused(http: TestClient) -> None:
    assert http.get("/themes").status_code == 401
    assert http.get("/themes", headers={"X-API-Key": "wrong"}).status_code == 401


def test_seed_contains_football(http: TestClient, auth_headers: dict[str, str]) -> None:
    themes = http.get("/themes", headers=auth_headers).json()
    assert [t["slug"] for t in themes] == ["football"]
    entities = http.get("/entities", params={"theme_id": themes[0]["id"]}, headers=auth_headers)
    assert len(entities.json()) >= 10


def test_opportunity_write_is_idempotent(http: TestClient, auth_headers: dict[str, str]) -> None:
    payload = opportunity_payload()
    first = http.post("/opportunities", json=payload, headers=auth_headers)
    second = http.post("/opportunities", json=payload, headers=auth_headers)
    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json() == {"id": first.json()["id"], "status": "duplicate"}
    assert len(http.get("/opportunities", headers=auth_headers).json()) == 1


def test_malformed_opportunity_is_rejected(http: TestClient, auth_headers: dict[str, str]) -> None:
    response = http.post(
        "/opportunities", json=opportunity_payload(sources=[]), headers=auth_headers
    )
    assert response.status_code == 422


def test_opportunity_with_unknown_theme_is_rejected(
    http: TestClient, auth_headers: dict[str, str]
) -> None:
    response = http.post(
        "/opportunities", json=opportunity_payload(theme_id=999), headers=auth_headers
    )
    assert response.status_code == 422


def test_theme_can_be_deactivated(http: TestClient, auth_headers: dict[str, str]) -> None:
    http.patch("/themes/1", json={"active": False}, headers=auth_headers)
    active = http.get("/themes", params={"active": True}, headers=auth_headers).json()
    assert active == []
