# SPDX-License-Identifier: MIT
"""CI runs the suite by tier and area, and no test runs nowhere (clew#94, 2.6).

docs/proposals/94-ci-by-area.md (owner Q/A 2026-12-01): the unit tier on the interpreter matrix,
and the integration tier once, sharded by area. A split that lost a test would be a silent hole in
the gate, so the selection is pinned: unit + integration is everything, the two are disjoint, and
every integration test belongs to exactly one area.

@brief Tests for scripts/run_tests.py tier and area selection.
@version 1
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _run_tests():  # noqa: ANN202
    """@brief Import scripts/run_tests.py as a module. @return It."""
    spec = importlib.util.spec_from_file_location("run_tests", REPO / "scripts" / "run_tests.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _collected(*args: str) -> set[str]:
    """@brief Node ids pytest collects with these arguments. @return Set."""
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "--co", "-q", "-p", "no:cacheprovider", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    ).stdout
    return {line.strip() for line in out.splitlines() if "::" in line}


def test_the_two_tiers_partition_the_suite() -> None:
    """@brief Unit + integration is the whole suite, with no test in both. The integration tier is
    every test under tests/integration/ PLUS the integration-marked tests in other files: before
    the fix, `-m integration` missed the directory's unmarked tests.
    """
    rt = _run_tests()
    everything = _collected("tests/", "--integration")
    unit = _collected(*rt.tier_args("unit"))
    integration = _collected(*rt.tier_args("integration"))
    assert unit | integration == everything
    assert not unit & integration
    assert {n for n in everything if n.startswith("tests/integration/")} <= integration


def test_every_integration_test_is_in_exactly_one_area() -> None:
    """@brief The areas partition the integration tier: a new integration file must be assigned to
    an area, or this fails, so it cannot silently run in no CI job.
    """
    rt = _run_tests()
    integration = _collected(*rt.tier_args("integration"))
    by_area = {area: _collected(*rt.tier_args("integration", area)) for area in rt.AREAS}
    union = set().union(*by_area.values())
    assert union == integration
    assert sum(len(v) for v in by_area.values()) == len(integration), "an area overlaps another"


def test_merged_junit_is_the_union_of_the_shards(tmp_path: Path) -> None:
    """@brief scripts/merge_junit.py: every testcase of every shard appears once in the merged
    file; the suite totals are the sums; a missing shard fails rather than merging fewer.
    """
    import xml.etree.ElementTree as ET

    def shard(name: str, cases: list[tuple[str, bool]]) -> Path:
        path = tmp_path / f"{name}.xml"
        body = "".join(
            f'<testcase classname="t.{name}" name="{c}" time="1">'
            + ("<failure/>" if bad else "")
            + "</testcase>"
            for c, bad in cases
        )
        path.write_text(
            f'<testsuites><testsuite name="pytest" tests="{len(cases)}" failures="{sum(b for _, b in cases)}">{body}</testsuite></testsuites>'
        )
        return path

    a = shard("unit", [("a", False), ("b", True)])
    b = shard("races", [("c", False)])
    out = tmp_path / "junit.xml"
    done = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "merge_junit.py"), str(out), str(a), str(b)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    root = ET.parse(out).getroot()
    names = sorted((c.get("classname"), c.get("name")) for c in root.iter("testcase"))
    assert names == [("t.races", "c"), ("t.unit", "a"), ("t.unit", "b")]
    assert root.get("tests") == "3" and root.get("failures") == "1"
    missing = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts" / "merge_junit.py"),
            str(out),
            str(a),
            str(tmp_path / "nope.xml"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode != 0 and "nope.xml" in missing.stderr
