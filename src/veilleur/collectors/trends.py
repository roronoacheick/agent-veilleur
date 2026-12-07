"""Tendances : pages Wikipédia les plus consultées la veille (API Wikimedia).

Un signal d'audience mesuré, public et sourcé : si un joueur ou un club suivi
entre dans le top des pages vues, l'intérêt du public est réel (règle 4 : pas de
« buzz » supposé). Seules les pages qui citent une entité suivie sont retenues,
avant même d'entrer dans le pipeline (sobriété).

Remplace Reddit, dont le robots.txt interdit toute collecte automatisée.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import ClassVar
from urllib.parse import quote

from pydantic import Field, ValidationError

from veilleur.collectors.base import CollectContext, CollectResult
from veilleur.collectors.structured import ApiPayload, JsonApiCollector, Params, load_params
from veilleur.config.sources import SourceConfig
from veilleur.domain.articles import RawItem
from veilleur.domain.matching import EntityMatcher
from veilleur.domain.models import OpportunityType

# Pages techniques à ignorer (accueil, recherche, méta...).
_NAMESPACES = ("Wikipédia:", "Wikipedia:", "Spécial:", "Special:", "Fichier:", "File:", "Portail:")


class WikipediaTopParams(Params):
    project: str = Field(default="fr.wikipedia", pattern=r"^[a-z]{2,3}\.wikipedia$")
    max_rank: int = Field(default=1000, ge=10, le=1000)
    max_items: int = Field(default=20, ge=1, le=100)


class TopArticle(ApiPayload):
    article: str
    views: int = Field(ge=0)
    rank: int = Field(ge=1)


class TopDay(ApiPayload):
    articles: list[TopArticle]


class TopResponse(ApiPayload):
    items: list[TopDay] = Field(min_length=1)


class WikipediaTopCollector(JsonApiCollector):
    kinds: ClassVar[frozenset[str]] = frozenset({"wikipedia_top"})

    def collect(self, source: SourceConfig, ctx: CollectContext) -> CollectResult:
        result = CollectResult()
        params = load_params(WikipediaTopParams, source, result)
        if params is None or source.url is None:
            if source.url is None:
                result.errors.append(f"source {source.id} : 'url' de l'API manquante")
            return result
        base = str(source.url).rstrip("/")

        # Les chiffres d'une journée sont publiés le lendemain : on essaie J-1 puis J-2.
        errors_before = len(result.errors)
        for back in (1, 2):
            day = ctx.now.date() - timedelta(days=back)
            url = f"{base}/{params.project}/all-access/{day:%Y/%m/%d}"
            data = self.get_json(url, source, result)
            if self.must_stop(result):
                return result
            if data is None:
                continue
            try:
                top = TopResponse.model_validate(data).items[0].articles
            except ValidationError:
                result.errors.append(f"réponse inattendue de Wikimedia ({day})")
                continue
            del result.errors[errors_before:]  # J-1 pas encore publié : pas une erreur
            self._emit(top, day, source, ctx, params, result)
            return result
        return result

    def _emit(
        self,
        top: list[TopArticle],
        day: date,
        source: SourceConfig,
        ctx: CollectContext,
        params: WikipediaTopParams,
        result: CollectResult,
    ) -> None:
        themes = ctx.themes_for(source)
        matcher = EntityMatcher(themes, {t.id: ctx.entities_by_theme.get(t.id, []) for t in themes})
        published = datetime.combine(day, time(23, 59), tzinfo=UTC)
        for entry in top:
            if entry.rank > params.max_rank or entry.article.startswith(_NAMESPACES):
                continue
            title = entry.article.replace("_", " ")
            if not matcher.match(title):
                continue
            popularity = round(1 - (entry.rank - 1) / params.max_rank, 3)
            result.items.append(
                RawItem(
                    source_id=source.id,
                    publisher=source.name,
                    # Page de statistiques publique du jour : prouve le chiffre cité et
                    # rend chaque journée de tendance distincte (idempotence).
                    url=(
                        "https://pageviews.wmcloud.org/?project="
                        f"{params.project}.org&pages={quote(entry.article)}"
                        f"&start={day.isoformat()}&end={day.isoformat()}"
                    ),
                    title=f"{title} parmi les pages Wikipédia les plus consultées",
                    summary=(
                        f"{entry.views} consultations le {day:%d/%m/%Y} sur "
                        f"{params.project} (rang {entry.rank}) : forte curiosité du public."
                    ),
                    published_at=published,
                    language=source.language,
                    reliability=source.reliability,
                    theme_slugs=tuple(t.slug for t in themes),
                    type_hint=OpportunityType.TREND,
                    popularity=max(0.0, popularity),
                )
            )
            if len(result.items) >= params.max_items:
                break
