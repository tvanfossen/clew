# SPDX-License-Identifier: MIT
"""The shared daemon: one clew MCP server per machine, stateless HTTP on loopback (2.3).

Owner Q/A 2026-11-27: one daemon per machine per clew version, reached by a thin stdio proxy per
session. These tests run a REAL daemon on a real loopback port and speak MCP to it over HTTP:
the token gates every request, each request answers for the project it names, a second daemon
leaves the first to serve, and an idle daemon exits.

@brief Tests for clew.mcp_server.daemon.
@version 1
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import anyio
import pytest

pytest.importorskip("mcp", reason="the MCP SDK is a REQUIRED dependency")

from clew.mcp_server import state as st
from clew.mcp_server.daemon import PROJECT_HEADER, daemon_dir, read_info, run_daemon
from clew.mcp_server.server import build_server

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


def _post(port: int, body: dict, token: str | None, project: str | None = None, pv: str = ""):
    """@brief One JSON-RPC POST to the daemon. @return (status, parsed body or None)."""
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if project is not None:
        headers[PROJECT_HEADER] = project
    if pv:
        headers["MCP-Protocol-Version"] = pv
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp", data=json.dumps(body).encode(), headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        return exc.code, None


async def _running(home: Path, timeout: float = 10.0):
    """@brief Wait for the daemon to publish itself. @return DaemonInfo."""
    with anyio.fail_after(timeout):
        while (info := read_info(daemon_dir(home))) is None:
            await anyio.sleep(0.05)
    return info


def _registered(tmp_path: Path, rich_db: Path, name: str) -> tuple[st.TargetRegistry, Path]:
    """@brief A registry holding one built index. @return (registry, repo)."""
    registry = st.TargetRegistry(tmp_path / "state")
    repo = tmp_path / name
    repo.mkdir()
    target = registry.register(repo)
    Path(target.db_path).write_bytes(rich_db.read_bytes())
    return registry, repo


@pytest.mark.anyio
async def test_the_daemon_answers_a_tokened_request_for_its_project(
    tmp_path: Path, rich_db: Path
) -> None:
    """@brief No token: 401. With it, a tool call naming no target answers for the header's project."""
    registry, repo = _registered(tmp_path, rich_db, "alpha")
    mcp, state = build_server(registry)
    home = tmp_path / "state"
    async with anyio.create_task_group() as tg:
        tg.start_soon(run_daemon, mcp, state, 0, home, 60.0)
        info = await _running(home)
        status, _ = await anyio.to_thread.run_sync(_post, info.port, INIT, None)
        assert status == 401
        status, init = await anyio.to_thread.run_sync(_post, info.port, INIT, info.token)
        assert status == 200 and "result" in init, init
        pv = init["result"]["protocolVersion"]
        call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "dossier", "arguments": {"subject": "sensor_poll"}},
        }
        status, reply = await anyio.to_thread.run_sync(
            lambda: _post(info.port, call, info.token, str(repo), pv)
        )
        assert status == 200 and "result" in reply, reply
        text = reply["result"]["content"][0]["text"]
        assert str(repo) in text, text[:300]
        tg.cancel_scope.cancel()


@pytest.mark.anyio
async def test_a_second_daemon_leaves_the_first_to_serve(tmp_path: Path, rich_db: Path) -> None:
    """@brief The lock holder serves; a racing second daemon returns at once."""
    registry, _repo = _registered(tmp_path, rich_db, "alpha")
    home = tmp_path / "state"
    async with anyio.create_task_group() as tg:
        tg.start_soon(run_daemon, *build_server(registry), 0, home, 60.0)
        first = await _running(home)
        started = time.monotonic()
        with anyio.fail_after(5):
            await run_daemon(*build_server(registry), 0, home, 60.0)
        assert time.monotonic() - started < 5
        assert read_info(daemon_dir(home)) == first, "the second daemon must not republish"
        tg.cancel_scope.cancel()


@pytest.mark.anyio
async def test_an_idle_daemon_exits_and_removes_its_description(
    tmp_path: Path, rich_db: Path
) -> None:
    """@brief With no request for the idle lifetime the daemon ends and daemon.json is gone."""
    registry, _repo = _registered(tmp_path, rich_db, "alpha")
    home = tmp_path / "state"
    with anyio.fail_after(15):
        async with anyio.create_task_group() as tg:
            tg.start_soon(run_daemon, *build_server(registry), 0, home, 1.0)
            await _running(home)
    assert read_info(daemon_dir(home)) is None
