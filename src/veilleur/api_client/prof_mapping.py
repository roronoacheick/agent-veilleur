"""Traduction entre nos modèles internes et le format des API du prof (en français).

Fonctions pures, sans réseau : faciles à tester. L'agent continue de raisonner avec ses
propres modèles (``OpportunityCreate``, score sur 100, sources détaillées...) ; seule la
frontière avec l'API change. Ce que le schéma du prof ne prévoit pas (clé d'idempotence,
détail du score, entités secondaires, sources détaillées) part dans ``extra``.
"""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from veilleur import __version__
from veilleur.domain.charter import Charter, CharterRule
from veilleur.domain.keys import idempotency_key
from veilleur.domain.models import (
    Entity,
    Opportunity,
    OpportunityCreate,
    OpportunityType,
    Question,
    QuestionCreate,
    QuestionReason,
    ScoreBreakdown,
    SourceRef,
    Theme,
)
from veilleur.llm.schemas import LlmCall

PARIS = ZoneInfo("Europe/Paris")
AGENT = f"AgentVeilleur/{__version__}"

TYPE_TO_PROF: dict[OpportunityType, str] = {
    OpportunityType.SCHEDULED_EVENT: "evenement_programme",
    OpportunityType.ANNIVERSARY: "date_anniversaire",
    OpportunityType.HOT_NEWS: "actualite_chaude",
    OpportunityType.HUMAN_STORY: "histoire_humaine",
    OpportunityType.TREND: "tendance",
    OpportunityType.HIGHLIGHT_DAY: "temps_fort",
}
TYPE_FROM_PROF = {v: k for k, v in TYPE_TO_PROF.items()}

QUESTION_STATUS = {"ouverte": "open", "repondue": "answered", "close": "closed"}

# Une actualité sans date se traite vite : au-delà, elle a perdu l'essentiel de sa
# fraîcheur (demi-vie de 3 jours dans le score). Estimation éditoriale, pas un fait.
NEWS_WINDOW = timedelta(days=3)
# Fiabilité « confirmé » : deux médias distincts, ou une source très fiable.
CONFIRMED_RELIABILITY = 0.8


# ─── Lecture du référentiel (app de référence) ─────────────────────


