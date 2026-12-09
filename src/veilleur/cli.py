"""Interface en ligne de commande : ``veilleur <commande>``."""

from __future__ import annotations

import argparse
import signal
import sys
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from veilleur import __version__
from veilleur.api_client import ApiError, ProfApiClient, make_api
from veilleur.bootstrap import build_agent
from veilleur.config import Settings, load_pipeline_config, load_sources
from veilleur.pipeline import ResumeResult, RunReport
from veilleur.runtime import StateStore, configure_logging


def cmd_check(settings: Settings) -> int:
    """Vérifie la configuration et la connexion à l'API, sans rien écrire."""
    print(f"Agent veilleur {__version__}")
    if settings.api_mode == "prof":
        print(f"  Référentiel  : {settings.reference_api_url} (lecture)")
        print(f"  Base équipe  : {settings.equipe_api_url} (écriture)")
    else:
        print(f"  API          : {settings.api_base_url} (imitation locale)")

    sources = load_sources(settings.sources_file)
    print(
        f"  Sources      : {sum(s.enabled for s in sources.sources)} actives "
        f"({settings.sources_file})"
    )

    with make_api(settings) as api:
        if not api.health():
            print("  ✗ API injoignable", file=sys.stderr)
            return 1
        try:
            themes = api.list_themes()
            for theme in themes:
                entities = api.list_entities(theme.id)
                covered = len(sources.enabled_for(theme.slug))
                print(f"  ✓ {theme.name:<12} {len(entities):>3} entités suivies, {covered} sources")
        except ApiError as exc:
            print(f"  ✗ {exc}", file=sys.stderr)
            return 1
    return 0


def print_report(report: RunReport, limit: int) -> None:
    mode = " (simulation, rien n'est écrit)" if report.dry_run else ""
    print(f"Run {report.run_id}{mode}")
    funnel = report.funnel
    steps = [
        "collected",
        "safe",
        "normalized",
        "unique",
        "candidates",
        "scored",
        "validated",
        "written",
    ]
    labels = {
        "collected": "collectés",
        "safe": "sûrs",
        "normalized": "normalisés",
        "unique": "uniques",
        "candidates": "candidats",
        "scored": "classés",
        "validated": "validés",
        "written": "écrits",
    }
    print("  Entonnoir : " + " → ".join(f"{funnel.get(s, 0)} {labels[s]}" for s in steps))
    if report.duplicates:
        print(f"  Déjà en base (idempotence) : {report.duplicates}")
    for reason, count in report.rejections.most_common():
        print(f"  ✗ {count:>4} × {reason}")
    if report.llm:
        llm = report.llm
        simulated = " (simulé)" if llm.provider == "fake" else ""
        print(
            f"  LLM {llm.provider}/{llm.model}{simulated} · prompt {llm.prompt_version} "
            f"({llm.prompt_sha}) · {llm.calls} appel(s), {llm.items_sent} envoyés, "
            f"{llm.items_from_cache} en cache, {llm.items_fallback} en repli"
        )
        print(
            f"  Tokens : {llm.usage.input_tokens} entrée + {llm.usage.output_tokens} sortie "
            f"+ {llm.usage.cache_read_tokens} lus en cache · coût ≈ {llm.cost_usd:.5f} $ · "
            f"économie vs envoi brut ≈ {llm.savings_ratio:.0%}"
        )
        for failure in llm.failures:
            print(f"  ⚠ LLM : {failure}")
    for event in report.security_events:
        print(f"  🛡 {event.stage} · {event.source_id} · {event.title} → {event.signals}")
    for source_id, url, reason in report.denied_sources:
        print(f"  ⛔ {source_id} refusée : {reason} ({url})")
    for error in report.errors:
        print(f"  ⚠ {error}")
    for question in report.questions:
        print(f"  ? {question.question}")
    for item in report.results[:limit]:
        flag = " ⚠ SENSIBLE" if item.sensitive_reason else ""
        rep = item.candidate.cluster.representative
        print(
            f"  [{item.score.total:>3}] {item.type.value:<15} {item.scored_by:<9} "
            f"{item.candidate.theme.slug:<10} {rep.title[:70]}{flag}"
        )


def print_resumed(results: list[ResumeResult]) -> None:
    for r in results:
        if r.abandoned:
            print(f"↺ Run {r.run_id} interrompu ({r.stage}) : rien à rejouer, marqué abandonné")
        else:
            print(
                f"↺ Run {r.run_id} interrompu pendant l'écriture : {r.replayed} écriture(s) "
                f"rejouée(s) → {r.created} créée(s), {r.duplicates} déjà en base, "
                f"{r.errors} erreur(s)"
            )


def cmd_run(settings: Settings, *, dry_run: bool, limit: int) -> int:
    agent = build_agent(settings)
    try:
        if not dry_run:
            print_resumed(agent.pipeline.resume_interrupted())
        report = agent.pipeline.run_once(dry_run=dry_run)
    except ApiError as exc:
        print(f"✗ API : {exc}", file=sys.stderr)
        return 1
    finally:
        agent.close()
    print_report(report, limit)
    print(f"  Journal de confiance : {settings.logs_dir}/trust-{report.started_at:%Y-%m-%d}.jsonl")
    return 0


