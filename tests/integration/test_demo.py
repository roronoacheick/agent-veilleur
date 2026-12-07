"""La démonstration scénarisée est elle-même un test : chaque affirmation est vérifiée."""

from __future__ import annotations

import io
from pathlib import Path

from tests.helpers import ROOT
from veilleur.config import Settings
from veilleur.demo import run_demo


def test_demo_proves_every_claim(tmp_path: Path) -> None:
    out = io.StringIO()
    settings = Settings(config_dir=ROOT / "config", data_dir=tmp_path, _env_file=None)
    code = run_demo(settings, out=out)
    text = out.getvalue()
    assert code == 0, text
    assert "✗" not in text
    assert "14/14 vérifications réussies" in text
    assert list((tmp_path / "demo").glob("*/logs/trust-*.jsonl"))  # journal conservé