def charter_from_prof(
    charte: list[dict[str, Any]], profil: list[dict[str, Any]], zones: list[dict[str, Any]]
) -> Charter:
    """Charte, profil et zones actives de l'app de référence (ordre stable : par id)."""

    def rule(row: dict[str, Any]) -> CharterRule:
        value = row.get("valeur")
        return CharterRule(
            rubric=str(row.get("rubrique") or ""),
            title=str(row.get("titre") or ""),
            content=str(row.get("contenu") or ""),
            network=row.get("reseau") or None,
            value=float(value) if isinstance(value, int | float) else None,
        )

    def by_id(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted((r for r in rows if not r.get("deleted_at")), key=lambda r: r["id"])

    return Charter(
        rules=tuple(rule(r) for r in by_id(charte)),
        profile=tuple(rule(r) for r in by_id(profil)),
        zones=tuple(
            (str(z["nom"]), int(z.get("priorite") or 9))
            for z in sorted(by_id(zones), key=lambda z: (z.get("priorite") or 9, z["id"]))
            if z.get("active", True)
        ),
    )


def theme_from_prof(data: dict[str, Any]) -> Theme:
    return Theme(
        id=data["id"],
        slug=data["slug"],
        name=data.get("nom") or data["slug"],
        active=data.get("active") is not False,
    )


def entity_from_prof(
    data: dict[str, Any],
    facts: dict[str, dict[str, Any]],
    answered: dict[str, str] | None = None,
) -> Entity:
    """Entité du référentiel + faits vérifiés (fichier local, puis réponses humaines)."""
    metadata: dict[str, Any] = {}
    if data.get("url_officielle"):
        metadata["url_officielle"] = data["url_officielle"]
    metadata.update(facts.get(data["nom"], {}))
    metadata.update(answered or {})
    return Entity(
        id=data["id"],
        theme_id=data["thematique_id"],
        type=data.get("type") or "autre",
        name=data["nom"],
        aliases=[a for a in data.get("alias") or [] if a],
        zone=data.get("ville") or data.get("pays"),
        active=data.get("active") is not False,
        metadata=metadata,
    )


# ─── Opportunités ──────────────────────────────────────────────────


def score_on_10(total: int) -> int:
    return max(0, min(10, round(total / 10)))


def reliability_of(sources: list[SourceRef]) -> str:
    """« confirme » si deux médias distincts ou une source très fiable, sinon « rumeur ».

    « dementi » n'est jamais déduit automatiquement : un démenti se lit dans un article,
    c'est une décision humaine ou une question.
    """
    publishers = {s.publisher.casefold() for s in sources}
    if len(publishers) >= 2 or max((s.reliability for s in sources), default=0) >= (
        CONFIRMED_RELIABILITY
    ):
        return "confirme"
    return "rumeur"


def _paris(day: dt.date, at: time) -> str:
    return datetime.combine(day, at, tzinfo=PARIS).isoformat()


def window_and_status(
    event_date: dt.date | None, detected_at: datetime
) -> tuple[str, str, str | None, str]:
    """(fenetre_debut, fenetre_fin, date_evenement, statut)."""
    start = detected_at.astimezone(PARIS)
    if event_date is None:
        end = start + NEWS_WINDOW
        return start.isoformat(), end.isoformat(), None, "en_cours"
    today = start.date()
    status = "a_venir" if event_date > today else "en_cours" if event_date == today else "termine"
    # On peut encore en parler le lendemain de l'événement (bilan, réactions).
    end = _paris(event_date + timedelta(days=1), time(23, 59))
    return start.isoformat(), end, _paris(event_date, time(0, 0)), status


def justification(score: ScoreBreakdown) -> str:
    return (
        f"{score.explanation} (pertinence {score.relevance}/100, fraîcheur "
        f"{score.freshness}/100, viralité {score.virality}/100, fiabilité "
        f"{score.reliability}/100, total {score.total}/100)"
    )[:2000]


def opportunity_to_prof(opp: OpportunityCreate) -> dict[str, Any]:
    debut, fin, date_evenement, statut = window_and_status(opp.event_date, opp.detected_at)
    urls = list(dict.fromkeys(str(s.url) for s in opp.sources))[:50]
    return {
        "thematique_id": opp.theme_id,
        "entite_id": opp.entity_ids[0] if opp.entity_ids else None,
        "type": TYPE_TO_PROF[opp.type],
        "titre": opp.title[:200],
        "resume": opp.summary[:3000],
        "date_evenement": date_evenement,
        "fenetre_debut": debut,
        "fenetre_fin": fin,
        "score": score_on_10(opp.score.total),
        "score_justification": justification(opp.score),
        "sensibilite": "elevee" if opp.sensitive else "faible",
        "sensibilite_raison": opp.sensitive_reason,
        "fiabilite": reliability_of(opp.sources),
        "statut": statut,
        "sources": urls,
        "extra": {
            "cle_idempotence": opp.idempotency_key,
            "agent": AGENT,
            "entites": opp.entity_ids,
            "score_detail": opp.score.model_dump(mode="json"),
            "sources_detail": [s.model_dump(mode="json") for s in opp.sources],
            "detecte_le": opp.detected_at.isoformat(),
        },
    }


def _when(value: Any, default: datetime) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return default
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=PARIS)
    return default


def _extra(data: dict[str, Any]) -> dict[str, Any]:
    extra = data.get("extra")
    return extra if isinstance(extra, dict) else {}


def key_of(data: dict[str, Any], kind: str) -> str:
    """Clé d'idempotence d'une entrée relue ; une entrée saisie à la main en reçoit une."""
    key = _extra(data).get("cle_idempotence")
    if isinstance(key, str) and len(key) == 64:
        return key
    return idempotency_key("prof", kind, data.get("id"))


