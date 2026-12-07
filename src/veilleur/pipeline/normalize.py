"""Normalisation : URL canonique, texte nettoyé, extrait court, date UTC, fraîcheur."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from veilleur.config.pipeline import NormalizationConfig
from veilleur.domain.articles import Article, RawItem, Rejection
from veilleur.text import fold, strip_html, truncate

# Paramètres de suivi marketing : ils ne changent pas le contenu de la page.
_TRACKING_PREFIXES = ("utm_", "at_", "ns_", "mc_", "pk_", "xtor")
_TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "msclkid", "igshid", "ref", "ref_src", "cmp"}
_DEFAULT_PORTS = {"http": 80, "https": 443}


def canonicalize_url(url: str) -> str:
    """URL canonique : schéma/hôte en minuscules, sans www, sans suivi ni fragment."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"URL non HTTP(S) : {url!r}")
    host = parts.hostname.lower().removeprefix("www.")
    if parts.port and parts.port != _DEFAULT_PORTS[scheme]:
        host = f"{host}:{parts.port}"
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith(_TRACKING_PREFIXES)
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("https" if scheme == "http" else scheme, host, path, urlencode(query), ""))


def article_id(canonical_url: str) -> str:
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:16]


def normalize(item: RawItem, config: NormalizationConfig, now: datetime) -> Article | Rejection:
    try:
        canonical = canonicalize_url(item.url)
    except ValueError:
        return Rejection("normalize", "URL invalide", item.url)

    title = strip_html(item.title)
    if len(title) < 5:
        return Rejection("normalize", "titre absent ou trop court", item.url)

    if item.published_at is None:
        return Rejection("normalize", "date de publication absente (source non datable)", item.url)
    published = (
        item.published_at.replace(tzinfo=UTC)
        if item.published_at.tzinfo is None
        else item.published_at.astimezone(UTC)
    )
    if published > now + timedelta(minutes=config.max_future_minutes):
        return Rejection("normalize", "date de publication dans le futur", item.url)
    if now - published > timedelta(hours=config.max_age_hours):
        return Rejection("normalize", "article trop ancien", item.url)

    if item.event_date is not None and item.event_date < now.date():
        return Rejection("normalize", "événement déjà passé", item.url)

    excerpt = truncate(strip_html(item.summary), config.max_excerpt_chars)
    return Article(
        id=article_id(canonical),
        url=item.url.strip(),
        canonical_url=canonical,
        title=title,
        title_key=fold(title),
        excerpt=excerpt,
        published_at=published,
        source_id=item.source_id,
        publisher=strip_html(item.publisher) or item.source_id,
        reliability=item.reliability,
        language=item.language,
        theme_slugs=item.theme_slugs,
        categories=tuple(strip_html(c) for c in item.categories if c.strip()),
        query_entity_id=item.query_entity_id,
        event_date=item.event_date,
        type_hint=item.type_hint,
        popularity=item.popularity,
    )
