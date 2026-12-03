# SPDX-License-Identifier: MIT
"""A committed file symlink out of the repository is never followed (2.9, clew#93 X5).

SECURITY.md promises a committed symlink pointing out of the tree is refused, not followed.
Doxygen honours it (EXCLUDE_SYMLINKS), but the tree walk took file symlinks into the scanned set
(`os.walk` does not follow directory links, but `is_file()` follows file links), so the JS/TS
and shell harvesters indexed the outside files' names and doc comments under in-repository
paths. The #93 pass reproduced it. A symlink that resolves outside the repository root is now
dropped from the walk, so every harvester inherits the refusal.

@brief Tests for out-of-tree file symlinks.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path


def test_an_out_of_tree_file_symlink_is_not_indexed(tmp_path: Path) -> None:
    """@brief An outside .js and .sh reached by committed symlinks contribute no rows; the
    repository's own .js and .sh do.
    """
    from clew.cli import build_index

    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    (repo / "src").mkdir(parents=True)
    outside.mkdir()
    (outside / "hidden.js").write_text(
        "/** MARKER_BRIEF_OUT */\nfunction markerJsOut() { return 1; }\n"
    )
    (outside / "hidden.sh").write_text("# MARKER_SH_OUT\nmarker_sh_out() {\n  echo hi\n}\n")
    (repo / "src" / "own.js").write_text("/** own brief */\nfunction ownJs() { return 2; }\n")
    (repo / "src" / "own.sh").write_text("# own\nown_sh() {\n  echo hi\n}\n")
    (repo / "src" / "link.js").symlink_to(outside / "hidden.js")
    (repo / "src" / "link.sh").symlink_to(outside / "hidden.sh")
    out = tmp_path / "state" / "out.db"
    out.parent.mkdir()
    build_index(output=str(out), repo_root=str(repo))
    conn = sqlite3.connect(out)
    names = {r[0] for r in conn.execute("SELECT name FROM memberdef")}
    briefs = " ".join(str(r[0]) for r in conn.execute("SELECT briefdescription FROM memberdef"))
    conn.close()
    assert "ownJs" in names and "own_sh" in names, sorted(names)
    assert "markerJsOut" not in names and "marker_sh_out" not in names
    assert "MARKER_BRIEF_OUT" not in briefs
