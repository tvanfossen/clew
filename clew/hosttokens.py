# SPDX-License-Identifier: MIT
"""The shared host's tokens: who may query which repositories (clew#71 part C, 2.5).

docs/proposals/71-shared-host.md (owner Q/A 2026-11-30 and 2026-12-01):

- `<state>/host/tokens.json`, 0600, holds per LABEL the SHA-256 of a token and the host
  repositories it may query. The token itself is printed once, by `clew host token add`, and never
  stored, so a leaked file cannot be replayed.
- A file readable by group or others is REFUSED, not used: a token file that has been widened is
  treated as compromised.
- A grant allows `dossier` and `search` on its repositories only (the daemon's gate enforces the
  methods, `server.resolve_target` the repositories).

@brief Issue, revoke and check host tokens.
@version 1
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from .hostrepos import _NAME, host_repos, host_root
from .mcp_server.state import logger

TOKENS_FILE = "tokens.json"


## @brief What one token may do.
## @version 1
@dataclass(frozen=True)
class Grant:
    """@brief A token's label and repositories."""

    label: str
    repos: tuple[str, ...]


## @brief The token file's path.
## @param home The clew state root.
## @return Path.
## @version 1
## @utility
def tokens_path(home: Path | None = None) -> Path:
    """@brief Token file path. @return Path."""
    return host_root(home) / TOKENS_FILE


## @brief The SHA-256 a token is stored as.
## @param token The token.
## @return Hex digest.
## @version 1
## @utility
def digest(token: str) -> str:
    """@brief Hash a token. @return Hex."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


## @brief Read the token file, refusing one that others can read.
## @param home The clew state root.
## @return {label: {"sha256", "repos"}}; empty when there is no file.
## v2: parsed once per (mtime, size) (2.9, #93 H9 c)
## @version 2
## @req REQ-DDB-MCP-001
def load(home: Path | None = None) -> dict[str, dict]:
    """@brief Load tokens. @return Mapping."""
    path = tokens_path(home)
    if not path.exists():
        return {}
    info = path.stat()
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise PermissionError(
            f"{path} is mode {mode:o}; a host token file must be 0600. Refusing every host token "
            "until it is fixed (chmod 600) and its tokens reissued."
        )
    ## 2.9 (#93 H9 c): parsed once per (mtime, size), so a flood of bad tokens is not a flood of
    ## reads and parses. The mode check above still runs every call; an add or revoke changes the
    ## mtime and is read at once.
    key = (str(path), info.st_mtime_ns, info.st_size)
    if _CACHE.get("key") != key:
        _CACHE["key"], _CACHE["data"] = key, json.loads(path.read_text(encoding="utf-8"))
    return dict(_CACHE["data"])


_CACHE: dict[str, object] = {}


## @brief Write the token file atomically, 0600.
## @param data The tokens.
## @param home The clew state root.
## @return None.
## @version 1
## @utility
def _save(data: dict[str, dict], home: Path | None) -> None:
    """@brief Save tokens. @return None."""
    path = tokens_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".tmp")
    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
    os.chmod(staging, 0o600)
    os.replace(staging, path)


## @brief Issue a token for a label and its repositories.
## @param label Who it is for.
## @param repos Host repository names it may query.
## @param home The clew state root.
## @return The token, the only time it exists outside the client.
## @version 1
## @req REQ-DDB-MCP-001
def issue(label: str, repos: list[str], home: Path | None = None) -> str:
    """REFUSED BY NAME: an unusable label, a label already issued (revoke it first), no
    repositories, or a repository this host does not keep.

    @brief Issue a token.
    @return Token.
    """
    if not _NAME.match(label):
        raise ValueError(f"Label {label!r} is not usable: letters, digits, '.', '_', '-' only.")
    data = load(home)
    if label in data:
        raise ValueError(f"A token labelled {label!r} exists; revoke it first.")
    known = host_repos(home)
    unknown = [r for r in repos if r not in known]
    if not repos or unknown:
        raise ValueError(
            f"Name at least one host repository; unknown: {', '.join(unknown) or '(none named)'}. "
            f"Known: {', '.join(known) or 'none'}."
        )
    token = secrets.token_urlsafe(32)
    data[label] = {"sha256": digest(token), "repos": sorted(set(repos))}
    _save(data, home)
    logger.info("host token %s issued for %s", label, ", ".join(sorted(set(repos))))
    return token


## @brief Revoke a label's token.
## @param label The label.
## @param home The clew state root.
## @return True when it existed.
## @version 1
## @req REQ-DDB-MCP-001
def revoke(label: str, home: Path | None = None) -> bool:
    """@brief Revoke a token. @return Whether it existed."""
    data = load(home)
    if data.pop(label, None) is None:
        return False
    _save(data, home)
    logger.info("host token %s revoked", label)
    return True


## @brief The grant a presented token carries.
## @param token The bearer token presented.
## @param home The clew state root.
## @return The Grant, or None for no match.
## @version 1
## @req REQ-DDB-MCP-001
def grant_for(token: str, home: Path | None = None) -> Grant | None:
    """EVERY ENTRY IS COMPARED, constant-time, so timing does not reveal which label came close.

    @brief Match a token.
    @return Grant or None.
    """
    presented = digest(token)
    found: Grant | None = None
    for label, entry in sorted(load(home).items()):
        if secrets.compare_digest(presented, str(entry.get("sha256", ""))):
            found = Grant(label, tuple(entry.get("repos", ())))
    return found
