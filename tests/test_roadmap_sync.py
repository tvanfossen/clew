# SPDX-License-Identifier: MIT
"""docs/ROADMAP.md against GitHub milestones (owner, 2026-11-29: the roadmap is maintained).

@brief Tests for scripts/roadmap_sync.
@version 1
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("roadmap_sync", ROOT / "scripts" / "roadmap_sync.py")
roadmap_sync = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(roadmap_sync)

TEXT = """# Roadmap
## v2.4.0 — Correctness
| issue | item | status | proposal |
|---|---|---|---|
| #77 | race | planned | — |
| #73 | theming | landed | [p](proposals/73-x.md) |
## v2.5.0 — Host
| issue | item | status | proposal |
|---|---|---|---|
| #71 | host | proposed | — |
## Released
| version | headline |
|---|---|
| 2.3.0 | x |
"""


def test_rows_are_read_per_milestone() -> None:
    """@brief Each row's issue, milestone and status; the Released table is not a milestone."""
    rows = roadmap_sync.parse(TEXT)
    assert rows == {
        77: ("v2.4.0", "planned"),
        73: ("v2.4.0", "landed"),
        71: ("v2.5.0", "proposed"),
    }


def test_drift_names_each_disagreement() -> None:
    """@brief A wrong milestone, a closed issue not landed, a landed row still open, an issue
    in a milestone the roadmap does not list — each reported; agreement reports nothing.
    """
    rows = roadmap_sync.parse(TEXT)
    github = {
        77: ("v2.5.0", "OPEN"),
        73: ("v2.4.0", "OPEN"),
        71: ("v2.5.0", "CLOSED"),
        99: ("v2.4.0", "OPEN"),
    }
    drift = roadmap_sync.drift(rows, github)
    assert any("#77" in d and "v2.5.0" in d for d in drift)
    assert any("#71" in d and "closed" in d for d in drift)
    assert any("#99" in d for d in drift)
    assert not any("#73" in d for d in drift), drift
    assert roadmap_sync.drift({73: ("v2.4.0", "landed")}, {73: ("v2.4.0", "CLOSED")}) == []


def test_the_shipped_roadmap_parses_and_every_row_has_a_known_status() -> None:
    """@brief docs/ROADMAP.md itself: rows found, statuses from the documented set."""
    rows = roadmap_sync.parse((ROOT / "docs" / "ROADMAP.md").read_text(encoding="utf-8"))
    assert len(rows) >= 10
    assert {status for _, status in rows.values()} <= roadmap_sync.STATUSES
