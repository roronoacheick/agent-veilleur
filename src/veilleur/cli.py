"""Interface en ligne de commande : ``veilleur <commande>``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from veilleur import __version__
from veilleur.api_client import ApiClient, ApiError
from veilleur.config import Settings, load_sources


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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="veilleur", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="vérifier la configuration et la connexion à l'API")

    args = parser.parse_args(argv)
    settings = Settings()
    if args.command == "check":
        return cmd_check(settings)
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
