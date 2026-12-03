# SPDX-License-Identifier: MIT
"""Shared helpers for the clew package.

The Rich Progress factory, the module logger, and the one seam that decides
WHERE pipeline output goes. Kept tiny; if more shared state grows, move those
helpers here in their own modules.

@brief Shared helpers for clew submodules.
@version 2
"""

from __future__ import annotations

import io
import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)

logger = logging.getLogger("clew")
console = Console()

## The console pipeline output is rendered to for the duration of ONE call.
##
## A ContextVar rather than a module-level rebind, because a caller silencing its
## own build must not silence anyone else's: a build dispatched to a worker thread
## runs beside a thread that may be writing to the real stdout, and each thread
## carries its own context, so a value set inside the worker is invisible there.
## None means "the process console", which is what a plain CLI build wants.
_render_target: ContextVar[Console | None] = ContextVar("clew_render_target", default=None)


## @brief A path's real path, memoized in the caller's dict when one is given.
## @param path The path.
## @param memo The caller's per-loop memo, or None.
## @return Its real path.
## @version 1
## @utility
def _real(path: str, memo: dict[str, str] | None) -> str:
    """@brief realpath, optionally memoized. @return The real path."""
    if memo is None:
        return os.path.realpath(path)
    found = memo.get(path)
    if found is None:
        found = memo[path] = os.path.realpath(path)
    return found


## @brief A file's real path: its directory's (memoized) real path plus its name, unless it is a symlink.
## @param path The file.
## @param memo The caller's per-loop memo, or None.
## @return Its real path.
## @version 1
## @utility
def _real_file(path: str, memo: dict[str, str] | None) -> str:
    """A SYMLINK IS RESOLVED IN FULL, every time: it is the case the containment check exists for.

    @brief Resolve one file cheaply.
    @return The real path.
    """
    if memo is None or os.path.islink(path):
        return os.path.realpath(path)
    head, name = os.path.split(path)
    return os.path.join(_real(head or ".", memo), name)


## @brief Resolve a path and require it to stay inside the repository.
## @param candidate The path to check — joined or absolute, resolved here.
## @param root The repository root it must stay inside.
## @param setting What named the path, for the warning ("kconfig.root", "config_header").
## @return The resolved path, or None when it escapes the repository.
## @param memo Optional per-loop resolution memo (root and directories), owned by the caller.
## v2 (1.3.4): the same rule on strings, with an optional per-loop memo.
## @version 2
## @req REQ-DDB-PIPE-014
def within_repo(
    candidate: Path, root: Path, *, setting: str, memo: dict[str, str] | None = None
) -> Path | None:
    """RESOLVE FIRST, THEN CONTAIN. The other order does not hold: git tracks symlinks, so a
    repository can ship `README.md -> /proc/self/environ` whose every string looks
    repo-relative, and joining an ABSOLUTE declared entry discards `root` entirely
    (`Path("/repo") / "/etc"` is `/etc`). The 1.1.0 audit found four pipeline stages reading a
    path that had been joined to the root and then only stat'ed — prose ingest, file-level
    docs, `kconfig.root`, `preprocessor.config_header` — each one an arbitrary read whose
    content is then served to a model LABELLED WITH THE IN-REPO PATH, which is the part an
    agent has no way to doubt.

    NON-RAISING, because all four call sites already have a skip-and-warn branch for a path
    that does not exist, and an escaping path is the same kind of event: this declaration or
    this file contributes nothing, and the log says which and why. A raise would turn a
    hostile README into a failed build at those sites, and the guard's own
    `resolve_contained_path` already covers the places where refusing outright IS the answer.

    `clew.guard` deliberately shares no code with the pipeline, so it keeps its own copy of
    this rule; that duplication is a layering decision, recorded in both docstrings.

    @brief Resolve-then-contain a repo-relative path, warning when it escapes.
    @return The resolved path, or None.
    @version 1
    """
    ## STRINGS, AND `memo` FOR A LOOP (1.3.4). `Path.resolve()` of the root on every call, a full
    ## component-by-component realpath of every file, and `root in resolved.parents` (which builds
    ## every ancestor as a Path) were most of what the per-file stages spent on this check —
    ## measured on a 19.5k-path tree, more than the reads it guards. A caller looping over many
    ## files passes one `memo` dict for THAT LOOP: the root and each directory are resolved once,
    ## and a file that is not itself a symlink resolves to its resolved directory plus its name,
    ## which is exactly what realpath would return. The memo lives only as long as the caller's
    ## loop, so a long-lived server never trusts a directory resolution from an earlier build.
    resolved_root = _real(os.fspath(root), memo)
    resolved_s = _real_file(os.fspath(candidate), memo)
    if resolved_s == resolved_root or resolved_s.startswith(resolved_root.rstrip(os.sep) + os.sep):
        return Path(resolved_s)
    resolved = Path(resolved_s)
    logger.warning(
        "%s resolves to %s, OUTSIDE the repository %s — refusing to read it. Paths here are "
        "repository-relative, and a symlink pointing out of the tree is not followed.",
        setting,
        resolved,
        resolved_root,
    )
    return None


