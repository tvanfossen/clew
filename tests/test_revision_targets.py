# SPDX-License-Identifier: MIT
"""`target: <repo>@<rev>` serves that revision (clew#71 part B, 2.5).

docs/proposals/71-shared-host.md (owner-approved 2026-11-30). A revision is a `--shared` clone of
the registered repository, checked out detached at the commit, under the state directory. It is
not a `git worktree`, which would write into the developer's own `.git`. It becomes an ordinary
Target, so the first-build path, `answering` and `db_status` work unchanged. Revisions are
deduplicated by commit and evicted by count and age.

@brief Tests for revision targets.
@version 1
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from clew.gitenv import git_argv, git_env


def _git(repo: Path, *args: str) -> str:
    """@brief git in the fixture. @return stdout."""
    return subprocess.run(
        git_argv(*args), cwd=repo, env=git_env(), capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str, str]:
    """@brief A repository with two commits. @return (root, first sha, second sha)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.c").write_text("int one(void) { return 1; }\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    first = _git(repo, "rev-parse", "HEAD")
    (repo / "a.c").write_text("int one(void) { return 1; }\nint two(void) { return 2; }\n")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "two")
    return repo, first, _git(repo, "rev-parse", "HEAD")


def test_split_revision_peels_only_a_trailing_rev() -> None:
    """@brief `path@rev` splits; a path with no `@`, or an empty rev, does not."""
    from clew.mcp_server.revisions import split_revision

    assert split_revision("/srv/repo@abc123") == ("/srv/repo", "abc123")
    assert split_revision("/srv/repo") == ("/srv/repo", None)
    assert split_revision("/srv/repo@") == ("/srv/repo@", None)


def test_a_revision_is_a_shared_clone_at_that_commit(tmp_path: Path) -> None:
    """@brief The target's tree holds the first commit's file, and the base repository gained no
    worktree entry.
    """
    from clew.mcp_server.revisions import revision_target
    from clew.mcp_server.state import TargetRegistry

    repo, first, _ = _repo(tmp_path)
    registry = TargetRegistry(tmp_path / "state")
    base = registry.register(repo)
    target = revision_target(base, first[:8], registry.home)
    tree = Path(target.repo_path)
    assert _git(tree, "rev-parse", "HEAD") == first
    assert "two" not in (tree / "a.c").read_text()
    assert not (repo / ".git" / "worktrees").exists()


def test_the_same_commit_is_one_target_however_it_is_named(tmp_path: Path) -> None:
    """@brief A branch name, a short sha and a full sha of one commit share one tree and one index."""
    from clew.mcp_server.revisions import revision_target
    from clew.mcp_server.state import TargetRegistry

    repo, _, second = _repo(tmp_path)
    registry = TargetRegistry(tmp_path / "state")
    base = registry.register(repo)
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    names = {
        revision_target(base, rev, registry.home).db_path for rev in (branch, second[:7], second)
    }
    assert len(names) == 1


def test_an_unknown_revision_is_refused_by_name(tmp_path: Path) -> None:
    """@brief No such commit: a refusal naming the revision and the repository."""
    from clew.mcp_server.revisions import revision_target
    from clew.mcp_server.state import TargetRegistry

    repo, _, _ = _repo(tmp_path)
    registry = TargetRegistry(tmp_path / "state")
    base = registry.register(repo)
    with pytest.raises(RuntimeError, match="no-such-rev"):
        revision_target(base, "no-such-rev", registry.home)


def test_eviction_keeps_the_newest_n(tmp_path: Path) -> None:
    """@brief With keep=1, materialising a second revision removes the first's tree."""
    from clew.mcp_server.revisions import revision_target
    from clew.mcp_server.state import TargetRegistry

    repo, first, second = _repo(tmp_path)
    registry = TargetRegistry(tmp_path / "state")
    base = registry.register(repo)
    old = Path(revision_target(base, first, registry.home, keep=1).repo_path)
    new = Path(revision_target(base, second, registry.home, keep=1).repo_path)
    assert new.is_dir() and not old.exists()


def test_the_server_resolves_a_revision_target(tmp_path: Path) -> None:
    """@brief `resolve_target("<repo>@<rev>")` through the server: the base by its usual rules,
    then the revision; an unknown revision is refused by name.
    """
    from clew.mcp_server import state as st
    from clew.mcp_server.server import build_server

    repo, first, _ = _repo(tmp_path)
    registry = st.TargetRegistry(tmp_path / "state")
    registry.register(repo)
    _mcp, srv = build_server(registry)
    target = srv.resolve_target(f"{repo}@{first[:8]}")
    assert _git(Path(target.repo_path), "rev-parse", "HEAD") == first
    with pytest.raises(RuntimeError, match="no-such-rev"):
        srv.resolve_target(f"{repo}@no-such-rev")


def test_an_index_built_on_a_revision_answers_from_that_commit(tmp_path: Path) -> None:
    """@brief Part A meets part B: the revision target's index, built by the real pipeline, stamps
    the asked commit (not the repository's HEAD), clean, so its replies name what they answer from.
    """
    from clew.cli import _build_argparser, _run_pipeline
    from clew.mcp_server.revisions import revision_target
    from clew.mcp_server.state import TargetRegistry
    from clew.mcp_server.tools_query import revision_of

    repo, first, second = _repo(tmp_path)
    registry = TargetRegistry(tmp_path / "state")
    target = revision_target(registry.register(repo), first, registry.home)
    _run_pipeline(
        _build_argparser().parse_args(["--output", target.db_path, "--repo-root", target.repo_path])
    )
    assert revision_of(target.db_path) == {"commit": first, "dirty": False}
    assert first != second
