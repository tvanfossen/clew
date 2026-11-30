# SPDX-License-Identifier: MIT
"""Python parameters come from the parse where doxygen's rows disagree (clew#78 part 2, 2.4).

Owner Q/A 2026-11-29: recover from the syntax tree. doxygen's sqlite3 output loses Python
parameters on a fresh build: in its raw db for clew, `check(self, column: str)` had one row
(`self`), `section` had no name, and `__init__(self, name: str, ...)` had no `str name`.
`argsstring` was right each time.

@brief Tests for clew/pyparams.py.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from clew.pyparams import META_REWRITTEN

SRC = '''"""@brief Fixture."""


class Vocab:
    """@brief A vocabulary."""

    def check(self, column: str) -> str:
        """@brief One column."""
        return column

    def check_pair(self, table: str, column: str) -> str:
        """@brief Two columns."""
        return table + column


def declaration_origin(source: object, section: str) -> str:
    """@brief Where it came from."""
    return section


def spread(first, *args: int, flag: bool = False, **kw) -> None:
    """@brief Every parameter form."""
'''


def _params(tmp_path: Path) -> tuple[dict[str, list[tuple]], dict[str, str]]:
    """@brief Build a real index of the fixture. @return ({function: [(type, declname, defval)]},
    build_meta).
    """
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "v.py").write_text(SRC, encoding="utf-8")
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    conn = sqlite3.connect(db)
    out: dict[str, list[tuple]] = {}
    for name, type_, declname, defval in conn.execute(
        "SELECT m.name, p.type, p.declname, p.defval FROM memberdef m JOIN memberdef_param x "
        "ON x.memberdef_id = m.rowid JOIN param p ON p.rowid = x.param_id "
        "WHERE m.kind = 'function' ORDER BY m.name, x.rowid"
    ):
        out.setdefault(name, []).append((type_, declname, defval))
    meta = dict(conn.execute("SELECT key, value FROM build_meta"))
    return out, meta


def test_every_parameter_is_present_with_its_name(tmp_path: Path) -> None:
    """@brief The names, in order, are the signature's: doxygen's losses are filled."""
    params, _ = _params(tmp_path)
    names = {f: [p[1] or p[0] for p in rows] for f, rows in params.items()}
    assert names["check"] == ["self", "column"]
    assert names["check_pair"] == ["self", "table", "column"]
    assert names["declaration_origin"] == ["source", "section"]
    assert names["spread"] == ["first", "*args", "flag", "**kw"]


def test_annotations_and_defaults_are_kept_as_written(tmp_path: Path) -> None:
    """@brief `column: str` has type str; `flag: bool = False` keeps its type and default."""
    params, _ = _params(tmp_path)
    assert ("str", "column", None) in params["check"]
    assert ("bool", "flag", "False") in params["spread"]


def test_the_rewrite_count_is_recorded(tmp_path: Path) -> None:
    """@brief build_meta says how many functions' parameters came from the parse."""
    _, meta = _params(tmp_path)
    assert int(meta[META_REWRITTEN]) >= 1


def test_no_parameter_row_is_left_unlinked(tmp_path: Path) -> None:
    """@brief A row the rewrite leaves behind (measured: 1 after a rebuild over an existing index,
    clew#78 repro) is dead data, and makes the rebuilt index differ from a fresh one.
    """
    from clew.cli import _build_argparser, _run_pipeline
    from clew.pyparams import recover_python_params

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "v.py").write_text(SRC, encoding="utf-8")
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO param(type, declname) VALUES ('int', 'stray')")
    conn.commit()
    conn.close()
    recover_python_params(db, repo)
    conn = sqlite3.connect(db)
    orphans = conn.execute(
        "SELECT COUNT(*) FROM param WHERE rowid NOT IN (SELECT param_id FROM memberdef_param)"
    ).fetchone()[0]
    assert orphans == 0
