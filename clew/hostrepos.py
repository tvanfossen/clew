# SPDX-License-Identifier: MIT
"""The shared host's repositories: `clew host add` and `clew host fetch` (clew#71 part D, 2.5).

docs/proposals/71-shared-host.md (owner-approved 2026-11-30). A host serves repositories it keeps
itself, not a developer's checkout:

- `add <remote>` clones the remote under `<state>/host/<name>` and registers it as a target.
- `fetch [name]` brings each (or one) current: `git fetch`, then a detached checkout of the
  remote's default branch, then a full build of that commit's index when the commit moved or no
  index exists yet. CI or a cron calls it; clew runs no webhook listener.
- Older commits are built on demand by `target: <repo>@<rev>` (part B). `fetch` runs part B's
  eviction for the repository too, so the rules hold even on a host nobody queries.

UNTRUSTED INPUT, EVEN FROM AN OPERATOR: a remote or name starting with `-` would reach git as an
option and is refused. A name is restricted to `[A-Za-z0-9._-]` because it names a directory.
Every git call goes through git_argv/git_env, which disarm command-valued config, `ext::` among
them.

@brief Add and fetch the shared host's repositories.
@version 1
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .gitenv import GIT_COMMAND_VALUED_KEYS, git_env, git_network_argv
from .mcp_server.revisions import (
    _CHECKOUT_TIMEOUT_SECONDS,
    DEFAULT_KEEP,
    DEFAULT_MAX_AGE_DAYS,
    _evict,
    _git,
)
from .mcp_server.state import Target, TargetRegistry, logger, state_home

## The directory under the state root that holds the host's own clones.
HOST_DIR = "host"
## No leading dot: staging directories are dot-named, and a name is a directory under the host root.
_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")


## @brief Run one network git command (clone, fetch) with the operator's ssh and credentials.
## @param cwd The directory.
## @param args git arguments.
## @return (return code, stdout, stderr).
## @version 1
## @utility
def _network_git(cwd: Path, *args: str) -> tuple[int, str, str]:
    """@brief Bounded network git. @return Triple."""
    try:
        done = subprocess.run(
            git_network_argv(*args),
            cwd=cwd,
            env=git_env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=_CHECKOUT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"git {args[0]} timed out after {_CHECKOUT_TIMEOUT_SECONDS}s"
    return done.returncode, done.stdout.strip(), done.stderr.strip()


## @brief The command-valued keys a clone's own config sets, includes followed.
## @param clone The clone.
## @return The keys, lower-cased as git reports them; empty when none.
## @version 1
## @utility
def local_command_keys(clone: Path) -> list[str]:
    """THE CHECK THAT MAKES THE NETWORK ARGV SAFE: `git_network_argv` leaves `NETWORK_KEYS` to
    config, so a clone's own config must not set them, or any other command-valued key. An include
    is followed (`--includes`) so a planted include cannot hide one.

    @brief Find command-valued keys in a clone's local config.
    @return Keys.
    """
    _code, out, _ = _git(clone, "config", "--local", "--includes", "--name-only", "--list")
    wanted = {key.lower() for key in GIT_COMMAND_VALUED_KEYS}
    return sorted({line.strip().lower() for line in out.splitlines()} & wanted)


## @brief The host directory, created, under a state root created private (2.9.1).
## @param home The clew state root; None for the per-user one.
## @return The host directory.
## @version 1
## @utility
def prepared_host_root(home: Path | None = None) -> Path:
    """@brief Host directory, private root. @return Path."""
    from .mcp_server.state import private_state_root, state_home

    private_state_root(home if home is not None else state_home(), home is None)
    root = host_root(home)
    root.mkdir(parents=True, exist_ok=True)
    return root


## @brief The directory holding the host's clones.
## @param home The clew state root; None for the per-user one.
## @return Path (not created).
## @version 1
## @utility
def host_root(home: Path | None = None) -> Path:
    """ABSOLUTE: git runs with this as its working directory, so a relative root would place a
    staging path relative to itself.

    @brief Host clone root.
    @return Path.
    """
    return ((home if home is not None else state_home()) / HOST_DIR).resolve()


## @brief The name a remote is kept under: its last path part without `.git`.
## @param remote The remote URL or path.
## @return The name.
## @version 1
## @utility
def name_for(remote: str) -> str:
    """@brief Default repository name. @return Name."""
    tail = remote.rstrip("/").replace(":", "/").rsplit("/", 1)[-1]
    return tail[:-4] if tail.endswith(".git") else tail


## @brief Clone a remote onto the host and register it.
## @param remote The remote to clone.
## @param name The name to keep it under; None derives it from the remote.
## @param home The clew state root.
## @return The registered Target.
## v2: the state root is created private where it is born (2.9.1)
## @version 2
## @req REQ-DDB-MCP-001
def add_repo(remote: str, name: str | None = None, home: Path | None = None) -> Target:
    """REFUSED BY NAME: an option-shaped remote, an unusable name, a name already taken.

    @brief Add a host repository.
    @return Target.
    """
    chosen = name or name_for(remote)
    if remote.startswith("-"):
        raise ValueError(f"Remote {remote!r} is not a remote; refusing it.")
    if not _NAME.match(chosen):
        raise ValueError(f"Name {chosen!r} is not usable: letters, digits, '.', '_', '-' only.")
    root = prepared_host_root(home)
    dest = root / chosen
    if dest.exists():
        raise ValueError(f"A host repository named {chosen!r} already exists at {dest}.")
    ## git runs in the host directory, so a local path typed relative to the caller is made absolute
    ## first; a URL is not a directory here and passes unchanged.
    if Path(remote).is_dir():
        remote = str(Path(remote).resolve())
    staging = root / f".{chosen}.adding"
    shutil.rmtree(staging, ignore_errors=True)
    code, _, err = _network_git(root, "clone", "--quiet", "--", remote, str(staging))
    if code != 0:
        shutil.rmtree(staging, ignore_errors=True)
        raise RuntimeError(f"Could not clone {remote}: {err}")
    staging.rename(dest)
    logger.info("host repository %s added from %s at %s", chosen, remote, dest)
    return TargetRegistry(home).register(dest)


## @brief The host's repositories, by name.
## @param home The clew state root.
## @return {name: clone path}, sorted.
## @version 1
## @utility
def host_repos(home: Path | None = None) -> dict[str, Path]:
    """@brief List host clones. @return Mapping."""
    root = host_root(home)
    if not root.is_dir():
        return {}
    ## A CLONE ROOT ONLY. git run in any other directory climbs to the enclosing checkout.
    return {
        p.name: p for p in sorted(root.iterdir()) if _NAME.match(p.name) and (p / ".git").is_dir()
    }


## @brief Bring host repositories current and build each moved commit's index.
## @param name One repository, or None for every one.
## @param home The clew state root.
## @param build The index build to run: (repo path, db path) -> None. Injected for tests.
## @return One row per repository: name, before, after, built, or an error.
## @version 1
## @req REQ-DDB-MCP-001
def fetch_repos(name: str | None, home: Path | None, build: Any) -> list[dict[str, Any]]:
    """ONE REPOSITORY'S FAILURE IS ITS ROW, NOT THE RUN'S: a cron fetching ten repositories
    should not leave nine stale because one remote was unreachable.

    @brief Fetch host repositories.
    @return Rows.
    """
    repos = host_repos(home)
    if name is not None and name not in repos:
        raise ValueError(f"No host repository named {name!r}. Known: {', '.join(repos) or 'none'}.")
    chosen = {name: repos[name]} if name is not None else repos
    registry = TargetRegistry(home)
    return [_fetch_one(n, path, registry, build) for n, path in chosen.items()]


## @brief Fetch, check out the remote default branch, build if it moved.
## @param name The repository's name.
## @param path Its clone.
## @param registry The target registry.
## @param build The index build.
## @return Its row.
## @version 1
## @utility
def _fetch_one(name: str, path: Path, registry: TargetRegistry, build: Any) -> dict[str, Any]:
    """@brief Fetch one repository. @return Row."""
    before = _git(path, "rev-parse", "HEAD")[1]
    planted = local_command_keys(path)
    if planted:
        refusal = f"refused: its own config sets {', '.join(planted)}, which would run a command"
        logger.warning("host fetch of %s %s", name, refusal)
        return {"name": name, "before": before, "error": refusal}
    code, _, err = _network_git(path, "fetch", "--quiet", "--prune", "origin")
    if code == 0:
        _git(path, "remote", "set-head", "origin", "--auto")
        code, after, err = _git(path, "rev-parse", "--verify", "--quiet", "origin/HEAD^{commit}")
    if code == 0:
        code, _, err = _git(
            path, "checkout", "--quiet", "--detach", after, timeout=_CHECKOUT_TIMEOUT_SECONDS
        )
    if code != 0:
        logger.warning("host fetch of %s failed: %s", name, err)
        return {"name": name, "before": before, "error": err or f"git exited {code}"}
    target = registry.register(path)
    built = after != before or not Path(target.db_path).exists()
    if built:
        build(path, Path(target.db_path))
    revisions = Path(registry.home) / "revisions" / target.slug
    if revisions.is_dir():
        _evict(revisions, registry, DEFAULT_KEEP, DEFAULT_MAX_AGE_DAYS, current=path)
    logger.info("host fetch of %s: %s -> %s (built: %s)", name, before, after, built)
    return {"name": name, "before": before, "after": after, "built": built}
