"""Exécution autonome (règle 3) : un run de veille à intervalle régulier, sans humain.

- une seule exécution à la fois (``max_instances=1``) et les runs manqués sont
  regroupés en un seul (``coalesce``) : jamais deux runs qui se marchent dessus ;
- léger décalage aléatoire (``jitter``) pour ne pas solliciter les sources à heure fixe ;
- un seul run à la fois, même lancé depuis un autre processus (verrou de fichier) ;
- un run qui échoue est journalisé, le planificateur continue ;
- au démarrage, les runs interrompus par un crash sont d'abord terminés ;
- entre deux créneaux, un guetteur lit les nouveautés du référentiel (``since``) et
  avance le prochain run à tout de suite s'il en trouve ;
- après chaque run, une règle fixe choisit l'intervalle suivant (échéances, jour ou nuit).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from typing import Any

from apscheduler.schedulers.base import BaseScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger

from veilleur.config.pipeline import SchedulerConfig
from veilleur.pipeline import Pipeline, RunReport
from veilleur.runtime.lock import RunLock
from veilleur.runtime.rhythm import next_pace
from veilleur.runtime.watcher import ChangeWatcher

log = logging.getLogger(__name__)

JOB_ID = "veille"
WATCH_JOB_ID = "nouveautes"


def run_job(
    pipeline: Pipeline, lock: RunLock | None = None, watcher: ChangeWatcher | None = None
) -> RunReport | None:
    """Tâche planifiée : ne lève jamais, pour que le planificateur continue."""
    changes = watcher.take() if watcher else []
    if changes:
        log.info(
            "cycle_declenche_par_nouveautes",
            extra={"fields": {"nouveautes": [c.label() for c in changes]}},
        )
    if lock is None:
        report = _run(pipeline)
    else:
        with lock.hold() as acquired:
            if not acquired:
                log.info("un run est déjà en cours (dashboard) : créneau sauté")
            report = _run(pipeline) if acquired else None
    if watcher and changes:
        if report is None:
            watcher.restore(changes)
        else:
            log.info(
                "nouveautes_traitees",
                extra={
                    "fields": {
                        "run_id": report.run_id,
                        "nouveautes": [c.label() for c in changes],
                        "created": report.created,
                        "duplicates": report.duplicates,
                    }
                },
            )
    return report


def _run(pipeline: Pipeline) -> RunReport | None:
    try:
        resumed = pipeline.resume_interrupted()
        for result in resumed:
            log.info("run %s repris : %d écriture(s) rejouée(s)", result.run_id, result.replayed)
        report = pipeline.run_once()
    except Exception:
        log.exception("run de veille en échec ; nouvel essai au prochain créneau")
        return None
    log.info(
        "run %s terminé : %d créée(s), %d déjà en base",
        report.run_id,
        report.created,
        report.duplicates,
    )
    return report


def paced_job(
    scheduler: BaseScheduler,
    pipeline: Pipeline,
    lock: RunLock | None,
    watcher: ChangeWatcher | None,
    event_dates: Callable[[], Iterable[date]],
    config: SchedulerConfig,
    now: Callable[[], datetime],
) -> RunReport | None:
    """Un run, puis l'intervalle suivant choisi par la règle de rythme."""
    report = run_job(pipeline, lock, watcher)
    try:
        dates = list(event_dates())
    except Exception as exc:
        log.warning("échéances illisibles, rythme par défaut : %r", exc)
        dates = []
    pace = next_pace(now(), dates, config)
    scheduler.reschedule_job(
        JOB_ID,
        trigger=IntervalTrigger(minutes=pace.minutes, jitter=config.jitter_seconds or None),
    )
    log.info("rythme", extra={"fields": {"minutes": pace.minutes, "raison": pace.reason}})
    return report


def watch_job(
    scheduler: BaseScheduler, watcher: ChangeWatcher, now: Callable[[], datetime]
) -> None:
    """Ne lève jamais : une API lente ne doit pas arrêter la surveillance."""
    try:
        changes = watcher.poll()
    except Exception as exc:
        log.warning("lecture des nouveautés en échec, nouvel essai au prochain passage : %r", exc)
        return
    if changes:
        log.info(
            "nouveautes_detectees",
            extra={
                "fields": {
                    "since": watcher.cursor.isoformat() if watcher.cursor else None,
                    "nouveautes": [c.label() for c in changes],
                }
            },
        )
    if watcher.pending:
        scheduler.modify_job(JOB_ID, next_run_time=now())


def build_scheduler(
    pipeline: Pipeline,
    config: SchedulerConfig,
    *,
    lock: RunLock | None = None,
    watcher: ChangeWatcher | None = None,
    event_dates: Callable[[], Iterable[date]] | None = None,
    scheduler: BaseScheduler | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> BaseScheduler:
    scheduler = scheduler or BlockingScheduler(timezone=UTC)
    first_run: dict[str, Any] = {"next_run_time": now()} if config.run_on_start else {}
    job: Callable[..., RunReport | None] = run_job
    args: list[Any] = [pipeline, lock, watcher]
    if event_dates is not None:
        job = paced_job
        args = [scheduler, pipeline, lock, watcher, event_dates, config, now]
    scheduler.add_job(
        job,
        IntervalTrigger(minutes=config.interval_minutes, jitter=config.jitter_seconds or None),
        args=args,
        id=JOB_ID,
        name="run de veille",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=config.misfire_grace_seconds,
        replace_existing=True,
        **first_run,
    )
    if watcher is not None and config.watch_seconds:
        scheduler.add_job(
            watch_job,
            IntervalTrigger(seconds=config.watch_seconds),
            args=[scheduler, watcher, now],
            id=WATCH_JOB_ID,
            name="lecture des nouveautés",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
    return scheduler
