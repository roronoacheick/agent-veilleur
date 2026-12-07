"""Commandes en ligne : vérification, run complet, simulation et historique."""

from __future__ import annotations

import functools
from pathlib import Path

import pytest

from tests.helpers import ROOT, FakeWeb
from veilleur import cli
from veilleur.api_client import ApiClient
from veilleur.bootstrap import build_agent
from veilleur.collectors import http as collectors_http
from veilleur.config import Settings
from veilleur.security import DomainRateLimiter


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(config_dir=ROOT / "config", data_dir=tmp_path, _env_file=None)


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, settings: Settings, api: ApiClient) -> FakeWeb:
    """La CLI parle au mock en mémoire et à un web simulé : aucun accès réseau."""
    web = FakeWeb()
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    monkeypatch.setattr(  # politesse entre requêtes : inutile face au web simulé
        collectors_http,
        "DomainRateLimiter",
        functools.partial(DomainRateLimiter, sleep=lambda _: None),
    )
    monkeypatch.setattr(ApiClient, "from_settings", classmethod(lambda _cls, _s: api))
    monkeypatch.setattr(
        cli, "build_agent", functools.partial(build_agent, api=api, web_client=web.client())
    )
    return web


def test_check_lists_themes(wired: FakeWeb, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "Football" in out
    assert "entités suivies" in out


def test_dry_run_writes_nothing(
    wired: FakeWeb, api: ApiClient, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "simulation, rien n'est écrit" in out
    assert "Entonnoir" in out
    assert api.list_opportunities() == []


def test_run_then_history(
    wired: FakeWeb, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["runs"]) == 0
    assert "Aucun run" in capsys.readouterr().out
    assert cli.main(["run"]) == 0
    assert settings.state_file.exists()
    assert list(settings.logs_dir.glob("trust-*.jsonl"))
    capsys.readouterr()
    assert cli.main(["runs"]) == 0
    assert "completed" in capsys.readouterr().out