## @brief The read-only SQLite URI for a database path, the path percent-quoted (2.9, #93 I8).
## @param path The database file.
## @return `file:<quoted path>?mode=ro`.
## @version 1
## @utility
def ro_uri(path: Path | str) -> str:
    """`f"file:{path}?mode=ro"` let a `?`, `#` or `%` in a path (a repository's directory name
    becomes its slug) change the parsed URI, so status reads of that repository failed.

    @brief Quote a read-only SQLite URI.
    @return URI.
    """
    from urllib.parse import quote

    return f"file:{quote(str(path))}?mode=ro"


## @brief os.environ + NO_COLOR/TERM=dumb so pipeline subprocesses emit no ANSI.
## @version 2
## @req REQ-DDB-PIPE-006
## @return Copy of os.environ with NO_COLOR=1, TERM=dumb, and CLICOLOR=0 set.
def clean_subprocess_env() -> dict[str, str]:
    """Return a copy of the environment with color/interactive TTY hints forced
    off (NO_COLOR=1, TERM=dumb, CLICOLOR=0). Passed to every pipeline subprocess
    (e.g. doxygen) so captured build output carries no SGR escape sequences.

    @brief Build a color-suppressing environment for pipeline subprocesses.
    @version 2
    """
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    env["CLICOLOR"] = "0"
    return env


## @brief The console every pipeline writer renders to right now.
## @return The console injected by `captured_output`, else the process console.
## @version 1
## @utility
def active_console() -> Console:
    """Read at write time rather than captured at import, so a caller can redirect
    the whole pipeline for one call without swapping `sys.stdout` — which is
    process-global and would take the frames of any other thread with it.

    @brief Resolve the current render target for pipeline output.
    @return The console to write to.
    @version 1
    """
    return _render_target.get() or console


## @brief A log handler that only accepts records raised on the thread that made it.
## @version 1
## @utility
class _OwnThreadHandler(logging.StreamHandler):
    """The render target is context-local, so two concurrent runs cannot see each
    other's bars. A logger is not: it is one object shared by every thread, and a
    handler added to it would collect the other run's records too. Matching on the
    creating thread restores the same isolation for the log half.

    @brief Stream handler scoped to one thread's records.
    @version 1
    """

    ## @brief Bind the handler to a stream and to the creating thread.
    ## @param stream Stream the records are written to.
    ## @version 1
    ## @utility
    def __init__(self, stream: io.StringIO) -> None:
        """@brief Record which thread's output this handler accepts."""
        super().__init__(stream)
        self.owner = threading.get_ident()

    ## @brief Emit only when the record came from the owning thread.
    ## @param record The record being handled.
    ## @version 1
    ## @utility
    def emit(self, record: logging.LogRecord) -> None:
        """@brief Drop records raised on any other thread."""
        if record.thread == self.owner:
            super().emit(record)


## @brief Send every pipeline writer into a buffer instead of the process stdout.
## @return Context manager yielding the buffer the output lands in.
## @version 2
## @utility
@contextmanager
def captured_output() -> Iterator[io.StringIO]:
    """The seam a caller uses when its `sys.stdout` is a protocol transport: the
    progress bars, the doxygen warning lines, the build summary and the pipeline's
    own log records all land in the yielded buffer, and stdout is untouched for
    anyone else.

    The LOG half is here because the log is where the pipeline explains itself —
    which Doxyfile it resolved, which scope tier it fell back to, what it refused.
    Capturing the rendered output alone would hand a caller a table of row counts
    and drop the sentence saying why the counts are what they are.

    The buffer stays readable after the block ends, so the partial output of a run
    that raised is still available to report.

    @brief Capture pipeline output and logging for the duration of a call.
    @return The buffer receiving everything the pipeline emits.
    @version 2
    """
    buffer = io.StringIO()
    handler = _OwnThreadHandler(buffer)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    level = logger.level
    token = _render_target.set(Console(file=buffer, no_color=True, width=100))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield buffer
    finally:
        logger.setLevel(level)
        logger.removeHandler(handler)
        _render_target.reset(token)


## @brief Single consistent Progress factory across all DB-build stages.
## @version 2
## @return A configured rich Progress instance with the standard column layout.
## @utility
def make_progress(known_total: bool = True) -> Progress:
    """Single consistent Progress factory across all DB-build stages, bound to
    whichever console is active when the bar is created.

    @brief Progress factory used by doxygen, AST, and XML stages.
    @version 2
    """
    cols = [
        SpinnerColumn(),
        TextColumn("  [bold]{task.description:<14}"),
        BarColumn(bar_width=28),
    ]
    if known_total:
        cols.append(TaskProgressColumn())
        cols.append(MofNCompleteColumn())
    else:
        cols.append(TextColumn("[cyan]{task.completed}[/] items"))
    cols.append(TimeElapsedColumn())
    return Progress(*cols, console=active_console(), transient=False)
