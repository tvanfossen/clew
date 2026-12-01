# SPDX-License-Identifier: MIT
"""The served half of clew#92: a C function names its ctypes bindings, a binding names its C function.

docs/proposals/92-ffi-call-edges.md (owner Q/A 2026-12-01). Read from `ffi_bindings` (`clew/ffibind.py`).
Both answers are ABSENT, not empty, when the index predates the layer or nothing binds.

@brief Read ctypes bindings for dossiers.
@version 1
"""

from __future__ import annotations

import sqlite3

from ..call_edges import _family
from .models import FfiBinding, FfiTarget


## @brief The ctypes bindings that name a C function.
## @param conn The index.
## @param name The function's name.
## @param file The function's file (only a C/C++ function is bound).
## @return Bindings, by file and line; empty otherwise.
## @version 1
## @req REQ-DDB-QUERY-004
def bound_from(conn: sqlite3.Connection, name: str, file: str) -> list[FfiBinding]:
    """@brief Bindings of a C function. @return List."""
    if _family(file or "") != "c":
        return []
    try:
        rows = conn.execute(
            "SELECT file, line, name FROM ffi_bindings WHERE symbol = ? ORDER BY file, line",
            (name,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [FfiBinding(file=str(f), line=int(ln), name=str(n)) for f, ln, n in rows]


## @brief The C function a binding names.
## @param conn The index.
## @param file The binding's file.
## @param line The binding's line.
## @param name The binding's name.
## @return The target, or None when this is no binding or its symbol has no C/C++ definition.
## @version 1
## @req REQ-DDB-QUERY-004
def binds(conn: sqlite3.Connection, file: str, line: int, name: str) -> FfiTarget | None:
    """ONE DEFINITION OR NONE: a symbol defined twice in C/C++ is not attributed to either.

    @brief What a binding binds.
    @return Target or None.
    """
    try:
        row = conn.execute(
            "SELECT symbol FROM ffi_bindings WHERE file = ? AND line = ? AND name = ?",
            (file, line, name),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    sites = {
        (str(p), int(s) if s is not None else None)
        for p, s in conn.execute(
            "SELECT p.name, m.bodystart FROM memberdef m JOIN path p ON p.rowid = m.bodyfile_id "
            "WHERE m.kind = 'function' AND m.name = ?",
            (row[0],),
        )
        if _family(str(p)) == "c"
    }
    if len(sites) != 1:
        return None
    ((path, start),) = sites
    return FfiTarget(symbol=str(row[0]), file=path, line=start)
