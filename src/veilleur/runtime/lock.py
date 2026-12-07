"""Verrou de run inter-processus.

L'agent planifié et le bouton « Lancer un run » du dashboard peuvent tourner dans
deux processus (deux conteneurs Docker partageant le volume de données). Sans
verrou, l'un prendrait le run en cours de l'autre pour un run interrompu et le
marquerait abandonné. Un verrou ``flock`` sur un fichier du dossier de données
garantit un seul run à la fois, toutes origines confondues ; il est libéré par le
système si le processus meurt, donc jamais de verrou fantôme après un crash.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows : verrou limité au processus
    fcntl = None  # type: ignore[assignment]


class RunLock:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def hold(self) -> Iterator[bool]:
        """Tente de prendre le verrou sans attendre ; renvoie ``False`` s'il est pris."""
        if fcntl is None:  # pragma: no cover
            yield True
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
