# SPDX-License-Identifier: MIT
"""Resolving a target never blocks the server's event loop (2.9, clew#93 H3/I6).

`_auto_refresh` called `resolve_target` synchronously inside the coroutine, and resolving
`repo@rev` runs `git clone` and `git checkout` (600 s bound each). Every session on a shared
daemon froze for the length of one checkout: the #93 pass measured a 1.12 s stall during a
1.4 s checkout. The resolve now runs in a worker thread, with the request's context (the grant
and the project) carried into it.

@brief Tests for resolving off the event loop.
@version 1
"""

from __future__ import annotations

import time
from pathlib import Path

import anyio
import pytest


@pytest.mark.anyio
async def test_a_slow_resolve_does_not_stall_the_loop(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """@brief While a resolve takes 0.6 s, a ticker on the same loop never waits more than 0.25 s,
    and the resolve sees the request's grant.
    """
    from clew.mcp_server import state as st
    from clew.mcp_server.server import REQUEST_GRANT, build_server

    _mcp, server = build_server(st.TargetRegistry(tmp_path / "state"))
    seen = {}

    def slow_resolve(target, sub_index=None):  # noqa: ANN001, ANN202
        seen["grant"] = REQUEST_GRANT.get()
        time.sleep(0.6)
        raise RuntimeError("no such target")

    monkeypatch.setattr(server, "resolve_target", slow_resolve)
    gaps: list[float] = []

    async def ticker() -> None:
        last = time.monotonic()
        for _ in range(12):
            await anyio.sleep(0.05)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    reset = REQUEST_GRANT.set("the-grant")
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(ticker)
            tg.start_soon(server._auto_refresh, "repo@abc123")
    finally:
        REQUEST_GRANT.reset(reset)
    assert max(gaps) < 0.25, gaps
    assert seen["grant"] == "the-grant"
