"""Règle 3 (planificateur) et briques du point de reprise / journal."""

from __future__ import annotations

import json
import logging
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler

from tests.helpers import NOW
from veilleur.config.pipeline import SchedulerConfig
from veilleur.domain import OpportunityCreate
from veilleur.runtime import JsonFormatter, RunLock, StateStore
from veilleur.runtime.scheduler import JOB_ID, build_scheduler, run_job

# ─── Planificateur ───


class StubPipeline:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.runs = 0
        self.resumes = 0
        self.ran = threading.Event()

    def resume_interrupted(self) -> list[Any]:
        self.resumes += 1
        return []

    def run_once(self) -> Any:
        self.runs += 1
        self.ran.set()
        if self.fail:
            raise RuntimeError("source injoignable")
        return type("Report", (), {"run_id": "r1", "created": 3, "duplicates": 0})()


def test_job_is_configured_for_safe_unattended_runs() -> None:
    config = SchedulerConfig(interval_minutes=15, jitter_seconds=30, misfire_grace_seconds=120)
    scheduler = build_scheduler(StubPipeline(), config, scheduler=BackgroundScheduler())  # type: ignore[arg-type]
    job = scheduler.get_job(JOB_ID)
    assert job is not None
    assert job.trigger.interval == timedelta(minutes=15)
    assert job.trigger.jitter == 30
    assert job.max_instances == 1  # jamais deux runs en parallèle
    assert job.coalesce  # runs manqués regroupés en un seul
    assert job.misfire_grace_time == 120


def test_scheduler_runs_autonomously_on_start() -> None:
    pipeline = StubPipeline()
    scheduler = build_scheduler(
        pipeline,  # type: ignore[arg-type]
        SchedulerConfig(run_on_start=True),
        scheduler=BackgroundScheduler(),
    )
    scheduler.start()
    try:
        assert pipeline.ran.wait(timeout=5)
    finally:
        scheduler.shutdown(wait=True)
    assert pipeline.resumes == 1  # reprise des runs interrompus avant chaque run
    assert pipeline.runs == 1


def test_failing_run_never_stops_the_scheduler(caplog: Any) -> None:
    pipeline = StubPipeline(fail=True)
    with caplog.at_level(logging.ERROR):
        assert run_job(pipeline) is None  # type: ignore[arg-type]
    assert "nouvel essai" in caplog.text
    assert pipeline.runs == 1


def test_run_lock_is_shared_across_processes(tmp_path: Path) -> None:
    """Agent planifié et dashboard (deux conteneurs) : jamais deux runs en même temps."""
    lock = RunLock(tmp_path / "run.lock")
    other = RunLock(tmp_path / "run.lock")  # autre processus, même fichier
    pipeline = StubPipeline()
    with lock.hold() as acquired:
        assert acquired
        with other.hold() as second:
            assert not second
        assert run_job(pipeline, lock=other) is None  # type: ignore[arg-type]
        assert pipeline.runs == 0  # créneau sauté, rien d'abandonné à tort
    assert run_job(pipeline, lock=other) is not None  # type: ignore[arg-type]
    assert pipeline.runs == 1


# ─── Point de reprise ───


def opportunity(make_opportunity: Any, title: str) -> OpportunityCreate:
    return make_opportunity(title=title)  # type: ignore[no-any-return]


def test_checkpoint_is_replayed_in_order_and_revalidated(make_opportunity: Any) -> None:
    store = StateStore()
    store.begin_run("r1", NOW, dry_run=False)
    opps = [opportunity(make_opportunity, f"Opportunité {i}") for i in range(3)]
    store.checkpoint_writes("r1", NOW, opps, [])
    store.mark_written("r1", opps[0].idempotency_key, "created", NOW)

    pending = store.pending_writes("r1")
    assert [p.key for p in pending] == [o.idempotency_key for o in opps[1:]]
    assert pending[0].opportunity() == opps[1]
    assert store.write_counts("r1") == {"created": 1, "pending": 2}
    assert [r.run_id for r in store.interrupted_runs()] == ["r1"]


def test_checkpoint_is_idempotent(make_opportunity: Any) -> None:
    store = StateStore()
    store.begin_run("r1", NOW, dry_run=False)
    opp = opportunity(make_opportunity, "Une seule")
    store.checkpoint_writes("r1", NOW, [opp], [])
    store.checkpoint_writes("r1", NOW, [opp], [])
    assert len(store.pending_writes("r1")) == 1


def test_settled_articles_expire_after_retention() -> None:
    store = StateStore()
    store.settle("k", "https://example.org/a", "written", NOW)
    assert store.settled_outcome("k", NOW + timedelta(days=13), retention_days=14) == "written"
    assert store.settled_outcome("k", NOW + timedelta(days=15), retention_days=14) is None
    assert store.prune(NOW + timedelta(days=15), retention_days=14) == 1


def test_run_history_keeps_summary() -> None:
    store = StateStore()
    store.begin_run("r1", NOW, dry_run=True)
    store.finish_run("r1", NOW + timedelta(seconds=4), {"created": 2, "llm": {"cost_usd": 0.01}})
    [run] = store.recent_runs()
    assert run.status == "completed"
    assert run.dry_run
    assert run.summary["llm"]["cost_usd"] == 0.01
    assert store.interrupted_runs() == []


# ─── Logs JSON ───


def test_json_formatter_emits_one_parsable_line_with_fields() -> None:
    record = logging.LogRecord("veilleur.trust", logging.INFO, __file__, 1, "opportunity", (), None)
    record.fields = {"ts": "x", "event": "opportunity", "run_id": "r1", "cost_usd": 0.002}
    line = JsonFormatter().format(record)
    assert "\n" not in line
    payload = json.loads(line)
    assert payload["message"] == "opportunity"
    assert payload["run_id"] == "r1"
    assert payload["level"] == "INFO"
