# SPDX-License-Identifier: MIT
"""Revision targets: `target: <repo>@<rev>` serves the index of that commit (clew#71 part B, 2.5).

docs/proposals/71-shared-host.md (owner-approved 2026-11-30). Several users, or one user's several
agents, ask about one repository at different commits. Each commit becomes an ordinary Target:

- A SHARED CLONE, NOT A WORKTREE. The tree is `git clone --shared --no-checkout` of the registered
  repository, checked out detached at the commit, under `<state>/revisions/<repo slug>/<sha>`.
  `git worktree add` would write into the developer's own `.git`; a shared clone touches nothing
  there, shares its objects, and keeps a `.git`, so the revision stamp (part A) and git-based
  scoping work as for any checkout.
- ONE COMMIT, ONE TARGET. A branch, a tag, a short or full sha all resolve to the full commit
  first, so every session asking for that commit shares one tree and one index.
- AN ORDINARY TARGET from there: registered like any repository, so the first-build path,
  `answering` and `db_status` need no change.
- EVICTED BY COUNT AND AGE, when a new revision is materialised: the `keep` most recently used per
  repository stay (default 5), and none older than `max_age_days` (default 14), through the
  registry's own containment-checked removal.

UNTRUSTED INPUT: a revision comes from an MCP caller. One starting with `-` is refused (git would
read it as an option), and the resolved commit must be 40 hex characters before it names a path
or reaches another git command.

@brief Materialise and evict per-commit revision targets.
@version 1
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from ..gitenv import GIT_TIMEOUT_SECONDS, git_argv, git_env
from .state import Target, TargetRegistry, logger

## How many revisions of one repository stay materialised, and for how long unused.
DEFAULT_KEEP = 5
DEFAULT_MAX_AGE_DAYS = 14.0
## A checkout of a large tree takes longer than a metadata git call.
_CHECKOUT_TIMEOUT_SECONDS = 600
_SHA = re.compile(r"^[0-9a-f]{40}$")


## @brief Split `path@rev` into its repository and revision.
## @param target The caller's target string.
## @return (repository part, revision) or (target, None) when it names no revision.
## @version 1
## @utility
def split_revision(target: str) -> tuple[str, str | None]:
    """The LAST `@` splits, and only with something after it: `repo@` is a path, not a revision.

    @brief Split a revision target.
    @return Pair.
    """
    repo, sep, rev = target.rpartition("@")
    if not sep or not repo or not rev:
        return target, None
    return repo, rev


## @brief Run one git command in a directory.
## @param cwd The directory.
## @param args git arguments.
## @param timeout Seconds.
## @return (return code, stdout, stderr).
## @version 1
## @utility
def _git(cwd: Path, *args: str, timeout: float = GIT_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    """@brief Bounded, disarmed git. @return Triple."""
    try:
        done = subprocess.run(
            git_argv(*args),
            cwd=cwd,
            env=git_env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"git {args[0]} timed out after {timeout}s"
    return done.returncode, done.stdout.strip(), done.stderr.strip()


## @brief Whether any ref of the repository reaches a commit (2.9, #93 H5).
## @param repo The repository.
## @param sha A full commit sha.
## @return True when a branch, remote branch or tag contains it.
## @version 1
## @utility
def reachable(repo: Path, sha: str) -> bool:
    """A FORCE-PUSHED-AWAY COMMIT STAYS IN THE OBJECT STORE until gc, and `rev-parse` resolves
    it; a host must not serve it to a token holder. `for-each-ref --contains` asks git which refs
    reach it, running nothing.

    @brief Reachability.
    @return Reached.
    """
    code, out, _ = _git(repo, "for-each-ref", "--contains", sha, "--count=1", "--format=%(refname)")
    return code == 0 and bool(out.strip())


## @brief The full commit a revision names in a repository.
## @param repo The repository.
## @param rev A branch, tag or (short) sha.
## @return The 40-character commit.
## @version 1
## @req REQ-DDB-MCP-001
def resolve_commit(repo: Path, rev: str) -> str:
    """@brief Resolve a revision, refusing by name. @return Sha."""
    if rev.startswith("-") or any(c.isspace() or ord(c) < 32 for c in rev):
        raise RuntimeError(f"Revision {rev!r} is not a revision name; refusing it.")
    code, out, _ = _git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    if code != 0 or not _SHA.match(out):
        raise RuntimeError(
            f"Unknown revision {rev!r} in {repo}: no commit by that name. Name a branch, a tag or "
            "a commit the repository holds (fetch it first if it is new)."
        )
    return out


## @brief The Target of one commit of a registered repository, materialised if needed.
## @param base The registered repository's Target.
## @param rev The revision the caller named.
## @param home The clew state root.
## @param keep How many revisions of this repository to keep materialised.
## @param max_age_days Evict a revision unused for longer than this.
## @return The revision's Target (registered, its tree checked out).
## @version 1
## @req REQ-DDB-MCP-001
def revision_target(
    base: Target,
    rev: str,
    home: Path,
    keep: int = DEFAULT_KEEP,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
) -> Target:
    """@brief Resolve and materialise a revision. @return Target."""
    repo = Path(base.repo_path)
    commit = resolve_commit(repo, rev)
    root = Path(home) / "revisions" / base.slug
    tree = root / commit
    if not tree.is_dir():
        _materialise(repo, commit, root, tree)
    os.utime(tree)
    registry = TargetRegistry(home)
    target = registry.register(tree)
    _evict(root, registry, keep, max_age_days, current=tree)
    return target


## @brief Clone and check out one commit, atomically.
## @param repo The source repository.
## @param commit The 40-character commit.
## @param root The repository's revisions directory.
## @param tree The final tree path.
## @return None.
## @version 1
## @utility
def _materialise(repo: Path, commit: str, root: Path, tree: Path) -> None:
    """TWO SESSIONS MAY ASK FOR ONE NEW COMMIT AT ONCE: each clones into its own temporary directory
    and renames it into place; the loser of the rename discards its copy and uses the winner's.

    @brief Materialise a revision.
    @return None.
    """
    root.mkdir(parents=True, exist_ok=True)
    staging = root / f".{commit}.{os.getpid()}.{time.monotonic_ns()}"
    try:
        code, _, err = _git(
            root,
            "clone",
            "--quiet",
            "--shared",
            "--no-checkout",
            str(repo),
            str(staging),
            timeout=_CHECKOUT_TIMEOUT_SECONDS,
        )
        if code == 0:
            code, _, err = _git(
                staging,
                "checkout",
                "--quiet",
                "--detach",
                commit,
                timeout=_CHECKOUT_TIMEOUT_SECONDS,
            )
        if code != 0:
            raise RuntimeError(f"Could not materialise {commit} of {repo}: {err}")
        try:
            staging.rename(tree)
        except OSError:
            if not tree.is_dir():
                raise
            logger.info(
                "revision %s of %s: materialised concurrently; using that one", commit, repo
            )
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    logger.info("revision %s of %s materialised at %s", commit, repo, tree)


## @brief Remove revisions beyond the newest `keep`, or unused past `max_age_days`.
## @param root The repository's revisions directory.
## @param registry The target registry.
## @param keep How many to keep.
## @param max_age_days The age limit.
## @param current The revision just used, never evicted.
## @return None.
## @version 1
## @utility
def _evict(
    root: Path, registry: TargetRegistry, keep: int, max_age_days: float, current: Path
) -> None:
    """THROUGH THE REGISTRY, whose removal is containment-checked, for the index; the tree is
    removed only when it resolves inside `root`.

    @brief Evict revisions.
    @return None.
    """
    trees = sorted(
        (p for p in root.iterdir() if p.is_dir() and _SHA.match(p.name)),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    cutoff = time.time() - max_age_days * 86400
    for index, tree in enumerate(trees):
        if tree == current or (index < keep and tree.stat().st_mtime >= cutoff):
            continue
        registry.drop(str(tree.resolve()))
        if root.resolve() in tree.resolve().parents:
            shutil.rmtree(tree, ignore_errors=True)
            logger.info(
                "revision %s evicted (keep %d, max age %.0f days)", tree.name, keep, max_age_days
            )
