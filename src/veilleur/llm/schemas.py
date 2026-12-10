"""Contrats d'entrée/sortie du LLM.

Deux niveaux de validation :
- ``BatchOutput`` : schéma envoyé au modèle (sortie JSON structurée garantie) ;
- ``Assessment`` : validation stricte item par item (bornes, cohérence). Un item
  invalide est écarté et passe en repli heuristique, sans faire échouer le lot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from veilleur.domain.models import OpportunityType
from veilleur.text import fold, truncate

TypeLiteral = Literal[
    "scheduled_event", "anniversary", "hot_news", "human_story", "trend", "highlight_day"
]


class AssessmentOut(BaseModel):
    """Forme brute produite par le modèle (contraintes simples, compatibles JSON Schema)."""

    id: str
    is_opportunity: bool
    type: TypeLiteral
    summary: str
    relevance: int
    virality: int
    explanation: str
    sensitive: bool
    sensitive_reason: str | None
    needs_human: bool
    question: str | None
    manipulation_suspected: bool


# Questions qui demandent ce que dit l'article ou plus de détails : le modèle ne voit qu'un
# extrait, ces questions n'apportent rien à l'équipe. Elles ne sont jamais posées.
CONTENT_REQUESTS = (
    "contenu",
    "que dit",
    "de quoi parle",
    "quels sont les details",
    "plus de details",
    "quel est le contexte",
    "quel contexte",
    "quelles sont les raisons",
    "pourquoi",
    "quel est l'impact",
    "quel impact",
    "comment affecte",
    "expliquer",
    "resume de l'article",
)


def is_actionable_question(question: str | None) -> bool:
    """Une vraie question pour un humain : courte, interrogative, et pas une demande de contenu.

    Les doutes légitimes (homonyme, contradiction, rumeur, date ambiguë) se formulent comme
    une question fermée ; « que dit l'article ? » ou « pourquoi ? » n'en sont pas.
    """
    if not question or len(question.strip()) < 10 or "?" not in question:
        return False
    text = fold(question)
    return not any(fold(pattern) in text for pattern in CONTENT_REQUESTS)


class BatchOutput(BaseModel):
    assessments: list[AssessmentOut]


class Assessment(BaseModel):
    """Évaluation validée d'un article, prête à être fusionnée dans une opportunité."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    is_opportunity: bool
    type: OpportunityType
    summary: str = Field(min_length=20, max_length=400)
    relevance: int = Field(ge=0, le=100)
    virality: int = Field(ge=0, le=100)
    explanation: str = Field(min_length=10, max_length=200)
    sensitive: bool
    sensitive_reason: str | None = Field(default=None, max_length=200)
    needs_human: bool
    question: str | None = Field(default=None, max_length=500)
    manipulation_suspected: bool

    @model_validator(mode="after")
    def _consistency(self) -> Self:
        if self.sensitive and not self.sensitive_reason:
            raise ValueError("sensitive sans sensitive_reason")
        if self.needs_human and not (self.question and len(self.question) >= 10):
            raise ValueError("needs_human sans question exploitable")
        return self

    @classmethod
    def from_output(cls, out: AssessmentOut) -> Assessment:
        """Répare par une règle ce qui peut l'être sans changer le sens de l'évaluation.

        Une note hors bornes est ramenée dans 0-100 et un texte trop long est coupé :
        jeter l'évaluation entière ferait payer l'article pour rien (repli heuristique).
        Un sujet sensible sans raison garde son drapeau, avec une raison générique.
        Seul un résumé vide ou trop court reste invalide : on ne l'invente pas.
        """
        data = out.model_dump(exclude={"id"})
        data["relevance"] = min(100, max(0, data["relevance"]))
        data["virality"] = min(100, max(0, data["virality"]))
        data["summary"] = truncate(data["summary"].strip(), 400)
        data["explanation"] = truncate(data["explanation"].strip(), 200)
        if data["sensitive"] and not (data["sensitive_reason"] or "").strip():
            data["sensitive_reason"] = "sujet sensible (raison non précisée)"
        if data["sensitive_reason"]:
            data["sensitive_reason"] = truncate(data["sensitive_reason"].strip(), 200)
        if not data["sensitive"]:
            data["sensitive_reason"] = None
        if not is_actionable_question(data["question"]):
            # Question inutile : l'article est évalué normalement, sans déranger un humain.
            data["needs_human"] = False
        if not data["needs_human"]:
            data["question"] = None
        else:
            data["question"] = truncate(data["question"].strip(), 500)
        return cls.model_validate(data)


@dataclass(frozen=True, slots=True)
class LlmItem:
    """Article préparé pour le modèle : uniquement des extraits nettoyés."""

    id: str
    cache_key: str
    publisher: str
    reliability: float
    published_at: str
    entities: tuple[str, ...]
    title: str
    excerpt: str
    other_publishers: tuple[str, ...] = ()
    # Indices heuristiques : utilisés par le fournisseur « fake », jamais envoyés au modèle.
    hint_type: str = "hot_news"
    hint_sensitive_reason: str | None = None


@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __iadd__(self, other: Usage) -> Usage:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens
        return self

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


@dataclass(slots=True)
class Attempt:
    """Une requête envoyée au fournisseur, avec les tokens qu'il a déclarés (0 s'il l'a refusée).

    Un échec peut être facturé (JSON invalide, réponse tronquée) : il est compté quand même.
    """

    usage: Usage
    status: str = "succes"  # succes | echec
    error: str | None = None


@dataclass(slots=True)
class ProviderResponse:
    output: BatchOutput | None
    usage: Usage
    stop_reason: str = "end_turn"
    model: str = ""
    raw_text: str = ""
    # Toutes les requêtes du lot, nouvelles tentatives comprises ; la dernière a réussi.
    attempts: list[Attempt] = field(default_factory=list)


@dataclass(slots=True)
class LlmCall:
    """Une ligne de la table ``logs`` : un appel au LLM, compté au token près."""

    at: datetime
    action: str
    model: str
    usage: Usage
    status: str
    items: int
    attempt: int = 1
    error: str | None = None
    duration_ms: int = 0


@dataclass(slots=True)
class LlmStats:
    """Compteurs de sobriété d'un run, affichés dans les logs et le dashboard."""

    provider: str = ""
    model: str = ""
    prompt_version: str = ""
    prompt_sha: str = ""
    calls: int = 0
    items_sent: int = 0
    items_from_cache: int = 0
    items_fallback: int = 0
    items_invalid: int = 0
    deferred: int = 0
    failures: list[str] = field(default_factory=list)
    budget_exhausted: bool = False
    window_budget: int = 0  # plafond de la nuit (0 = aucun)
    window_used: int = 0  # tokens déjà dépensés dans la fenêtre avant ce cycle
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    naive_input_tokens: int = 0  # estimation si chaque article brut était envoyé seul
    call_log: list[LlmCall] = field(default_factory=list)  # un élément par requête facturée

    @property
    def tokens_saved(self) -> int:
        spent = (
            self.usage.input_tokens + self.usage.cache_read_tokens + self.usage.cache_write_tokens
        )
        return max(0, self.naive_input_tokens - spent)

    @property
    def savings_ratio(self) -> float:
        if not self.naive_input_tokens:
            return 0.0
        return self.tokens_saved / self.naive_input_tokens
