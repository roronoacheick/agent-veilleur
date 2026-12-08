"""Règles 7 et 9 : journal de confiance, reprise après crash, dédoublonnage inter-runs."""

from __future__ import annotations

import json
from pathlib import Path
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
from veilleur.domain import OpportunityCreate
from veilleur.llm import AssessmentCache, FakeProvider, LlmScorer
from veilleur.pipeline import Pipeline
from veilleur.runtime import FileJournal, Journal, StateStore
from veilleur.security import InjectionDetector, load_security_config

TRAP_URL = "https://trap.example.org/rss.xml"
DETECTOR = InjectionDetector(load_security_config(ROOT / "config" / "security.yaml"))
EXPECTED_WRITES = 5  # opportunités sûres du jeu de test (cf. test_llm_pipeline)


class SimulatedCrash(BaseException):
    """Comme un kill -9 : ni ``except Exception`` ni nettoyage ne l'interceptent."""


class CrashingApi:
    """Délègue à l'API réelle mais « coupe le courant » à la n-ième écriture."""

    def __init__(self, api: ApiClient, crash_on: int, *, after_write: bool = False) -> None:
        self._api = api
        self._crash_on = crash_on
        self._after_write = after_write
        self.writes = 0

    def create_opportunity(self, opportunity: OpportunityCreate) -> Any:
        self.writes += 1
        if self.writes == self._crash_on:
            if self._after_write:  # écrit côté API, mais crash avant la coche locale
                self._api.create_opportunity(opportunity)
            raise SimulatedCrash
        return self._api.create_opportunity(opportunity)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._api, name)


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
    api: Any,
    state: StateStore | None,
    *,
    provider: FakeProvider | None = None,
    cache: AssessmentCache | None = None,
    journal: Journal | None = None,
    batch_size: int = 8,
) -> Pipeline:
    web = FakeWeb()
    web.routes[TRAP_URL] = httpx.Response(200, content=fixture("trapped.xml"))
    config = pipeline_config()
    scorer = LlmScorer(
        provider or FakeProvider(model="claude-haiku-5-5"),
        config.llm.model_copy(update={"batch_size": batch_size}),
        cache or AssessmentCache(),
    )
    return Pipeline(
        api,
        sources_with_trap(),
        config,
        make_registry(make_fetcher(web)),
        detector=DETECTOR,
        llm=scorer,
        journal=journal or Journal(),
        state=state,
        clock=lambda: NOW,
    )


def stored_keys(api: ApiClient) -> list[str]:
    return [o.idempotency_key for o in api.list_opportunities()]


# ─── Règle 9 : reprise après crash ───


def test_crash_during_writes_resumes_without_recollecting_or_paying_again(
    api: ApiClient, tmp_path: Path
) -> None:
    db = tmp_path / "state.sqlite3"
    state = StateStore(db)
    with pytest.raises(SimulatedCrash):
        make_pipeline(CrashingApi(api, crash_on=3), state).run_once()
    assert len(stored_keys(api)) == 2  # deux écritures avant la coupure
    [interrupted] = state.interrupted_runs()
    assert interrupted.status == "running"
    assert interrupted.stage == "write"
    state.close()

    # « Redémarrage du processus » : nouvelle instance, même fichier SQLite.
    state = StateStore(db)
    provider = FakeProvider(model="claude-haiku-5-5")
    journal = Journal()
    web_pipeline = make_pipeline(api, state, provider=provider, journal=journal)
    [result] = web_pipeline.resume_interrupted()

    assert result.run_id == interrupted.run_id
    assert not result.abandoned
    assert result.replayed == EXPECTED_WRITES - 2
    assert result.created == EXPECTED_WRITES - 2
    assert provider.calls == []  # aucun appel LLM pour reprendre
    keys = stored_keys(api)
    assert len(keys) == len(set(keys)) == EXPECTED_WRITES
    assert state.get_run(interrupted.run_id).status == "resumed"  # type: ignore[union-attr]
    assert state.interrupted_runs() == []
    assert journal.of("run_resumed")[0]["replayed"] == EXPECTED_WRITES - 2


def test_crash_between_api_write_and_local_checkmark_creates_no_duplicate(
    api: ApiClient, tmp_path: Path
) -> None:
    state = StateStore(tmp_path / "state.sqlite3")
    with pytest.raises(SimulatedCrash):
        make_pipeline(CrashingApi(api, crash_on=2, after_write=True), state).run_once()

    [result] = make_pipeline(api, state).resume_interrupted()
    assert result.duplicates == 1  # l'API avait déjà reçu l'écriture : idempotence
    keys = stored_keys(api)
    assert len(keys) == len(set(keys)) == EXPECTED_WRITES


