# SPDX-License-Identifier: MIT
"""The thin stdio proxy each session runs in front of the shared daemon (2.3).

Owner Q/A 2026-11-27: a THIN stdio proxy per session, because the client documents no ordering
between a plugin's SessionStart hook and its MCP connection and a failed first HTTP connection
needs a manual reconnect. The proxy holds no index, no watcher and no builds: it imports nothing
from `clew` (so it does not load the pipeline), starts the daemon when none answers, and relays
each JSON-RPC line to it with the session's project.

@brief Tests for clew_proxy.
@version 1
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("mcp", reason="the MCP SDK is a REQUIRED dependency")

import clew_proxy
from clew.mcp_server import state as st
from clew.mcp_server.daemon import daemon_dir, read_info

ROOT = Path(__file__).resolve().parents[1]
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
CALL = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {"name": "dossier", "arguments": {"subject": "sensor_poll"}},
}


def test_the_proxy_loads_nothing_from_clew() -> None:
    """@brief A session proxy must not import the pipeline (measured: +63 MB for `import clew`)."""
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import clew_proxy, sys; print(sorted(m for m in sys.modules if m == 'clew' or m.startswith('clew.')))",
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
        check=True,
    )
    assert out.stdout.strip() == "[]", out.stdout


@pytest.mark.parametrize(
    "env",
    [{}, {"XDG_STATE_HOME": "/tmp/x"}, {"CLEW_STATE_HOME": "/tmp/y"}],
)
def test_the_proxy_finds_the_daemon_where_the_server_puts_it(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief One state root, computed twice (the proxy cannot import it), always equal."""
    for key in ("XDG_STATE_HOME", "CLEW_STATE_HOME"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert clew_proxy.state_home() == st.state_home()
    assert clew_proxy.daemon_dir() == daemon_dir()


def _session(tmp_path: Path, rich_db: Path) -> tuple[dict[str, str], Path, Path]:
    """@brief A state home with one built index, and a proxy environment. @return (env, home, repo)."""
    home = tmp_path / "state"
    registry = st.TargetRegistry(home)
    repo = tmp_path / "alpha"
    repo.mkdir()
    target = registry.register(repo)
    Path(target.db_path).write_bytes(rich_db.read_bytes())
    env = dict(
        os.environ,
        CLEW_STATE_HOME=str(home),
        CLAUDE_PROJECT_DIR=str(repo),
        CLEW_DAEMON_IDLE_SECONDS="3",
        CLEW_REFRESH_INTERVAL="0",
        PYTHONPATH=str(ROOT),
    )
    return env, home, repo


def _exchange(proc: subprocess.Popen, message: dict, timeout: float = 120.0) -> dict:
    """A DEADLINE ON THE READ (2.9): a proxy that never answers once hung the whole gate for over
    an hour, with no output to say where. It now fails here, with the proxy's stderr.

    @brief Write one line, read one line. @return The parsed reply.
    """
    import select

    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()
    ready, _, _ = select.select([proc.stdout], [], [], timeout)
    if not ready:
        proc.kill()
        pytest.fail(f"no reply from the proxy within {timeout} s; stderr: {proc.stderr.read()}")
    line = proc.stdout.readline()
    assert line, proc.stderr.read() if proc.poll() is not None else "no reply"
    return json.loads(line)


def _wait_gone(home: Path, timeout: float = 20.0) -> None:
    """@brief Wait for the idle daemon to exit and unpublish itself."""
    deadline = time.monotonic() + timeout
    while read_info(daemon_dir(home)) is not None and time.monotonic() < deadline:
        time.sleep(0.2)
    assert read_info(daemon_dir(home)) is None, "the daemon did not idle out"


def test_the_proxy_starts_a_daemon_relays_and_restarts_it_after_an_idle_exit(
    tmp_path: Path, rich_db: Path
) -> None:
    """@brief First request starts the daemon; replies answer for the session's project; a daemon
    that idled out is started again by the next request, which still answers.
    """
    env, home, repo = _session(tmp_path, rich_db)
    proc = subprocess.Popen(
        [sys.executable, "-m", "clew_proxy"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=ROOT,
    )
    try:
        init = _exchange(proc, INIT)
        assert "result" in init, init
        first = read_info(daemon_dir(home))
        assert first is not None, "the proxy did not start a daemon"
        reply = _exchange(proc, CALL)
        assert str(repo) in reply["result"]["content"][0]["text"]
        _wait_gone(home)
        again = _exchange(proc, {**CALL, "id": 3})
        assert str(repo) in again["result"]["content"][0]["text"], again
        second = read_info(daemon_dir(home))
        assert second is not None and second.pid != first.pid
    finally:
        proc.stdin.close()
        proc.wait(timeout=20)
    _wait_gone(home)


def test_the_plugin_runs_the_proxy() -> None:
    """@brief The plugin's MCP entry is the session proxy, at the pinned release."""
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    args = plugin["mcpServers"]["clew"]["args"]
    assert args[-1] == "clew-proxy" and any(a.startswith("clew-trace==") for a in args), args


def test_the_daemon_counts_two_sessions_requests_per_project(tmp_path: Path, rich_db: Path) -> None:
    """@brief clew#89 end to end: two proxies for two projects send 3 and 2 dossier calls through one
    daemon, and `clew host metrics` reports exactly those counts per project.
    """
    env, home, alpha = _session(tmp_path, rich_db)
    beta = tmp_path / "beta"
    beta.mkdir()
    target = st.TargetRegistry(home).register(beta)
    Path(target.db_path).write_bytes(rich_db.read_bytes())
    sent = {str(alpha): 3, str(beta): 2}
    for project, count in sent.items():
        proc = subprocess.Popen(
            [sys.executable, "-m", "clew_proxy"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**env, "CLAUDE_PROJECT_DIR": project},
            cwd=ROOT,
        )
        try:
            assert "result" in _exchange(proc, INIT)
            for n in range(count):
                assert "result" in _exchange(proc, {**CALL, "id": 10 + n})
        finally:
            proc.stdin.close()
            proc.wait(timeout=20)
    printed = subprocess.run(
        [sys.executable, "-m", "clew", "host", "metrics"],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    rows = json.loads(printed.stdout)["calls"]
    counted = {r["project"]: r["count"] for r in rows if r["tool"] == "dossier"}
    assert counted == sent, rows
    _wait_gone(home)


def test_a_daemon_that_cannot_start_still_gets_an_answer(monkeypatch) -> None:  # noqa: ANN001
    """FOUND BY THE 2.9 GATE. `Relay.forward` promises one answer per request, but a
    RuntimeError from `ensure_daemon` (the daemon did not start in time) escaped `_send`, which
    caught only OSError and HTTPError. The worker died with no reply, and a session (or this
    suite, which has no timeout of its own on a read) waited forever. It now gets a JSON-RPC
    error on its id.

    @brief A start failure is answered, not swallowed.
    @return None.
    @version 1
    """
    import io

    import clew_proxy

    def no_daemon() -> tuple[int, str]:
        raise RuntimeError("the clew daemon did not start; see daemon.log")

    monkeypatch.setattr(clew_proxy, "ensure_daemon", no_daemon)
    out = io.StringIO()
    clew_proxy.Relay(None, out).forward(
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/list"})
    )
    reply = json.loads(out.getvalue())
    assert reply["id"] == 7 and "error" in reply
