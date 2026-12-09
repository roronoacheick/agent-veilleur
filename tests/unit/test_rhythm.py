from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from veilleur.config.pipeline import SchedulerConfig
from veilleur.runtime.rhythm import next_pace
from veilleur.runtime.scheduler import JOB_ID, build_scheduler

CONFIG = SchedulerConfig(interval_minutes=10)
AFTERNOON = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)  # 15 h à Paris
NIGHT = datetime(2026, 12, 10, 2, 0, tzinfo=UTC)  # 3 h à Paris
TODAY = date(2026, 12, 9)


@pytest.mark.parametrize(
    ("now", "events", "minutes"),
    [
        (AFTERNOON, [TODAY], 5),
        (AFTERNOON, [TODAY + timedelta(days=1)], 5),
        (AFTERNOON, [TODAY + timedelta(days=3)], 10),
        (AFTERNOON, [TODAY - timedelta(days=1)], 10),
        (AFTERNOON, [], 10),
        (NIGHT, [date(2026, 12, 10)], 10),
        (NIGHT, [], 30),
    ],
)
def test_pace_follows_deadlines_and_night(now: datetime, events: list[date], minutes: int) -> None:
    assert next_pace(now, events, CONFIG).minutes == minutes


def test_pace_explains_its_choice() -> None:
    pace = next_pace(AFTERNOON, [TODAY + timedelta(days=1), TODAY], CONFIG)
    assert pace.reason == "événement suivi aujourd'hui (2 au total)"


def test_night_is_read_in_paris_time() -> None:
    eleven_pm_utc = datetime(2026, 12, 9, 23, 30, tzinfo=UTC)  # 0 h 30 à Paris : pas encore la nuit
    assert next_pace(eleven_pm_utc, [], CONFIG).minutes == 10
    assert next_pace(eleven_pm_utc + timedelta(hours=1), [], CONFIG).minutes == 30


class StubPipeline:
    def resume_interrupted(self) -> list[Any]:
        return []

    def run_once(self) -> Any:
        return type("Report", (), {"run_id": "r1", "created": 0, "duplicates": 0})()


def _scheduler(event_dates: Any) -> BackgroundScheduler:
    scheduler = build_scheduler(
        StubPipeline(),  # type: ignore[arg-type]
        SchedulerConfig(interval_minutes=10, run_on_start=False, jitter_seconds=0),
        event_dates=event_dates,
        scheduler=BackgroundScheduler(),
        now=lambda: AFTERNOON,
    )
    scheduler.start(paused=True)
    return scheduler


def test_run_reschedules_the_next_cycle_with_the_rule() -> None:
    scheduler = _scheduler(lambda: [TODAY])
    try:
        job = scheduler.get_job(JOB_ID)
        job.func(*job.args)
        assert scheduler.get_job(JOB_ID).trigger.interval == timedelta(minutes=5)
    finally:
        scheduler.shutdown(wait=False)


def test_unreadable_deadlines_fall_back_to_the_default_pace() -> None:
    def broken() -> list[date]:
        raise TimeoutError("API du prof indisponible")

    scheduler = _scheduler(broken)
    try:
        job = scheduler.get_job(JOB_ID)
        job.func(*job.args)
        assert scheduler.get_job(JOB_ID).trigger.interval == timedelta(minutes=10)
    finally:
        scheduler.shutdown(wait=False)
