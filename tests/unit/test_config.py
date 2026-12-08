from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.helpers import pipeline_config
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
        "anniversaires-entites",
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


def test_llm_key_is_read_from_env_file_and_masked(tmp_path: Path) -> None:
    # La clé est dans .env (pas dans l'environnement) : elle doit quand même arriver au
    # fournisseur choisi, et figurer parmi les valeurs masquées dans les journaux.
    env = tmp_path / ".env"
    env.write_text("VEILLEUR_LLM_PROVIDER=groq\nGROQ_API_KEY=gsk_test_cle\n", encoding="utf-8")
    settings = Settings(_env_file=env)  # type: ignore[call-arg]
    assert settings.llm_provider == "groq"
    assert settings.llm_api_key == "gsk_test_cle"
    assert "gsk_test_cle" in settings.secret_values()
    assert "gsk_test_cle" not in repr(settings)


def test_groq_uses_its_own_model() -> None:
    llm = pipeline_config().llm
    assert llm.model_for("groq") == "openai/gpt-oss-20b"
    assert llm.model_for("anthropic") == llm.model
    assert "openai/gpt-oss-20b" in llm.pricing_usd_per_mtok
