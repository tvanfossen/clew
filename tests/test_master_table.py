# SPDX-License-Identifier: MIT
"""An in-repository product table (`requirements.master`) (clew#85 item 3, 2.7).

docs/proposals/85-variants-audiences.md: a project-level table living in the same repository (CSV or
YAML), with its own columns kept and shown, mapped to library requirements by `satisfies` or by a
catalog field naming the row (`master: <id>`), plus a per-row disposition file.

@brief Tests for the master table page and its checks.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import pytest

MASTER = "Section,Scope,Owner\nS-1,Provisioning,ops\nS-2,Telemetry,data\nS-3,Billing,fin\n"
CATALOG = """\
- id: REQ-A
  name: claim a device
  master: S-1
- id: REQ-B
  name: stream metrics
  satisfies: [S-2]
"""
DECL = """\
requirements:
  file: docs/requirements.yaml
  master: {file: docs/master.csv, id: Section, columns: [Scope, Owner], dispositions: docs/dispositions.yaml}
"""


def _repo(tmp_path: Path, catalog: str = CATALOG) -> tuple[Path, Path]:
    """@brief A repository with the table, the catalog, dispositions, indexed. @return (repo, db)."""
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "master.csv").write_text(MASTER)
    (repo / "docs" / "requirements.yaml").write_text(catalog)
    (repo / "docs" / "dispositions.yaml").write_text(
        "S-3: {status: deferred, note: next release}\n"
    )
    (repo / ".clew.yaml").write_text(DECL)
    (repo / "a.c").write_text("/** @brief A. @req REQ-A */\nint a(void) { return 0; }\n")
    db = tmp_path / "clew.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    return repo, db


def test_the_master_section_parses_and_a_missing_id_column_is_a_problem(tmp_path: Path) -> None:
    """@brief file, id, columns, dispositions read; an `id` column the table lacks is named."""
    from clew.wiki.config import load_wiki_config

    repo, _db = _repo(tmp_path)
    config, problems = load_wiki_config(repo)
    assert not problems and config.master is not None
    assert (config.master.file, config.master.id, config.master.columns) == (
        "docs/master.csv",
        "Section",
        ("Scope", "Owner"),
    )
    from clew.wiki.master import master_rows

    rows = master_rows(repo, config.master)
    assert [r.id for r in rows] == ["S-1", "S-2", "S-3"] and rows[0].columns == {
        "Scope": "Provisioning",
        "Owner": "ops",
    }
    (repo / ".clew.yaml").write_text(DECL.replace("id: Section", "id: Nope"))
    with pytest.raises(ValueError, match="Nope"):
        master_rows(repo, load_wiki_config(repo)[0].master)


def test_rows_map_to_requirements_both_ways_with_dispositions(tmp_path: Path) -> None:
    """@brief S-1 <- REQ-A (by `master:`), S-2 <- REQ-B (by `satisfies`), S-3 unmapped but carrying
    its disposition; the table's own columns are kept.
    """
    from clew.wiki.config import load_wiki_config
    from clew.wiki.master import master_table

    repo, db = _repo(tmp_path)
    table = {r.id: r for r in master_table(repo, db, load_wiki_config(repo)[0].master)}
    assert table["S-1"].requirements == ("REQ-A",) and table["S-2"].requirements == ("REQ-B",)
    assert table["S-3"].requirements == () and table["S-3"].disposition == (
        "deferred",
        "next release",
    )
    assert table["S-2"].columns["Owner"] == "data"


def test_the_page_shows_the_table_and_flags_unmapped_rows(tmp_path: Path) -> None:
    """@brief master.md: every row with its own columns, mapped requirements linked, the unmapped row
    flagged, the disposition shown.
    """
    from clew.wiki.config import load_wiki_config
    from clew.wiki.master import master_page

    repo, db = _repo(tmp_path)
    source = tmp_path / "src"
    source.mkdir()
    assert master_page(repo, db, load_wiki_config(repo)[0], source) == "master"
    text = (source / "master.md").read_text()
    for word in (
        "Provisioning",
        "Telemetry",
        "Billing",
        "ops",
        "req-REQ-A",
        "req-REQ-B",
        "deferred",
        "next release",
        "unmapped",
    ):
        assert word in text, word


def test_check_names_a_mapping_to_a_row_the_table_lacks(tmp_path: Path) -> None:
    """@brief A catalog `master: S-9` with no S-9 row is a `clew wiki check` problem naming both."""
    from clew.wiki.check import check_wiki

    repo, db = _repo(tmp_path, CATALOG.replace("master: S-1", "master: S-9"))
    problems = check_wiki(repo, db)
    assert any("S-9" in p and "REQ-A" in p for p in problems), problems


def test_the_gate_accepts_satisfies_naming_a_master_row(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """@brief `satisfies: [S-2]` names a master row: the gate's satisfies check accepts it (the
    table's ids are known), and one naming no row at all is still a violation.
    """
    from clew.guard.config import load_config
    from clew.guard.main import _validate_files

    repo, _db = _repo(tmp_path)
    monkeypatch.chdir(repo)
    config = load_config(None)
    assert not [v for v in _validate_files([], config, no_git=True) if "satisfies" in v.message]
    (repo / "docs" / "requirements.yaml").write_text(
        CATALOG.replace("satisfies: [S-2]", "satisfies: [S-8]")
    )
    bad = [
        v.message
        for v in _validate_files([], load_config(None), no_git=True)
        if "satisfies" in v.message
    ]
    assert len(bad) == 1 and "S-8" in bad[0]
