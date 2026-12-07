"""Interface en ligne de commande : ``veilleur <commande>``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from veilleur import __version__
from veilleur.api_client import ApiClient, ApiError
from veilleur.bootstrap import build_agent
from veilleur.config import Settings, load_sources
from veilleur.pipeline import RunReport


def cmd_check(settings: Settings) -> int:
    """Vérifie la configuration et la connexion à l'API, sans rien écrire."""
    print(f"Agent veilleur {__version__}")
    print(f"  API          : {settings.api_base_url}")

    sources = load_sources(settings.sources_file)
    print(
        f"  Sources      : {sum(s.enabled for s in sources.sources)} actives "
        f"({settings.sources_file})"
    )

    with ApiClient.from_settings(settings) as api:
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


def cmd_run(settings: Settings, *, dry_run: bool, limit: int) -> int:
    agent = build_agent(settings)
    try:
        report = agent.pipeline.run_once(dry_run=dry_run)
    except ApiError as exc:
        print(f"✗ API : {exc}", file=sys.stderr)
        return 1
    finally:
        agent.close()
    print_report(report, limit)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="veilleur", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="vérifier la configuration et la connexion à l'API")
    run = sub.add_parser("run", help="exécuter un run complet de veille")
    run.add_argument("--dry-run", action="store_true", help="ne rien écrire dans la base")
    run.add_argument("--limit", type=int, default=15, help="nb d'opportunités affichées")

    args = parser.parse_args(argv)
    settings = Settings()
    if args.command == "check":
        return cmd_check(settings)
    if args.command == "run":
        return cmd_run(settings, dry_run=args.dry_run, limit=args.limit)
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
