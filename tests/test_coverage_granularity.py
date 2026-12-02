# SPDX-License-Identifier: MIT
"""Per-test-FILE coverage, labelled as such (clew#85 item 5, 2.7).

docs/proposals/85-variants-audiences.md (owner Q/A 2026-12-01: a recipe plus
`tests.coverage_granularity: file`). Ceedling's gcov plugin writes one run per test RUNNER (one test
file), so an LCOV whose `TN:` sections name test files is honest at file level and no finer. The wiki
accepts it and says "measured at file level" wherever it would otherwise claim a per-test link.

@brief Tests for coverage granularity.
@version 1
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace


def test_coverage_granularity_parses_test_or_file_and_refuses_anything_else(tmp_path: Path) -> None:
    """@brief Default `test`; `file` read; another value is a problem naming both choices."""
    from clew.wiki.config import load_wiki_config

    assert load_wiki_config(tmp_path)[0].inputs.coverage_granularity == "test"
    (tmp_path / ".clew.yaml").write_text("tests:\n  coverage_granularity: file\n")
    assert load_wiki_config(tmp_path)[0].inputs.coverage_granularity == "file"
    (tmp_path / ".clew.yaml").write_text("tests:\n  coverage_granularity: line\n")
    problems = load_wiki_config(tmp_path)[1]
    assert problems and "test" in problems[0] and "file" in problems[0]


def test_a_file_level_measured_link_says_so() -> None:
    """@brief A measured link reads `measured` at test level and `measured at file level` at file
    level; a tagged link carries no label either way.
    """
    from clew.wiki.reqmodal import via

    row = SimpleNamespace(
        measured_tests=("test_foo.c",), declared_tests=(), inferred_tests=(), measured_level="file"
    )
    assert "measured at file level" in via(row, "test_foo.c")
    per_test = SimpleNamespace(
        measured_tests=("t",), declared_tests=(), inferred_tests=(), measured_level="test"
    )
    label = via(per_test, "t")
    assert ">measured<" in label and "file level" not in label
    assert via(row, "something_tagged") == ""


def test_evidence_rows_carry_the_level_they_were_measured_at() -> None:
    """@brief RequirementEvidence defaults to `test` and carries `file` when told."""
    from clew.wiki.evidence import RequirementEvidence

    assert (
        RequirementEvidence(
            req_id="R", title="t", tier="x", tests=(), implementers=()
        ).measured_level
        == "test"
    )
    assert (
        RequirementEvidence(
            req_id="R", title="t", tier="x", tests=(), implementers=(), measured_level="file"
        ).measured_level
        == "file"
    )
