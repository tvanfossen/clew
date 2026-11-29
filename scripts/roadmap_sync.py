# SPDX-License-Identifier: MIT
"""REPORT WHERE docs/ROADMAP.md AND THE GITHUB MILESTONES DISAGREE.

Owner, 2026-11-29: the roadmap is maintained for tracking. ROADMAP.md is the source of truth;
each `## vX.Y.Z` section is a milestone and each table row an issue in it. This script reads both
and names every disagreement: an issue under a different milestone, a closed issue whose row is
not `landed`/`withdrawn`, and an issue GitHub files under a roadmap milestone that the roadmap
does not list. A `landed` row whose issue is still open is NOT drift: an issue closes when its
release ships, not when its commit lands.

READ-ONLY: it never edits GitHub or the file. Needs `gh`, authenticated.

Usage:
    .venv/bin/python scripts/roadmap_sync.py [--roadmap docs/ROADMAP.md]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

## The statuses docs/ROADMAP.md documents.
STATUSES = frozenset({"planned", "proposed", "approved", "landed", "withdrawn"})
## Statuses a closed issue may have.
_DONE = frozenset({"landed", "withdrawn"})
_MILESTONE = re.compile(r"^##\s+(v\d+\.\d+\.\d+)\b")
_ROW = re.compile(r"^\|\s*#(\d+)\s*\|[^|]*\|\s*([a-z]+)\s*\|")


## @brief Read the roadmap's rows.
## @param text ROADMAP.md content.
## @return {issue: (milestone, status)}.
## @version 1
## @utility
def parse(text: str) -> dict[int, tuple[str, str]]:
    """A `##` heading that is not a version (Released, How an item moves) ends the milestone.

    @brief Rows per milestone.
    @return Mapping.
    """
    rows: dict[int, tuple[str, str]] = {}
    milestone = None
    for line in text.splitlines():
        if line.startswith("## "):
            match = _MILESTONE.match(line)
            milestone = match.group(1) if match else None
            continue
        row = _ROW.match(line)
        if milestone and row:
            rows[int(row.group(1))] = (milestone, row.group(2))
    return rows


## @brief Every disagreement between the roadmap and GitHub.
## @param rows parse() output.
## @param github {issue: (milestone title, "OPEN"|"CLOSED")} for issues in any milestone.
## @return One line per disagreement; empty when they agree.
## @version 1
## @utility
def drift(rows: dict[int, tuple[str, str]], github: dict[int, tuple[str, str]]) -> list[str]:
    """@brief Compare both ways. @return Lines."""
    out = []
    milestones = {m for m, _ in rows.values()}
    for issue, (milestone, status) in sorted(rows.items()):
        if status not in STATUSES:
            out.append(f"#{issue}: status {status!r} is not one of {sorted(STATUSES)}")
        gh_milestone, state = github.get(issue, (None, None))
        if gh_milestone != milestone:
            out.append(f"#{issue}: roadmap {milestone}, GitHub {gh_milestone or 'no milestone'}")
        if state == "CLOSED" and status not in _DONE:
            out.append(f"#{issue}: closed on GitHub but {status!r} in the roadmap")
    for issue, (gh_milestone, _) in sorted(github.items()):
        if issue not in rows and gh_milestone in milestones:
            out.append(f"#{issue}: in GitHub milestone {gh_milestone}, not in the roadmap")
    return out


## @brief The issues GitHub files under a milestone.
## @return {issue: (milestone title, state)}.
## @version 1
## @utility
def github_issues() -> dict[int, tuple[str, str]]:
    """@brief One `gh issue list` call. @return Mapping."""
    raw = subprocess.run(
        [
            "gh",
            "issue",
            "list",
            "--state",
            "all",
            "--limit",
            "500",
            "--json",
            "number,state,milestone",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {
        item["number"]: (item["milestone"]["title"], item["state"])
        for item in json.loads(raw)
        if item.get("milestone")
    }


## @brief Print the drift. @return 0 when none, 1 otherwise.
## @version 1
## @utility
def main() -> int:
    """@brief CLI. @return Exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--roadmap", default=str(Path(__file__).resolve().parents[1] / "docs" / "ROADMAP.md")
    )
    args = parser.parse_args()
    rows = parse(Path(args.roadmap).read_text(encoding="utf-8"))
    lines = drift(rows, github_issues())
    print(f"{len(rows)} roadmap rows; {len(lines)} disagreements")
    for line in lines:
        print(f"  {line}")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
