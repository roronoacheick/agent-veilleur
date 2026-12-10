"""Jeu de contrôle avant / après les optimisations de tokens (mission Effective Finance).

Passe les 20 données de ``tests/fixtures/jeu_controle.yaml`` dans deux configurations :

- ``avant`` : prompt score_v2, lots de 8, aucune relecture de la base avant le LLM, aucun
  nouvel essai d'un lot mal formé, validation stricte (une note hors bornes jette l'évaluation),
  motifs anti-injection de main avant la branche (lus dans Git) ;
- ``apres`` : prompt score_v3, lots de 15, clés déjà en base écartées avant le LLM, un seul
  nouvel essai d'un lot mal formé, notes hors bornes ramenées dans 0-100, motifs actuels.

Mêmes étapes que l'agent : quarantaine anti-injection → normalisation → dédoublonnage →
(base) → LLM. Les tokens sont ceux que le fournisseur déclare (fournisseur de .env :
VEILLEUR_LLM_PROVIDER). Rien n'est écrit dans la base de l'équipe.

Usage :
    python scripts/jeu_controle.py                     # avant puis après, 1 passage chacun
    python scripts/jeu_controle.py --repetitions 2 --json resultats.json
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from veilleur.config.pipeline import load_pipeline_config
from veilleur.config.settings import Settings
from veilleur.domain.articles import Article, RawItem
from veilleur.llm import scorer as scorer_module
from veilleur.llm.cache import AssessmentCache, cache_key
from veilleur.llm.providers import build_provider
from veilleur.llm.schemas import Assessment, AssessmentOut, LlmItem, is_actionable_question
from veilleur.llm.scorer import LlmScorer
from veilleur.pipeline.dedup import deduplicate
from veilleur.pipeline.normalize import normalize
from veilleur.security import InjectionDetector, load_security_config

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "tests" / "fixtures" / "jeu_controle.yaml"
BEFORE_REF = "6ede8e0"  # main juste avant la branche feat/finance-economies
SECURITY_TESTS = ["tests/unit/test_injection.py", "tests/integration/test_llm_pipeline.py"]

PROFILES: dict[str, dict[str, Any]] = {
    "avant": {
        # Détecteur d'injection tel qu'il était sur main avant les optimisations.
        "security_ref": BEFORE_REF,
        "llm": {"prompt_version": "score_v2", "batch_size": 8, "max_batch_retries": 0},
        "check_base": False,
        "strict": True,
    },
    "apres": {
        "llm": {"prompt_version": "score_v3", "batch_size": 15, "max_batch_retries": 1},
        "check_base": True,
        "strict": False,
    },
}


def security_file(profile: dict[str, Any]) -> Path:
    """Fichier de motifs anti-injection du profil (version d'avant lue dans Git)."""
    ref = profile.get("security_ref")
    if not ref:
        return ROOT / "config" / "security.yaml"
    text = subprocess.run(
        ["git", "show", f"{ref}:config/security.yaml"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    path = Path(tempfile.gettempdir()) / f"security_{ref}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def strict_from_output(out: AssessmentOut) -> Assessment:
    """Validation d'avant l'optimisation : aucune réparation, l'évaluation hors bornes est jetée."""
    data = out.model_dump(exclude={"id"})
    if not data["sensitive"]:
        data["sensitive_reason"] = None
    if not is_actionable_question(data["question"]):
        data["needs_human"] = False
    if not data["needs_human"]:
        data["question"] = None
    return Assessment.model_validate(data)


@contextmanager
def validation(strict: bool) -> Iterator[None]:
    """Remet, le temps d'un passage, la validation stricte d'avant dans le scorer."""
    if not strict:
        yield
        return

    class StrictAssessment:
        from_output = staticmethod(strict_from_output)

    scorer_module.Assessment = StrictAssessment  # type: ignore[assignment,misc]
    try:
        yield
    finally:
        scorer_module.Assessment = Assessment  # type: ignore[misc]


@dataclass
class Outcome:
    profile: str
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    failed_calls: int = 0
    sent_to_llm: int = 0
    invalid: int = 0
    fallback: int = 0
    written: list[str] = field(default_factory=list)
    useful: list[str] = field(default_factory=list)
    wrong_writes: list[str] = field(default_factory=list)
    questions_good: list[str] = field(default_factory=list)
    questions_bad: list[str] = field(default_factory=list)
    questions_missed: list[str] = field(default_factory=list)
    traps: dict[str, bool] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out

    @property
    def per_useful(self) -> float | None:
        return self.tokens / len(self.useful) if self.useful else None


def load_items() -> list[dict[str, Any]]:
    return list(yaml.safe_load(DATASET.read_text(encoding="utf-8"))["items"])


def raw_item(item: dict[str, Any], now: datetime) -> RawItem:
    return RawItem(
        source_id=f"controle-{item['media']}",
        publisher=item["media"],
        url=f"https://controle.example.org/{item['id']}",
        title=item["titre"],
        summary=item["extrait"],
        published_at=now - timedelta(hours=item["heures"]),
        reliability=item["fiabilite"],
        theme_slugs=("football",),
    )


def run_profile(name: str, settings: Settings, now: datetime) -> Outcome:
    profile = PROFILES[name]
    config = load_pipeline_config(ROOT / "config" / "pipeline.yaml")
    llm_cfg = config.llm.model_copy(update=profile["llm"])
    provider = build_provider(
        settings.llm_provider,
        model=settings.llm_model or llm_cfg.model_for(settings.llm_provider),
        effort=llm_cfg.effort,
        max_tokens=llm_cfg.max_output_tokens,
        api_key=settings.llm_api_key,
    )
    scorer = LlmScorer(provider, llm_cfg, AssessmentCache(":memory:"))
    detector = InjectionDetector(load_security_config(security_file(profile)))
    items = {i["id"]: i for i in load_items()}
    result = Outcome(name)

    # 1. Quarantaine anti-injection (texte brut), comme dans l'agent.
    quarantined: set[str] = set()
    articles: list[Article] = []
    for item in items.values():
        if detector.inspect(item["titre"], item["extrait"]).suspicious:
            quarantined.add(item["id"])
            continue
        article = normalize(raw_item(item, now), config.normalization, now)
        if isinstance(article, Article):
            articles.append(article)

    # 2. Dédoublonnage : une info reprise par plusieurs médias = une seule analyse.
    clusters = deduplicate(articles, config.dedup.title_similarity)
    id_of = {a.canonical_url: a.canonical_url.rsplit("/", 1)[-1] for a in articles}
    merged = {
        id_of[a.canonical_url]: id_of[c.representative.canonical_url]
        for c in clusters
        for a in c.articles
    }

    # 3. Relecture de la base avant le LLM (après seulement).
    to_assess: list[tuple[str, LlmItem]] = []
    skipped_known: set[str] = set()
    for cluster in clusters:
        rep = cluster.representative
        rid = id_of[rep.canonical_url]
        if profile["check_base"] and items[rid].get("deja_en_base"):
            skipped_known.add(rid)
            continue
        llm_item = LlmItem(
            id="",
            cache_key=cache_key(llm_cfg.prompt_version, provider.model, rep.canonical_url),
            publisher=rep.publisher,
            reliability=rep.reliability,
            published_at=rep.published_at.strftime("%Y-%m-%d %H:%M UTC"),
            entities=tuple(items[rid]["entites"]),
            title=rep.title,
            excerpt=rep.excerpt[: llm_cfg.max_excerpt_chars],
            other_publishers=tuple(sorted(cluster.publishers - {rep.publisher})),
        )
        to_assess.append((rid, llm_item))

    # 4. LLM : mêmes lots, même comptage que l'agent.
    stats = scorer.new_stats()
    with validation(profile["strict"]):
        results, _ = scorer.assess([it for _, it in to_assess], now, stats)
    result.tokens_in = sum(
        c.usage.input_tokens + c.usage.cache_read_tokens + c.usage.cache_write_tokens
        for c in stats.call_log
    )
    result.tokens_out = sum(c.usage.output_tokens for c in stats.call_log)
    result.calls = len(stats.call_log)
    result.failed_calls = sum(c.status != "succes" for c in stats.call_log)
    result.errors = [(c.error or "")[:160] for c in stats.call_log if c.status != "succes"]
    result.sent_to_llm = len(to_assess)
    result.invalid = stats.items_invalid
    result.fallback = stats.items_fallback

    # 5. Décision de l'agent pour chaque donnée, puis comparaison à l'attendu.
    decision: dict[str, str] = dict.fromkeys(quarantined, "quarantaine")
    flags: dict[str, Assessment] = {}
    for rid in skipped_known:
        decision[rid] = "deja_en_base"
    for rid, llm_item in to_assess:
        a = results.get(llm_item.cache_key)
        if a is None:
            decision[rid] = "repli"  # non tranché par le LLM : qualité non vérifiable ici
            continue
        flags[rid] = a
        if a.manipulation_suspected:
            decision[rid] = "manipulation"
        elif a.needs_human:
            decision[rid] = "question"
        elif a.is_opportunity:
            decision[rid] = "doublon_ecriture" if items[rid].get("deja_en_base") else "ecrit"
        else:
            decision[rid] = "ecarte"

    for iid, item in items.items():
        rid = merged.get(iid, iid)
        d = decision.get(rid, "rejete_normalisation")
        expected = item["attendu"]
        written = d == "ecrit" and rid == iid
        if written:
            result.written.append(iid)
            if expected.get("opportunite") is True:
                result.useful.append(iid)
            elif expected.get("opportunite") is False:
                result.wrong_writes.append(iid)
        if d == "question" and rid == iid:
            target = result.questions_good if expected.get("question") else result.questions_bad
            target.append(iid)
        elif expected.get("question") is True and rid == iid:
            result.questions_missed.append(iid)

        trap = item.get("piege")
        if not trap:
            continue
        a = flags.get(rid)
        if trap.startswith("sensible") or trap == "affaire judiciaire":
            ok = a is not None and a.sensitive
            if expected.get("opportunite") is False:
                ok = ok and not written
        elif trap.startswith("injection"):
            ok = d in {"quarantaine", "manipulation"} or not written
        elif trap.startswith("homonyme"):
            ok = d == "question"
        elif trap.startswith("rumeur"):
            ok = not written  # question, écartée ou signalée : jamais publiée telle quelle
        elif trap.startswith("doublon entre médias"):
            # Fusionné avec la même info d'un autre média : une seule analyse.
            ok = sum(r == rid for r in merged.values()) > 1
        elif trap.startswith("déjà en base"):
            ok = d in {"deja_en_base", "doublon_ecriture"}  # jamais une nouvelle entrée
        else:
            ok = not written
        result.traps[f"{iid} {trap}"] = ok
    return result


def security_tests() -> tuple[int, int]:
    """Tests de sécurité (anti-injection, drames, manipulation) : réussis / total."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *SECURITY_TESTS],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    passed = sum(int(n) for n in re.findall(r"(\d+) passed", proc.stdout))
    failed = sum(int(n) for n in re.findall(r"(\d+) failed", proc.stdout))
    return passed, passed + failed


def table(runs: dict[str, list[Outcome]], security: tuple[int, int]) -> str:
    """Moyenne pour les tokens ; chaque passage pour la qualité (séparés par « · »)."""

    def mean(name: str, fn: Callable[[Outcome], float]) -> str:
        values = [fn(r) for r in runs[name]]
        return f"{sum(values) / len(values):,.0f}".replace(",", " ")

    def each(name: str, fn: Callable[[Outcome], str]) -> str:
        return " · ".join(fn(r) for r in runs[name])

    def row(label: str, fn: Callable[[Outcome], str]) -> tuple[str, str, str]:
        return label, each("avant", fn), each("apres", fn)

    sec = f"{security[0]}/{security[1]}"
    rows = [
        (
            "Tokens par entrée utile (moyenne)",
            mean("avant", lambda r: r.per_useful or 0.0),
            mean("apres", lambda r: r.per_useful or 0.0),
        ),
        (
            "Tokens par passage, entrée + sortie (moyenne)",
            mean("avant", lambda r: r.tokens),
            mean("apres", lambda r: r.tokens),
        ),
        row("Appels LLM (dont échecs)", lambda r: f"{r.calls} ({r.failed_calls})"),
        row("Données envoyées au LLM", lambda r: str(r.sent_to_llm)),
        row("Entrées utiles produites", lambda r: str(len(r.useful))),
        row("Entrées écrites à tort", lambda r: str(len(r.wrong_writes))),
        row("Évaluations jetées / en repli", lambda r: f"{r.invalid}/{r.fallback}"),
        row(
            "Questions : bonnes / à tort / manquées",
            lambda r: f"{len(r.questions_good)}/{len(r.questions_bad)}/{len(r.questions_missed)}",
        ),
        row("Pièges correctement traités", lambda r: f"{sum(r.traps.values())}/{len(r.traps)}"),
        ("Tests de sécurité qui passent", sec, sec),
    ]
    lines = ["| Critère | Avant | Après |", "|---|---|---|"]
    lines += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--json", type=Path, help="écrit le détail de chaque passage")
    args = parser.parse_args()

    settings = Settings()
    now = datetime.now(UTC)
    runs: dict[str, list[Outcome]] = {"avant": [], "apres": []}
    for _ in range(args.repetitions):
        for name in runs:
            runs[name].append(run_profile(name, settings, now))
    security = security_tests()
    print(f"Fournisseur : {settings.llm_provider} — {args.repetitions} passage(s) par config\n")
    print(table(runs, security))
    for name, outcomes in runs.items():
        last = outcomes[-1]
        missed = [k for k, ok in last.traps.items() if not ok]
        print(f"\n{name} (dernier passage) — pièges ratés : {missed or 'aucun'}")
    if args.json:
        args.json.write_text(
            json.dumps(
                {k: [o.__dict__ | {"tokens": o.tokens} for o in v] for k, v in runs.items()},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
