# SPDX-License-Identifier: MIT
"""The shared daemon's own use, counted per minute (clew#89, 2.5).

docs/proposals/89-daemon-metrics.md (owner-approved 2026-11-30). One daemon serves every project on
a machine (2.3) and, on a shared host, many users (#71), so scraping `ps` and transcripts cannot
attribute its load. It records, per minute bucket:

- per project and tool: request count, total and maximum latency, reply bytes, errors;
- per target: refresh count and refresh CPU-seconds (the build thread's own, not the process's).

`metrics.sqlite` beside `daemon.json`, created 0600, pruned past 7 days on write. NO REQUEST TEXT:
the project path, the tool name and numbers are all it holds. Read back as a window; a window with
nothing in it is `None` (absent), never a row of zeros.

@brief Per-minute self-metrics for the shared daemon.
@version 1
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

## How long buckets are kept.
RETENTION_SECONDS = 7 * 86400
FILE_NAME = "metrics.sqlite"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    minute INTEGER NOT NULL, project TEXT NOT NULL, tool TEXT NOT NULL,
    count INTEGER NOT NULL, total_ms REAL NOT NULL, max_ms REAL NOT NULL,
    bytes INTEGER NOT NULL, errors INTEGER NOT NULL,
    PRIMARY KEY (minute, project, tool));
CREATE TABLE IF NOT EXISTS refreshes (
    minute INTEGER NOT NULL, target TEXT NOT NULL, count INTEGER NOT NULL, cpu_s REAL NOT NULL,
    PRIMARY KEY (minute, target));
"""


