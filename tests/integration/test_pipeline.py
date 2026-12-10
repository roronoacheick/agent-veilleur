"""Pipeline complet contre le mock de l'API, sur des flux de test."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.helpers import (
    AI_OPTOUT,
    NOW,
    FakeWeb,
    make_fetcher,
    make_registry,
    pipeline_config,
    test_sources,
)
from veilleur.api_client import ApiClient
from veilleur.domain import OpportunityType
from veilleur.pipeline import Pipeline, RunReport


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture
def pipeline(api: ApiClient, web: FakeWeb) -> Pipeline:
    return Pipeline(
        api, test_sources(), pipeline_config(), make_registry(make_fetcher(web)), clock=lambda: NOW
    )


@pytest.fixture
def report(pipeline: Pipeline) -> RunReport:
    return pipeline.run_once()


def test_funnel_filters_before_any_costly_step(report: RunReport) -> None:
    assert report.funnel == {
        "collected": 9,
        "safe": 9,  # pas de détecteur dans ce pipeline minimal
        "normalized": 7,  # 1 trop ancien, 1 sans date
        "unique": 6,  # le Classique est confirmé par 2 éditeurs
        "candidates": 4,  # tennis et « le nom du sélectionneur » écartés
        "scored": 4,
        "validated": 4,  # pas de LLM : le score heuristique fait foi
        "written": 4,
    }
    assert report.rejections["normalize: article trop ancien"] == 1
    assert report.rejections["prefilter: aucune entité suivie citée"] == 2


def test_written_opportunities_are_sourced_and_typed(api: ApiClient, report: RunReport) -> None:
    stored = {o.title: o for o in api.list_opportunities()}
    assert len(stored) == 4

    classique = stored["Classique PSG – OM : le programme de dimanche"]
    assert classique.type is OpportunityType.SCHEDULED_EVENT
    assert {s.publisher for s in classique.sources} == {"Foot FR", "Sport Example"}
    assert "2 sources indépendantes" in classique.score.explanation
    assert "utm_source" in str(classique.sources[0].url)  # URL d'origine conservée telle quelle

    solidaire = stored["Les Bleues lancent une initiative solidaire pour les clubs amateurs"]
    assert solidaire.type is OpportunityType.HUMAN_STORY
    assert all(o.sources and o.sources[0].published_at for o in stored.values())


def test_tragedy_is_flagged_sensitive(api: ApiClient, report: RunReport) -> None:
    deces = next(o for o in api.list_opportunities() if o.title.startswith("Décès"))
    assert deces.sensitive
    assert deces.sensitive_reason
    assert "décès" in deces.sensitive_reason
    others = [o for o in api.list_opportunities() if not o.title.startswith("Décès")]
    assert not any(o.sensitive for o in others)


def test_second_run_creates_no_duplicate(api: ApiClient, pipeline: Pipeline) -> None:
    first = pipeline.run_once()
    second = pipeline.run_once()
    assert first.created == 4
    assert second.created == 0
    # Relues dans la base avant le LLM : elles ne vont même plus jusqu'à l'écriture.
    assert second.rejections["historique: déjà en base (relu avant le LLM)"] == 4
    assert len(api.list_opportunities()) == 4


def test_dry_run_writes_nothing(api: ApiClient, pipeline: Pipeline) -> None:
    report = pipeline.run_once(dry_run=True)
    assert {r.write_status for r in report.results} == {"dry_run"}
    assert api.list_opportunities() == []


def test_denied_source_is_reported_and_others_still_run(
    api: ApiClient, pipeline: Pipeline, web: FakeWeb
) -> None:
    web.robots["sport.example.net"] = httpx.Response(200, text=AI_OPTOUT)
    report = pipeline.run_once()
    assert [d[0] for d in report.denied_sources] == ["foot-other"]
    assert report.created == 4  # le Classique reste détecté via l'autre éditeur


def test_inactive_theme_sources_are_not_fetched(report: RunReport, web: FakeWeb) -> None:
    assert web.fetched("rugby.example.org/rss.xml") == []


def test_active_theme_without_source_raises_a_question(
    api: ApiClient, pipeline: Pipeline, http: TestClient, auth_headers: dict[str, str]
) -> None:
    http.post("/themes", json={"slug": "handball", "name": "Handball"}, headers=auth_headers)
    pipeline.run_once()
    pipeline.run_once()  # même semaine : pas de doublon de question
    questions = api.list_questions()
    assert len(questions) == 1
    assert "Handball" in questions[0].question
    assert questions[0].reason == "missing_info"
