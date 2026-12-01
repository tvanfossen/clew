# SPDX-License-Identifier: MIT
"""Every reply names the revision its index answers from (clew#71 part A, 2.5).

docs/proposals/71-shared-host.md (owner-approved 2026-11-30): a server-side index sees only what
was there when it was built, so a reply must say which commit that was and whether the working
tree was dirty, letting an agent tell when the developer's tree has moved on. Useful locally at
once. Absent, never empty, when the index predates it or the tree is not a git checkout.

@brief Tests for the revision stamp and its served key.
@version 1
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

from clew.gitenv import git_argv, git_env

SRC = "/** @brief Main. */\nint main(void) { return 0; }\n"


def _git(repo: Path, *args: str) -> str:
    """@brief Run git in the fixture. @return stdout."""
    return subprocess.run(
        git_argv(*args), cwd=repo, env=git_env(), capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(tmp_path: Path, git: bool = True) -> Path:
    """@brief A one-file repository, committed. @return Its root."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.c").write_text(SRC)
    if git:
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    return repo


def _build(repo: Path, db: Path) -> dict[str, str]:
    """@brief Build through the CLI pipeline. @return build_meta's revision keys."""
    from clew.cli import _build_argparser, _run_pipeline

    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    return dict(
        sqlite3.connect(db).execute("SELECT key, value FROM build_meta WHERE key LIKE 'revision.%'")
    )


def test_a_clean_checkout_records_its_commit(tmp_path: Path) -> None:
    """@brief revision.commit is HEAD, revision.dirty is 0."""
    repo = _repo(tmp_path)
    meta = _build(repo, tmp_path / "x.db")
    assert meta == {"revision.commit": _git(repo, "rev-parse", "HEAD"), "revision.dirty": "0"}


def test_an_edited_tree_is_recorded_dirty(tmp_path: Path) -> None:
    """@brief A modified file (or an untracked one, which the index reads too) is dirty."""
    repo = _repo(tmp_path)
    (repo / "extra.c").write_text(SRC)
    assert _build(repo, tmp_path / "x.db")["revision.dirty"] == "1"


def test_a_tree_that_is_not_a_checkout_records_nothing(tmp_path: Path) -> None:
    """@brief No git, no revision keys: absent, not empty."""
    repo = _repo(tmp_path, git=False)
    assert _build(repo, tmp_path / "x.db") == {}


def test_a_reply_names_its_revision(tmp_path: Path) -> None:
    """@brief A dossier reply carries `revision: {commit, dirty}`, dirty a real boolean."""
    from clew.mcp_server.tools_query import revision_of

    repo = _repo(tmp_path)
    db = tmp_path / "x.db"
    _build(repo, db)
    assert revision_of(db) == {"commit": _git(repo, "rev-parse", "HEAD"), "dirty": False}


def test_an_index_without_the_stamp_serves_no_revision(tmp_path: Path) -> None:
    """@brief An index built before 2.5 has no keys, and the reply has no `revision`."""
    from clew.mcp_server.tools_query import revision_of

    repo = _repo(tmp_path, git=False)
    db = tmp_path / "x.db"
    _build(repo, db)
    assert revision_of(db) is None


def test_a_fast_refresh_restamps_the_revision(tmp_path: Path) -> None:
    """@brief `clew refresh` (the fast tier, which skips the full pipeline) after an edit: the
    stamp says the tree is dirty now, not what the last full build saw.
    """
    import sys

    repo = _repo(tmp_path)
    db = tmp_path / "x.db"
    assert _build(repo, db)["revision.dirty"] == "0"
    with (repo / "main.c").open("a") as fh:
        fh.write("/* edited */\n")
    subprocess.run(
        [sys.executable, "-m", "clew", "refresh", "--repo-root", str(repo), "--output", str(db)],
        check=True,
        capture_output=True,
        timeout=600,
    )
    meta = dict(sqlite3.connect(db).execute("SELECT key, value FROM build_meta"))
    assert meta.get("fast.pending") == "1", "the fast tier must have run for this to test it"
    assert meta["revision.dirty"] == "1"
