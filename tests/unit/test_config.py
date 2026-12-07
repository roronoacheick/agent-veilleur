from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from veilleur.config import Settings, SourceConfig, load_sources

ROOT = Path(__file__).resolve().parents[2]


def test_project_sources_file_is_valid() -> None:
    sources = load_sources(ROOT / "config" / "sources.yaml")
    assert sources.sources, "au moins une source doit être configurée"
    assert all(0 <= s.reliability <= 1 for s in sources.sources)


def test_rugby_feed_is_ready_before_the_theme_exists() -> None:
    sources = load_sources(ROOT / "config" / "sources.yaml")
    assert [s.id for s in sources.enabled_for("rugby")] == [
        "lequipe-rugby",
        "calendrier-editorial",  # sources transverses (« * »)
        "wikipedia-tendances-fr",
    ]


def test_sources_rejected_after_robots_review_are_disabled() -> None:
    sources = {s.id: s for s in load_sources(ROOT / "config" / "sources.yaml").sources}
    assert not sources["rmc-football"].enabled
    assert not sources["google-news-entities"].enabled
    assert not sources["reddit-soccer"].enabled


def _source(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "id": "demo",
        "name": "Demo",
        "kind": "rss",
        "url": "https://example.org/rss",
        "themes": ["football"],
        "reliability": 0.8,
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize(
    "overrides",
    [
        {"reliability": 1.5},
        {"url": None},
        {"url_template": "https://example.org/?q={query}"},
        {"url": None, "url_template": "https://example.org/search"},
        {"themes": []},
        {"id": "Pas Un Slug"},
    ],
)
def test_invalid_source_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SourceConfig.model_validate(_source(**overrides))


def test_duplicate_source_ids_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "sources.yaml"
    entry = "  - {{id: a, name: {name}, kind: rss, url: '{url}', themes: [x], reliability: 1}}\n"
    path.write_text(
        "version: 1\nsources:\n"
        + entry.format(name="Alpha", url="https://a.org/rss")
        + entry.format(name="Bravo", url="https://b.org/rss"),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="double"):
        load_sources(path)


def test_settings_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VEILLEUR_API_BASE_URL", "https://api.example.org/")
    monkeypatch.setenv("VEILLEUR_API_KEY", "secret")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.api_base_url == "https://api.example.org"
    assert settings.api_key.get_secret_value() == "secret"
    assert "secret" not in repr(settings)


def test_settings_reject_invalid_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VEILLEUR_API_BASE_URL", "pas-une-url")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]
