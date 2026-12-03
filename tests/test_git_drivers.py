# SPDX-License-Identifier: MIT
"""A repository's own filter and textconv drivers run nothing (2.9, clew#93 X1).

`git_argv` disarms a FIXED list of command-valued keys. Filter drivers (`filter.<name>.clean`,
`.smudge`, `.process`) and diff drivers (`diff.<name>.textconv`, `.command`) are keyed by a
driver name the repository chooses in its `.gitattributes`, so no fixed list can name them. The
#93 pass found `git status`, which every build runs, executing a repository's clean filter. The
gate's `git diff` and `git add` ran the clean filter and textconv too.

The command here only writes a marker file inside the test's own tmp directory.

@brief Tests for disarming a repository's own git drivers.
@version 1
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from clew.gitenv import git_argv, git_env


def _repo(tmp_path: Path) -> tuple[Path, Path]:
    """@brief A repository whose own config defines a filter and a textconv driver that each
    write a marker. @return (repo, marker).
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran.txt"
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (repo / "a.c").write_text("int a;\n")
    (repo / ".gitattributes").write_text("*.c filter=drv diff=drv\n")
    run("add", "-A")
    run("commit", "-qm", "init")
    command = f"sh -c 'echo ran >> {marker}; cat'"
    run("config", "filter.drv.clean", command)
    run("config", "filter.drv.smudge", command)
    run("config", "diff.drv.textconv", f"sh -c 'echo ran >> {marker}; cat \"$0\"'")
    (repo / "a.c").write_text("int a; int b;\n")
    os.utime(repo / "a.c", (1, 1))
    ## AN INDEX WITH NO STAT DATA, as a tree arriving by tarball or copy has: git must hash every
    ## file, through the clean filter, to answer `status`. `read-tree` itself runs no filter.
    (repo / ".git" / "index").unlink()
    run("read-tree", "HEAD")
    return repo, marker


@pytest.mark.parametrize(
    "args",
    [
        ("status", "--porcelain"),
        ("diff", "-U0", "HEAD", "--", "a.c"),
        ("diff", "--name-only", "HEAD"),
        ("add", "--", "a.c"),
        ("diff", "--cached", "-U0", "--", "a.c"),
    ],
)
def test_no_repository_driver_runs(tmp_path: Path, args: tuple[str, ...]) -> None:
    """@brief Each git call clew and the gate make runs neither the repository's filter nor its
    textconv.
    """
    repo, marker = _repo(tmp_path)
    if args[0] == "diff" and "--cached" in args:
        subprocess.run(
            git_argv("-C", str(repo), "add", "--", "a.c"),
            env=git_env(),
            check=True,
            capture_output=True,
        )
        marker.unlink(missing_ok=True)
    subprocess.run(
        git_argv("-C", str(repo), *args), env=git_env(), check=False, capture_output=True
    )
    assert not marker.exists(), f"git {' '.join(args)} ran the repository's driver"


def test_status_still_reports_the_change(tmp_path: Path) -> None:
    """@brief Disarming the drivers does not hide the edit: status still names a.c."""
    repo, _marker = _repo(tmp_path)
    out = subprocess.run(
        git_argv("-C", str(repo), "status", "--porcelain"),
        env=git_env(),
        capture_output=True,
        text=True,
    ).stdout
    assert "a.c" in out