def cmd_schedule(settings: Settings) -> int:
    """Mode autonome : un run toutes les N minutes, jusqu'à l'arrêt (Ctrl-C, SIGTERM)."""
    from veilleur.runtime.scheduler import build_scheduler
    from veilleur.runtime.watcher import ChangeWatcher

    configure_logging(settings.log_level, settings.log_format, secrets=settings.secret_values())
    config = load_pipeline_config(settings.pipeline_file)
    agent = build_agent(settings, mirror_journal_to_log=True)
    watcher = (
        ChangeWatcher(agent.api, margin=timedelta(seconds=config.scheduler.watch_margin_seconds))
        if isinstance(agent.api, ProfApiClient)
        else None
    )

    def event_dates() -> list[date]:
        return [o.event_date for o in agent.api.list_opportunities(limit=200) if o.event_date]

    scheduler = build_scheduler(
        agent.pipeline,
        config.scheduler,
        lock=agent.run_lock,
        watcher=watcher,
        event_dates=event_dates,
    )

    def stop(signum: int, _frame: Any) -> None:
        scheduler.shutdown(wait=False)

    signal.signal(signal.SIGTERM, stop)
    print(
        f"Agent veilleur autonome : un run toutes les {config.scheduler.soon_interval_minutes} "
        f"à {config.scheduler.night_interval_minutes} min selon les échéances"
        + (
            f", nouveautés lues toutes les {config.scheduler.watch_seconds} s"
            if watcher and config.scheduler.watch_seconds
            else ""
        )
        + " (Ctrl-C pour arrêter)",
        file=sys.stderr,
    )
    try:
        scheduler.start()
    except KeyboardInterrupt:
        pass
    finally:
        agent.close()
    return 0


def cmd_dashboard(settings: Settings, host: str, port: int) -> int:
    """Salle de contrôle web : opportunités, questions, sécurité, coûts, runs, réglages."""
    import uvicorn

    from veilleur.dashboard import DashboardData, JournalReader, RunTrigger, create_app

    configure_logging(settings.log_level, settings.log_format, secrets=settings.secret_values())

    def run_now() -> str:
        agent = build_agent(settings)
        try:
            with agent.run_lock.hold() as acquired:
                if not acquired:
                    return "un run est déjà en cours (agent planifié)"
                agent.pipeline.resume_interrupted()
                report = agent.pipeline.run_once()
        finally:
            agent.close()
        return f"run {report.run_id} terminé : {report.created} créée(s)"

    api = make_api(settings)
    state = StateStore(settings.state_file)
    data = DashboardData(api, state, JournalReader(settings.logs_dir))
    token = settings.dashboard_token.get_secret_value() if settings.dashboard_token else None
    app = create_app(
        data,
        run_trigger=RunTrigger(run_now),
        readonly=settings.dashboard_readonly,
        token=token,
    )
    local = host in {"127.0.0.1", "::1", "localhost"}
    if not local and not settings.dashboard_readonly and token is None:
        # Exposé au réseau sans protection : les boutons d'écriture (dont « Lancer un run »,
        # qui écrit en production) seraient accessibles à tous. Préférer la lecture seule.
        print(
            "  ⚠ dashboard exposé sans protection : définir VEILLEUR_DASHBOARD_READONLY=true "
            "pour une démo publique, ou VEILLEUR_DASHBOARD_TOKEN pour un accès distant.",
            file=sys.stderr,
        )
    mode = "lecture seule" if settings.dashboard_readonly else "écriture activée"
    print(f"Salle de contrôle : http://{host}:{port} ({mode})", file=sys.stderr)
    try:
        # Le flux SSE garde des connexions ouvertes : arrêt rapide sur Ctrl-C.
        uvicorn.run(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=2)
    finally:
        api.close()
        state.close()
    return 0


def cmd_runs(settings: Settings, limit: int) -> int:
    """Historique des runs enregistrés dans le point de reprise SQLite."""
    if not settings.state_file.exists():
        print("Aucun run enregistré pour l'instant.")
        return 0
    store = StateStore(settings.state_file)
    try:
        for run in store.recent_runs(limit):
            summary = run.summary
            llm = summary.get("llm") or {}
            duration = summary.get("duration_s")
            print(
                f"{run.started_at:%Y-%m-%d %H:%M} {run.run_id} {run.status:<9} "
                f"{'simulation ' if run.dry_run else ''}"
                f"créées={summary.get('created', '-')} "
                f"doublons={summary.get('duplicates', '-')} "
                f"coût≈{llm.get('cost_usd', 0):.5f}$ "
                f"durée={f'{duration:.1f}s' if duration is not None else '-'}"
                + (f" erreur={run.error}" if run.error else "")
            )
    finally:
        store.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="veilleur", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="vérifier la configuration et la connexion à l'API")
    run = sub.add_parser("run", help="exécuter un run complet de veille")
    run.add_argument("--dry-run", action="store_true", help="ne rien écrire dans la base")
    run.add_argument("--limit", type=int, default=15, help="nb d'opportunités affichées")
    sub.add_parser("schedule", help="mode autonome : un run à intervalle régulier")
    dash = sub.add_parser("dashboard", help="salle de contrôle web")
    dash.add_argument("--host", default="127.0.0.1", help="127.0.0.1 par défaut (local)")
    dash.add_argument("--port", type=int, default=8000)
    sub.add_parser("demo", help="démonstration scénarisée des règles (hors ligne, sans clé)")
    runs = sub.add_parser("runs", help="historique des runs (point de reprise SQLite)")
    runs.add_argument("--limit", type=int, default=20)

    args = parser.parse_args(argv)
    settings = Settings()
    if args.command == "check":
        return cmd_check(settings)
    if args.command == "run":
        return cmd_run(settings, dry_run=args.dry_run, limit=args.limit)
    if args.command == "schedule":
        return cmd_schedule(settings)
    if args.command == "dashboard":
        return cmd_dashboard(settings, args.host, args.port)
    if args.command == "runs":
        return cmd_runs(settings, args.limit)
    if args.command == "demo":
        from veilleur.demo import run_demo

        return run_demo(settings)
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
