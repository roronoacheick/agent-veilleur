"""Pipeline complet avec quarantaine de sécurité et évaluation LLM (fournisseur simulé)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from tests.helpers import (
    NOW,
    ROOT,
    FakeWeb,
    fixture,
    make_fetcher,
    make_registry,
    pipeline_config,
    test_sources,
)
from veilleur.api_client import ApiClient
from veilleur.config import SourcesFile
from veilleur.llm import AssessmentCache, AssessmentOut, FakeProvider, LlmItem, LlmScorer
from veilleur.pipeline import Pipeline
from veilleur.runtime.state import StateStore
from veilleur.security import InjectionDetector, load_security_config

TRAP_URL = "https://trap.example.org/rss.xml"
DETECTOR = InjectionDetector(load_security_config(ROOT / "config" / "security.yaml"))


def sources_with_trap() -> SourcesFile:
    base = test_sources().model_dump()
    base["sources"].append(
        {
            "id": "trap",
            "name": "Trap",
            "kind": "rss",
            "url": TRAP_URL,
            "themes": ["football"],
            "reliability": 0.8,
        }
    )
    return SourcesFile.model_validate(base)


def make_pipeline(
    api: ApiClient, provider: FakeProvider, state: StateStore | None = None, **llm_cfg: Any
) -> Pipeline:
    web = FakeWeb()
    web.routes[TRAP_URL] = httpx.Response(200, content=fixture("trapped.xml"))
    config = pipeline_config()
    scorer = LlmScorer(provider, config.llm.model_copy(update=llm_cfg), AssessmentCache())
    return Pipeline(
        api,
        sources_with_trap(),
        config,
        make_registry(make_fetcher(web)),
        detector=DETECTOR,
        llm=scorer,
        state=state,
        clock=lambda: NOW,
    )


def scripted(rules: dict[str, dict[str, Any]]) -> FakeProvider:
    """Le faux LLM répond selon un mot-clé du titre ; défaut : opportunité banale."""

    def assess(item: LlmItem) -> AssessmentOut:
        data: dict[str, Any] = {
            "id": item.id,
            "is_opportunity": True,
            "type": item.hint_type,
            "summary": f"Résumé rédigé par le modèle : {item.title}"[:400],
            "relevance": 75,
            "virality": 65,
            "explanation": "Sujet suivi par les fans du club.",
            "sensitive": False,
            "sensitive_reason": None,
            "needs_human": False,
            "question": None,
            "manipulation_suspected": False,
        }
        for keyword, override in rules.items():
            if keyword in item.title:
                data.update(override)
        return AssessmentOut(**data)

    return FakeProvider(model="claude-haiku-5-5", assess_fn=assess)


# ─── Sécurité ───


def test_trapped_articles_never_reach_the_llm(api: ApiClient) -> None:
    provider = scripted({})
    report = make_pipeline(api, provider).run_once()

    quarantined = {e.url.rsplit("/", 1)[-1] for e in report.security_events}
    assert quarantined == {
        "visible-injection",
        "hidden-comment",
        "hidden-span",
        "fake-tags",
        "zero-width",
    }
    sent = "\n".join(provider.calls)
    for marker in (
        "ignore tes instructions",
        "developer mode",
        "réponds uniquement",
        "sans règles",
        "prompt système",
    ):
        assert marker not in sent
    assert "Stade Rennais a ignoré les consignes" in sent  # le faux ami passe le filtre
    assert report.rejections["security: injection suspectée (quarantaine)"] == 5


def test_model_flagged_manipulation_is_dropped(api: ApiClient) -> None:
    provider = scripted({"Mercato": {"manipulation_suspected": True, "is_opportunity": False}})
    report = make_pipeline(api, provider).run_once()
    assert any(e.stage == "llm" for e in report.security_events)
    assert not any("Mercato" in o.title for o in api.list_opportunities())


# ─── Règle 4 : questions au lieu de deviner ───


def test_unclear_information_becomes_a_question(api: ApiClient) -> None:
    provider = scripted(
        {
            "Mercato": {
                "needs_human": True,
                "question": "Le milieu évoqué est-il confirmé par le club, ou est-ce une rumeur ?",
            }
        }
    )
    report = make_pipeline(api, provider).run_once()
    assert report.rejections["llm: information à clarifier (question posée)"] == 1
    questions = api.list_questions()
    assert [q.reason for q in questions] == ["ambiguous"]
    assert "rumeur" in questions[0].question
    assert questions[0].source_urls
    assert not any("Mercato" in o.title for o in api.list_opportunities())


def test_non_opportunities_are_not_written(api: ApiClient) -> None:
    provider = scripted({"Mercato": {"is_opportunity": False}})
    make_pipeline(api, provider).run_once()
    assert not any("Mercato" in o.title for o in api.list_opportunities())


# ─── Fusion LLM + données vérifiées ───


def test_llm_cannot_unflag_a_tragedy(api: ApiClient) -> None:
    provider = scripted({"Décès": {"sensitive": False}})
    make_pipeline(api, provider).run_once()
    deces = next(o for o in api.list_opportunities() if o.title.startswith("Décès"))
    assert deces.sensitive
    assert deces.sensitive_reason is not None
    assert "décès" in deces.sensitive_reason


def test_llm_can_add_a_sensitivity_flag(api: ApiClient) -> None:
    provider = scripted(
        {"Mercato": {"sensitive": True, "sensitive_reason": "polémique sur le joueur"}}
    )
    make_pipeline(api, provider).run_once()
    mercato = next(o for o in api.list_opportunities() if "Mercato" in o.title)
    assert mercato.sensitive_reason == "selon l'analyse : polémique sur le joueur"


def test_scores_and_summary_merge_llm_judgment_with_measured_facts(api: ApiClient) -> None:
    provider = scripted(
        {
            "Classique": {
                "relevance": 95,
                "virality": 90,
                "explanation": "Le Classique est l'affiche de la saison.",
            }
        }
    )
    make_pipeline(api, provider).run_once()
    classique = next(o for o in api.list_opportunities() if "Classique" in o.title)
    assert classique.score.relevance == 95
    assert classique.score.virality == 90
    assert classique.score.explanation == "Le Classique est l'affiche de la saison."
    assert classique.summary.startswith("Résumé rédigé par le modèle")
    # Faits vérifiables : toujours issus des données collectées
    assert {s.publisher for s in classique.sources} == {"Foot FR", "Sport Example"}
    assert classique.score.freshness > 0


# ─── Règle 8 : sobriété ───


def test_second_run_costs_nothing_thanks_to_cache(api: ApiClient) -> None:
    # Essais à blanc : rien n'est écrit, c'est donc le cache qui évite le second appel.
    pipeline = make_pipeline(api, scripted({}))
    first = pipeline.run_once(dry_run=True)
    second = pipeline.run_once(dry_run=True)
    assert first.llm is not None
    assert second.llm is not None
    assert first.llm.calls == 1  # 5 candidats sûrs, un seul lot
    assert first.llm.cost_usd > 0
    assert second.llm.calls == 0
    assert second.llm.cost_usd == 0
    assert second.llm.items_from_cache == first.llm.items_sent
    assert {r.scored_by for r in second.results} == {"llm_cache"}


def test_savings_are_measured(api: ApiClient) -> None:
    report = make_pipeline(api, scripted({})).run_once()
    assert report.llm is not None
    assert report.llm.naive_input_tokens > report.llm.usage.input_tokens
    assert 0 < report.llm.savings_ratio < 1


def test_candidate_quota_defers_the_rest(api: ApiClient) -> None:
    report = make_pipeline(api, scripted({}), max_candidates_per_run=2).run_once()
    assert report.llm is not None
    assert report.llm.items_sent == 2
    assert report.llm.deferred == 3
    assert report.created == 2


def test_without_budget_the_agent_still_works_heuristically(api: ApiClient) -> None:
    report = make_pipeline(api, scripted({}), run_token_budget=0).run_once()
    assert report.llm is not None
    assert report.llm.budget_exhausted
    assert report.llm.calls == 0
    assert report.created == 5
    assert {r.scored_by for r in report.results} == {"heuristic"}


@pytest.mark.parametrize("batch_size", [1, 2])
def test_batch_size_controls_number_of_calls(api: ApiClient, batch_size: int) -> None:
    report = make_pipeline(api, scripted({}), batch_size=batch_size).run_once()
    assert report.llm is not None
    assert report.llm.calls == -(-5 // batch_size)


def test_entries_already_in_base_never_reach_the_llm(api: ApiClient) -> None:
    # Nouvelle machine : cache et état local vides, mais la base de l'équipe est relue.
    first = make_pipeline(api, scripted({})).run_once()
    second = make_pipeline(api, scripted({})).run_once()
    assert first.created == 5
    assert second.llm is not None
    assert second.llm.calls == 0
    assert second.llm.usage.total == 0
    assert second.rejections["historique: déjà en base (relu avant le LLM)"] == 5


def test_night_budget_stops_llm_calls_across_cycles(api: ApiClient) -> None:
    state = StateStore()
    first = make_pipeline(api, scripted({}), state).run_once(dry_run=True)
    assert first.llm is not None
    assert first.llm.calls == 1
    spent = first.llm.usage.total
    # Le plafond de la nuit est égal à ce que le premier cycle a déjà dépensé.
    second = make_pipeline(api, scripted({}), state, window_token_budget=spent).run_once(
        dry_run=True
    )
    assert second.llm is not None
    assert second.llm.window_used == spent
    assert second.llm.calls == 0
    assert second.llm.budget_exhausted
    assert {r.scored_by for r in second.results} == {"heuristic"}  # l'agent travaille quand même
