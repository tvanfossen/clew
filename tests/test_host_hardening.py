# SPDX-License-Identifier: MIT
"""Three host-daemon hardenings from #93 H9 (2.9; owner Q/A 2026-12-03).

- (b) a host token's `limit`, `max_body_lines` and `max_neighbors` were unbounded, a per-request
  CPU and memory cost a remote client chose; they are clamped at the gate.
- (c) every request with a bad bearer token read and parsed tokens.json before being refused;
  the file is cached by modification time (a token added or revoked still applies at once).
- (d) the unix socket was chmod-ed 0660 just after bind, so it existed briefly at the umask's
  mode; it is bound under a 0117 umask and is 0660 from creation.

@brief Tests for host-daemon hardening.
@version 1
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest


def test_a_host_tokens_size_arguments_are_clamped() -> None:
    """@brief Over-large limit / max_body_lines / max_neighbors come back at their caps; others
    are untouched; a non-tools/call message passes as it was.
    """
    from clew.mcp_server.daemon import HOST_ARGUMENT_CAPS, host_clamped

    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "search",
            "arguments": {
                "text": "x",
                "limit": 10**9,
                "max_body_lines": 10**9,
                "max_neighbors": 10**9,
            },
        },
    }
    out = json.loads(host_clamped(json.dumps(message).encode()))["params"]["arguments"]
    assert out["text"] == "x"
    for key, cap in HOST_ARGUMENT_CAPS.items():
        assert out[key] == cap
    small = dict(message, params={"name": "search", "arguments": {"limit": 5}})
    assert json.loads(host_clamped(json.dumps(small).encode()))["params"]["arguments"]["limit"] == 5
    other = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "tools/list"}).encode()
    assert host_clamped(other) == other


def test_tokens_are_read_once_until_the_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief Two lookups read tokens.json once; after a change, it is read again."""
    from clew import hosttokens

    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    path = hosttokens.tokens_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ci": {"sha256": "0" * 64, "repos": ["alpha"]}}))
    path.chmod(0o600)
    reads = []
    real = Path.read_text

    def counting(self, *a, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
        if self == path:
            reads.append(1)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting)
    hosttokens.grant_for("nope", home)
    hosttokens.grant_for("nope", home)
    assert len(reads) == 1
    path.write_text(json.dumps({"ci": {"sha256": "1" * 64, "repos": ["alpha"]}}))
    path.chmod(0o600)
    os.utime(path, ns=(1, 10**18))
    hosttokens.grant_for("nope", home)
    assert len(reads) == 2


def test_the_unix_socket_is_0660_from_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief With chmod disabled, the bound socket is still 0660: its mode comes from the umask
    it was created under, not a chmod after the fact.
    """
    from clew.mcp_server import daemon

    monkeypatch.setattr(daemon.os, "chmod", lambda *a, **k: None)
    path = str(tmp_path / "s.sock")
    listener = daemon._unix_listener(path)
    try:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o660
    finally:
        listener.close()
