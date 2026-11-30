# SPDX-License-Identifier: MIT
"""Thread lifecycle for Rust and Win32 (clew#82, 2.4, owner-approved 2026-11-29).

2.1 resolved C++, pthreads and Python. Rust's `h.join()` was never seen (tree-sitter-rust names a
member call's receiver `value`), and nothing ended a Win32 handle: mbedtls's one Win32 thread
(`_beginthread(TimerProc, 0, NULL)`, programs/test/benchmark.c:430) read `unknown`. Owner rulings:
a discarded Rust JoinHandle is `detached` (dropping one detaches the thread), and so is a Win32
handle closed with no wait. docs/proposals/82-thread-lifecycle-rust-win32.md.

@brief Tests for Rust and Win32 thread lifecycle.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

## EACH SPAWN HAS ITS OWN ENTRY: `threads` is UNIQUE(name, entry, kind), so spawns sharing one
## entry collapse into one row (the documented first-wins collapse, as in test_thread_lifecycle).
RUST = """use std::thread;

fn w1() {}
fn w2() {}
fn w3() {}
fn w4() {}
fn w5() {}

fn run() {
    let h = thread::spawn(w1);
    h.join().unwrap();
    thread::spawn(w2);
    let _ = std::thread::spawn(w3);
    let kept = thread::spawn(w4);
    thread::scope(|s| {
        s.spawn(w5);
    });
}
"""

WIN32 = """#include <windows.h>
#include <process.h>

static DWORD WINAPI waited(LPVOID p) { return 0; }
static DWORD WINAPI closed(LPVOID p) { return 0; }
static void timer(void *p) {}
static unsigned __stdcall pooled(void *p) { return 0; }

void run(void) {
    HANDLE a = CreateThread(NULL, 0, waited, NULL, 0, NULL);
    WaitForSingleObject(a, INFINITE);
    CloseHandle(a);
    HANDLE b = CreateThread(NULL, 0, closed, NULL, 0, NULL);
    CloseHandle(b);
    _beginthread(timer, 0, NULL);
    HANDLE hs[2];
    hs[0] = (HANDLE)_beginthreadex(NULL, 0, pooled, NULL, 0, NULL);
    WaitForMultipleObjects(2, hs, TRUE, INFINITE);
}
"""


def _threads(tmp_path: Path) -> dict[tuple[str, int], tuple[str | None, int | None]]:
    """@brief Build a real index of both fixtures. @return {(file, spawn line): (state, line)}."""
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "w.c").write_text(WIN32)
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    rows = sqlite3.connect(db).execute(
        "SELECT p.name, t.spawn_line, t.lifecycle, t.lifecycle_line FROM threads t "
        "JOIN path p ON p.rowid = t.spawn_path_rowid"
    )
    return {(Path(f).name, int(line)): (life, at) for f, line, life, at in rows}


def _rust_walk() -> dict[int, tuple[str | None, int | None]]:
    """@brief The spawn walk over the Rust fixture, as test_rust_ast does: a Rust file enters a
    real index only through rustdoc on a Cargo crate. @return {spawn line: (state, line)}.
    """
    import tempfile

    from clew.harvest import _ast_parse_one_file
    from clew.threads import _walk_spawn_sites, load_thread_patterns, patterns_by_name

    path = Path(tempfile.mkdtemp()) / "r.rs"
    path.write_text(RUST, encoding="utf-8")
    tree, src = _ast_parse_one_file("r.rs", path, {})
    sites = _walk_spawn_sites(tree, src, patterns_by_name(load_thread_patterns(None)))
    return {int(site[5]): (site[8], site[9]) for site in sites}


def test_rust_spawns_record_how_they_end() -> None:
    """@brief join on the handle, a dropped handle, a kept but unjoined one, a scoped spawn."""
    threads = _rust_walk()
    assert threads[10] == ("joined", 11), "h.join()"
    assert threads[12] == ("detached", 12), "handle dropped: detached"
    assert threads[13] == ("detached", 13), "let _ = ...: dropped"
    assert threads[14] == ("unknown", None), "kept, never joined here"
    assert threads[16] == ("joined", 17), "thread::scope joins at its end"


def test_win32_spawns_record_how_they_end(tmp_path: Path) -> None:
    """@brief WaitFor* joins (a close beside it does not detach), a close alone detaches,
    _beginthread detaches, WaitForMultipleObjects joins the array.
    """
    threads = _threads(tmp_path)
    assert threads[("w.c", 10)] == ("joined", 11), "WaitForSingleObject"
    assert threads[("w.c", 13)] == ("detached", 14), "CloseHandle with no wait"
    assert threads[("w.c", 15)] == ("detached", 15), "_beginthread closes its own handle"
    assert threads[("w.c", 17)] == ("joined", 18), "WaitForMultipleObjects on the array"


def test_a_lambda_spawns_chained_detach_does_not_end_a_member_handle() -> None:
    """@brief Found measuring #82 on entropic (external_bridge.cpp): `ct->thread = std::thread(...)`
    is joined at 850, while a different thread, `std::thread([this, task_id]() {...}).detach()`,
    ends at 1222. Cutting a handle at its FIRST `[` (for `hs[0]`) reduced that lambda spawn's
    receiver to `thread`, the member's last name, and the member read detached. Only a trailing
    subscript names an array element.
    """
    from clew.threadlife import handle_name

    assert handle_name("hs[0]") == "hs"
    assert handle_name("workers[i]->thread") == "thread"
    assert handle_name("std::thread([this, task_id]() { run(); })") != "thread"
