# SPDX-License-Identifier: MIT
"""The splice subset includes the files a changed file's members reference as namespaces or classes
(clew#78 part 3, 2.4, owner Q/A 2026-11-29: adopt).

Reproduced on clew at e771557a: after a full rebuild over an existing index, the 10 xrefs from
`clew/vocabulary.py`'s variables to namespaces in other files (`clew.context`, `clew.guard`, ...)
were missing. `_CLOSURE_EDGES` joined both ends of an xref to `memberdef`, so a reference to a
COMPOUND (a namespace, a class) never pulled its file into the doxygen subset. Measured cost of the
edge, full-tier refresh after a comment edit, median of 3: self -1.1%, mbedtls +1.1%, entropic
+4.4%, mattermost +6.6%.

@brief Tests for the splice closure's compound references.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from clew.doxygen_splice import xref_closure


def test_a_reference_to_a_namespace_pulls_its_file_into_the_closure(tmp_path: Path) -> None:
    """@brief A variable in a.py references the namespace defined in b.py: changing a.py puts
    b.py in the subset, so doxygen can re-emit the reference.
    """
    db = tmp_path / "m.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE path(rowid INTEGER PRIMARY KEY, name TEXT);"
        "CREATE TABLE memberdef(rowid INTEGER PRIMARY KEY, file_id INTEGER);"
        "CREATE TABLE compounddef(rowid INTEGER PRIMARY KEY, file_id INTEGER);"
        "CREATE TABLE xrefs(src_rowid INTEGER, dst_rowid INTEGER, context TEXT);"
        "CREATE TABLE compoundref(base_rowid INTEGER, derived_rowid INTEGER);"
        "CREATE TABLE reimplements(memberdef_rowid INTEGER, reimplemented_rowid INTEGER);"
        "INSERT INTO path VALUES (1, 'pkg/a.py'), (2, 'pkg/b.py'), (3, 'pkg/c.py');"
        "INSERT INTO memberdef VALUES (10, 1);"
        "INSERT INTO compounddef VALUES (20, 2), (30, 3);"
        "INSERT INTO xrefs VALUES (10, 20, 'initializer');"
    )
    conn.commit()
    conn.close()
    assert xref_closure(db, {"pkg/a.py"}, tmp_path) == {"pkg/a.py", "pkg/b.py"}
