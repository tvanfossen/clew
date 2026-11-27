# SPDX-License-Identifier: MIT
"""A Python `@req` tag doxygen lost is recovered from the source (2.3).

FOUND REPRODUCING CI (2.2.0): under doxygen 1.9.8, the version Ubuntu 24.04 ships, one construct
its Python scanner misreads (an apostrophe in a `##` comment inside a function body) drops every
later doc block in the file. On clew's own index that left 9 test-to-requirement links in all.
The gate's parser reads `##` blocks and docstrings itself, so after doxygen a pass adds every
`@req` it finds on a Python function that doxygen's row lacks. Only adds: a tag doxygen kept is
never removed, and an id must match the declared pattern as doxygen's are.

@brief Tests for recovering Python requirement tags.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SRC = '''"""@brief Util."""


## @brief Clamp.
## @req REQ-A-001
def clamp(x):
    """@brief Clamp."""
    return max(0, x)
'''

TEST = '''"""@brief Tests."""
from src.util import clamp


## @brief Clamps.
## @req REQ-A-001
def test_clamp():
    """@brief Clamps."""
    assert clamp(-1) == 0
'''


def test_a_tag_doxygen_lost_is_recovered_with_its_covering_test(tmp_path: Path) -> None:
    """@brief Blank the doc text doxygen would have dropped; the recovery restores both links."""
    from clew.cli import _build_argparser, _run_pipeline
    from clew.requirements import import_req_test_edges, recover_python_req_edges

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "__init__.py").write_text("")
    (repo / "src" / "util.py").write_text(SRC)
    (repo / "tests" / "test_util.py").write_text(TEST)
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    conn = sqlite3.connect(db)
    conn.execute(
        "UPDATE memberdef SET briefdescription = '', detaileddescription = '' "
        "WHERE name IN ('clamp', 'test_clamp')"
    )
    conn.execute("DELETE FROM req_edges")
    conn.commit()
    conn.close()

    recovered = recover_python_req_edges(db, repo)
    import_req_test_edges(db)
    conn = sqlite3.connect(db)
    edges = sorted(
        conn.execute(
            "SELECT m.name, r.req_id FROM req_edges r JOIN memberdef m ON m.rowid = r.memberdef_rowid"
        )
    )
    tests = conn.execute("SELECT COUNT(*) FROM req_test_edges").fetchone()[0]
    assert (recovered, edges, tests) == (
        2,
        [("clamp", "REQ-A-001"), ("test_clamp", "REQ-A-001")],
        1,
    )
    assert recover_python_req_edges(db, repo) == 0, "a second pass adds nothing"