def opportunity_from_prof(data: dict[str, Any]) -> Opportunity | None:
    """Opportunité relue (pour le dashboard). ``None`` si elle est inexploitable."""
    extra = _extra(data)
    created = _when(data.get("created_at"), datetime.now(UTC))
    detected = _when(extra.get("detecte_le"), created)
    note = int(data.get("score") or 0) * 10
    justif = (data.get("score_justification") or "Score attribué dans l'app de l'équipe.")[:300]
    detail = extra.get("score_detail")
    score = (
        detail
        if isinstance(detail, dict)
        else {
            "relevance": note,
            "freshness": note,
            "virality": note,
            "reliability": note,
            "total": note,
            "explanation": justif if len(justif) >= 10 else "Score de l'app de l'équipe.",
        }
    )
    sources = extra.get("sources_detail")
    if not isinstance(sources, list) or not sources:
        sources = [
            {
                "url": url,
                "title": data.get("titre") or url,
                "publisher": urlsplit(url).hostname or "source",
                "published_at": created.isoformat(),
                "reliability": 0.5,
            }
            for url in data.get("sources") or []
        ]
    sensitive = data.get("sensibilite") in ("elevee", "ne_pas_traiter")
    date_evenement = data.get("date_evenement")
    entity_ids = extra.get("entites") or ([data["entite_id"]] if data.get("entite_id") else [])
    try:
        return Opportunity.model_validate(
            {
                "id": data["id"],
                "idempotency_key": key_of(data, "opportunites"),
                "theme_id": data["thematique_id"],
                "type": TYPE_FROM_PROF.get(data.get("type", ""), OpportunityType.HOT_NEWS),
                "title": data.get("titre") or "",
                "summary": data.get("resume") or "",
                "entity_ids": entity_ids,
                "event_date": _when(date_evenement, created).astimezone(PARIS).date()
                if date_evenement
                else None,
                "sources": sources[:20],
                "score": score,
                "sensitive": sensitive,
                "sensitive_reason": (data.get("sensibilite_raison") or data["sensibilite"])[:300]
                if sensitive
                else None,
                "detected_at": detected,
                "status": data.get("statut") or "a_venir",
                "created_at": created,
            }
        )
    except (ValidationError, KeyError, TypeError, ValueError):
        return None


# ─── Questions ─────────────────────────────────────────────────────


def question_subject(question: QuestionCreate) -> str | None:
    """Objet de la question : l'entrée en doute, l'article, ou la thématique sans source."""
    if question.subject:
        return question.subject
    if question.source_urls:
        return str(question.source_urls[0])[:300]
    return f"thematiques/{question.theme_id}" if question.theme_id else None


def question_to_prof(question: QuestionCreate) -> dict[str, Any]:
    return {
        "question": question.question,
        "contexte": question.context or None,
        "objet": question_subject(question),
        "sources": [str(u) for u in question.source_urls][:50],
        "priorite": "haute" if question.reason == QuestionReason.CONTRADICTORY else "normale",
        "extra": {
            "cle_idempotence": question.idempotency_key,
            "agent": AGENT,
            "raison": question.reason.value,
            "thematique_id": question.theme_id,
            "posee_le": question.created_at.isoformat(),
        },
    }


def question_from_prof(data: dict[str, Any]) -> Question | None:
    extra = _extra(data)
    created = _when(data.get("created_at"), datetime.now(UTC))
    reason = extra.get("raison")
    text = data.get("question") or ""
    try:
        return Question.model_validate(
            {
                "id": data["id"],
                "idempotency_key": key_of(data, "questions"),
                "theme_id": extra.get("thematique_id"),
                "reason": reason
                if reason in QuestionReason._value2member_map_
                else QuestionReason.MISSING_INFO,
                "question": text if len(text) >= 10 else f"Question : {text}",
                "context": (data.get("contexte") or "")[:1000],
                "source_urls": [u for u in data.get("sources") or [] if u.startswith("http")][:20],
                "created_at": created,
                "status": QUESTION_STATUS.get(data.get("statut") or "ouverte", "open"),
                "answer": data.get("reponse"),
            }
        )
    except (ValidationError, KeyError, TypeError, ValueError):
        return None


# ─── Logs ──────────────────────────────────────────────────────────


