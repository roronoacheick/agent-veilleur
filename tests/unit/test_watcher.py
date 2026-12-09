from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler

from veilleur.config.pipeline import SchedulerConfig
from veilleur.runtime.scheduler import JOB_ID, WATCH_JOB_ID, build_scheduler, run_job, watch_job
from veilleur.runtime.watcher import ChangeWatcher

T0 = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)


def _iso(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeReference:
    """Référentiel du prof et log « curseur » de l'app de l'équipe, en mémoire."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = [
            self.row("entites", 3, "Olympique Lyonnais", T0 - timedelta(days=2)),
        ]
        self.saved: list[dict[str, Any]] = []
        self.calls: list[datetime | None] = []
        self.on_read: Any = None

    @staticmethod
    def row(table: str, id_: int, nom: str, created: datetime, updated: datetime | None = None):
        return {
            "_table": table,
            "id": id_,
            "nom": nom,
            "created_at": _iso(created),
            "updated_at": _iso(updated or created),
            "deleted_at": None,
        }

    def touch(self, table: str, id_: int, nom: str, when: datetime, created: datetime) -> None:
        self.rows = [r for r in self.rows if (r["_table"], r["id"]) != (table, id_)]
        self.rows.append(self.row(table, id_, nom, created, when))

    def changes_since(self, since: datetime | None) -> list[dict[str, Any]]:
        self.calls.append(since)
        snapshot = [
            dict(r)
            for r in self.rows
            if since is None or datetime.fromisoformat(r["updated_at"]) >= since
        ]
        if self.on_read:
            self.on_read()
        return snapshot

    def load_cursor(self) -> dict[str, Any] | None:
        return self.saved[-1]["curseur"] if self.saved else None

    def save_cursor(self, cursor: dict[str, Any], reason: str) -> None:
        self.saved.append({"curseur": cursor, "raison": reason})


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def _watcher(ref: FakeReference, clock: Clock) -> ChangeWatcher:
    return ChangeWatcher(ref, margin=timedelta(minutes=2), now=clock)


def test_first_pass_sets_the_cursor_in_the_team_app_without_triggering() -> None:
    ref, clock = FakeReference(), Clock()
    assert _watcher(ref, clock).poll() == []
    assert ref.calls == [None]
    assert ref.saved[-1]["curseur"]["depuis"] == T0.isoformat()


def test_new_entry_is_read_with_since_minus_margin() -> None:
    ref, clock = FakeReference(), Clock()
    watcher = _watcher(ref, clock)
    watcher.poll()
    clock.now = T0 + timedelta(minutes=2)
    ref.touch("thematiques", 3, "Rugby", T0 + timedelta(minutes=1), T0 + timedelta(minutes=1))

    changes = watcher.poll()

    assert ref.calls[-1] == T0 - timedelta(minutes=2)
    assert [c.label() for c in changes] == ["thematiques/3 « Rugby » nouvelle"]
    assert watcher.cursor == clock.now
    assert watcher.pending


def test_entry_seen_in_the_margin_is_not_reported_twice() -> None:
    ref, clock = FakeReference(), Clock()
    watcher = _watcher(ref, clock)
    watcher.poll()
    clock.now = T0 + timedelta(minutes=2)
    ref.touch("entites", 20, "Paris FC", T0 + timedelta(minutes=1), T0 + timedelta(minutes=1))
    assert len(watcher.poll()) == 1

    clock.now = T0 + timedelta(minutes=4)
    assert watcher.poll() == []


def test_late_write_inside_the_margin_is_not_missed() -> None:
    ref, clock = FakeReference(), Clock()
    watcher = _watcher(ref, clock)
    watcher.poll()
    clock.now = T0 + timedelta(minutes=2)
    watcher.poll()

    clock.now = T0 + timedelta(minutes=4)
    stamped_before_cursor = T0 + timedelta(minutes=1, seconds=50)
    ref.touch("sources", 9, "RMC Sport", stamped_before_cursor, stamped_before_cursor)

    assert [c.id for c in watcher.poll()] == [9]


def test_cursor_is_the_start_of_the_read() -> None:
    ref, clock = FakeReference(), Clock()
    watcher = _watcher(ref, clock)
    watcher.poll()
    clock.now = T0 + timedelta(minutes=10)
    during_read = T0 + timedelta(minutes=10, seconds=5)

    def write_after_the_snapshot() -> None:
        ref.touch("entites", 21, "Lens", during_read, during_read)
        ref.on_read = None

    ref.on_read = write_after_the_snapshot
    assert watcher.poll() == []
    assert watcher.cursor == T0 + timedelta(minutes=10)

    clock.now = T0 + timedelta(minutes=12)
    assert [c.id for c in watcher.poll()] == [21]


def test_modified_entry_is_an_update_not_a_new_entry() -> None:
    ref, clock = FakeReference(), Clock()
    watcher = _watcher(ref, clock)
    watcher.poll()
    clock.now = T0 + timedelta(minutes=2)
    ref.touch("entites", 3, "OL Lyonnes", T0 + timedelta(minutes=1), T0 - timedelta(days=2))

    (change,) = watcher.poll()

    assert (change.id, change.kind) == (3, "modifiée")


def test_cursor_survives_a_restart() -> None:
    ref, clock = FakeReference(), Clock()
    first = _watcher(ref, clock)
    first.poll()
    clock.now = T0 + timedelta(minutes=2)
    ref.touch("entites", 20, "Paris FC", T0 + timedelta(minutes=1), T0 + timedelta(minutes=1))
    assert len(first.poll()) == 1

    clock.now = T0 + timedelta(minutes=30)
    restarted = _watcher(ref, clock)

    assert restarted.poll() == []
    assert ref.calls[-1] == T0
    clock.now = T0 + timedelta(minutes=32)
    ref.touch("entites", 20, "Paris FC", T0 + timedelta(minutes=31), T0 + timedelta(minutes=1))
    assert [c.kind for c in restarted.poll()] == ["modifiée"]


class StubPipeline:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.runs = 0

    def resume_interrupted(self) -> list[Any]:
        return []

    def run_once(self) -> Any:
        self.runs += 1
        if self.fail:
            raise RuntimeError("API du prof indisponible")
        return type("Report", (), {"run_id": "r1", "created": 1, "duplicates": 0})()


def test_novelty_moves_the_next_run_to_now() -> None:
    ref, clock = FakeReference(), Clock()
    watcher = _watcher(ref, clock)
    scheduler = build_scheduler(
        StubPipeline(),  # type: ignore[arg-type]
        SchedulerConfig(run_on_start=False, watch_seconds=120),
        watcher=watcher,
        scheduler=BackgroundScheduler(),
        now=clock,
    )
    scheduler.start(paused=True)
    try:
        assert scheduler.get_job(WATCH_JOB_ID).trigger.interval == timedelta(seconds=120)
        watch_job(scheduler, watcher, clock)
        clock.now = T0 + timedelta(minutes=2)
        ref.touch("thematiques", 3, "Rugby", T0 + timedelta(minutes=1), T0 - timedelta(days=2))
        watch_job(scheduler, watcher, clock)
        assert scheduler.get_job(JOB_ID).next_run_time == clock.now
    finally:
        scheduler.shutdown(wait=False)


def test_failed_run_keeps_the_novelties_for_the_next_one() -> None:
    ref, clock = FakeReference(), Clock()
    watcher = _watcher(ref, clock)
    watcher.poll()
    clock.now = T0 + timedelta(minutes=2)
    ref.touch("thematiques", 3, "Rugby", T0 + timedelta(minutes=1), T0 - timedelta(days=2))
    watcher.poll()

    assert run_job(StubPipeline(fail=True), watcher=watcher) is None  # type: ignore[arg-type]
    assert watcher.pending
    assert run_job(StubPipeline(), watcher=watcher) is not None  # type: ignore[arg-type]
    assert not watcher.pending


def test_unreachable_reference_never_stops_the_watch() -> None:
    class Down(FakeReference):
        def changes_since(self, since: datetime | None) -> list[dict[str, Any]]:
            raise TimeoutError("ReadTimeout")

    watcher = _watcher(Down(), Clock())
    scheduler = BackgroundScheduler()
    watch_job(scheduler, watcher, Clock())
    assert not watcher.pending
