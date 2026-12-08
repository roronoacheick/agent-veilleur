from __future__ import annotations

from datetime import timedelta

import pytest

from tests.helpers import NOW, pipeline_config
from veilleur.domain.articles import Article, RawItem, Rejection
from veilleur.pipeline.normalize import canonicalize_url, normalize
from veilleur.text import KeywordIndex, fold, strip_html, truncate

CFG = pipeline_config().normalization


def raw(**overrides: object) -> RawItem:
    data: dict[str, object] = {
        "source_id": "src",
        "publisher": "Éditeur",
        "url": "https://www.example.org/a/",
        "title": "Un titre d'article",
        "summary": "<p>Résumé <b>court</b></p>",
        "published_at": NOW - timedelta(hours=2),
        "reliability": 0.8,
    }
    data.update(overrides)
    return RawItem.model_validate(data)


def test_strip_html_removes_tags_scripts_and_entities() -> None:
    dirty = "<p>Hello&nbsp;<b>PSG</b></p><script>alert(1)</script><!-- caché -->&amp; co"
    assert strip_html(dirty) == "Hello PSG & co"


def test_fold_removes_case_accents_and_punctuation() -> None:
    assert fold("L'Équipe — Coupe du Monde !") == "l equipe coupe du monde"


def test_truncate_on_word_boundary() -> None:
    assert truncate("un deux trois quatre", 12) == "un deux…"
    assert truncate("court", 50) == "court"


def test_keyword_index_matches_word_prefixes_only() -> None:
    index = KeywordIndex(["violen", "Ballon d'Or"])
    assert index.find(fold("Des violences et le Ballon d'or")) == ["violen", "ballon d or"]
    assert index.find(fold("non-violent")) == ["violen"]
    assert index.find(fold("inviolenté")) == []


def test_keyword_index_whole_word_marker() -> None:
    index = KeywordIndex(["finale$", "affiche$", "violen"])
    assert index.find(fold("La finale de la Coupe")) == ["finale"]
    assert index.find(fold("Le PSG finalement prolongé, il affichera ses ambitions")) == []
    assert index.find(fold("Violences au stade")) == ["violen"]
    assert KeywordIndex(["final$", "final"]).find("finalement") == ["final"]  # préfixe prioritaire


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("L'équipe type de la 15e journée de Ligue 1", "hot_news"),
        ("Le PSG finalement prolongé", "hot_news"),
        ("PSG – OM : l'affiche du dimanche soir", "scheduled_event"),
        ("Tirage au sort de la Ligue des champions", "scheduled_event"),
    ],
)
def test_classifier_on_real_titles(title: str, expected: str) -> None:
    keywords = pipeline_config().classification.type_keywords
    hits = {t: KeywordIndex(k).find(fold(title)) for t, k in keywords.items()}
    found = next((str(t) for t, h in hits.items() if h), "hot_news")
    assert found == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.Example.org/a/?utm_source=x&b=2&a=1#frag", "https://example.org/a?a=1&b=2"),
        ("http://example.org/a?at_medium=RSS_feeds", "https://example.org/a"),
        ("https://example.org:443/", "https://example.org/"),
        ("https://example.org:8080/x?fbclid=1", "https://example.org:8080/x"),
    ],
)
def test_canonical_url(url: str, expected: str) -> None:
    assert canonicalize_url(url) == expected


def test_canonical_url_rejects_non_http() -> None:
    with pytest.raises(ValueError, match="HTTP"):
        canonicalize_url("javascript:alert(1)")


def test_normalize_produces_clean_article() -> None:
    article = normalize(raw(), CFG, NOW)
    assert isinstance(article, Article)
    assert article.canonical_url == "https://example.org/a"
    assert article.excerpt == "Résumé court"
    assert article.published_at.tzinfo is not None


def test_excerpt_is_capped() -> None:
    article = normalize(raw(summary="mot " * 500), CFG, NOW)
    assert isinstance(article, Article)
    assert len(article.excerpt) <= CFG.max_excerpt_chars


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"published_at": None}, "date de publication absente"),
        ({"published_at": NOW - timedelta(days=10)}, "trop ancien"),
        ({"published_at": NOW + timedelta(days=1)}, "futur"),
        ({"url": "ftp://example.org/x"}, "URL invalide"),
        ({"title": "<b></b>"}, "titre"),
    ],
)
def test_normalize_rejections(overrides: dict[str, object], reason: str) -> None:
    result = normalize(raw(**overrides), CFG, NOW)
    assert isinstance(result, Rejection)
    assert reason in result.reason


def test_anniversary_arithmetic() -> None:
    from datetime import date

    from veilleur.collectors.anniversaries import next_anniversary, roundness

    assert next_anniversary(date(1998, 12, 20), date(2026, 12, 8)) == (date(2026, 12, 20), 28)
    assert next_anniversary(date(1993, 5, 26), date(2026, 12, 8)) == (date(2027, 5, 26), 34)
    # Né un 29 février : fêté le 28 les années non bissextiles.
    assert next_anniversary(date(2000, 2, 29), date(2027, 1, 1)) == (date(2027, 2, 28), 27)
    # Pas d'« anniversaire zéro » l'année même de l'événement.
    assert next_anniversary(date(2026, 12, 10), date(2026, 12, 8)) == (date(2027, 12, 10), 1)
    assert [roundness(n) for n in (100, 50, 30, 15, 28)] == [1.0, 1.0, 0.85, 0.7, 0.45]
