# SPDX-License-Identifier: MIT
"""One deeply nested file does not abort the whole build (2.9, clew#93 X8).

The JS/TS and Python AST walkers recurse in Python with no depth guard. A file holding
`[[[...50000...]]]` raised RecursionError out of a harvester worker, and the build exited 1, so
one hostile (or generated) file blocked indexing of the whole repository. The #93 pass
reproduced it for .js and .py. The file is now skipped, named in a warning, and the build goes
on.

@brief Tests for deep nesting in a single file.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("name", "body", "own_file", "own_body", "own_fn"),
    [
        (
            "deep.js",
            "var x = " + "[" * 50000 + "]" * 50000 + ";\n",
            "ok.js",
            "function okJs() { return 1; }\n",
            "okJs",
        ),
        (
            "deep.py",
            "x = " + "(" * 50000 + ")" * 50000 + "\n",
            "ok.py",
            "def ok_py():\n    return 1\n",
            "ok_py",
        ),
    ],
)
def test_a_deeply_nested_file_is_skipped_and_the_build_completes(
    tmp_path: Path, name: str, body: str, own_file: str, own_body: str, own_fn: str
) -> None:
    """@brief The build succeeds and still indexes the repository's other file."""
    from clew.cli import build_index

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / name).write_text(body)
    (repo / own_file).write_text(own_body)
    out = tmp_path / "state" / "out.db"
    out.parent.mkdir()
    build_index(output=str(out), repo_root=str(repo))
    conn = sqlite3.connect(out)
    names = {r[0] for r in conn.execute("SELECT name FROM memberdef")}
    conn.close()
    assert own_fn in names
