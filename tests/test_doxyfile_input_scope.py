# SPDX-License-Identifier: MIT
"""A Doxyfile's INPUT stays inside the repository (2.9, clew#93 I3).

Under `scope='doxyfile'` the repository's Doxyfile states the scope, and its INPUT entries were
resolved but never contained: `INPUT = /home/user/secrets .` indexed and served files outside
the tree. The #93 pass reproduced it (an outside `secret_fn` and its initialiser served by
dossier). The default scope was not affected. An INPUT entry that resolves outside the
repository is now dropped and named.

@brief Tests for INPUT containment under the doxyfile scope.
@version 1
"""

from __future__ import annotations

import sqlite3
import shutil
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("doxygen") is None, reason="needs doxygen")
@pytest.mark.parametrize("spelling", ["absolute", "relative"])
def test_an_input_outside_the_repository_is_not_indexed(tmp_path: Path, spelling: str) -> None:
    """@brief With `INPUT = <outside> .`, the outside function is absent and the repository's own
    is present.
    """
    from clew.cli import build_index

    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    (outside / "secret.c").write_text(
        "/** @brief secret holder */\nint secret_fn(void) { return 1; }\n"
    )
    (repo / "main.c").write_text("/** @brief entry */\nint main(void) { return 0; }\n")
    named = str(outside) if spelling == "absolute" else "../outside"
    (repo / "Doxyfile").write_text(f"INPUT = {named} .\nRECURSIVE = YES\n")
    out = tmp_path / "state" / "out.db"
    out.parent.mkdir()
    build_index(output=str(out), repo_root=str(repo), scope="doxyfile")
    conn = sqlite3.connect(out)
    names = {r[0] for r in conn.execute("SELECT name FROM memberdef")}
    conn.close()
    assert "main" in names
    assert "secret_fn" not in names
