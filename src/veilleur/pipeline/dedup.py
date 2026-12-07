"""Dédoublonnage : URL canonique identique, puis similarité de titres.

Les doublons ne sont pas jetés : ils forment un cluster dont les sources
multiples servent ensuite de confirmation croisée (bonus de fiabilité).
"""

from __future__ import annotations

from collections.abc import Iterable

from rapidfuzz import fuzz, process

from veilleur.domain.articles import Article, Cluster

_MIN_KEY_LENGTH = 12  # titres trop courts : comparaison floue non significative


def deduplicate(articles: Iterable[Article], title_similarity: float) -> list[Cluster]:
    clusters: list[Cluster] = []
    by_url: dict[str, Cluster] = {}
    keys: list[str] = []  # title_key du premier article de chaque cluster (même index)

    for article in sorted(articles, key=lambda a: (a.published_at, a.canonical_url)):
        cluster = by_url.get(article.canonical_url)
        if cluster is None and len(article.title_key) >= _MIN_KEY_LENGTH and keys:
            match = process.extractOne(
                article.title_key,
                keys,
                scorer=fuzz.token_sort_ratio,
                score_cutoff=title_similarity,
            )
            if match is not None:
                cluster = clusters[match[2]]
        if cluster is None:
            cluster = Cluster()
            clusters.append(cluster)
            keys.append(article.title_key)
        if all(a.canonical_url != article.canonical_url for a in cluster.articles):
            cluster.articles.append(article)
        by_url[article.canonical_url] = cluster
    return clusters
