# SPDX-License-Identifier: MIT
"""Host tokens: who may query which repositories (clew#71 part C, 2.5).

docs/proposals/71-shared-host.md (owner Q/A 2026-11-30, 2026-12-01):
- the token file is 0600 and keeps SHA-256 hashes, never tokens;
- a widened file is refused;
- a token allows `dossier` and `search` only, on its repositories;
- any other repository is refused as unknown, so the refusal reveals nothing.

@brief Tests for host tokens, the gate's method allow-list, and the target ACL.
@version 1
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import anyio
import pytest

from clew.gitenv import git_argv, git_env


def _git(repo: Path, *args: str) -> str:
    """@brief git in the fixture. @return stdout."""
    return subprocess.run(
        git_argv(*args), cwd=repo, env=git_env(), capture_output=True, text=True, check=True
    ).stdout.strip()


def _host(tmp_path: Path, names: tuple[str, ...] = ("alpha", "beta")) -> Path:
    """@brief A state home whose host keeps one clone per name. @return The home."""
    from clew.hostrepos import add_repo

    home = tmp_path / "state"
    for name in names:
        up = tmp_path / "up" / name
        up.mkdir(parents=True)
        (up / "a.c").write_text("int one(void) { return 1; }\n")
        _git(up, "init", "-q")
        _git(up, "add", "-A")
        _git(up, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
        add_repo(str(up), home=home)
    return home


def test_a_token_is_stored_only_as_its_hash_in_a_private_file(tmp_path: Path) -> None:
    """@brief The printed token is nowhere in the file; the file is 0600; the grant matches."""
    from clew.hosttokens import grant_for, issue, tokens_path

    home = _host(tmp_path)
    token = issue("ci", ["alpha"], home)
    path = tokens_path(home)
    assert token not in path.read_text()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    grant = grant_for(token, home)
    assert grant is not None and grant.label == "ci" and grant.repos == ("alpha",)
    assert grant_for(token + "x", home) is None


def test_issue_refuses_unknown_repositories_and_reused_labels(tmp_path: Path) -> None:
    """@brief Unknown repository, no repository, a label already issued: refused by name."""
    from clew.hosttokens import issue

    home = _host(tmp_path)
    with pytest.raises(ValueError, match="gamma"):
        issue("ci", ["gamma"], home)
    with pytest.raises(ValueError):
        issue("ci", [], home)
    issue("ci", ["alpha"], home)
    with pytest.raises(ValueError, match="exists"):
        issue("ci", ["beta"], home)


def test_a_revoked_token_stops_matching(tmp_path: Path) -> None:
    """@brief revoke removes the label; its token no longer grants anything."""
    from clew.hosttokens import grant_for, issue, revoke

    home = _host(tmp_path)
    token = issue("ci", ["alpha"], home)
    assert revoke("ci", home) and not revoke("ci", home)
    assert grant_for(token, home) is None


def test_a_widened_token_file_is_refused(tmp_path: Path) -> None:
    """@brief Group- or world-readable: every host token is refused, by a PermissionError naming it."""
    from clew.hosttokens import grant_for, issue, tokens_path

    home = _host(tmp_path)
    token = issue("ci", ["alpha"], home)
    os.chmod(tokens_path(home), 0o644)
    with pytest.raises(PermissionError, match="0600"):
        grant_for(token, home)


def _call(
    gate, body: dict | list | bytes, auth: bytes, method: str = "POST", server: tuple | None = None
) -> tuple[int, bytes, list]:  # noqa: ANN001
    """@brief One ASGI request through the gate. @return (status, body, what reached MCP)."""
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    sent: list = []
    reached: list = []

    async def receive() -> dict:
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    class Manager:
        async def handle_request(self, scope, receive, send):  # noqa: ANN001, ANN201
            reached.append(await receive())
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

    gate.manager = Manager()
    scope = {
        "type": "http",
        "path": "/mcp",
        "method": method,
        "headers": [(b"authorization", auth)],
        ## 2.9 (#93 H8): the listener the request arrived on, when a test names one.
        **({"server": server} if server is not None else {}),
    }
    anyio.run(gate, scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return (
        status,
        b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"),
        reached,
    )


def _tool(name: str) -> dict:
    """@brief A tools/call message. @return It."""
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }


def test_a_host_token_reaches_only_dossier_and_search(tmp_path: Path) -> None:
    """@brief Through the gate with a host token: dossier, search, initialize, tools/list pass and the
    body reaches MCP intact. index, resources, prompts, a batch, a GET, and an unknown token are
    stopped before MCP. The local token is unrestricted.
    """
    from clew.hosttokens import grant_for, issue
    from clew.mcp_server.daemon import Gate

    home = _host(tmp_path)
    token = issue("ci", ["alpha"], home)
    gate = Gate(None, "local", grants=lambda t: grant_for(t, home))
    host = f"Bearer {token}".encode()
    for ok in (
        _tool("dossier"),
        _tool("search"),
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
    ):
        status, _, reached = _call(gate, ok, host)
        assert status == 200 and json.loads(reached[0]["body"]) == ok
    refused = (
        _tool("index"),
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "resources/read",
            "params": {"uri": "clew://wiki/x/llms.txt"},
        },
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "prompts/get",
            "params": {"name": "propose_declaration"},
        },
        [_tool("dossier")],
        b"not json",
    )
    for bad in refused:
        status, _, reached = _call(gate, bad, host)
        assert status >= 400 and not reached, bad
    assert _call(gate, _tool("dossier"), host, method="GET")[0] >= 400
    assert _call(gate, _tool("dossier"), b"Bearer nope")[0] == 401
    assert _call(gate, _tool("index"), b"Bearer local")[0] == 200


def test_a_grant_resolves_only_its_repositories_and_refuses_the_rest_as_unknown(
    tmp_path: Path,
) -> None:
    """@brief With a grant for alpha: `alpha` and `alpha@<rev>` resolve to the host clone; `beta` (on
    the host, not granted), `nowhere` (not on the host), a local path and no target at all are each
    refused with ONE message shape that names only the granted repositories.
    """
    from clew.hostrepos import host_repos
    from clew.hosttokens import Grant
    from clew.mcp_server import state as st
    from clew.mcp_server.server import REQUEST_GRANT, build_server

    home = _host(tmp_path)
    _mcp, server = build_server(st.TargetRegistry(home))
    clone = host_repos(home)["alpha"]
    reset = REQUEST_GRANT.set(Grant("ci", ("alpha",)))
    try:
        assert Path(server.resolve_target("alpha").repo_path) == clone
        head = _git(clone, "rev-parse", "HEAD")
        assert (
            _git(Path(server.resolve_target(f"alpha@{head[:8]}").repo_path), "rev-parse", "HEAD")
            == head
        )
        messages = set()
        for asked in ("beta", "nowhere", str(host_repos(home)["beta"]), None):
            with pytest.raises(RuntimeError) as refused:
                if asked is None:
                    server._answerable(None)
                else:
                    server.resolve_target(asked)
            ## The caller's own string is echoed back; nothing BEYOND it may name the host.
            text = str(refused.value).replace(repr(asked), "<asked>")
            assert "beta" not in text and str(home) not in text, text
            messages.add(text)
        assert len(messages) == 1, messages
    finally:
        REQUEST_GRANT.reset(reset)


def _post(port: int, auth: str, message: dict) -> tuple[int, dict | None]:
    """@brief One JSON-RPC POST to a host daemon. @return (HTTP status, parsed body or None)."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=json.dumps(message).encode(),
        headers={
            "Authorization": f"Bearer {auth}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            return reply.status, json.loads(reply.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, None


def test_a_host_daemon_serves_a_token_its_repository_and_nothing_else(tmp_path: Path) -> None:
    """@brief End to end: `clew-mcp --daemon --host --port P`, a token for alpha (its index built by
    `clew host fetch`'s builder). dossier on alpha answers; beta is refused as unknown; `index` is
    stopped at the gate (403); a revoked token is refused (401) without a restart.
    """
    import socket
    import sys
    import time

    from clew.host_command import build_index
    from clew.hostrepos import host_repos
    from clew.hosttokens import issue, revoke
    from clew.mcp_server.state import TargetRegistry

    home = _host(tmp_path)
    clone = host_repos(home)["alpha"]
    build_index(clone, Path(TargetRegistry(home).register(clone).db_path))
    token = issue("ci", ["alpha"], home)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = dict(os.environ, CLEW_STATE_HOME=str(home), CLEW_REFRESH_INTERVAL="0")
    env.pop("CLAUDE_PROJECT_DIR", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "clew.mcp_server", "--daemon", "--host", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.2)
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call"}
        status, reply = _post(
            port,
            token,
            {
                **call,
                "params": {"name": "dossier", "arguments": {"subject": "one", "target": "alpha"}},
            },
        )
        assert status == 200 and not reply["result"].get("isError"), reply
        ## #93 H6 (2.9): the reply names the repository, never a path on the host.
        answered = reply["result"]["content"][0]["text"]
        assert str(home) not in answered and '"target": "alpha"' in answered, answered
        status, reply = _post(
            port,
            token,
            {
                **call,
                "params": {"name": "dossier", "arguments": {"subject": "one", "target": "beta"}},
            },
        )
        text = reply["result"]["content"][0]["text"]
        assert reply["result"]["isError"] and "Unknown target 'beta'" in text and "alpha" in text
        assert (
            _post(
                port,
                token,
                {**call, "params": {"name": "index", "arguments": {"action": "targets"}}},
            )[0]
            == 403
        )
        revoke("ci", home)
        assert (
            _post(
                port,
                token,
                {
                    **call,
                    "params": {
                        "name": "dossier",
                        "arguments": {"subject": "one", "target": "alpha"},
                    },
                },
            )[0]
            == 401
        )
    finally:
        proc.terminate()
        proc.wait(timeout=20)


def test_a_grant_refuses_a_sub_index_the_repository_does_not_declare(tmp_path: Path) -> None:
    """#93 H1 (high) and H2 (medium), 2.9. Under a grant, an invented `sub_index` resolved by the
    ordinary rules: without `@rev` it registered a new target and directory before the refusal
    (H2), and with `@rev` it got its own `revisions/<slug>.<name>/` root with its own keep-5, so a
    token holder could make the host check out and build without bound (H1). Now a `sub_index`
    outside the repository's own declared set is refused, by the grant's one message shape,
    before anything is registered, cloned or built.

    @brief An undeclared sub_index is refused under a grant and leaves no state behind.
    """
    from clew.hostrepos import host_repos
    from clew.hosttokens import Grant
    from clew.mcp_server import state as st
    from clew.mcp_server.server import REQUEST_GRANT, build_server

    home = _host(tmp_path)
    registry = st.TargetRegistry(home)
    _mcp, server = build_server(registry)
    head = _git(host_repos(home)["alpha"], "rev-parse", "HEAD")
    before = len(registry.targets())
    reset = REQUEST_GRANT.set(Grant("ci", ("alpha",)))
    try:
        for asked in ("alpha", f"alpha@{head[:8]}"):
            for name in ("pad1", "pad2"):
                with pytest.raises(RuntimeError) as refused:
                    server.resolve_target(asked, name)
                assert str(home) not in str(refused.value)
    finally:
        REQUEST_GRANT.reset(reset)
    assert len(registry.targets()) == before
    assert not (home / "revisions").exists() or not any((home / "revisions").iterdir())


def test_a_grant_refuses_a_commit_no_ref_reaches(tmp_path: Path) -> None:
    """#93 H5 (2.9). `rev-parse --verify <rev>^{commit}` accepts any object the clone holds,
    including a commit force-pushed away upstream that survives until gc, and a 4-hex prefix finds
    one. The reviewer built an index of a scrubbed commit holding a leaked key. Under a grant, a
    revision must now be reachable from one of the clone's refs; anything else is refused by the
    grant's one message.

    @brief An unreachable commit is not served to a token holder; a reachable one is.
    """
    from clew.hostrepos import host_repos
    from clew.hosttokens import Grant
    from clew.mcp_server import state as st
    from clew.mcp_server.server import REQUEST_GRANT, build_server

    home = _host(tmp_path)
    _mcp, server = build_server(st.TargetRegistry(home))
    clone = host_repos(home)["alpha"]
    head = _git(clone, "rev-parse", "HEAD")
    tree = _git(clone, "rev-parse", "HEAD^{tree}")
    ## A commit the clone holds that no ref reaches, as a force-push leaves behind.
    orphan = subprocess.run(
        git_argv("-C", str(clone), "commit-tree", tree, "-p", head, "-m", "scrubbed"),
        env={
            **git_env(),
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@x",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@x",
        },
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    reset = REQUEST_GRANT.set(Grant("ci", ("alpha",)))
    try:
        with pytest.raises(RuntimeError):
            server.resolve_target(f"alpha@{orphan}")
        with pytest.raises(RuntimeError):
            server.resolve_target(f"alpha@{orphan[:8]}")
        assert server.resolve_target(f"alpha@{head[:8]}") is not None
    finally:
        REQUEST_GRANT.reset(reset)


def test_a_grant_reply_names_repositories_not_host_paths(tmp_path: Path) -> None:
    """#93 H6 (2.9; owner Q/A 2026-12-03: names under a grant). Every reply and refusal to a host
    token named the host's absolute paths (the clone, the revision tree, the state root: the
    operator's username and layout). Under a grant they are rewritten: a clone's path becomes
    its name, a revision tree `name@sha`, anything else under the state root `<host>`.

    @brief Host paths become names in what a token holder sees.
    """
    from clew.hostrepos import host_repos
    from clew.mcp_server.server import host_labelled
    from clew.mcp_server.state import target_for

    home = _host(tmp_path)
    clone = host_repos(home)["alpha"]
    slug = target_for(str(clone), home).slug
    sha = "a" * 40
    reply = {
        "target": str(clone),
        "file": f"{clone}/src/a.c",
        "revision_target": str(home / "revisions" / slug / sha),
        "note": f"run index(action='refresh', target='{clone}') in {home}/targets",
    }
    out = host_labelled(reply, home)
    assert out["target"] == "alpha"
    assert out["file"] == "alpha/src/a.c"
    assert out["revision_target"] == f"alpha@{sha}"
    assert str(home) not in json.dumps(out) and "<host>" in out["note"]


def test_the_local_token_works_only_on_the_local_listener_of_a_host_daemon(tmp_path: Path) -> None:
    """#93 H8 (2.9; owner Q/A 2026-12-03: a separate local listener). A `--host` daemon accepted
    its unrestricted local token on the port the reverse proxy forwards, so a leaked local token
    file was a network credential with every tool. A host daemon now has a second loopback
    listener for this machine's sessions; the local token is accepted only there, and the
    forwarded port takes host tokens alone.

    @brief The local token is refused on the host port and accepted on the local one.
    """
    from clew.hosttokens import grant_for, issue
    from clew.mcp_server.daemon import Gate

    home = _host(tmp_path)
    host_token = issue("ci", ["alpha"], home)
    gate = Gate(None, "local", grants=lambda t: grant_for(t, home), local_port=5555)
    host_port = ("127.0.0.1", 8765)
    local_port = ("127.0.0.1", 5555)
    assert _call(gate, _tool("index"), b"Bearer local", server=host_port)[0] == 401
    assert _call(gate, _tool("index"), b"Bearer local", server=local_port)[0] == 200
    assert (
        _call(gate, _tool("dossier"), f"Bearer {host_token}".encode(), server=host_port)[0] == 200
    )


def test_a_host_daemon_publishes_its_local_listener_not_the_host_port(tmp_path: Path) -> None:
    """@brief With `--host --port P`, daemon.json names a port other than P, so this machine's
    proxies never reach the listener the reverse proxy forwards.
    """
    import socket
    import sys
    import time

    from clew.mcp_server.daemon import daemon_dir, read_info

    home = _host(tmp_path)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        host_port = probe.getsockname()[1]
    env = {**os.environ, "CLEW_STATE_HOME": str(home), "CLEW_REFRESH_INTERVAL": "0"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "clew.mcp_server", "--daemon", "--host", "--port", str(host_port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        info = None
        for _ in range(200):
            info = read_info(daemon_dir(home))
            if info is not None:
                break
            time.sleep(0.1)
        assert info is not None, proc.stderr.read() if proc.poll() is not None else "no daemon.json"
        assert info.port != host_port
    finally:
        proc.terminate()
        proc.wait(timeout=20)
