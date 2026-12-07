"""Exécution autonome (règle 3) : un run de veille à intervalle régulier, sans humain.

- une seule exécution à la fois (``max_instances=1``) et les runs manqués sont
  regroupés en un seul (``coalesce``) : jamais deux runs qui se marchent dessus ;
- léger décalage aléatoire (``jitter``) pour ne pas solliciter les sources à heure fixe ;
- un seul run à la fois, même lancé depuis un autre processus (verrou de fichier) ;
- un run qui échoue est journalisé, le planificateur continue ;
- au démarrage, les runs interrompus par un crash sont d'abord terminés.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from apscheduler.schedulers.base import BaseScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger

from veilleur.config.pipeline import SchedulerConfig
from veilleur.pipeline import Pipeline, RunReport
from veilleur.runtime.lock import RunLock

log = logging.getLogger(__name__)

JOB_ID = "veille"


def run_job(pipeline: Pipeline, lock: RunLock | None = None) -> RunReport | None:
    """Tâche planifiée : ne lève jamais, pour que le planificateur continue."""
    if lock is None:
        return _run(pipeline)
    with lock.hold() as acquired:
        if not acquired:
            log.info("un run est déjà en cours (dashboard) : créneau sauté")
            return None
        return _run(pipeline)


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


def build_scheduler(
    pipeline: Pipeline,
    config: SchedulerConfig,
    *,
    lock: RunLock | None = None,
    scheduler: BaseScheduler | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> BaseScheduler:
    scheduler = scheduler or BlockingScheduler(timezone=UTC)
    first_run: dict[str, Any] = {"next_run_time": now()} if config.run_on_start else {}
    scheduler.add_job(
        run_job,
        IntervalTrigger(minutes=config.interval_minutes, jitter=config.jitter_seconds or None),
        args=[pipeline, lock],
        id=JOB_ID,
        name="run de veille",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=config.misfire_grace_seconds,
        replace_existing=True,
        **first_run,
    )
    return scheduler
