# SPDX-License-Identifier: MIT
"""The splice links each parameter to its own row (clew#78 part 1, 2.4, owner-approved 2026-11-29).

Reproduced on clew at e771557a: after a full rebuild over an existing index,
`check(self, column: str)` read `check(self, str source)` and `declaration_origin(source, section)`
read `(object site, str page)`, which are other functions' parameter names. `_insert_params` fell
back to doxygen's unique key `(type, defname)` compared with `COALESCE(defname, '')`; SQLite treats
NULLs as distinct in a unique index, so a NULL-defname row (every Python parameter) can never
collide, yet the COALESCE matched it to the first row of the same type.

@brief Tests for the splice's parameter relinking.
@version 1
"""

from __future__ import annotations

import sqlite3

from clew.doxygen_splice import SpliceReport, _insert_params

_SCHEMA = """
CREATE TABLE path(rowid INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE refid(rowid INTEGER PRIMARY KEY, refid TEXT);
CREATE TABLE memberdef(rowid INTEGER PRIMARY KEY, name TEXT, file_id INTEGER);
CREATE TABLE param(rowid INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, attributes TEXT, type TEXT,
    declname TEXT, defname TEXT, array TEXT, defval TEXT, briefdescription TEXT);
CREATE UNIQUE INDEX idx_param ON param (type, defname);
CREATE TABLE memberdef_param(rowid INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
    memberdef_id INTEGER NOT NULL, param_id INTEGER NOT NULL);
"""


def _db() -> sqlite3.Connection:
    """@brief An empty doxygen-shaped database. @return Connection."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(_SCHEMA)
    conn.execute("INSERT INTO path VALUES (1, 'clew/v.py')")
    return conn


def _function(conn: sqlite3.Connection, rowid: int, name: str, params: list[tuple]) -> None:
    """@brief A function and its parameters, as doxygen writes them (`params`: type, declname,
    defname). @return None.
    """
    conn.execute("INSERT INTO refid VALUES (?, ?)", (rowid, f"ref_{name}"))
    conn.execute("INSERT INTO memberdef VALUES (?, ?, 1)", (rowid, name))
    for type_, declname, defname in params:
        row = conn.execute(
            "SELECT rowid FROM param WHERE type IS ? AND declname IS ? AND defname IS ?",
            (type_, declname, defname),
        ).fetchone()
        pid = (
            row[0]
            if row
            else conn.execute(
                "INSERT INTO param(type, declname, defname) VALUES (?, ?, ?)",
                (type_, declname, defname),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO memberdef_param(memberdef_id, param_id) VALUES (?, ?)", (rowid, pid)
        )


def _names(conn: sqlite3.Connection, name: str) -> list[tuple]:
    """@brief A function's parameters, in link order. @return (type, declname) pairs."""
    return conn.execute(
        "SELECT p.type, p.declname FROM memberdef m JOIN memberdef_param x ON x.memberdef_id = m.rowid "
        "JOIN param p ON p.rowid = x.param_id WHERE m.name = ? ORDER BY x.rowid",
        (name,),
    ).fetchall()


def test_a_null_defname_parameter_gets_its_own_row_not_the_first_of_its_type() -> None:
    """@brief The working copy holds another function's `str page` (defname NULL); the subset's
    `check(str column)` must link to a `str column` row, never to `str page`.
    """
    work, sub = _db(), _db()
    _function(work, 10, "other", [("str", "page", None)])
    work.execute("INSERT INTO refid VALUES (20, 'ref_check')")
    work.execute("INSERT INTO memberdef VALUES (20, 'check', 1)")
    _function(sub, 20, "check", [("str", "column", None)])
    _insert_params(work, sub, {"clew/v.py"}, {"sub_paths": {"clew/v.py": 1}}, SpliceReport())
    assert _names(work, "check") == [("str", "column")]
    assert _names(work, "other") == [("str", "page")]


def test_a_real_key_collision_still_reuses_the_row() -> None:
    """@brief gh#22's case, kept: both defnames set and equal, differing only in a column the
    unique index does not key on, reuse the existing row instead of violating the index.
    """
    work, sub = _db(), _db()
    _function(work, 10, "decl", [("int", "n", "n")])
    work.execute("UPDATE param SET briefdescription = 'documented on the declaration'")
    work.execute("INSERT INTO refid VALUES (20, 'ref_def')")
    work.execute("INSERT INTO memberdef VALUES (20, 'def', 1)")
    _function(sub, 20, "def", [("int", "n", "n")])
    _insert_params(work, sub, {"clew/v.py"}, {"sub_paths": {"clew/v.py": 1}}, SpliceReport())
    assert work.execute("SELECT COUNT(*) FROM param").fetchone()[0] == 1
    assert _names(work, "def") == [("int", "n")]
