# #82 Thread lifecycle for Rust and Win32

status: approved (owner Q/A 2026-11-29)
milestone: v2.4.0

## Problem
2.1 (`clew/threadlife.py`) reads how a thread ends from the spawning file's syntax, for C++
(`.join()` / `.detach()`, `std::jthread`), pthreads and Python. Two kinds spawn threads but
are never resolved:
- **Rust**: `thread::spawn` / `std::thread::spawn` are spawn patterns, but `h.join()` is never
  seen. `_ended` reads a member call's receiver from `argument` (C++) or `object` (Python), and
  tree-sitter-rust names it `value`. Rust's semantics also differ: dropping a `JoinHandle`
  DETACHES the thread (std docs), and `thread::scope` joins every thread spawned in it.
- **Win32**: `_beginthread`, `_beginthreadex` and `CreateThread` are spawn patterns, but nothing
  ends a Win32 handle. mbedtls's one Win32 thread (`programs/test/benchmark.c:430`,
  `_beginthread(TimerProc, 0, NULL)`) is `unknown`.

Local corpus: sassafras-class has 2 Rust spawns (`portal/tests/health.rs:17`,
`signup.rs:237`), both with the handle discarded; mbedtls has 1 Win32 spawn. Small, so fixtures
carry the specification.

## Change (`clew/threadlife.py`)
- **Rust receivers**: `_ended` also reads `value`, so `h.join()` ends handle `h`.
- **Rust, a discarded handle is detached**: a spawn whose result is not kept (an expression
  statement, or `let _ = ...`) drops its `JoinHandle`, which detaches the thread. The line is
  the spawn's.
- **Rust scoped threads are joined**: a spawn on the scope argument inside `thread::scope(|s|
  ...)` (`s.spawn(...)`) is `joined` at the scope's closing line. `s.spawn` becomes a spawn
  pattern only inside a `thread::scope` closure.
- **Win32 joins**: `WaitForSingleObject(h, ...)` and `WaitForSingleObjectEx` end `h` as
  `joined`. `WaitForMultipleObjects(n, hs, ...)` ends the array `hs`, matched by name like
  any handle.
- **Win32 detach**: `CloseHandle(h)` with no wait on `h` in the file is `detached` (the thread
  runs on, unwaited). A wait and a close is the ordinary join idiom, so it reads as `joined`.
  This is an exception to 2.1's "detach and join reads detached" rule, and it applies only to
  CloseHandle, which is not a detach call.
- **`_beginthread` is detached**: its handle closes itself when the thread exits, so it cannot
  be waited on reliably (Microsoft's documentation says to use `_beginthreadex` for that). The
  line is the spawn's.

The thread stage version moves (payloads change). No column or table changes.

## Not changed
- Joins from another file stay `unknown`, as in 2.1.
- No async runtimes (tokio tasks are not OS threads).

## Tests (RED first)
Rust fixtures:
- `let h = thread::spawn(f); h.join()` → joined
- `thread::spawn(f);` → detached
- `let _ = thread::spawn(f);` → detached
- `thread::scope(|s| { s.spawn(f); })` → joined
- `let h = thread::spawn(f);` with no join → unknown

Win32 fixtures:
- `CreateThread` + `WaitForSingleObject` (+ `CloseHandle`) → joined
- `CreateThread` + `CloseHandle` only → detached
- `_beginthread(...)` → detached
- `_beginthreadex` + `WaitForMultipleObjects` on an array → joined

## Measurement
mbedtls (1 Win32: unknown → detached), sassafras-class (2 Rust), and the existing thread counts
on entropic and self unchanged.

## Decisions (owner Q/A 2026-11-29)
1. **A discarded Rust `JoinHandle` reads `detached`**, at the spawn's line.
2. **Win32 `CloseHandle` with no wait reads `detached`.**
