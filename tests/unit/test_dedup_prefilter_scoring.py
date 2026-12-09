from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from tests.helpers import NOW, pipeline_config
from veilleur.config.pipeline import ScoreWeights
from veilleur.domain import Entity, OpportunityType, Theme
from veilleur.domain.articles import Article, Candidate, Cluster
from veilleur.domain.matching import AmbiguityDetector
from veilleur.pipeline.dedup import deduplicate
from veilleur.pipeline.normalize import article_id, canonicalize_url
from veilleur.pipeline.prefilter import EntityMatcher
from veilleur.pipeline.scoring import Classifier, HeuristicScorer
from veilleur.text import fold

CFG = pipeline_config()
FOOT = Theme(id=1, slug="football", name="Football", active=True)
BASKET = Theme(id=2, slug="basketball", name="Basket", active=True)
PSG = Entity(id=1, theme_id=1, type="club", name="Paris Saint-Germain", aliases=["PSG"])
OM = Entity(id=2, theme_id=1, type="club", name="Olympique de Marseille", aliases=["OM"])
BLEUS = Entity(id=3, theme_id=1, type="team", name="Équipe de France", aliases=["Les Bleus"])
WEMBY = Entity(id=4, theme_id=2, type="player", name="Victor Wembanyama", aliases=["Wemby"])
OFF = Entity(id=5, theme_id=1, type="club", name="Club inactif", active=False)
ENTITIES = {1: [PSG, OM, BLEUS, OFF], 2: [WEMBY]}


def article(
    title: str,
    url: str,
    *,
    publisher: str = "Éd",
    hours_ago: float = 1.0,
    reliability: float = 0.8,
    excerpt: str = "",
    themes: tuple[str, ...] = (),
) -> Article:
    canonical = canonicalize_url(url)
    return Article(
        id=article_id(canonical),
        url=url,
        canonical_url=canonical,
        title=title,
        title_key=fold(title),
        excerpt=excerpt,
        published_at=NOW - timedelta(hours=hours_ago),
        source_id="s",
        publisher=publisher,
        reliability=reliability,
        language="fr",
        theme_slugs=themes,
    )


# ─── Dédoublonnage ───


def test_same_canonical_url_is_merged() -> None:
    a = article("PSG : la compo", "https://ex.org/a?utm_source=rss")
    b = article("PSG : la compo officielle", "https://www.ex.org/a")
    assert len(deduplicate([a, b], 88)) == 1


def test_similar_titles_from_two_publishers_form_one_cluster() -> None:
    a = article("Classique PSG – OM : le programme de dimanche", "https://a.org/1", publisher="A")
    b = article(
        "Classique PSG-OM : le programme de dimanche soir", "https://b.org/2", publisher="B"
    )
    clusters = deduplicate([a, b], 88)
    assert len(clusters) == 1
    assert clusters[0].publishers == {"A", "B"}


def test_different_stories_stay_apart() -> None:
    a = article("Le PSG remporte le Classique face à l'OM", "https://a.org/1")
    b = article("Le PSG annonce la prolongation de son capitaine", "https://a.org/2")
    assert len(deduplicate([a, b], 88)) == 2


def test_representative_is_most_reliable_source() -> None:
    weak = article("Info mercato PSG exclusive du jour", "https://w.org/1", reliability=0.4)
    strong = article("Info mercato PSG exclusive du jour !", "https://s.org/1", reliability=0.9)
    cluster = deduplicate([weak, strong], 88)[0]
    assert cluster.representative.canonical_url == "https://s.org/1"


# ─── Pré-filtrage ───


@pytest.fixture
def matcher() -> EntityMatcher:
    return EntityMatcher([FOOT, BASKET], ENTITIES)


def test_acronyms_are_case_sensitive(matcher: EntityMatcher) -> None:
    assert [e.id for e, _ in matcher.match("Victoire de l'OM au Vélodrome")] == [2]
    assert matcher.match("Le nom du futur entraîneur") == []
    assert matcher.match("om et psg en minuscules") == []


def test_names_match_without_accents_or_case(matcher: EntityMatcher) -> None:
    found = matcher.match("Liste de l'EQUIPE DE FRANCE pour mars")
    assert [e.name for e, _ in found] == ["Équipe de France"]


def test_inactive_entity_is_ignored(matcher: EntityMatcher) -> None:
    assert matcher.match("Le Club inactif gagne") == []


def test_theme_follows_cited_entities(matcher: EntityMatcher) -> None:
    cluster = Cluster([article("Wemby impressionne encore", "https://b.org/1")])
    candidate = matcher.to_candidate(cluster)
    assert candidate is not None
    assert candidate.theme.slug == "basketball"
    assert matcher.to_candidate(Cluster([article("Rien à voir ici", "https://x.org")])) is None