## @brief The daemon's metrics store.
## @version 1
class Metrics:
    """ONE CONNECTION, ONE LOCK: requests arrive on several threads and a write is a few rows.

    @brief Self-metrics store.
    """

    ## @brief Open (creating 0600) the store in a directory.
    ## @param directory The daemon's directory.
    ## @version 1
    ## @utility
    def __init__(self, directory: Path) -> None:
        path = Path(directory) / FILE_NAME
        if not path.exists():
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        ## MEASURED, NOT TASTE (.claude/tmp/r5/metrics_overhead.py, 2,000 calls with an 8 KB reply):
        ## the default rollback journal fsyncs every commit, 4.1 ms median per request against the
        ## proposal's well-under-1-ms target. WAL with synchronous=NORMAL does not fsync each commit;
        ## a power loss can lose the last commits, which for a usage counter is acceptable.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA)
        self._lock = threading.Lock()
        self._pruned = 0

    ## @brief Count one tool call.
    ## @param project The project the request named.
    ## @param tool The tool.
    ## @param seconds Its latency.
    ## @param size Its reply's bytes.
    ## @param error Whether it failed.
    ## @param now The time (epoch seconds), for tests.
    ## @return None.
    ## @version 1
    ## @req REQ-DDB-MCP-001
    def record_call(
        self,
        project: str,
        tool: str,
        seconds: float,
        size: int,
        error: bool,
        now: float | None = None,
    ) -> None:
        """@brief Count a call. @return None."""
        when = time.time() if now is None else now
        ms = seconds * 1000.0
        with self._lock:
            self._conn.execute(
                "INSERT INTO calls VALUES (?, ?, ?, 1, ?, ?, ?, ?) "
                "ON CONFLICT(minute, project, tool) DO UPDATE SET count = count + 1, "
                "total_ms = total_ms + excluded.total_ms, max_ms = MAX(max_ms, excluded.max_ms), "
                "bytes = bytes + excluded.bytes, errors = errors + excluded.errors",
                (int(when // 60), project, tool, ms, ms, int(size), int(bool(error))),
            )
            self._prune(when)
            self._conn.commit()

    ## @brief Count one refresh and its CPU-seconds.
    ## @param target The target refreshed.
    ## @param cpu_s The build thread's CPU-seconds.
    ## @param now The time, for tests.
    ## @return None.
    ## @version 1
    ## @req REQ-DDB-MCP-001
    def record_refresh(self, target: str, cpu_s: float, now: float | None = None) -> None:
        """@brief Count a refresh. @return None."""
        when = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "INSERT INTO refreshes VALUES (?, ?, 1, ?) ON CONFLICT(minute, target) DO UPDATE "
                "SET count = count + 1, cpu_s = cpu_s + excluded.cpu_s",
                (int(when // 60), target, float(cpu_s)),
            )
            self._prune(when)
            self._conn.commit()

    ## @brief Drop buckets past retention, at most once a minute.
    ## @param now The time.
    ## @return None.
    ## @version 1
    ## @utility
    def _prune(self, now: float) -> None:
        """@brief Prune. @return None."""
        minute = int(now // 60)
        if minute == self._pruned:
            return
        self._pruned = minute
        floor = int((now - RETENTION_SECONDS) // 60)
        for table in ("calls", "refreshes"):
            self._conn.execute(f"DELETE FROM {table} WHERE minute < ?", (floor,))  # noqa: S608

    ## @brief Totals over a window, with the per-minute series.
    ## @param since Window start (epoch seconds).
    ## @param now Window end, for tests.
    ## @return {"calls": {(project, tool): totals}, "refreshes": {target: totals}, "series": [...]},
    ##         or None when the window holds nothing.
    ## @version 1
    ## @req REQ-DDB-MCP-001
    def window(self, since: float, now: float | None = None) -> dict[str, Any] | None:
        """@brief Read a window. @return Mapping or None."""
        end = int((time.time() if now is None else now) // 60)
        start = int(since // 60)
        with self._lock:
            calls = self._conn.execute(
                "SELECT project, tool, SUM(count), SUM(total_ms), MAX(max_ms), SUM(bytes), SUM(errors) "
                "FROM calls WHERE minute BETWEEN ? AND ? GROUP BY project, tool",
                (start, end),
            ).fetchall()
            refreshes = self._conn.execute(
                "SELECT target, SUM(count), SUM(cpu_s) FROM refreshes WHERE minute BETWEEN ? AND ? "
                "GROUP BY target",
                (start, end),
            ).fetchall()
            series = self._conn.execute(
                "SELECT minute, SUM(count), SUM(errors) FROM calls WHERE minute BETWEEN ? AND ? "
                "GROUP BY minute ORDER BY minute",
                (start, end),
            ).fetchall()
        if not calls and not refreshes:
            return None
        return {
            "calls": {
                (p, t): {"count": c, "total_ms": tm, "max_ms": mx, "bytes": b, "errors": e}
                for p, t, c, tm, mx, b, e in calls
            },
            "refreshes": {t: {"count": c, "cpu_s": cpu} for t, c, cpu in refreshes},
            "series": [{"minute": m * 60, "count": c, "errors": e} for m, c, e in series],
        }

    ## @brief The window as a reply: totals per project and tool, per target, and the series.
    ## @param hours How far back.
    ## @param now The time, for tests.
    ## @return The reply; a `note` and no figures when the window holds nothing.
    ## @version 1
    ## @req REQ-DDB-MCP-001
    def report(self, hours: float, now: float | None = None) -> dict[str, Any]:
        """ONE SHAPE FOR `index(action='metrics')` AND `clew host metrics`, so the soak's script
        and an agent read the same figures.

        @brief Report a window.
        @return Reply.
        """
        end = time.time() if now is None else now
        window = self.window(since=end - hours * 3600, now=end)
        if window is None:
            return {
                "window_hours": hours,
                "note": f"No requests and no refreshes in the last {hours:g} hours.",
            }
        return {
            "window_hours": hours,
            "calls": [
                {"project": p, "tool": t, **v} for (p, t), v in sorted(window["calls"].items())
            ],
            "refreshes": [{"target": t, **v} for t, v in sorted(window["refreshes"].items())],
            "series": window["series"],
        }
