# SPDX-License-Identifier: MIT
"""Build variants: one catalog, one site per variant (clew#85 item 1, 2.7).

docs/proposals/85-variants-audiences.md (owner Q/A 2026-12-01: a site per variant). A catalog entry
may carry `variant: pro` or `variant: [pro, lite]`; absent means every variant. `clew wiki build
--variant pro` builds from a copy of the index holding only that variant's requirements, so every
page agrees by construction, and writes its own site under `<out>/pro/`.

@brief Tests for catalog variants and the variant-filtered index.
@version 1
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

## The conventional flat `[{id, ...}]` catalog (FIXTURE CORRECTED: first written under a
## `requirements:` key, a shape the reader does not ingest).
CATALOG = """\
- id: REQ-A
  name: every variant
- id: REQ-P
  name: pro only
  variant: pro
- id: REQ-L
  name: pro and lite
  variant: [pro, lite]
"""


def _index(tmp_path: Path) -> Path:
    """@brief A tiny repository with the catalog and one implementer each, indexed. @return The db."""
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "requirements.yaml").write_text(CATALOG)
    ## The gate finds a catalog only where `.clew.yaml` declares it (the index also finds the
    ## conventional path); declared so both read the same file.
    (repo / ".clew.yaml").write_text("requirements:\n  file: docs/requirements.yaml\n")
    (repo / "a.c").write_text(
        "/** @brief A. @req REQ-A */\nint a(void) { return 0; }\n"
        "/** @brief P. @req REQ-P */\nint p(void) { return 0; }\n"
        "/** @brief L. @req REQ-L */\nint l(void) { return 0; }\n"
    )
    db = tmp_path / "clew.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    return db


def test_the_variant_field_is_read_into_its_own_column(tmp_path: Path) -> None:
    """@brief `variants` holds the JSON list (one string becomes a list); absent is NULL (every
    variant); the field is never left in `extra`.
    """
    conn = sqlite3.connect(_index(tmp_path))
    rows = dict(conn.execute("SELECT id, variants FROM requirements"))
    assert rows["REQ-A"] is None
    assert json.loads(rows["REQ-P"]) == ["pro"] and json.loads(rows["REQ-L"]) == ["lite", "pro"]
    assert all(
        "variant" not in (e or "") for (e,) in conn.execute("SELECT extra FROM requirements")
    )


def test_a_variant_index_keeps_only_that_variants_requirements_and_their_rows(
    tmp_path: Path,
) -> None:
    """@brief For `lite`: REQ-A (every variant) and REQ-L stay; REQ-P goes, and with it every row that
    names it (implementer edges), so no page can still show it. The source index is untouched.
    """
    from clew.wiki.variants import variant_index

    db = _index(tmp_path)
    lite = variant_index(db, "lite", tmp_path / "lite.db")
    conn = sqlite3.connect(lite)
    assert sorted(r for (r,) in conn.execute("SELECT id FROM requirements")) == ["REQ-A", "REQ-L"]
    assert "REQ-P" not in {r for (r,) in conn.execute("SELECT req_id FROM req_edges")}
    assert {r for (r,) in sqlite3.connect(db).execute("SELECT id FROM requirements")} == {
        "REQ-A",
        "REQ-L",
        "REQ-P",
    }


def test_an_unknown_variant_is_refused_by_name(tmp_path: Path) -> None:
    """@brief `--variant max` when the catalog names only pro and lite: refused, listing the known."""
    import pytest

    from clew.wiki.variants import variant_index

    with pytest.raises(ValueError, match="max.*lite, pro"):
        variant_index(_index(tmp_path), "max", tmp_path / "x.db")


def test_junit_may_name_evidence_per_variant(tmp_path: Path) -> None:
    """@brief `tests.junit` as a list applies to every variant; as a mapping, `*` is every variant and
    each other key one variant. A mapping value that is not a list of paths is a problem.
    """
    from clew.wiki.config import load_wiki_config

    (tmp_path / ".clew.yaml").write_text("tests:\n  junit: {'*': [all.xml], pro: [pro.xml]}\n")
    config, problems = load_wiki_config(tmp_path)
    assert not problems and config.junit == ("all.xml",)
    assert config.junit_for("pro") == ("all.xml", "pro.xml") and config.junit_for("lite") == (
        "all.xml",
    )
    (tmp_path / ".clew.yaml").write_text("tests:\n  junit: [a.xml]\n")
    assert load_wiki_config(tmp_path)[0].junit_for("pro") == ("a.xml",)
    (tmp_path / ".clew.yaml").write_text("tests:\n  junit: {pro: 3}\n")
    assert load_wiki_config(tmp_path)[1]


def test_clew_wiki_build_variant_writes_that_variants_site(tmp_path: Path) -> None:
    """@brief `clew wiki build --variant lite --out OUT`: OUT/lite/html exists, its requirement pages
    are REQ-A and REQ-L only, and the full index still has all three.
    """
    from clew.wiki.command import wiki_main

    db = _index(tmp_path)
    out = tmp_path / "site"
    status = wiki_main(
        [
            "build",
            "--index",
            str(db),
            "--repo-root",
            str(tmp_path / "repo"),
            "--out",
            str(out),
            "--variant",
            "lite",
        ]
    )
    assert status == 0
    pages = {p.name for p in (out / "lite" / "html").rglob("req-*.html")}
    assert any("REQ-A" in n for n in pages) and any("REQ-L" in n for n in pages)
    assert not any("REQ-P" in n for n in pages)


def test_guard_coverage_counts_one_variant(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """@brief `clew guard coverage --variant lite` counts REQ-A and REQ-L only. `p()` still carries
    `@req REQ-P`, which is pro's requirement: it is another variant's, NOT an orphan reference, so
    the lite gate does not fail on it.
    """
    import contextlib
    import io

    from clew.guard.main import main as guard_main

    _index(tmp_path)
    monkeypatch.chdir(tmp_path / "repo")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        status = guard_main(["coverage", ".", "--format", "json", "--variant", "lite"])
    report = json.loads(out.getvalue())
    counted = (
        set(report["covered"]) | set(report["uncovered"]) | {e["req_id"] for e in report["exempt"]}
    )
    assert counted == {"REQ-A", "REQ-L"} and report["total_requirements"] == 2
    assert "REQ-P" not in report["orphan_refs"] and status == 0
