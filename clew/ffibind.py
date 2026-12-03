# SPDX-License-Identifier: MIT
"""ctypes bindings: which Python name stands for which C function (clew#92, 2.6).

docs/proposals/92-ffi-call-edges.md (owner Q/A 2026-12-01). #91's language filter refuses a
Python call to a C function, because a shared name across languages is a coincidence. A ctypes
binding is the one case where it is not: the binding names the C symbol explicitly. On entropic,
`entropic_alloc = _bind("entropic_alloc", ...)` (python/src/entropic/_bindings.py) is how three
real runtime edges reach C++.

A binding is read from Python source only, never guessed from a name:

- `NAME = <binder>("sym", ...)`, where a binder is a function whose body passes its own first
  parameter to `getattr` (DETECTED: entropic's `_bind` does `getattr(_lib, name)`), or one named
  in `.clew.yaml` `ffi: {binders: [...]}` (DECLARED);
- `NAME = <lib>.sym`, `NAME = getattr(<lib>, "sym")`, and `<lib>.sym(...)`, where `<lib>` is
  assigned in that module from `ctypes.CDLL(...)`, `ctypes.cdll.LoadLibrary(...)` or their
  `PyDLL` / `WinDLL` / `windll` / `oledll` siblings.

A computed symbol name (`getattr(lib, var)`) binds nothing. cffi and Rust `extern "C"` are not
read: no measured repository uses them (owner Q/A 2026-12-01).

@brief Harvest ctypes bindings and serve them to call resolution.
@version 1
"""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path
from typing import Any

from ._common import logger, within_repo
from .indexcache import IndexCache, memoized

## Bumped whenever extraction changes, so a cached result from older logic is not reused.
FFI_STAGE_VERSION = 1
## The `.clew.yaml` section and its one key.
SECTION_FFI = "ffi"
FFI_KEYS = frozenset({"binders"})
## The ctypes loaders whose result is a library object.
_LOADERS = frozenset({"CDLL", "PyDLL", "WinDLL", "OleDLL", "LoadLibrary"})

_DDL = """
CREATE TABLE IF NOT EXISTS ffi_bindings (
    file TEXT NOT NULL,
    line INTEGER NOT NULL,
    name TEXT NOT NULL,
    symbol TEXT NOT NULL,
    binder TEXT NOT NULL,
    PRIMARY KEY (file, line, name)
)
"""
_INSERT = "INSERT OR IGNORE INTO ffi_bindings VALUES (?, ?, ?, ?, ?)"


