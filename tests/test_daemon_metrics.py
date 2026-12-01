# SPDX-License-Identifier: MIT
"""The shared daemon counts its own use (clew#89, 2.5, owner-approved 2026-11-30).

docs/proposals/89-daemon-metrics.md: per minute, per project and tool, the request count, total and
maximum latency, reply bytes and errors; per target, refresh count and CPU-seconds. Stored 0600
beside daemon.json, pruned past 7 days, never any request text. Read back by
`index(action='metrics')` and `clew host metrics`; a window with no requests reports no data,
never zeros.

@brief Tests for the daemon's self-metrics.
@version 1
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from clew.mcp_server.metrics import Metrics

T0 = 1_800_000_000.0  # a fixed epoch second, so buckets are deterministic


def test_calls_are_counted_per_project_and_tool(tmp_path: Path) -> None:
    """@brief Two projects, two tools: separate counts, bytes, latency, errors."""
    m = Metrics(tmp_path)
    m.record_call("/a", "dossier", 0.010, 1200, error=False, now=T0)
    m.record_call("/a", "dossier", 0.030, 800, error=True, now=T0 + 1)
    m.record_call("/b", "search", 0.005, 300, error=False, now=T0 + 2)
    w = m.window(since=T0 - 60, now=T0 + 60)
    a = w["calls"][("/a", "dossier")]
    assert (a["count"], a["errors"], a["bytes"]) == (2, 1, 2000)
    assert abs(a["total_ms"] - 40.0) < 0.01 and abs(a["max_ms"] - 30.0) < 0.01
    assert w["calls"][("/b", "search")]["count"] == 1


def test_refresh_cpu_is_recorded_per_target(tmp_path: Path) -> None:
    """@brief Two refreshes of one target sum their CPU-seconds."""
    m = Metrics(tmp_path)
    m.record_refresh("/a", 1.5, now=T0)
    m.record_refresh("/a", 0.5, now=T0 + 61)
    r = m.window(since=T0 - 60, now=T0 + 120)["refreshes"]["/a"]
    assert r["count"] == 2 and abs(r["cpu_s"] - 2.0) < 1e-9


def test_buckets_past_seven_days_are_pruned(tmp_path: Path) -> None:
    """@brief A bucket 8 days old is gone after the next write."""
    m = Metrics(tmp_path)
    m.record_call("/a", "dossier", 0.01, 10, error=False, now=T0)
    m.record_call("/a", "dossier", 0.01, 10, error=False, now=T0 + 8 * 86400)
    ## Pruned to nothing: the window is absent (None), the same as one that never held data.
    assert m.window(since=T0 - 60, now=T0 + 60) is None


def test_the_file_is_private_and_holds_no_request_text(tmp_path: Path) -> None:
    """@brief 0600, and nothing but counts, sizes, times and names."""
    m = Metrics(tmp_path)
    m.record_call("/a", "dossier", 0.01, 10, error=False, now=T0)
    path = tmp_path / "metrics.sqlite"
    ## WAL (the measured fix for a per-commit fsync) adds -wal and -shm beside it: private too.
    for each in (path, *path.parent.glob("metrics.sqlite-*")):
        assert stat.S_IMODE(os.stat(each).st_mode) == 0o600, each
        assert b"sensor_poll" not in each.read_bytes()


def test_an_empty_window_reports_no_data_not_zeros(tmp_path: Path) -> None:
    """@brief Absent, never zero-filled: `None` for a window with nothing in it."""
    m = Metrics(tmp_path)
    assert m.window(since=T0, now=T0 + 60) is None


def test_a_wrapped_tool_call_is_counted_and_read_back(tmp_path: Path) -> None:
    """@brief The server's tool wrapper records one call (project, tool, bytes, error) and
    `index(action='metrics')`'s reader returns it; outside the daemon nothing is kept.
    """
    from types import SimpleNamespace

    import anyio
    import pytest

    from clew.mcp_server import server as srv_mod

    def dossier(subject: str, target: str | None = None) -> dict:
        return {"subject": subject, "body": "x" * 100}

    def failing(subject: str, target: str | None = None) -> dict:
        raise RuntimeError("no such symbol")

    async def before(target, sub_index):  # noqa: ANN001, ANN202
        return None

    assert "not the shared daemon" in srv_mod.read_metrics()["note"]
    srv_mod.METRICS = Metrics(tmp_path)
    try:
        ok = srv_mod._answering_with_refresh(dossier, before)
        bad = srv_mod._answering_with_refresh(failing, before)
        ctx = SimpleNamespace(session=None)
        anyio.run(lambda: ok(subject="sensor_poll", target="/repo", ctx=ctx))
        with pytest.raises(Exception):
            anyio.run(lambda: bad(subject="x", target="/repo", ctx=ctx))
        reply = srv_mod.read_metrics()
        rows = {r["tool"]: r for r in reply["calls"]}
        assert rows["dossier"]["count"] == 1 and rows["dossier"]["bytes"] > 100
        assert rows["dossier"]["project"] == "/repo" and rows["failing"]["errors"] == 1
        assert b"sensor_poll" not in (tmp_path / "metrics.sqlite").read_bytes()
    finally:
        srv_mod.METRICS = None


def test_clew_host_metrics_prints_the_daemon_figures(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """@brief `clew host metrics` reads the daemon's file for this version, and with no file it says
    no daemon kept metrics rather than printing zeros.
    """
    import io
    import json
    import time

    from clew.host_command import host_main
    from clew.mcp_server.daemon import daemon_dir

    monkeypatch.setenv("CLEW_STATE_HOME", str(tmp_path))
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    assert host_main(["metrics"]) == 0
    assert "No shared daemon" in json.loads(out.getvalue())["note"]
    directory = daemon_dir()
    directory.mkdir(parents=True)
    Metrics(directory).record_call("/a", "search", 0.002, 50, error=False, now=time.time())
    out.truncate(0)
    out.seek(0)
    assert host_main(["metrics", "--since", "1"]) == 0
    reply = json.loads(out.getvalue())
    assert reply["window_hours"] == 1 and reply["calls"][0]["tool"] == "search"
    assert host_main(["metrics", "--since", "0"]) == 2


@pytest.mark.anyio
async def test_the_index_tool_is_counted_and_serves_the_metrics(tmp_path: Path) -> None:
    """@brief `index(action='metrics')` through the real tool: the reply carries the window, and the
    index call itself is counted as tool `index`.
    """
    from clew.mcp_server import server as srv_mod
    from clew.mcp_server import state as st

    srv_mod.METRICS = Metrics(tmp_path)
    try:
        _mcp, state = srv_mod.build_server(st.TargetRegistry(tmp_path / "state"))
        served = await state.index(None, action="metrics")
        assert served["action"] == "metrics" and "not the shared daemon" not in str(served)
        reply = srv_mod.read_metrics()
        assert reply["window_hours"] == 24
        assert {r["tool"] for r in reply["calls"]} == {"index"}
    finally:
        srv_mod.METRICS = None