# ─── Classification et scoring ───


def candidate_for(*articles: Article, entities: list[Entity] | None = None) -> Candidate:
    entities = entities or [PSG]
    return Candidate(Cluster(list(articles)), FOOT, entities, [e.aliases[0] for e in entities])


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Classique PSG – OM : l'affiche de dimanche", OpportunityType.SCHEDULED_EVENT),
        ("Il y a 30 ans, le PSG : anniversaire d'un titre", OpportunityType.ANNIVERSARY),
        ("Une initiative solidaire du PSG pour une association", OpportunityType.HUMAN_STORY),
        ("La vidéo virale du gardien du PSG", OpportunityType.TREND),
        ("Le PSG prolonge son défenseur", OpportunityType.HOT_NEWS),
    ],
)
def test_classification(title: str, expected: OpportunityType) -> None:
    result = Classifier(CFG.classification).classify(candidate_for(article(title, "https://a.org")))
    assert result.type is expected


@pytest.mark.parametrize(
    ("title", "reason"),
    [
        ("Décès d'une légende du PSG", "décès"),
        ("Rupture des ligaments croisés pour un joueur du PSG", "blessure grave"),
        ("Chants racistes lors du match du PSG", "discrimination"),
    ],
)
def test_sensitive_topics_are_flagged(title: str, reason: str) -> None:
    result = Classifier(CFG.classification).classify(candidate_for(article(title, "https://a.org")))
    assert result.sensitive_reason is not None
    assert reason in result.sensitive_reason


def test_neutral_topic_is_not_sensitive() -> None:
    result = Classifier(CFG.classification).classify(
        candidate_for(article("Le PSG même sans son capitaine", "https://a.org"))
    )
    assert result.sensitive_reason is None
    assert result.type is OpportunityType.HOT_NEWS  # « même » n'est pas un mème


def test_buzzer_is_not_a_buzz() -> None:
    result = Classifier(CFG.classification).classify(
        candidate_for(article("Le PSG gagne au buzzer", "https://a.org"))
    )
    assert result.type is OpportunityType.HOT_NEWS


def test_multi_source_confirmation_raises_reliability() -> None:
    scorer = HeuristicScorer(CFG.scoring)
    classifier = Classifier(CFG.classification)
    single = candidate_for(article("Mercato PSG : accord trouvé", "https://a.org", publisher="A"))
    double = candidate_for(
        article("Mercato PSG : accord trouvé", "https://a.org", publisher="A"),
        article("Mercato PSG : un accord trouvé", "https://b.org", publisher="B"),
    )
    s1 = scorer.score(single, classifier.classify(single), NOW)
    s2 = scorer.score(double, classifier.classify(double), NOW)
    assert s2.reliability > s1.reliability
    assert s2.virality > s1.virality
    assert "2 sources indépendantes" in s2.explanation


def test_freshness_decays_with_age() -> None:
    scorer = HeuristicScorer(CFG.scoring)
    classifier = Classifier(CFG.classification)
    fresh = candidate_for(article("PSG news", "https://a.org", hours_ago=0))
    old = candidate_for(article("PSG news", "https://a.org", hours_ago=48))
    assert scorer.score(fresh, classifier.classify(fresh), NOW).freshness == 100
    assert scorer.score(old, classifier.classify(old), NOW).freshness == 25


def test_score_weights_must_sum_to_one() -> None:
    with pytest.raises(ValidationError, match="somme des poids"):
        ScoreWeights(relevance=0.5, freshness=0.5, virality=0.5, reliability=0.5)


def _club(id_: int, name: str, aliases: list[str], active: bool) -> Entity:
    return Entity(id=id_, theme_id=1, type="club", name=name, aliases=aliases, active=active)


AMBIGUOUS_REFERENTIAL = [
    _club(4, "RC Lens", ["Racing Club de Lens", "Sang et Or"], True),
    _club(14, "Racing Club de Valmont", ["Racing", "RCV"], False),
    _club(1, "Paris Saint-Germain", ["PSG", "Paris SG"], True),
]


@pytest.mark.parametrize(
    ("text", "ambiguous"),
    [
        ("Le Racing s'impose face à Clermont", True),
        ("Le Racing Club de Lens enchaîne", False),
        ("Le Racing Club de Valmont en crise", False),
        ("Le PSG gagne encore", False),
        ("Le Racing Club de Lens et le Racing", True),
    ],
)
def test_a_name_shared_by_two_entities_is_ambiguous(text: str, ambiguous: bool) -> None:
    found = AmbiguityDetector(AMBIGUOUS_REFERENTIAL).find(text)
    assert (found is not None) is ambiguous
    if found:
        assert found.term == "Racing"
        assert [e.name for e in found.followed] == ["RC Lens"]