def test_crash_before_checkpoint_is_abandoned_and_llm_cache_avoids_paying_twice(
    api: ApiClient, tmp_path: Path
) -> None:
    class CrashOnSecondBatch(FakeProvider):
        def assess(self, system, user, items):  # type: ignore[no-untyped-def]
            if len(self.calls) == 1:
                raise SimulatedCrash
            return super().assess(system, user, items)

    state = StateStore(tmp_path / "state.sqlite3")
    cache = AssessmentCache(tmp_path / "llm_cache.sqlite3")
    with pytest.raises(SimulatedCrash):
        make_pipeline(
            api,
            state,
            provider=CrashOnSecondBatch(model="claude-haiku-5-5"),
            cache=cache,
            batch_size=1,
        ).run_once()
    assert stored_keys(api) == []

    pipeline = make_pipeline(api, state, cache=cache, batch_size=1)
    [result] = pipeline.resume_interrupted()
    assert result.abandoned
    assert result.stage == "llm"

    report = pipeline.run_once()
    assert report.llm is not None
    assert report.llm.items_from_cache == 1  # le lot évalué avant le crash n'est pas repayé
    assert report.llm.items_sent == EXPECTED_WRITES - 1
    assert report.created == EXPECTED_WRITES


def test_ordinary_failure_is_recorded(api: ApiClient) -> None:
    class Down:
        def set_cycle(self, run_id: str) -> None: ...

        def record_run(self, *_: Any, **__: Any) -> None: ...

        def list_themes(self) -> Any:
            raise RuntimeError("API en maintenance")

    state = StateStore()
    journal = Journal()
    with pytest.raises(RuntimeError):
        make_pipeline(Down(), state, journal=journal).run_once()
    [run] = state.recent_runs()
    assert run.status == "failed"
    assert run.error is not None
    assert "maintenance" in run.error
    assert journal.of("run_failed")
    assert state.interrupted_runs() == []  # rien en attente : pas de reprise à faire


# ─── Dédoublonnage inter-runs ───


def test_second_run_skips_already_settled_articles_before_the_llm(api: ApiClient) -> None:
    state = StateStore()
    provider = FakeProvider(model="claude-haiku-5-5")
    pipeline = make_pipeline(api, state, provider=provider)
    first = pipeline.run_once()
    calls_after_first = len(provider.calls)
    second = pipeline.run_once()

    assert first.created == EXPECTED_WRITES
    assert second.created == 0
    assert second.duplicates == 0  # même pas tenté : tranché lors du run précédent
    assert second.rejections["historique: déjà traité lors d'un run précédent"] == EXPECTED_WRITES
    assert len(provider.calls) == calls_after_first
    assert [r.status for r in state.recent_runs()] == ["completed", "completed"]


def test_dry_run_settles_nothing(api: ApiClient) -> None:
    state = StateStore()
    pipeline = make_pipeline(api, state)
    pipeline.run_once(dry_run=True)
    assert pipeline.run_once().created == EXPECTED_WRITES


# ─── Règle 7 : journal de confiance ───


def test_trust_log_explains_every_decision_with_tokens_and_cost(
    api: ApiClient, tmp_path: Path
) -> None:
    journal = FileJournal(tmp_path / "logs", secrets=["test-key"], clock=lambda: NOW)
    report = make_pipeline(api, StateStore(), journal=journal).run_once()
    journal.close()

    lines = (tmp_path / "logs" / "trust-2026-12-07.jsonl").read_text("utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    events = [r["event"] for r in records]
    assert events[0] == "run_started"
    assert events[-1] == "run_finished"
    assert {r["run_id"] for r in records} == {report.run_id}

    by_event: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_event.setdefault(record["event"], []).append(record)

    # rugby-fr n'est pas lue : la thématique rugby est absente dans le jeu de test
    assert {r["source_id"] for r in by_event["source_collected"]} == {
        "foot-fr",
        "foot-other",
        "basket-fr",
        "trap",
    }
    assert len(by_event["security_quarantine"]) == 5
    assert all(r["signals"] for r in by_event["security_quarantine"])

    [usage] = by_event["llm_usage"]
    assert usage["tokens"]["input"] > 0
    assert usage["cost_usd"] > 0

    opportunities = by_event["opportunity"]
    assert len(opportunities) == EXPECTED_WRITES
    for opp in opportunities:
        assert opp["status"] == "created"
        assert opp["score"]["explanation"]
        assert opp["sources"]
        assert opp["scored_by"] == "llm"
    assert by_event["checkpoint"][0]["opportunities"] == EXPECTED_WRITES

    finished = by_event["run_finished"][0]
    assert finished["created"] == EXPECTED_WRITES
    assert finished["llm"]["cost_usd"] == usage["cost_usd"]
    assert finished["funnel"]["written"] == EXPECTED_WRITES


def test_trust_log_never_contains_known_secrets(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, secrets=["sk-ant-secret-value"], clock=lambda: NOW)
    journal.emit("llm_error", error="401 avec la clé sk-ant-secret-value refusée")
    journal.close()
    content = (tmp_path / "trust-2026-12-07.jsonl").read_text("utf-8")
    assert "sk-ant-secret-value" not in content
    assert "***" in content
