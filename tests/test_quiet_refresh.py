# SPDX-License-Identifier: MIT
"""Background refresh works the way a language server does: only for the session's own project,
only while the session is in use, from file events rather than a sweep (2.3, owner Q/A 2026-11-27).

FOUND on the owner's machine (2026-11-27): six clew MCP servers, one per Claude Code session.
One of them, a session for the clew repository opened 16 days earlier, was rebuilding a
DIFFERENT repository (sassafras-class, 4,340 files with `extern/`) every few minutes, at 55% CPU
measured over 20 s, because it had answered one query about it on Nov 20. The rule was "every
index this session has used is checked every 15 s and rebuilt when stale, for the life of the
session". The owner's ruling, all five:

1. the background set is the session's OWN project (its default target), watched by OS file
   events; the 15 s stat sweep runs only where a watch could not start;
2. any other target is refreshed when it is queried, and a query's fast refresh gets its one
   pending full build, then is dropped;
3. background work runs only while the session is in use: within `CLEW_IDLE_SECONDS` (default
   600) of the last tool call. An idle session stops its watches; the next query measures
   staleness itself;
4. a burst of file events is debounced into one pass, and background builds run at low CPU
   and disk priority;
5. the server ends when its parent process is gone.

@brief Tests for the quiet background refresh.
@version 1
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import anyio
import pytest

pytest.importorskip("mcp", reason="the MCP SDK is a REQUIRED dependency")

from clew.mcp_server import server as server_module
from clew.mcp_server import state as st
from clew.mcp_server.priority import BACKGROUND_NICE
from clew.mcp_server.server import build_server, idle_window, serve
from test_background_indexing import _RecordingBuild


def _session(tmp_path: Path, rich_db: Path, *names: str):
    """@brief A server whose own project is the first repository. @return (state, targets)."""
    registry = st.TargetRegistry(tmp_path / "state")
    _mcp, state = build_server(registry)
    targets = []
    for name in names:
        repo = tmp_path / name
        repo.mkdir()
        target = registry.register(repo)
        Path(target.db_path).write_bytes(rich_db.read_bytes())
        targets.append(target)
    state.active = targets[0]
    return _mcp, state, targets


@pytest.mark.anyio
async def test_the_background_pass_covers_only_the_session_s_own_project(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief A target queried once is not kept current by the background pass; the own one is."""
    _mcp, state, (own, other) = _session(tmp_path, rich_db, "own", "other")
    state.tools.dossier("sensor_poll", target=other.repo_path)
    state._touched[own.slug] = own
    state._note_call()
    monkeypatch.setattr(state, "_data_stale", lambda _t: True)
    monkeypatch.setattr(state, "_try_fast", lambda _t: True)
    state._pending_full.clear()
    assert await state.refresh_touched() == [own.slug]


