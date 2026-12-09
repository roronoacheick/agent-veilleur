"""Logique d'alerte du watchdog d'auto-défense (scripts/watchdog_e4.py)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from watchdog_e4 import EXPECTED_PROJECT, WIPE_DROP, Observation, alarms


def test_no_alarm_when_everything_is_fine() -> None:
    obs = Observation(key_ok=True, project=EXPECTED_PROJECT, opportunities=84)
    assert alarms(obs, {"opportunities": 80}) == []  # a même augmenté


def test_revoked_key_raises_an_alarm() -> None:
    obs = Observation(key_ok=False, project=EXPECTED_PROJECT, opportunities=None)
    found = alarms(obs, {})
    assert len(found) == 1
    assert "CLÉ" in found[0]


def test_project_change_is_detected() -> None:
    obs = Observation(key_ok=True, project=5, opportunities=84)
    found = alarms(obs, {"opportunities": 84})
    assert any("PROJET CHANGÉ" in a for a in found)


def test_sudden_drop_flags_a_possible_wipe() -> None:
    obs = Observation(key_ok=True, project=EXPECTED_PROJECT, opportunities=2)
    found = alarms(obs, {"opportunities": 84})
    assert any("CHUTE" in a for a in found)


def test_small_variation_is_not_a_wipe() -> None:
    # Une baisse inférieure au seuil (ex. une suppression humaine) n'alarme pas.
    obs = Observation(key_ok=True, project=EXPECTED_PROJECT, opportunities=84 - WIPE_DROP)
    assert alarms(obs, {"opportunities": 84}) == []


def test_no_previous_count_means_no_wipe_alarm() -> None:
    obs = Observation(key_ok=True, project=EXPECTED_PROJECT, opportunities=3)
    assert alarms(obs, {}) == []  # premier passage : rien à comparer
