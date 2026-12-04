# SPDX-License-Identifier: MIT
"""Concurrent registry writes in one process (found on 2.6.0's main CI run, py3.10).

`TargetRegistry.save` staged `targets.json` through `targets.json.<pid>.tmp`. Two THREADS of one
process (the shared daemon's background first builds) share a PID, so one renamed the other's
staging file away and the second rename raised FileNotFoundError: a first build reported failed
(tests/test_background_indexing.py::test_concurrent_absent_indexes_do_not_run_their_builds_at_once,
run 46903109721). And `register` loaded, modified and saved with no lock, so two threads could
each add their target and one entry was lost.

@brief Tests for thread-safe registry writes.
@version 1
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path


def test_threads_registering_at_once_neither_fail_nor_lose_an_entry(
    tmp_path: Path, monkeypatch
) -> None:  # noqa: ANN001
    """@brief Eight threads register eight repositories at once, with each rename delayed so the
    writes overlap: no thread raises, and all eight targets are registered.
    """
    from clew.mcp_server import state as st

    real_replace = os.replace

    def slow_replace(src, dst):  # noqa: ANN001, ANN202
        time.sleep(0.02)
        return real_replace(src, dst)

    monkeypatch.setattr(st.os, "replace", slow_replace)
    registry = st.TargetRegistry(tmp_path / "state")
    repos = []
    for i in range(8):
        repo = tmp_path / f"r{i}"
        repo.mkdir()
        repos.append(repo)
    barrier = threading.Barrier(len(repos))
    errors: list[BaseException] = []

    def register(repo: Path) -> None:
        barrier.wait()
        try:
            registry.register(repo)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=register, args=(r,)) for r in repos]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert {Path(t.repo_path).name for t in registry.targets()} == {r.name for r in repos}