@pytest.mark.anyio
async def test_an_idle_session_does_no_background_work(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief Past the idle window nothing is measured or built, not even the own project."""
    _mcp, state, (own,) = _session(tmp_path, rich_db, "own")
    state._touched[own.slug] = own
    state._last_call = time.monotonic() - idle_window({}) - 1
    measured: list[str] = []
    monkeypatch.setattr(state, "_data_stale", lambda t: measured.append(t.slug) or True)
    assert await state.refresh_touched() == []
    assert measured == []


@pytest.mark.anyio
async def test_a_queried_target_gets_its_one_pending_full_build_then_is_dropped(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief A query's fast refresh is followed by one full build in the background, not more."""
    _mcp, state, (_own, other) = _session(tmp_path, rich_db, "own", "other")
    build = _RecordingBuild(rich_db)
    state._run_build = build
    monkeypatch.setattr(state, "_try_fast", lambda _t: True)
    monkeypatch.setattr(state, "_data_stale", lambda t: t.slug == other.slug)
    state.tools.dossier("sensor_poll", target=other.repo_path)
    await state._auto_refresh(other.repo_path)
    monkeypatch.setattr(state, "_data_stale", lambda _t: False)
    monkeypatch.setattr(state, "_derived_pending", lambda t: t.slug == other.slug)
    await state.refresh_touched()
    await state.refresh_touched()
    assert build.built == [None], build.built


@pytest.mark.anyio
async def test_a_watched_project_is_not_swept_on_the_interval(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief With its watch running, no file event means no pass, however short the interval."""
    _mcp, state, (own,) = _session(tmp_path, rich_db, "own")
    state._note_call()
    passes: list[float] = []

    async def _record() -> list[str]:
        passes.append(time.monotonic())
        return []

    monkeypatch.setattr(state, "refresh_touched", _record)
    with anyio.move_on_after(1.5):
        await state.keep_current(0.05)
    assert passes == [], f"{len(passes)} passes with no file event"
    assert state._watcher.watching(own.repo_path) is False, "the watch stops with the loop"


@pytest.mark.anyio
async def test_a_burst_of_file_events_is_one_pass(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief Six events over half a second (a commit's writes) are refreshed once."""
    _mcp, state, _targets = _session(tmp_path, rich_db, "own")
    state._note_call()
    passes: list[float] = []

    async def _record() -> list[str]:
        passes.append(time.monotonic())
        return []

    monkeypatch.setattr(state, "refresh_touched", _record)

    def _burst() -> None:
        for _ in range(6):
            state._on_file_change()
            time.sleep(0.1)

    with anyio.move_on_after(4):
        async with anyio.create_task_group() as tg:
            tg.start_soon(state.keep_current, 60)
            await anyio.sleep(0.3)
            await anyio.to_thread.run_sync(_burst)
            await anyio.sleep(2.5)
            tg.cancel_scope.cancel()
    assert len(passes) == 1, passes


def _priority() -> int:
    """@brief This thread's nice value where the platform has per-thread priority. @return Nice."""
    return os.getpriority(os.PRIO_PROCESS, threading.get_native_id())


@pytest.mark.anyio
async def test_a_background_build_runs_at_low_priority_and_a_query_s_does_not(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Linux, where a thread has its own nice value, the background build's thread is
    lowered and the query's is not; elsewhere both still run.

    @brief Background builds are niced; query-time builds are not.
    """
    _mcp, state, (own,) = _session(tmp_path, rich_db, "own")
    state._note_call()
    seen: list[int] = []

    def _build(_target: st.Target, *_args: object) -> dict[str, object]:
        seen.append(_priority())
        return {"ok": True, "built": True}

    state._run_build = _build
    monkeypatch.setattr(state, "_try_fast", lambda _t: False)
    monkeypatch.setattr(state, "_data_stale", lambda _t: True)
    await state.refresh_touched()
    await state._refresh_stale(own, wait=1)
    assert len(seen) == 2, seen
    if sys.platform.startswith("linux"):
        assert seen[0] >= BACKGROUND_NICE and seen[1] < seen[0], seen


@pytest.mark.anyio
async def test_the_server_ends_when_its_parent_is_gone(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@brief A changed parent pid (the client died, the server was re-parented) ends serving."""
    mcp, state, _targets = _session(tmp_path, rich_db, "own")
    monkeypatch.setattr(server_module, "_PARENT_CHECK_SECONDS", 0.1)
    real = os.getppid()
    calls = {"n": 0}

    def _ppid() -> int:
        calls["n"] += 1
        return real if calls["n"] < 3 else 1

    monkeypatch.setattr(server_module, "_parent_pid", _ppid)
    state._parent = real

    async def _forever(_mcp: object) -> None:
        await anyio.sleep_forever()

    with anyio.fail_after(5):
        await serve(mcp, state, 15, _forever)


def test_the_idle_window_reads_the_environment() -> None:
    """@brief Default 600 s; a number; a malformed value falls back to the default."""
    assert idle_window({}) == server_module.DEFAULT_IDLE_SECONDS == 600
    assert idle_window({server_module.IDLE_ENV: "60"}) == 60
    assert idle_window({server_module.IDLE_ENV: "never"}) == 600


@pytest.mark.anyio
async def test_one_server_answers_each_request_for_its_own_project(
    tmp_path: Path, rich_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE SHARED SERVER (2.3, owner Q/A 2026-11-27: one daemon per machine, a thin proxy per
    session). Each request carries its session's project; the default target of that request is
    that project, and the background set is every project with a call inside the idle window.

    @brief Per-request default target and a per-project background set.
    """
    from clew.mcp_server.server import REQUEST_PROJECT

    registry = st.TargetRegistry(tmp_path / "state")
    _mcp, state = build_server(registry)
    repos = {}
    for name in ("alpha", "beta"):
        repo = tmp_path / name
        repo.mkdir()
        target = registry.register(repo)
        Path(target.db_path).write_bytes(rich_db.read_bytes())
        repos[name] = (str(repo), target)
    for name, (repo, target) in repos.items():
        token = REQUEST_PROJECT.set(repo)
        try:
            state._note_call()
            assert state._current_active().slug == target.slug, name
            assert state.tools.dossier("sensor_poll").get("target") == repo, name
        finally:
            REQUEST_PROJECT.reset(token)
    assert state.active is None, "no request project: the process default, unset here"
    monkeypatch.setattr(state, "_data_stale", lambda _t: True)
    monkeypatch.setattr(state, "_try_fast", lambda _t: True)
    assert sorted(await state.refresh_touched()) == sorted(t.slug for _r, t in repos.values())
    state._project_calls[repos["alpha"][0]] -= idle_window({}) + 1
    assert await state.refresh_touched() == [repos["beta"][1].slug], "alpha went idle"