def run_log(run_id: str, summary: dict[str, Any], *, failed: str | None = None) -> dict[str, Any]:
    """Résumé lisible d'un cycle, en fin de run (journal de confiance côté équipe).

    Il ne déclare aucun token : chaque appel au LLM a déjà sa ligne ``appel_llm`` (envoyée dès
    l'étape LLM, ou en fin de cycle si cet envoi a échoué). Les redéclarer ici ferait compter
    chaque token deux fois dans la table ``logs`` ; le total du cycle reste dans ``extra.bilan``.
    """
    funnel = summary.get("funnel") or {}
    llm = summary.get("llm") or {}
    phrase = (
        f"Cycle {run_id} : {funnel.get('collected', 0)} articles lus, "
        f"{funnel.get('candidates', 0)} candidats, {summary.get('created', 0)} opportunités "
        f"créées, {summary.get('updated', 0)} mises à jour, {summary.get('duplicates', 0)} "
        f"doublons évités, {summary.get('questions', 0)} "
        f"question(s) posée(s)."
    )
    charter = summary.get("charte") or {}
    if charter:
        budget = charter.get("budget_max")
        phrase += (
            f" Charte v{charter.get('version')} relue ({charter.get('regles')} règles"
            + (f", budget {budget:g} €" if isinstance(budget, int | float) else "")
            + ")."
        )
    if summary.get("reponses_appliquees"):
        phrase += f" {summary['reponses_appliquees']} réponse(s) humaine(s) appliquée(s)."
    if summary.get("resumed"):
        phrase = (
            f"Cycle {run_id} repris après un redémarrage (interrompu à l'étape "
            f"{summary.get('interrupted_at')}) : {summary.get('replayed', 0)} écriture(s) "
            f"rejouée(s) depuis le point de reprise, {summary.get('created', 0)} créée(s), "
            f"{summary.get('updated', 0)} mise(s) à jour, {summary.get('duplicates', 0)} "
            f"doublon(s) évité(s), {summary.get('errors', 0)} erreur(s)."
        )
    elif not funnel.get("candidates") and not llm.get("calls"):
        phrase += " Aucune nouveauté à évaluer : aucun appel au LLM."
    doubts = []
    if summary.get("security_events"):
        doubts.append(f"{summary['security_events']} contenu(s) mis en quarantaine")
    window = summary.get("plafond_tokens") or {}
    if window and not window.get("restant"):
        doubts.append(
            f"plafond de {window.get('plafond')} tokens sur {window.get('heures')} h atteint : "
            "LLM non appelé, repli heuristique"
        )
    if llm.get("deferred"):
        doubts.append(f"{llm['deferred']} candidat(s) reportés (quota LLM du cycle)")
    if summary.get("errors"):
        doubts.append(f"{summary['errors']} erreur(s), détail dans le journal local")
    if failed:
        doubts.append(f"cycle interrompu : {failed}")
    return {
        "horodatage": datetime.now(UTC).isoformat(),
        "cycle": run_id,
        "action": "resume",
        "statut": "echec" if failed else "succes",
        "resume": phrase[:2000],
        "doutes": "; ".join(doubts) or None,
        "tokens_entree": None,
        "tokens_sortie": None,
        "modele": llm.get("model") or None,
        "extra": {
            "agent": AGENT,
            "bilan": summary,
            "tokens_declares": "lignes appel_llm",
        },
    }


def llm_call_log(run_id: str, call: LlmCall) -> dict[str, Any]:
    """Un appel au LLM, avec les tokens déclarés par le fournisseur (pas une estimation).

    ``tokens_entree`` est tout ce que le modèle a lu : entrée normale + lue en cache + écrite
    en cache (le détail est dans ``extra.tokens``, car le cache est facturé moins cher).
    """
    u = call.usage
    retry = f", tentative {call.attempt}" if call.attempt > 1 else ""
    return {
        "horodatage": call.at.isoformat(),
        "cycle": run_id or None,
        "action": call.action,
        "raison": f"Évaluation d'un lot de {call.items} candidat(s) par le LLM{retry}.",
        "resultat": f"{call.items} candidat(s) évalué(s)" if call.status == "succes" else None,
        "doutes": call.error[:3000] if call.error else None,
        "tokens_entree": u.input_tokens + u.cache_read_tokens + u.cache_write_tokens,
        "tokens_sortie": u.output_tokens,
        "modele": call.model[:100] or None,
        "statut": call.status,
        "extra": {
            "agent": AGENT,
            "tokens": {
                "input": u.input_tokens,
                "cache_read": u.cache_read_tokens,
                "cache_write": u.cache_write_tokens,
                "output": u.output_tokens,
            },
            "tentative": call.attempt,
            "duree_ms": call.duration_ms,
        },
    }


def write_log(
    run_id: str, action: str, path: str, reason: str, sources: list[str]
) -> dict[str, Any]:
    return {
        "horodatage": datetime.now(UTC).isoformat(),
        "cycle": run_id or None,
        "action": action,
        "raison": reason[:3000],
        "sources": sources[:100],
        "resultat": path,
        "statut": "succes",
        "extra": {"agent": AGENT},
    }


def cursor_log(run_id: str, cursor: dict[str, Any], reason: str) -> dict[str, Any]:
    """Curseur des nouveautés, gardé dans l'app de l'équipe pour survivre au redéploiement."""
    return {
        "horodatage": datetime.now(UTC).isoformat(),
        "cycle": run_id or None,
        "action": "curseur",
        "raison": reason[:3000],
        "resultat": f"since={cursor.get('depuis')}",
        "statut": "succes",
        "extra": {"agent": AGENT, "curseur": cursor},
    }