## @brief Every ctypes binding in one Python source text.
## @param text The module's source.
## @param binders Declared binder function names, beside the detected ones.
## @return Rows {line, name, symbol, binder}, in source order.
## @version 1
## @req REQ-DDB-PIPE-003
def parse_ffi(text: str, binders: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """A FILE THAT DOES NOT PARSE BINDS NOTHING; the AST layers report parse failures already.

    @brief Parse bindings.
    @return Rows.
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    known = set(binders) | _detected_binders(tree)
    libs = _library_names(tree)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        for row in _bindings_at(node, known, libs):
            if (row["line"], row["name"]) not in seen:
                seen.add((row["line"], row["name"]))
                rows.append(row)
    return sorted(rows, key=lambda r: (r["line"], r["name"]))


## @brief The functions whose body passes their first parameter to `getattr`.
## @param tree The module.
## @return Their names.
## @version 1
## @utility
def _detected_binders(tree: ast.AST) -> set[str]:
    """@brief Detect binders. @return Names."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.args.args:
            continue
        first = node.args.args[0].arg
        if any(_getattr_of(call, first) for call in ast.walk(node)):
            found.add(node.name)
    return found


## @brief Whether a node is `getattr(<anything>, <name>)`.
## @param node An AST node.
## @param name The parameter name.
## @return True when it is.
## @version 1
## @utility
def _getattr_of(node: ast.AST, name: str) -> bool:
    """@brief Match getattr on a name. @return Bool."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Name)
        and node.args[1].id == name
    )


## @brief The module-level names assigned a ctypes library.
## @param tree The module.
## @return Their names.
## @version 1
## @utility
def _library_names(tree: ast.Module) -> set[str]:
    """@brief Find CDLL variables. @return Names."""
    names: set[str] = set()
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.Assign) and _is_loader(node.value):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return names


## @brief Whether an expression loads a ctypes library.
## @param value The expression.
## @return True for `CDLL(...)`, `ctypes.CDLL(...)`, `ctypes.cdll.LoadLibrary(...)` and siblings.
## @version 1
## @utility
def _is_loader(value: ast.AST) -> bool:
    """@brief Match a loader call. @return Bool."""
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    tail = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return tail in _LOADERS


## @brief The bindings one node makes.
## @param node An AST node.
## @param binders Binder names.
## @param libs Library variable names.
## @return Rows.
## @version 1
## @utility
def _bindings_at(node: ast.AST, binders: set[str], libs: set[str]) -> list[dict[str, Any]]:
    """AN ASSIGNMENT NAMES THE BINDING; a bare `lib.sym(...)` call binds `sym` to itself.

    @brief Bindings at a node.
    @return Rows.
    """
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
    ):
        found = _bound_symbol(node.value, binders, libs)
        if found is not None:
            return [_row(node.lineno, node.targets[0].id, *found)]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        receiver = node.func.value
        if isinstance(receiver, ast.Name) and receiver.id in libs:
            return [_row(node.lineno, node.func.attr, node.func.attr, receiver.id)]
    return []


## @brief The C symbol an assigned expression binds, and through what.
## @param value The right-hand side.
## @param binders Binder names.
## @param libs Library variable names.
## @return (symbol, binder) or None.
## @version 1
## @utility
def _bound_symbol(value: ast.AST, binders: set[str], libs: set[str]) -> tuple[str, str] | None:
    """@brief Match a binding expression. @return Pair or None."""
    found: tuple[str, str] | None = None
    if (
        isinstance(value, ast.Attribute)
        and isinstance(value.value, ast.Name)
        and value.value.id in libs
    ):
        found = (value.attr, value.value.id)
    elif (
        isinstance(value, ast.Call)
        and value.args
        and _literal(value.args[-1 if _is_getattr(value) else 0])
    ):
        name = value.func.id if isinstance(value.func, ast.Name) else ""
        if _is_getattr(value) and isinstance(value.args[0], ast.Name) and value.args[0].id in libs:
            found = (value.args[1].value, value.args[0].id)
        elif name in binders and not _is_getattr(value):
            found = (value.args[0].value, name)
    return found


## @brief Whether a call is `getattr(x, y)`.
## @param call The call.
## @return True when it is, with two arguments.
## @version 1
## @utility
def _is_getattr(call: ast.Call) -> bool:
    """@brief Match getattr. @return Bool."""
    return isinstance(call.func, ast.Name) and call.func.id == "getattr" and len(call.args) == 2


## @brief Whether a node is a string literal.
## @param node An AST node.
## @return True for a str constant.
## @version 1
## @utility
def _literal(node: ast.AST) -> bool:
    """@brief Match a string literal. @return Bool."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


## @brief One binding row.
## @param line Its line.
## @param name The Python name.
## @param symbol The C symbol.
## @param binder The binder or library variable.
## @return The row.
## @version 1
## @utility
def _row(line: int, name: str, symbol: str, binder: str) -> dict[str, Any]:
    """@brief Make a row. @return Mapping."""
    return {"line": line, "name": name, "symbol": symbol, "binder": binder}


## @brief The binder names a repository declares.
## @param repo_root The repository.
## @return Declared binders; empty when none or when the declaration cannot be read.
## @version 1
## @utility
def declared_binders(repo_root: Path) -> tuple[str, ...]:
    """THE FULL BUILD REFUSES AN UNREADABLE DECLARATION; this reader falls back to none, as the fast
    tier's readers do.

    @brief Read `ffi.binders`.
    @return Names.
    """
    from .declaration import load_declaration
    from .vocabulary import DeclarationError

    try:
        section = load_declaration(repo_root).get(SECTION_FFI)
    except DeclarationError:
        return ()
    names = section.get("binders") if isinstance(section, dict) else None
    return tuple(sorted(str(n) for n in names)) if isinstance(names, list) else ()


## @brief One file's bindings, through the content-keyed cache.
## @param cache The index cache, or None.
## @param repo_root The repository.
## @param rel The file, repo-relative.
## @param binders Declared binders (part of the cache key).
## @return Rows.
## @version 1
## @utility
def ffi_of(
    cache: IndexCache | None, repo_root: Path, rel: str, binders: tuple[str, ...]
) -> list[dict]:
    """@brief Cached parse. @return Rows."""
    path = repo_root / rel

    def read() -> list[dict]:
        return parse_ffi(path.read_text(encoding="utf-8", errors="replace"), binders)

    key = f"{rel}:{','.join(binders)}"
    return memoized(cache, rel, path, "ffi_bindings", FFI_STAGE_VERSION, key, read) or []


## @brief Build the `ffi_bindings` table.
## @param db_path The index.
## @param repo_root The repository.
## @param cache The run's index cache, or None.
## @param binders Declared binders from the build's declaration (file plus stated options); None
##        reads `.clew.yaml` alone.
## @return Rows written.
## v2: an indexed file not on disk is skipped and counted, not fatal (2.9 gate)
## @version 2
## @req REQ-DDB-PIPE-003
def ingest_ffi_bindings(
    db_path: Path,
    repo_root: Path,
    cache: IndexCache | None = None,
    binders: tuple[str, ...] | None = None,
) -> int:
    """CREATED AT ZERO ROWS: an empty table says "looked, nothing binds"; a missing one would say
    this layer never ran.

    @brief Ingest bindings.
    @return Count.
    """
    from .filedocs import _indexed_files

    binders = declared_binders(repo_root) if binders is None else binders
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(_DDL)
        conn.execute("DELETE FROM ffi_bindings")
        resolved: dict[str, str] = {}
        rows: list[tuple] = []
        missing: list[str] = []
        for rel in _indexed_files(conn):
            ## IN-TREE ONLY: a committed symlink out of the repository is refused, as for every layer.
            if (
                not rel.endswith(".py")
                or within_repo(
                    repo_root / rel, repo_root, setting=f"ffi bindings of {rel}", memo=resolved
                )
                is None
            ):
                continue
            ## ON DISK ONLY (found by the 2.9 gate): a warm rebuild's inventory can still name a
            ## deleted file, and reading it unguarded ended the whole build. Skipped and counted,
            ## as filedocs, kerneldoc and licenses skip an unreadable file.
            if not (repo_root / rel).is_file():
                missing.append(rel)
                continue
            rows += [_as_tuple(rel, r) for r in ffi_of(cache, repo_root, rel, binders)]
        conn.executemany(_INSERT, rows)
        conn.commit()
    finally:
        conn.close()
    if missing:
        logger.warning(
            "ffi bindings: %d indexed file(s) not on disk, skipped: %s",
            len(missing),
            ", ".join(missing),
        )
    logger.info("ffi bindings: %d row(s), %d declared binder(s)", len(rows), len(binders))
    return len(rows)


## @brief A row as the table stores it.
## @param rel The file.
## @param r The parsed row.
## @return Tuple.
## @version 1
## @utility
def _as_tuple(rel: str, r: dict[str, Any]) -> tuple:
    """@brief Row tuple. @return Tuple."""
    return (rel, r["line"], r["name"], r["symbol"], r["binder"])


## @brief Rewrite one file's bindings (the fast tier).
## @param conn The index.
## @param repo_root The repository.
## @param rel The edited file.
## @param cache The index cache.
## @return None.
## @version 1
## @utility
def refresh_ffi_bindings(
    conn: sqlite3.Connection, repo_root: Path, rel: str, cache: IndexCache
) -> None:
    """A CHANGED BINDING SET REFUSES THE FAST TIER. A binding resolves calls in OTHER files, and the
    fast tier re-folds only the edited ones, so a renamed or retargeted binding would leave its
    callers' edges pointing at the old symbol. Unchanged bindings (the common edit) pass.

    @brief Refresh one file.
    @return None.
    """
    from .fasttier_defs import FastRefusal

    conn.execute(_DDL)
    old = sorted(conn.execute("SELECT name, symbol FROM ffi_bindings WHERE file = ?", (rel,)))
    rows: list[tuple] = []
    if (
        rel.endswith(".py")
        and within_repo(repo_root / rel, repo_root, setting=f"ffi bindings of {rel}") is not None
    ):
        rows = [
            _as_tuple(rel, r) for r in ffi_of(cache, repo_root, rel, declared_binders(repo_root))
        ]
    if sorted((r[2], r[3]) for r in rows) != old:
        raise FastRefusal(f"the ctypes bindings in {rel} changed; their callers need a full build")
    conn.execute("DELETE FROM ffi_bindings WHERE file = ?", (rel,))
    conn.executemany(_INSERT, rows)


## @brief Python binding name -> C symbol, for call resolution.
## @param conn The index.
## @return The map; empty without the table.
## @version 1
## @utility
def ffi_map(conn: sqlite3.Connection) -> dict[str, str]:
    """A NAME BOUND TO TWO DIFFERENT SYMBOLS binds neither: which one a call means is not known.

    @brief The binding map.
    @return Mapping.
    """
    try:
        rows = conn.execute("SELECT name, symbol FROM ffi_bindings").fetchall()
    except sqlite3.OperationalError:
        return {}
    symbols: dict[str, set[str]] = {}
    for name, symbol in rows:
        symbols.setdefault(str(name), set()).add(str(symbol))
    return {name: next(iter(found)) for name, found in symbols.items() if len(found) == 1}
