"""Associe chaque ``kind`` de source au collector qui sait le traiter."""

from __future__ import annotations

from collections.abc import Iterable

from veilleur.collectors.base import Collector


class CollectorRegistry:
    def __init__(self, collectors: Iterable[Collector] = ()) -> None:
        self._by_kind: dict[str, Collector] = {}
        for collector in collectors:
            self.register(collector)

    def register(self, collector: Collector) -> None:
        for kind in collector.kinds:
            if kind in self._by_kind:
                raise ValueError(f"le type de source '{kind}' a déjà un collector")
            self._by_kind[kind] = collector

    def get(self, kind: str) -> Collector | None:
        return self._by_kind.get(kind)

    @property
    def kinds(self) -> set[str]:
        return set(self._by_kind)
