"""Pré-filtrage par entités suivies (voir :mod:`veilleur.domain.matching`).

Le module est partagé avec les collectors (tendances) : il vit dans ``domain``
pour éviter une dépendance circulaire collectors → pipeline.
"""

from veilleur.domain.matching import EntityMatcher

__all__ = ["EntityMatcher"]
