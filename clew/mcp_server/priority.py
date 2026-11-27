# SPDX-License-Identifier: MIT
"""Run a background build at low CPU and disk priority, without lowering anything else.

2.3 (owner Q/A 2026-11-27, the quiet background refresh). A build nobody is waiting for should
yield to the work somebody is: the agent's own build, its tests, the editor. On Linux a thread
has its OWN nice value and I/O priority, and a process it starts (doxygen, a compiler) inherits
both, so the build runs on a FRESH thread that lowers only itself and ends with the build.

A POOL THREAD IS NEVER LOWERED: an unprivileged process cannot raise a priority back, so a lowered
worker returned to the pool would slow the next QUERY that lands on it. Where the platform has no
per-thread priority the build runs unchanged and that is logged once.

@brief Low-priority execution for background builds.
@version 1
"""

from __future__ import annotations

import logging
import os
import platform
import sys
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("clew")

## The nice value a background build runs at (0 is normal, 19 the lowest).
BACKGROUND_NICE = 10
## `ioprio_set` by architecture; the best-effort class at its lowest level, for one thread.
_IOPRIO_SYSCALL = {"x86_64": 251, "aarch64": 30, "i686": 289, "armv7l": 314}
_IOPRIO_WHO_PROCESS = 1
_IOPRIO_BEST_EFFORT_LOWEST = (2 << 13) | 7
_logged: set[str] = set()


## @brief Run `fn(*args)` on a fresh thread that has lowered its own priority.
## @param fn The build to run.
## @param args Its arguments.
## @return What `fn` returned; an exception it raised is raised here.
## @version 1
## @req REQ-DDB-MCP-004
def run_low_priority(fn: Callable[..., Any], *args: Any) -> Any:
    """@brief Run at low priority on a thread of its own. @return The result."""
    outcome: dict[str, Any] = {}

    def _body() -> None:
        lower_this_thread()
        try:
            outcome["value"] = fn(*args)
        except BaseException as exc:  # handed back to the caller, unchanged
            outcome["error"] = exc

    worker = threading.Thread(target=_body, name="clew-background-build", daemon=True)
    worker.start()
    worker.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


## @brief Lower the calling thread's CPU and disk priority, where the platform allows it.
## @return None; a refusal is logged once, never raised.
## @version 1
## @utility
def lower_this_thread() -> None:
    """@brief Nice the thread and set its I/O class. @return None."""
    if not sys.platform.startswith("linux"):
        _once("platform", "background builds run at normal priority: no per-thread priority here")
        return
    tid = threading.get_native_id()
    try:
        current = os.getpriority(os.PRIO_PROCESS, tid)
        os.setpriority(os.PRIO_PROCESS, tid, max(current, BACKGROUND_NICE))
    except OSError as exc:
        _once("nice", f"background build priority unchanged: {exc}")
    _lower_io(tid)


## @brief Set one thread's I/O priority to the lowest best-effort level (Linux).
## @param tid The thread id.
## @return None.
## @version 1
## @utility
def _lower_io(tid: int) -> None:
    """@brief ioprio_set through libc. @return None."""
    number = _IOPRIO_SYSCALL.get(platform.machine())
    if number is None:
        _once("ioprio-arch", f"background build I/O priority unchanged on {platform.machine()}")
        return
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        if libc.syscall(number, _IOPRIO_WHO_PROCESS, tid, _IOPRIO_BEST_EFFORT_LOWEST) != 0:
            _once("ioprio", f"background build I/O priority unchanged: errno {ctypes.get_errno()}")
    except OSError as exc:
        _once("ioprio", f"background build I/O priority unchanged: {exc}")


## @brief Log one message per kind, once per process.
## @param kind The kind of refusal.
## @param message What to log.
## @return None.
## @version 1
## @utility
def _once(kind: str, message: str) -> None:
    """@brief Log once. @return None."""
    if kind not in _logged:
        _logged.add(kind)
        logger.info(message)
