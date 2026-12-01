# SPDX-License-Identifier: MIT
"""Two-layer call-graph importer for the unified `call_edges` table.

Schema: `call_edges(caller_rowid, callee_rowid, source, confidence)`
where source ∈ {doxygen_sqlite, macro_hop, ast, ast_member, fnptr,
declared_dispatch, binding} and
confidence ∈ {exact, resolved, fuzzy}. Each layer populates the table with a
different source tag; `mark_reachability` reads the union.

`ast` vs `ast_member` both come from Layer 3 but are kept apart on purpose: an
`ast` edge's callee was a bare identifier (a free function, unambiguous), while
an `ast_member` edge was recovered by unwrapping a member/qualified/template
callee down to its unqualified tail, which often matches several classes. On
On a large C++ codebase the `ast_member` layer dominates, and it is mostly
fuzzy — merging them would hide exactly the distinction a consumer needs to
weigh an edge.

  Layer 1 — `build_call_edges`:
      Imports inline-context xrefs from doxygen's sqlite3 backend.
      confidence='exact'.

  Layer 3 — `import_ast_call_edges`:
      Walks tree-sitter ASTs of every indexed C/C++ file. Catches
      static helpers, calls through macros, calls inside lambdas, and
      calls in source files that lack doxygen-formatted docstrings
      entirely. confidence='resolved' for unique-name matches,
      'fuzzy' when multiple candidates share a name.

  Layer 4 — `callback_edges.import_callback_registration_edges` (a
      sibling module, not defined here): resolves calls through a
      registered callback (`GLOBAL = PARAM;` inside a registration
      function, then `GLOBAL(...)` call sites elsewhere) into real
      call_edges rows. source='fnptr'.

Layer 3 (and Layer 4, which reuses its AST plumbing) parses through
lang-parsing-substrate, a hard dependency, so it always runs.

  SELF-EDGE GUARD — `prune_fabricated_self_edges`, run at the end of
      Layer 3 because that is the only point where every name-resolving
      layer has run AND the AST evidence to check them is in hand. See
      its docstring for the call-shape rule and the measured mechanisms.

@brief Two-layer call-graph importers (+ sibling Layer 4, fnptr) and the
       self-edge guard.
@version 5
"""

from __future__ import annotations

import bisect
import hashlib
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ._common import logger
from .construction import (
    CPP_EVIDENCE,
    FIELD_SITE,
    bare_construction,
    class_tail,
    construction_sites,
    constructor_qualifier,
    field_types,
    implicit_fields,
    init_entry_class,
)
from .harvest import (
    Harvester,
    _ast_parse_one_file,
    _ts_language_for,
    run_harvest,
)
from .indexcache import IndexCache
from .jsast import harvest_calls as harvest_js_calls
from .jsast import is_js_tree
from .pyast import SELF_NAMES, harvest_calls, is_python_tree, node_text
from .ffibind import ffi_map
from .vocabulary import (
    CALL_MATCH_RESOLVED,
    CALL_SOURCE_AST,
    CALL_SOURCE_AST_MEMBER,
    CALL_SOURCE_BINDING,
    CALL_SOURCE_FFI,
    CALL_SOURCE_JSX,
    CALL_SOURCE_DOXYGEN_SQLITE,
    CALL_SOURCE_FNPTR,
    CALL_SOURCE_MACRO_HOP,
    STAGE_AST_CALLS,
    check,
)

# Re-exported for the sibling AST stages (callback_edges, shared_key_edges,
# threads, doxygen) that grew up importing this plumbing from here; it now
# lives in `harvest` so the harvest driver has no back-dependency on this module.
__all__ = [
    "_ast_caller_at_line",
    "_ast_parse_one_file",
    "_build_function_indexes",
    "_ts_language_for",
    "build_call_edges",
    "import_ast_call_edges",
    "prune_fabricated_self_edges",
]

# ─── Layer 1: doxygen sqlite3 inline xrefs ──────────────────────────────────


## @brief Create call_edges table keyed on memberdef.rowid and import.
## v7: clew#92: ctypes bindings
## @version 7
## @req REQ-DDB-PIPE-003
def build_call_edges(db_path: Path) -> None:
    """Create call_edges table keyed on memberdef.rowid and import
    inline-context xrefs emitted by doxygen's sqlite3 backend.

    'inline' in doxygen's xref context means "referenced from within
    a function body" — the closest proxy for a call edge in the
    sqlite3 backend. The `source` CHECK includes 'fnptr' for the
    sibling `callback_edges` module's Layer 4, which inserts into this
    same table after Layers 1-3 have run.

    @brief Build call_edges table and import doxygen sqlite3 inline xrefs.
    @version 6
    """
    conn = sqlite3.connect(str(db_path))
    conn.execute("DROP TABLE IF EXISTS call_edges")
    conn.execute(
        f"""
        CREATE TABLE call_edges (
            caller_rowid INTEGER NOT NULL REFERENCES memberdef(rowid),
            callee_rowid INTEGER NOT NULL REFERENCES memberdef(rowid),
            source       TEXT NOT NULL {check("call_edges", "source")},
            confidence   TEXT NOT NULL {check("call_edges", "confidence")},
            -- WHY this edge exists, when the answer is a macro (gh#350). NULL on every
            -- other layer, because only the macro hop is COMPOSED from two observations
            -- and only there is the intermediary a thing a caller cannot see. It is the
            -- macro's memberdef ROWID and not its expansion TEXT: doxygen already stores
            -- that text in `memberdef.initializer`, and copying it here would create a
            -- second place for it to be stale. The query layer joins for it.
            via_macro_rowid INTEGER REFERENCES memberdef(rowid),
            UNIQUE(caller_rowid, callee_rowid, source)
        )
        """,
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_call_edges_caller ON call_edges(caller_rowid)",
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_call_edges_callee ON call_edges(callee_rowid)",
    )
    imported = conn.execute(
        """
        INSERT OR IGNORE INTO call_edges
            (caller_rowid, callee_rowid, source, confidence)
        SELECT x.src_rowid, x.dst_rowid, 'doxygen_sqlite', 'exact'
        FROM xrefs x
        JOIN memberdef m1 ON m1.rowid = x.src_rowid
        JOIN memberdef m2 ON m2.rowid = x.dst_rowid
        WHERE x.context = 'inline'
          AND m1.kind = 'function'
          AND m2.kind = 'function'
        """,
    ).rowcount
    ## clew#92 (owner Q/A 2026-12-01): doxygen links by NAME across languages too, so #91's
    ## filter applies to its rows. A real Python -> C call is recovered as `ffi` from its binding.
    dropped = _drop_uncallable(conn)
    conn.commit()
    conn.close()
    logger.info(
        "call_edges: imported %d edges from doxygen sqlite3 xrefs; dropped %d between languages "
        "that cannot call each other",
        imported,
        dropped,
    )


## @brief Delete doxygen call edges between languages that cannot call each other (clew#92).
## @param conn Open connection, with doxygen's rows just imported.
## @return Rows deleted.
## @version 1
## @req REQ-DDB-PIPE-003
def _drop_uncallable(conn: sqlite3.Connection) -> int:
    """THE SAME RULE AS THE AST FOLD (`_CALLS_INTO`), so the two layers agree. A function whose file
    is unknown, or whose language no grammar names, stays: absence of evidence keeps the edge.
    Measured on entropic (1.4.0-final clone): 10 doxygen Python -> C++ rows, all real FFI calls
    linked by coincidence of name, every pair recovered as `ffi`.

    @brief Drop cross-language doxygen edges.
    @return Count.
    """
    ## A partial index without doxygen's `path` table has no file to judge a language by.
    if not _table_exists(conn, "path"):
        return 0
    rows = conn.execute(
        "SELECT e.rowid, pa.name, pb.name FROM call_edges e "
        "JOIN memberdef a ON a.rowid = e.caller_rowid JOIN memberdef b ON b.rowid = e.callee_rowid "
        "LEFT JOIN path pa ON pa.rowid = COALESCE(a.bodyfile_id, a.file_id) "
        "LEFT JOIN path pb ON pb.rowid = COALESCE(b.bodyfile_id, b.file_id)"
    ).fetchall()
    families: dict[str, str] = {}

    def family(rel: str | None) -> str:
        if rel not in families:
            families[rel] = _family(rel or "")
        return families[rel]

    drop = [
        (rowid,)
        for rowid, caller, callee in rows
        if family(caller)
        and family(callee)
        and family(callee) not in _CALLS_INTO.get(family(caller), {family(caller)})
    ]
    conn.executemany("DELETE FROM call_edges WHERE rowid = ?", drop)
    return len(drop)


## @brief True when a table exists (a mini/partial db may lack doxygen's xrefs).
## @param conn Open connection.
## @param name Table to look for.
## @return True if a user table of that name exists.
## @version 1
## @utility
def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    """@brief Report whether a user table exists.
    @return True when present.
    @version 1
    """
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


## @brief Compose caller→callee edges through the macro hop doxygen already records.
## @param db_path Path to the clew.db being built.
## @return Number of edges imported.
## @version 4
## @req REQ-DDB-PIPE-003
def import_macro_hop_edges(db_path: Path) -> int:
    """Recover the calls a codebase makes THROUGH function-like macros.

    THE HOPS WERE ALWAYS THERE. doxygen models a `#define` as a first-class memberdef of
    `kind='macro definition'` and records both halves in `xrefs`:
    `caller (function) → STORE_SET_FOO (macro definition)` and
    `STORE_SET_FOO → store_set (function)`. `import_call_edges` requires BOTH endpoints
    to be `kind='function'`, so every one of those pairs was discarded — and a codebase
    whose accessor convention is entirely macros therefore produced ZERO outgoing call
    edges for its macro-only callers. Not a doxygen limitation; ours.

    Composing the two hops is sound: expanding the macro at that call site produces a
    call to the callee. A macro that wraps SEVERAL calls emits several edges, and all of
    them are real — the caller does reach each one.

    NOT FIXED BY THE PREPROCESSOR, which is where I looked first and was wrong.
    `MACRO_EXPANSION=YES` + `EXPAND_ONLY_PREDEF=NO` is a measured NO-OP here: zero delta
    on memberdef, functions, bodies, call_edges by source and shared_key_edges, on a
    purpose-built fixture AND on entropic, with the instrument validated (on a macro that
    GENERATES definitions the same flag moves functions 1→5 and edges 1→13).

    CONFIDENCE is 'resolved', not 'exact'. Both hops are doxygen's own observations, so
    this is stronger than any name match — but the join is ours, and 'exact' is reserved
    for what doxygen stated directly. `CALL_SOURCE` ranks it accordingly.

    SCOPE IS THE REAL GATE, and it is worth knowing before trusting a zero here: with the
    macro's DEFINING HEADER outside the indexed set, doxygen has no macro memberdef to
    hang either hop on — measured, macro rows 7→1 and function→macro xrefs 15→0, so the
    call sites leave no trace at all. Documentation is NOT the gate (undocumented macros
    index fine under the forced `EXTRACT_ALL`). So an empty result here means "no
    macro-mediated calls IN SCOPE", which is a claim about `index_scope`, not about the
    repo.

    Self-referential and non-function endpoints are excluded: a macro referencing itself
    or another macro would compose a hop that is not a call.

    THE MACRO ITSELF IS NOW RECORDED (gh#350), in `via_macro_rowid`. Before it, a caller saw
    an edge at confidence `resolved` and could not see the thing that made it — the one layer
    here whose edge does not correspond to any text in the caller's body. Naming the
    intermediary PUBLISHES A FACT: it infers no role, needs no threshold and needs no ranking.
    The caller reads the macro and judges for itself. That is deliberately the opposite of the
    rejected auto-discovery direction, which tried to infer a role FROM the expansion and could
    not, because `do { } while (0)` is a disabled trace macro AND a compiler hint AND a
    portability stub.

    `MIN(macro.rowid)` RATHER THAN AN ARBITRARY PICK, and it is a real choice. `UNIQUE(caller,
    callee, source)` means one caller→callee pair holds ONE macro-hop row even when the pair is
    genuinely reachable through two different macros, so something has to choose. Joining the
    macro to the UNIQUE key would multiply rows per neighbour, which is the inflation gh#38
    removed — every neighbour list doubled and every depth cap truncating half the real edges.
    So the pair stays one row and `MIN` makes which macro it names DETERMINISTIC; a bare
    `DISTINCT` left it to whatever the query planner returned first, which would differ between
    two builds of the same commit. The macro named is therefore ONE witness, not the only one.

    @brief Import call edges composed through a macro definition, naming the macro.
    @return Count of edges imported.
    @version 4
    """
    conn = sqlite3.connect(str(db_path))
    try:
        if not _table_exists(conn, "xrefs"):
            logger.info("call_edges: no xrefs table — skipping the macro hop layer")
            return 0
        imported = conn.execute(
            f"""
            INSERT OR IGNORE INTO call_edges
                (caller_rowid, callee_rowid, source, confidence, via_macro_rowid)
            SELECT xin.src_rowid, xout.dst_rowid,
                   '{CALL_SOURCE_MACRO_HOP}', '{CALL_MATCH_RESOLVED}',
                   MIN(macro.rowid)
            FROM xrefs xin
            JOIN memberdef caller ON caller.rowid = xin.src_rowid
            JOIN memberdef macro  ON macro.rowid  = xin.dst_rowid
            JOIN xrefs xout       ON xout.src_rowid = macro.rowid
            JOIN memberdef callee ON callee.rowid = xout.dst_rowid
            WHERE caller.kind = 'function'
              AND macro.kind  = 'macro definition'
              AND callee.kind = 'function'
              AND xin.src_rowid <> xout.dst_rowid
            GROUP BY xin.src_rowid, xout.dst_rowid
            """,
        ).rowcount
        conn.commit()
    finally:
        conn.close()
    logger.info("call_edges: imported %d edges composed through a macro definition", imported)
    return imported


# ─── Layer 3: tree-sitter AST walk ──────────────────────────────────────────


## @brief Build name->rowids and bodyfile_id->function-range indexes.
## @version 3
## @utility
def _build_function_indexes(
    conn: sqlite3.Connection,
) -> tuple[dict[str, list[int]], dict[int, list[tuple[int, str, int, int]]]]:
    """Build (name → rowids) and (bodyfile_id → [(rowid, name, bodystart, bodyend)]).

    Grouped by `bodyfile_id` — the file the body actually lives in — not
    `file_id`. Doxygen assigns EVERY memberdef a `file_id` (the declaring
    file) and gives even a bare prototype (no body at all) a nonzero
    `bodystart`/`bodyend` pair; when a function is declared in one file
    and defined in another, its `bodyfile_id` correctly points at the
    defining file while `file_id` still points at the declaration.
    Grouping by `file_id` files a declaration-only row's bogus body range
    under the WRONG file, where it can coincidentally overlap a real
    function's actual body range and make `_ast_caller_at_line` pick the
    declaration instead of the true enclosing function (confirmed live:
    a cross-file callback-registration chain was misattributed this way).

    @brief Build name->rowids and bodyfile_id->function-range indexes.
    @version 3
    """
    name_to_rowids: dict[str, list[int]] = {}
    for rowid, name in conn.execute(
        "SELECT rowid, name FROM memberdef WHERE kind = 'function'",
    ).fetchall():
        name_to_rowids.setdefault(name, []).append(rowid)
    file_funcs: dict[int, list[tuple[int, str, int, int]]] = {}
    for rowid, name, file_id, bodyfile_id, bodystart, bodyend in conn.execute(
        """
        SELECT rowid, name, file_id, bodyfile_id, bodystart, bodyend
        FROM memberdef
        WHERE kind = 'function' AND bodystart > 0
        """,
    ).fetchall():
        file_funcs.setdefault(bodyfile_id or file_id, _FuncRanges()).append(
            (rowid, name, bodystart, bodyend),
        )
    return name_to_rowids, file_funcs


# The three provenance tags this module and its Layer 4 sibling write. They are
# RE-EXPORTS of the `call_source` vocabulary members, not second spellings: the
# same tokens are the CHECK on `call_edges.source`, and a constant that drifts
# from its own CHECK fails at INSERT time with no hint of which of the two is
# wrong. The commentary stays here, beside the code that decides between them.

## Provenance for an edge whose callee was a bare `identifier` — a free
## function, unambiguous by construction.
SOURCE_AST = CALL_SOURCE_AST
## Provenance for an edge recovered by UNWRAPPING a member/qualified/template
## callee. The name that survives is the unqualified tail (`obj.method()` ->
## `method`), which frequently matches several classes, so these skew heavily
## fuzzy — most of what this layer recovers. Kept separable rather
## than merged into 'ast' so a consumer can weigh them: chain_trace can opt in
## deliberately, and callers/callees can label them instead of silently mixing
## a name-only match in with a confirmed one.
SOURCE_AST_MEMBER = CALL_SOURCE_AST_MEMBER
## Provenance for an edge resolved through a registered function pointer
## (Layer 4, callback_edges). Shares _ast_record_call_edge's tiering.
SOURCE_FNPTR = CALL_SOURCE_FNPTR
## Provenance for a reference that was BOUND rather than called — a keyword argument
## handing a function to a framework that will invoke it later (gh#1). Shares
## _ast_record_call_edge's tiering, which is why it can never be graded 'exact': a
## single candidate earns 'resolved' and several earn 'fuzzy'.
SOURCE_BINDING = CALL_SOURCE_BINDING
SOURCE_JSX = CALL_SOURCE_JSX


## @brief One file's function body ranges, with a bisect index when they do not nest.
## @version 1
## @utility
class _FuncRanges(list):
    """A `list` SUBCLASS SO EVERY EXISTING CONSUMER IS UNTOUCHED. Nine call sites across four
    modules take this value and most only iterate it; making the acceleration a separate
    structure would mean changing all of them and their signatures to gain the same answer.

    THE DISJOINT TEST IS WHAT MAKES THE FAST PATH SAFE. When no two body ranges overlap, exactly
    one can contain a given line, so bisect and a scan cannot disagree — the result is identical
    by construction rather than by testing. Nesting is the only case where "the enclosing
    function" is ambiguous, and there the scan is kept.

    In C and C++ most files are entirely disjoint: bodies sit side by side. Lambdas, nested
    classes and in-class method definitions are what produce nesting, so the fallback is the
    exception rather than the rule.

    @brief A file's function ranges with an optional bisect index.
    @version 1
    """

    __slots__ = ("_starts", "_index")

    ## @brief Build the bisect index, or record that this file must use the scan.
    ## @return None.
    ## @version 1
    ## @utility
    def _prepare(self) -> None:
        """Sorted by body start, then checked for overlap in one pass: ranges are disjoint when
        each start is strictly after the previous end.

        @brief Prepare the lookup index.
        @version 1
        """
        ordered = sorted(self, key=lambda row: (row[2], row[3]))
        disjoint = all(ordered[i][2] > ordered[i - 1][3] for i in range(1, len(ordered)))
        self._index = ordered if disjoint else None
        self._starts = [row[2] for row in ordered] if disjoint else []

    ## Version 2: nested bodies resolve to the INNERMOST span (see `_ast_caller_at_line`).
    ##
    ## @brief The rowid of the function whose body contains `line`.
    ## @param line Source line to locate.
    ## @return The enclosing function's rowid, or None.
    ## @version 2
    ## @utility
    def caller_at(self, line: int) -> int | None:
        """@brief Locate the enclosing function.
        @return Its rowid, or None.
        @version 2
        """
        if getattr(self, "_index", ...) is ...:
            self._prepare()
        if self._index is None:
            ## Nested bodies: the innermost containing span, shared with the plain-list path.
            return _innermost(self, line)
        at = bisect.bisect_right(self._starts, line) - 1
        if at < 0:
            return None
        rid, _name, bs, be = self._index[at]
        return rid if bs <= line <= be else None


## @brief The innermost function span containing a line.
## @param rows (rowid, name, body start, body end) per function.
## @param line Source line to locate.
## @return The rowid of the smallest containing span, or None.
## @version 1
## @utility
def _innermost(rows: Any, line: int) -> int | None:
    """ONE DEFINITION, used by both lookup paths, so the two cannot disagree about nesting.

    @brief Smallest containing span.
    @return Rowid or None.
    @version 1
    """
    best: tuple[int, int] | None = None
    for rid, _name, bs, be in rows:
        if bs <= line <= be and (best is None or be - bs < best[1]):
            best = (rid, be - bs)
    return best[0] if best is not None else None


## Version 3: innermost span, not list order — see the docstring.
##
## @brief Ast caller at line.
## @version 3
## @utility
def _ast_caller_at_line(
    funcs_in_file: list[tuple[int, str, int, int]],
    call_line: int,
) -> int | None:
    """WHICH FUNCTION'S BODY CONTAINS THIS LINE. Linear in the file's function count and called
    once per call site, so its cost is O(functions x call sites) per file — 466,595 calls on a
    1,549-file target, and the shape that grows worst on the corpora that already build slowly.

    THE FAST PATH IS ONLY TAKEN WHEN IT IS PROVABLY IDENTICAL. `_FuncRanges.caller_at` uses a
    bisect when a file's body ranges are DISJOINT, where the containing range is unique and any
    correct method must return it. When ranges nest — a lambda inside a function, a method inside
    a class body — it falls back to this scan, because then "the enclosing function" has more
    than one answer and the existing one must be preserved.

    INNERMOST WINS (version 3, CLEW_BUILD_VERSION 9). The answer used to be "first in list order",
    which this docstring itself called an accident: `_build_function_indexes` has no ORDER BY.
    It stopped being harmless once TypeScript mixins were indexed — `getFileUrl` is defined inside
    the arrow `ClientFiles`, both spans contain its body, and list order credited every call in
    the REST client to the mixin factory instead of the method that makes it. The innermost
    containing span is the function whose body the line is in, by definition; ties (one span)
    keep the first.

    @brief The rowid of the function whose body contains a line.
    @return The enclosing function's rowid, or None.
    @version 3
    """
    if isinstance(funcs_in_file, _FuncRanges):
        return funcs_in_file.caller_at(call_line)
    return _innermost(funcs_in_file, call_line)


## @brief Ast record call edge.
## @param caller_rowid Enclosing function's rowid.
## @param callee_name Unqualified callee name harvested from the call site.
## @param name_to_rowids Name index built from _build_function_indexes.
## @param edges_resolved Accumulator for (caller, callee, source) with one match.
## @param edges_fuzzy Accumulator for (caller, callee, source) with several.
## @param source Provenance to stamp: 'ast' (bare identifier) or 'ast_member'.
## @param qualified The qualified callee text the call site wrote, or '' (#75).
## @param definition_of rowid → doxygen `definition` signature, for qualifier narrowing.
## @param bases_of Class name → its direct base class names, for inherited-method lookup.
##
## Version 8: a bare call with several candidates resolves lexically first (`_lexical`).
## Version 7: a qualified call the class itself cannot answer is looked up in its declared bases,
## nearest first, as the language does. Found on mattermost-mobile's TypeScript mixins.
## @param one_function Candidate sets that name one function, from _one_function_targets.
## Version 10: merges PR #59 — `one_function` (a bare call naming one decl/def pair).
## v11 (agent C's W4): passes the caller's definition, so an object is owned only in its module.
## v12 (W8): passes `file_of` to the lexical lookup.
## @version 12
## @utility
def _ast_record_call_edge(
    caller_rowid: int,
    callee_name: str,
    name_to_rowids: dict[str, list[int]],
    edges_resolved: list[tuple[int, int, str]],
    edges_fuzzy: list[tuple[int, int, str]],
    source: str = SOURCE_AST,
    *,
    qualified: str = "",
    definition_of: dict[int, str] | None = None,
    receiver: str = "",
    argc: int = -1,
    receiver_types: dict[str, set[str]] | None = None,
    scope_of: dict[int, str] | None = None,
    argc_of: dict[int, int] | None = None,
    construction: bool = False,
    unresolved: list[list[int]] | None = None,
    bases_of: dict[str, set[str]] | None = None,
    via_import: bool | None = None,
    class_scopes: frozenset[str] | None = None,
    implementors: dict[str, set[str]] | None = None,
    one_function: dict[tuple[int, ...], int] | None = None,
    file_of: dict[int, str] | None = None,
) -> None:
    """A UNIQUE NAME IS NOT EVIDENCE ABOUT A RECEIVER, and conflating the two made this
    layer assert fabrications as certainties.

    For `source='ast'` a single candidate really is resolved: the call site was a bare
    `identifier`, so the name IS the whole call and there is nothing else to verify.

    For `source='ast_member'` it is not. That edge was recovered by unwrapping
    `obj.method()` / `Ns::Class::method()` down to the UNQUALIFIED tail, so the receiver's
    type was never checked. A single candidate means only "exactly one function in the
    index happens to carry this name" — which is a fact about the index, not about the
    call. Measured on the public entropic index: 1,762 such edges were stamped
    `confidence='resolved'`, and `dossier('store')` returned 34 callers of which ONE was
    real — 2.9% precision, presented as certain. Meanwhile multi-candidate member calls
    were already honestly `fuzzy`, so the layer was MORE trustworthy where it knew less.

    Demoted rather than dropped, deliberately: `ast_member` is the sole evidence for
    77.7% of logical edges, so discarding it would cost far more than it fixes. `fuzzy`
    is exactly what it means — a function of that name exists and the specific one was
    never confirmed — and every consumer already reads that correctly, because both the
    reachability and thread BFS traverse only non-fuzzy edges and the tool descriptions
    already tell a model that `ast_member` edges are mostly fuzzy and may be wrong.

    A BARE CALL TO A DECL/DEF PAIR is resolved too: the pair is one function, so the name is
    still the whole call (see `_one_function_targets`).

    @brief Record one AST call edge, grading confidence by what was actually verified.
    @return None.
    @version 8
    """
    candidates = name_to_rowids.get(callee_name, [])
    if qualified and candidates:
        ## FAIL CLOSED on a qualified miss, and note that this needs NO branch of its own:
        ## narrowing to nothing leaves `candidates` empty and the loop below emits nothing,
        ## which is exactly what an unindexed free function already does. When the call site
        ## names a class explicitly and no indexed function bears it, the callee is OUTSIDE
        ## the index — `std::to_string`, `nlohmann::json::parse`, `::close` are 299 of the
        ## 662 matchable qualified sites on entropic. Falling back to the unqualified
        ## fan-out here would reintroduce exactly the fabrication fd384e5 removed, but with
        ## the call site's own evidence contradicting it, which is worse than the original.
        all_named = candidates
        candidates = _narrow_by_qualifier(qualified, candidates, definition_of)
        ## AN INHERITED METHOD IS FOUND WHERE THE LANGUAGE FINDS IT. `this.doFetch()` inside a
        ## class that does not define `doFetch` names the nearest base that does; the qualified
        ## match above looks only at the class itself and failed closed on every such call.
        if not candidates and bases_of:
            candidates = _inherited(qualified, all_named, definition_of or {}, bases_of)
        if len(candidates) == 1:
            ## GENUINELY resolved: the class was written at the call site and exactly one
            ## indexed function bears it. This is the only path on which an `ast_member`
            ## edge earns `resolved` — a unique NAME never did (see below).
            edges_resolved.append((caller_rowid, candidates[0], source))
            return
        ## CONSTRUCTION IS THE ONE CASE WHERE SEVERAL SURVIVORS ARE NOT A NAME GUESS (gh#15).
        ## A qualified call narrowing to several records NOTHING, deliberately and under a
        ## pinned test: one true observation must not become N assertions. But
        ## `make_unique<T>` NAMED T, so every survivor is a constructor of the class the call
        ## site wrote, and the set is bounded by that class rather than by a shared name.
        ## Refusing here would reproduce gh#15's silence for every class whose constructor is
        ## declared and defined separately, which is most of them.
        ##
        ## Fuzzy, not resolved: `_collapse_duplicate_targets` promotes the decl/def pair to one
        ## resolved edge and leaves genuine constructor overloads fuzzy, which is what they are.
        if construction and len(candidates) > 1:
            for rowid in candidates:
                edges_fuzzy.append((caller_rowid, rowid, source))
            return
    ## A MEMBER CALL REACHES A FREE FUNCTION ONLY THROUGH WHAT HOLDS IT (JS/TS): a module the file
    ## imports, or the object it is a property of. `xs.map()` on a local array is contrary
    ## evidence about every free `map`; `transitions.action()` names its owner and resolves.
    ## A receiver that is not a bare name (`Object.keys(o).map`) is a call's result: contrary
    ## evidence too, so the rule applies whenever the site is a JS/TS member call.
    if source == SOURCE_AST_MEMBER and via_import is not None and class_scopes is not None:
        candidates, owned = _member_reachable(
            candidates,
            receiver,
            via_import,
            definition_of or {},
            class_scopes,
            (definition_of or {}).get(caller_rowid, ""),
        )
        if len(owned) == 1:
            edges_resolved.append((caller_rowid, owned[0], source))
            return
    if source == SOURCE_AST_MEMBER and receiver and receiver_types and implementors:
        family = _interface_family(
            receiver, candidates, receiver_types, implementors, definition_of or {}
        )
        if family is not None:
            for rowid in family:
                edges_fuzzy.append((caller_rowid, rowid, source))
            return
    ## THE RECEIVER'S DECLARED TYPE IS EVIDENCE, and reading it is what makes a member call
    ## verifiable rather than merely reportable. `handle->engine->run_turn(input)` looked
    ## unresolvable only because nobody consulted `engine`'s type, which the index already
    ## holds: scoping to `entropic::AgentEngine` eliminates two same-named helpers in
    ## `tests/model/` outright, and arity separates what remains.
    ##
    ## Placed BEFORE the refusal below so a receiver-verified call earns `resolved` on the same
    ## footing as a qualified one — in both cases the SOURCE TEXT names the target, which is
    ## the distinction that whole refusal rests on.
    if source == SOURCE_AST_MEMBER and receiver and receiver_types:
        narrowed, receiver_verified = _narrow_by_receiver(
            receiver, argc, candidates, receiver_types, scope_of or {}, argc_of or {}
        )
        if receiver_verified and len(narrowed) == 1:
            edges_resolved.append((caller_rowid, narrowed[0], source))
            return
        ## THE RECEIVER IS VERIFIED BUT THE OVERLOAD IS NOT, which is exactly what `fuzzy`
        ## means and the one case where emitting several rows is honest rather than a fan-out.
        ## On entropic both `AgentEngine::run_turn` overloads take ONE argument
        ## (`const std::string&`, `std::vector<Message>`), so arity cannot split them and
        ## distinguishing further needs the argument's TYPE — real type checking, which this
        ## layer does not do.
        ##
        ## What makes this different from the expansion gh#347 removed is the BOUND: every row
        ## here is a method of the class the receiver is DECLARED to be, so the set is the
        ## overloads of one method on one class — not every same-named function in the repo,
        ## which is how `tests/` came to emit 778 edges per function. Fuzzy keeps it out of
        ## `mark_reachability` and the thread BFS while letting `callees` show that the call
        ## exists at all, which is the whole complaint: silence read as "calls nothing".
        if receiver_verified and len(narrowed) > 1:
            for rowid in narrowed:
                edges_fuzzy.append((caller_rowid, rowid, source))
            return
        candidates = narrowed
    ## A DECL/DEF PAIR COUNTS AS ONE CANDIDATE for a bare call. Two rows for one function were
    ## refused here as if they were two functions, so every bare C call to a prototyped function
    ## earned no edge; `_one_function_targets` admits a set only when it is one identity and at
    ## most one body, so two same-named functions are still refused below.
    target = _bare_call_target(candidates, source, one_function)
    if target is not None:
        edges_resolved.append((caller_rowid, target, source))
        return
    ## A BARE NAME RESOLVES LEXICALLY FIRST, as the language resolves it: the innermost enclosing
    ## scope that declares it, outward to the module. Only for parse-built definitions, whose
    ## `definition` IS the dotted scope path; doxygen-resolved languages are untouched.
    if source == SOURCE_AST and len(candidates) > 1 and definition_of:
        lexical = _lexical(caller_rowid, callee_name, candidates, definition_of, file_of)
        if lexical is not None:
            edges_resolved.append((caller_rowid, lexical, source))
            return
    ## AN UNRESOLVED CALL PRODUCES NO ROW (gh#347). This used to fan out — one row per
    ## same-named candidate — turning ONE true observation into N assertions. tree-sitter was
    ## never the problem: it correctly found a `call_expression`. The defect was resolving the
    ## callee TOKEN against a name index and, where N memberdefs shared the name, emitting all
    ## N. Measured on entropic: 1,982,040 of 2,049,965 edges (96.7%) were that expansion, and
    ## `tests/` alone emitted 778 edges per function against its own `src/`'s 25.
    ##
    ## A NAME IS NOT EVIDENCE OF LINKAGE, and it cannot be, because it is MUTABLE: rename
    ## `func_a` to `function_a` and anything keyed on the name silently changes meaning, while
    ## a real call chain is invariant under rename because both ends move together. A name is a
    ## human convention for humans reading output — never a key, a join, or proof.
    ##
    ## NOT REPLACED BY A ROW WITH A NULL CALLEE CARRYING THE NAME. That was proposed and
    ## rejected: storing `callee_name` preserves name-as-signal in a column.
    ##
    ## A SINGLE CANDIDATE WITH AN UNVERIFIED RECEIVER ALSO GETS NOTHING, which is why the
    ## `unverified_receiver` term above is load-bearing rather than an optimisation. `obj.foo()`
    ## where exactly one indexed `foo` exists is still not proof that `obj` is that class — the
    ## real receiver may be a class this index never saw.
    ##
    ## This repo already condemned this exact expansion in `event_edges._harvest_tagged`
    ## ("5294 edges where 175 are real") and fixed it for that layer only.
    ##
    ## `edges_fuzzy` stays in the signature deliberately: the insert path reports its length, so
    ## the build log now states a measured ZERO rather than falling silent about a layer that
    ## used to dominate the table.
    ##
    ## BUT THE REFUSAL IS RECORDED (gh#15). Emitting no row is right; leaving no TRACE was not.
    ## A consumer reading `callers: []` could not tell a symbol nothing calls from a symbol
    ## whose callers all failed to resolve, and gh#15's reporter acted on the first reading of
    ## the second and shipped a wrong conclusion. Every candidate this site could have meant
    ## takes one unresolved inbound site, so an empty `callers` can be graded at query time
    ## against a MEASUREMENT rather than hedged with a sentence — which `emptiness.py` records
    ## as the rule ("fix the corpus, not the sentence about the corpus") and gh#393 as the
    ## precedent for what a blanket hedge costs.
    ##
    ## THE NAME IS NOT STORED, so this does not reintroduce name-as-signal in a column: what is
    ## counted is a set of ROWIDS that were already resolved candidates, and the count says how
    ## often resolution was attempted against them and failed.
    if (
        unresolved is not None
        and candidates
        and not _receiver_contradicts(receiver, candidates, receiver_types, scope_of)
    ):
        unresolved.append(list(candidates))
    return


## @brief The one row a call resolves to without a receiver, or None.
## @param candidates The candidate rowids left after qualifier and receiver narrowing.
## @param source The call site's provenance.
## @param one_function Candidate sets that name one function, from _one_function_targets.
## @return The rowid, or None when the call must be refused.
## @version 1
## @utility
def _bare_call_target(
    candidates: list[int],
    source: str,
    one_function: dict[tuple[int, ...], int] | None,
) -> int | None:
    """A member call never resolves here: its receiver was not verified, and one row of that
    name is a fact about the index, not about the call. Anything else resolves when it has one
    candidate, or when its candidates are one function's decl/def rows.

    @brief Pick the target of a call that needs no receiver.
    @return The rowid, or None.
    @version 1
    """
    if source == SOURCE_AST_MEMBER:
        return None
    if len(candidates) == 1:
        return candidates[0]
    return (one_function or {}).get(tuple(candidates))


## Type spellings that name no class, so a receiver declared as one of them tells us nothing.
_NOT_A_CLASS = frozenset(
    {
        "auto",
        "void",
        "bool",
        "char",
        "short",
        "int",
        "long",
        "float",
        "double",
        "size_t",
        "unsigned",
        "signed",
        "wchar_t",
        "nullptr_t",
        "T",
        "U",
    }
)


## @brief The class name a declared type refers to, with wrappers peeled off.
## @param type_text A doxygen `memberdef.type` string.
## @return The bare class name, or '' when none is identifiable.
## @version 1
## @utility
def _receiver_class(type_text: str) -> str:
    """PEELS SMART POINTERS AND REFERENCES, because that is how a receiver is almost always
    spelled. `handle->engine` on entropic has declared type
    `std::unique_ptr< entropic::AgentEngine >`, and the class that owns the method is the
    TEMPLATE ARGUMENT, not the wrapper. Recursing handles the nested case
    (`unique_ptr<shared_ptr<Foo>>`) without a special branch.

    Returns '' rather than a guess for anything unidentifiable — `auto`, a template parameter,
    a function type. An empty result makes the caller fall through to today's behaviour, which
    is to emit no edge.

    @brief Reduce a declared type to its class name.
    @return Class name or ''.
    @version 1
    """
    text = (type_text or "").strip()
    for _ in range(6):
        if "<" not in text:
            break
        inner = text[text.index("<") + 1 : text.rindex(">")] if ">" in text else ""
        ## A multi-argument template (`map<K, V>`) names no single receiver class, so refuse
        ## rather than pick the first argument.
        if "," in inner:
            return ""
        text = inner.strip()
    text = text.replace("*", " ").replace("&", " ").strip()
    words = [w for w in text.split() if w not in ("const", "volatile", "struct", "class", "enum")]
    if len(words) != 1:
        return ""
    ## `auto` and the builtins name no class, so returning them would send the narrowing
    ## looking for a scope that cannot exist. Refuse instead, which falls through to
    ## today's behaviour.
    return "" if words[0] in _NOT_A_CLASS else words[0]


## Version 2: a parse-built variable is receiver evidence only as a class member.
##
## @brief Declared types of every member variable, keyed by the variable's own name.
## @param conn Open connection to the database being built.
## @return Mapping of variable name to the set of class names it may denote; empty when the
##         table carries no `type` column.
## @version 2
## @utility
def _receiver_types(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """THE RECEIVER'S TYPE IS ALREADY IN THE INDEX, which is the whole basis of this layer.
    doxygen records a member variable with its declared type, so `handle->engine`'s class is a
    documented fact rather than an inference — clew was simply not reading it.

    A SET per name, not one type, because two unrelated classes can both have a member called
    `engine` — and the narrowing REFUSES whenever the set holds more than one, since there is
    then no fact about which class the receiver is. Storing the set rather than the first type
    is what makes that refusal possible; keeping one arbitrary type would look identical and be
    a guess.

    @brief Index member-variable names to their declared classes.
    @return Name-to-classes mapping.
    @version 2
    """
    ## DEGRADES ON A TABLE WITHOUT THE COLUMN rather than raising. A minimal fixture, and any
    ## index predating this layer, has a `memberdef` with no `type` — receiver resolution simply
    ## does not apply there, which is missing knowledge and not an error. Five hermetic tests
    ## build exactly that shape and caught this immediately.
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(memberdef)")}
    if not {"type", "kind", "name"} <= columns:
        return {}
    ## A PARSE-BUILT VARIABLE COUNTS ONLY AS A CLASS MEMBER. Typing is keyed by the bare member
    ## name, so a TypeScript module constant — a test file's `const client: Other` — would type
    ## every `client.x()` in the tree; measured on mattermost-mobile it erased 370 functions'
    ## refused-site counts. doxygen's rows are unchanged.
    from .vocabulary import SYMBOL_SOURCE_COLUMN, SYMBOL_SOURCE_PARSE

    member_only = ""
    has_member = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'member'"
    ).fetchone()
    if SYMBOL_SOURCE_COLUMN in columns and has_member:
        member_only = (
            f" AND (COALESCE({SYMBOL_SOURCE_COLUMN}, '') <> '{SYMBOL_SOURCE_PARSE}' "
            "OR rowid IN (SELECT memberdef_rowid FROM member))"
        )
    types: dict[str, set[str]] = {}
    for name, type_text in conn.execute(
        "SELECT name, COALESCE(type, '') FROM memberdef WHERE kind = 'variable'" + member_only
    ):
        klass = _receiver_class(str(type_text))
        if klass:
            types.setdefault(str(name), set()).add(klass)
    return types


## @brief Candidates whose owning class matches the receiver's declared type.
## @param receiver The receiver's trailing member name, e.g. 'engine'.
## @param argc Argument count at the call site, or -1 when unknown.
## @param candidates Rowids sharing the callee name.
## @param receiver_types Name-to-classes mapping from `_receiver_types`.
## @param scope_of Rowid to owning scope.
## @param argc_of Rowid to declared parameter count.
## @return (survivors, verified) — `verified` is True only when the receiver's class
##         actually matched at least one candidate, so a caller can tell a real narrowing
##         from 'the receiver told us nothing'.
## @version 2
## @utility
def _narrow_by_receiver(
    receiver: str,
    argc: int,
    candidates: list[int],
    receiver_types: dict[str, set[str]],
    scope_of: dict[int, str],
    argc_of: dict[int, int],
) -> tuple[list[int], bool]:
    """TURNS AN UNVERIFIED MEMBER CALL INTO A VERIFIED ONE, using evidence the source text
    already carries. On entropic, `handle->engine->run_turn(input)`:

        engine   is a member variable, declared `std::unique_ptr< entropic::AgentEngine >`
        run_turn has FOUR rows — two `entropic::AgentEngine` overloads, and two unrelated
                 file-local helpers in `tests/model/*.cpp`

    Scoping to the declared class ELIMINATES the two test helpers outright — not
    deprioritises them, eliminates them, because the receiver's type says they cannot be the
    target. Argument count then separates the surviving overloads:
    `(const std::string&)` takes one, `(std::vector<Message>)` takes one — equal, so arity
    cannot split those two, and the call correctly stays unresolved rather than picking.

    RETURNS THE INPUT UNCHANGED when the receiver is unknown, so this can only ever NARROW.
    A receiver that is a local, a parameter, an `auto`, or a name doxygen never indexed leaves
    the caller exactly where it was: no edge, which is today's behaviour.

    @brief Narrow candidates by the receiver's declared class and the call's arity.
    @return Surviving candidates.
    @version 2
    """
    classes = receiver_types.get(receiver or "", set())
    if not classes or not candidates:
        return candidates, False
    ## INTERSECT THE RECEIVER'S POSSIBLE CLASSES WITH THE CLASSES THAT ACTUALLY DECLARE THIS
    ## METHOD, and require exactly one survivor. Two weaker rules were tried and both were
    ## wrong in opposite directions:
    ##
    ##   UNION — accept any candidate matching ANY of the receiver's classes. Measured: 56
    ##   fuzzy groups spanned more than one class, `parse_tool_calls` reaching five classes in
    ##   five files. A cross-file fan-out wearing a type-resolution costume.
    ##
    ##   SINGLE CLASS ONLY — refuse whenever the receiver name is declared more than once.
    ##   Measured: kills the case this exists for, because `engine` is declared in FOUR classes
    ##   in entropic (an AgentEngine unique_ptr, an AgentEngine*, a Python ChessEngine, an
    ##   `auto`), so `run_turn` refused again.
    ##
    ## The intersection is what carries evidence: `engine` may be four things, but only ONE of
    ## them declares `run_turn`, so the pair (receiver name, method name) pins the class even
    ## though neither does alone. `parse_tool_calls` exists on all five of its receiver's
    ## classes, so it stays refused — which is correct, since nothing here distinguishes them.
    ## COUNTED AS DISTINCT SCOPES, NOT DISTINCT TYPE SPELLINGS, and that distinction cost a
    ## fourth iteration to find. `engine` is declared both as
    ## `std::unique_ptr< entropic::AgentEngine >` and as `AgentEngine *`, which are the SAME
    ## class written two ways; `_scope_is` matches either against the one real scope, so
    ## counting spellings saw two owners and refused. The target is a scope in the index, so
    ## the scope is what must be unique.
    matched = {
        scope_of.get(rowid, "")
        for rowid in candidates
        if any(_scope_is(scope_of.get(rowid, ""), klass) for klass in classes)
    }
    ## ONE CLASS, NOT ONE STRING (gh#15). `len(matched) != 1` was the test, and it reproduced
    ## the spelling defect above one level down: doxygen emits a method twice, a header
    ## declaration and a definition, and writes the two rows' `scope` differently —
    ## `entropic::ServerManager` on one and `ServerManager` on the other. Both denote the one
    ## class the receiver is declared to be, `_scope_is` matches both, and counting the strings
    ## saw two owners and refused. Measured on entropic that silently dropped every call made
    ## through a pointer member: `init_builtins` and `load_plugins` each have exactly one
    ## production caller and reported none.
    if not _one_class(matched):
        return candidates, False
    ## EVERY SPELLING OF THE PINNED CLASS, not one picked arbitrarily. Selecting a single scope
    ## string would keep whichever row doxygen happened to write that way and drop the other,
    ## which is a coin flip between a declaration and a definition.
    scoped = [rowid for rowid in candidates if scope_of.get(rowid, "") in matched]
    ## NO MATCH IS NOT A NARROWING, and conflating the two nearly reshipped the exact fan-out
    ## gh#347 removed. Returning the untouched candidate list with `verified=False` is what
    ## stops the caller emitting one row per same-named function in the repo: measured, that
    ## mistake put 11,390 fuzzy edges into the entropic index in a single build.
    if not scoped:
        return candidates, False
    if len(scoped) > 1 and argc >= 0:
        by_arity = [rowid for rowid in scoped if argc_of.get(rowid, -1) == argc]
        if by_arity:
            return by_arity, True
    return scoped, True


## @brief The name a `definition` declares, without the return type in front of it.
## @param name The memberdef's bare name.
## @param definition doxygen's `definition` text, or a recovered row's declarator.
## @return The declared (possibly qualified) name, or `definition` unchanged when it is not
##         recognisably `<anything> <qualified name>`.
## @version 1
## @utility
def _declared_name(name: str, definition: str) -> str:
    """THE RETURN TYPE IS NOT PART OF WHICH FUNCTION THIS IS. doxygen writes a prototype's
    `definition` as `MBEDTLS_CHECK_RETURN_TYPICAL int mbedtls_aes_crypt_ecb`, and
    `recover_ast_symbols` writes the definition it recovered as the bare declarator,
    `mbedtls_aes_crypt_ecb`. Both name one function; compared whole they never matched, so a
    decl/def pair split across the two layers was never recognised as one.

    THE QUALIFIER STAYS. Only what precedes the last token is dropped, and only when that token
    ends in the function's own name, so `void ns::A::run` and `void ns::B::run` keep their
    classes. A name with a space in it (`operator bool`) or a `definition` whose last token is
    not the name falls back to the whole `definition`, which is the comparison this replaced.

    @brief Strip the return type from a definition string.
    @return The declared name.
    @version 1
    """
    words = definition.split()
    last = words[-1].lstrip("*&") if words else ""
    if " " in name or not (last == name or last.endswith("::" + name)):
        return definition
    return last


## @brief Every indexed function's identity, and which rows have bodies.
## @param conn Open connection to the database being built.
## @return (rowid → identity triple, set of rowids doxygen gave a body).
## @version 2
## @utility
def _function_identities(
    conn: sqlite3.Connection,
) -> tuple[dict[int, tuple[str, str, str]], set[int]]:
    """DEGRADES TO EMPTY rather than raising, on the same terms as `_receiver_types` one
    function up: `definition` and `argsstring` are doxygen's columns, not every database's, and
    a minimal fixture without them simply cannot say whether two rows are one function. An empty
    map makes the collapse inert — every group stays fuzzy, which is the behaviour before it
    existed — instead of failing a build.

    THE IDENTITY IS (name, declared name, parameter list without whitespace), not the raw
    columns. A prototype doxygen read and the definition `recover_ast_symbols` recovered spell
    one function differently: the `definition` carries a return type on one side only (see
    `_declared_name`), and the recovered `argsstring` keeps the source's line breaks while
    doxygen's is normalized. Compared raw, the two rows were two identities, so a call to the
    function was neither resolved nor counted as unresolved. The parameter TEXT is kept, so a
    different parameter list is still a different function.

    @brief Index function rowids to their identity, and note which carry a body.
    @return (identity map, defined rowids); both empty when the columns are absent.
    @version 2
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(memberdef)")}
    if not {"name", "definition", "argsstring", "bodystart"} <= columns:
        return {}, set()
    identity_of: dict[int, tuple[str, str, str]] = {}
    defined: set[int] = set()
    for rowid, name, definition, args, bodystart in conn.execute(
        "SELECT rowid, name, COALESCE(definition,''), COALESCE(argsstring,''), "
        "COALESCE(bodystart,0) FROM memberdef WHERE kind = 'function'"
    ):
        identity_of[int(rowid)] = (
            str(name),
            _declared_name(str(name), str(definition)),
            "".join(str(args).split()),
        )
        if int(bodystart) > 0:
            defined.add(int(rowid))
    return identity_of, defined


## @brief Every function row's body, and which rows sit in the file that holds their body.
## @param conn Open connection to the database being built.
## @return (rowid → (bodyfile, bodystart) for rows with a body, rowids defined in their own file).
## @version 1
## @utility
def _function_bodies(conn: sqlite3.Connection) -> tuple[dict[int, tuple[int, int]], set[int]]:
    """A BODY, NOT A ROW, IS ONE FUNCTION. doxygen copies a definition's body range onto the
    header row that declares it, so two rows can carry one body; and two `static` helpers with
    the same signature in two files are two bodies under one identity. `_one_function_targets`
    needs both facts, so this records where each row's body is and which row lives beside it.

    DEGRADES TO EMPTY when the columns are absent, as `_function_identities` does, which leaves
    every bare call to a decl/def pair refused as it was.

    @brief Map function rows to their bodies.
    @return (body map, home rowids).
    @version 1
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(memberdef)")}
    if not {"bodyfile_id", "bodystart", "file_id"} <= columns:
        return {}, set()
    body_of: dict[int, tuple[int, int]] = {}
    homes: set[int] = set()
    for rowid, bodyfile, bodystart, file_id in conn.execute(
        "SELECT rowid, COALESCE(bodyfile_id, 0), COALESCE(bodystart, 0), file_id "
        "FROM memberdef WHERE kind = 'function' AND COALESCE(bodystart, 0) > 0"
    ):
        body_of[int(rowid)] = (int(bodyfile), int(bodystart))
        if bodyfile and int(bodyfile) == int(file_id or 0):
            homes.add(int(rowid))
    return body_of, homes


## @brief The candidate sets that name one function, each mapped to the row a call should reach.
## @param name_to_rowids Name index built from _build_function_indexes.
## @param identity_of rowid → identity, from _function_identities.
## @param body_of rowid → (bodyfile, bodystart), from _function_bodies.
## @param homes Rows defined in the file that holds their body.
## @return tuple(candidate rowids) → the rowid to resolve to.
## @version 1
## @utility
def _one_function_targets(
    name_to_rowids: dict[str, list[int]],
    identity_of: dict[int, tuple[str, str, str]],
    body_of: dict[int, tuple[int, int]],
    *,
    homes: set[int],
) -> dict[tuple[int, ...], int]:
    """A BARE CALL TO A DECL/DEF PAIR IS A CALL TO ONE FUNCTION. `_ast_record_call_edge`
    resolves a bare identifier when its name matches one row, because then the name IS the whole
    call. A C function declared in a header and defined in a source file is two rows, so every
    bare call to it was refused, and `_collapse_duplicate_targets` — which knows the pair is one
    function — only ever sees receiver-verified member calls. Measured on public mbedtls
    (068ff080b369, whole-tree `clew --rebuild`): `mbedtls_platform_zeroize` had no inbound edge
    and 244 unresolved inbound sites.

    TWO CONDITIONS, BOTH REQUIRED. Every row shares one identity (`_attributable`, the test the
    unresolved count already uses), AND the rows carry at most one body. The second is what keeps
    gh#347's rule: two `static int helper(void)` definitions in two files share an identity and
    are two functions, and a name cannot say which one a call meant.

    KEYED BY THE CANDIDATE SET, NOT THE NAME. The lookup asks "do these rows name one function",
    which is a fact about rows; the name only produced them.

    THE ROW BESIDE ITS BODY WINS, then any row with the body, then the lowest rowid — the same
    preference `_one_target` applies, made deterministic.

    @brief Find the candidate sets that are one function.
    @return The target map.
    @version 1
    """
    targets: dict[tuple[int, ...], int] = {}
    for rowids in name_to_rowids.values():
        if len(rowids) < 2 or _attributable(rowids, identity_of) is None:
            continue
        bodies = {body_of[r] for r in rowids if r in body_of}
        if len(bodies) > 1:
            continue
        ranked = sorted(rowids, key=lambda r: (r not in homes, r not in body_of, r))
        targets[tuple(rowids)] = ranked[0]
    return targets


## @brief Promote a receiver-verified fuzzy group to one resolved edge when it names one function.
## @param edges_fuzzy (caller, callee, source) triples the receiver narrowing left unresolved.
## @param identity_of rowid → (name, definition, argsstring).
## @param defined The rowids doxygen gave a body, so a definition outranks its declaration.
## @return (promoted_to_resolved, still_fuzzy).
## @version 1
## @utility
def _collapse_duplicate_targets(
    edges_fuzzy: list[tuple[int, int, str]],
    identity_of: dict[int, tuple[str, str, str]],
    defined: set[int],
) -> tuple[list[tuple[int, int, str]], list[tuple[int, int, str]]]:
    """A DECLARATION AND ITS DEFINITION ARE ONE TARGET, NOT AN AMBIGUITY (gh#15). Once the
    receiver has pinned the class, the surviving candidates for a C++ method are usually the two
    memberdef rows doxygen writes for it — the header declaration and the definition — and
    grading that pair `fuzzy` calls a fully determined call unresolved. The cost is not
    cosmetic: `fuzzy` is skipped by `mark_reachability` and by the thread BFS, so the chain the
    caller was trying to walk still does not connect.

    Measured on entropic once the scope collapse landed: 756 fuzzy rows over 373 logical calls,
    and 354 of those calls (95%) were one function written twice.

    IDENTITY INCLUDES THE PARAMETER LIST, and that is the whole safety argument. Two genuine
    overloads share a `definition` — both `run_turn`s are `entropic::AgentEngine::run_turn` —
    and differ only in `argsstring`, so an identity keyed on the definition alone would merge
    the overloads this layer is required to leave unresolved, asserting one of them at random.

    GROUPED BY (caller, source, callee NAME), which reconstructs the candidate set one narrowing
    produced, because every row in it came from `name_to_rowids[callee_name]`. Grouping by
    identity instead would split a genuinely ambiguous call into one group per overload and
    promote every one of them, which is the fabrication this guards against inverted.

    FAIL CLOSED ON A MISSING IDENTITY. A rowid absent from `identity_of` — a thin index, a
    `memberdef` without the columns — yields no key, and an absent key must never read as equal
    to another absent key. Those rows stay fuzzy.

    @brief Collapse decl/def duplicates in a fuzzy group into one resolved edge.
    @return (promoted, remaining) edge triples.
    @version 1
    """
    groups: dict[tuple[int, str, str], list[tuple[int, int, str]]] = {}
    ungrouped: list[tuple[int, int, str]] = []
    for edge in edges_fuzzy:
        known = identity_of.get(edge[1])
        if known is None:
            ungrouped.append(edge)
            continue
        groups.setdefault((edge[0], edge[2], known[0]), []).append(edge)
    promoted: list[tuple[int, int, str]] = []
    remaining: list[tuple[int, int, str]] = list(ungrouped)
    for edges in groups.values():
        winner = _one_target(edges, identity_of, defined)
        if winner is None:
            remaining.extend(edges)
        else:
            promoted.append(winner)
    return promoted, remaining


## @brief The single edge a fuzzy group collapses to, or None when it names several functions.
## @param edges One group's (caller, callee, source) triples.
## @param identity_of rowid → (name, definition, argsstring).
## @param defined The rowids doxygen gave a body.
## @return The winning triple, or None when the group is genuinely ambiguous.
## @version 1
## @utility
def _one_target(
    edges: list[tuple[int, int, str]],
    identity_of: dict[int, tuple[str, str, str]],
    defined: set[int],
) -> tuple[int, int, str] | None:
    """THE DEFINITION WINS, because it is the row carrying a body and therefore the one a
    consumer following the edge wants to read; among rows that are all declarations or all
    definitions the lowest rowid wins, so a build is deterministic rather than dict-ordered.

    @brief Pick the one edge a collapsible group resolves to.
    @return The winning triple, or None when several functions remain.
    @version 1
    """
    if len({identity_of[edge[1]] for edge in edges}) != 1:
        return None
    return min(edges, key=lambda edge: (edge[1] not in defined, edge[1]))


## @brief Whether the receiver's declared class RULES OUT every candidate.
## @param receiver The receiver's trailing member name, or ''.
## @param candidates The candidate rowids the site refused between.
## @param receiver_types Name-to-classes mapping from `_receiver_types`.
## @param scope_of Rowid to owning scope.
## @return True only when the receiver is known AND matches no candidate.
## @version 1
## @utility
def _receiver_contradicts(
    receiver: str,
    candidates: list[int],
    receiver_types: dict[str, set[str]] | None,
    scope_of: dict[int, str] | None,
) -> bool:
    """CONTRARY EVIDENCE, NOT ABSENT EVIDENCE, and the distinction is the whole fix (gh#18).

    `IndexCache.close` reported 403 unresolved inbound sites because it is the only indexed
    `close` in a Python repository, so every `conn.close()` in the tree credited it — a
    number about how often a bare name appears in member-call position rather than about
    that symbol. `_receiver_types['conn']` is `{'sqlite3'}` and the candidate's scope is
    `clew.indexcache.IndexCache`, so the site does not merely fail to CONFIRM the call: it
    rules it out.

    THE RULE IS "CONTRADICTS", NOT "DOES NOT CONFIRM", and that was settled by measurement
    rather than taste. Dropping refusals whose receiver merely went unresolved made 84% of
    entropic's empty-caller symbols report "cannot say", withdrawing confidence from
    thousands of correct measured negatives — the blanket hedge `emptiness.py` records
    gh#393 withdrawing. Silence is not evidence.

    UNAVAILABLE BEFORE gh#21, which is why gh#18 sat open: Python emitted no receiver at
    all, so every refusal was blind and there was nothing here to read.

    @brief Whether the receiver's class excludes every candidate.
    @return True when the receiver is known and matches nothing.
    @version 1
    """
    classes = (receiver_types or {}).get(receiver or "", set())
    if not classes or not candidates:
        return False
    scopes = scope_of or {}
    return not any(
        _scope_is(scopes.get(rowid, ""), klass) for rowid in candidates for klass in classes
    )


## @brief Whether a set of memberdef scopes all denote one class.
## @param scopes The distinct `memberdef.scope` values that matched the receiver's type.
## @return True when they are spellings of a single class.
## @version 1
## @utility
def _one_class(scopes: set[str]) -> bool:
    """PAIRWISE, not transitively, and that is the conservative half. `_scope_is` is a
    `::`-boundary match in both directions, so `entropic::ServerManager` and `ServerManager`
    collapse — but `a::Session` and `b::Session` do NOT, because neither is a boundary suffix
    of the other. Requiring EVERY pair to match means a set like
    {`a::X`, `X`, `b::X`} refuses rather than chaining two real matches into a false one: a
    bare `X` sitting between two namespaces is exactly the ambiguity this must not resolve.

    An empty set is not one class — nothing matched, which is the caller's refusal path.

    @brief Whether every scope in the set names the same class.
    @return True for one class written one or more ways.
    @version 1
    """
    if not scopes:
        return False
    ordered = sorted(scopes)
    return all(
        _scope_is(ordered[i], ordered[j])
        for i in range(len(ordered))
        for j in range(i + 1, len(ordered))
    )


## @brief Whether a memberdef scope denotes the given class.
## @param scope The `memberdef.scope` value.
## @param klass A class name, possibly unqualified.
## @return True when they name the same class.
## @version 2
## @utility
def _scope_is(scope: str, klass: str) -> bool:
    """Matched at a `::` boundary in BOTH directions, because either side may be the qualified
    one: a member declared `AgentEngine*` has an unqualified class while the method's scope is
    `entropic::AgentEngine`, and the reverse happens when a type is written fully qualified in
    a namespace the method's scope omits. A bare substring test would let `Engine` match
    `MyEngineFactory`.

    @brief Compare a scope against a class name.
    @return True on a boundary-respecting match.
    @version 2
    """
    if not scope or not klass:
        return False
    if scope == klass:
        return True
    ## BOTH SEPARATORS (gh#18). This understood `::` only, and Python's scopes are
    ## DOT-separated — `clew.indexcache.IndexCache` — so it returned False for every Python
    ## receiver and `_narrow_by_receiver` could never match one. gh#21 gave Python a receiver
    ## and its whole receiver half was still inert; the +90 edges it measured all came from
    ## the `self.` qualifier path instead. Caught by a gh#18 control asserting that a MATCHING
    ## receiver is not treated as a contradiction.
    ##
    ## Widening is safe for C++ rather than merely convenient: a C++ scope is `::`-separated,
    ## so no `.` boundary exists in one for this to match at. The negative cases hold in both
    ## dialects — `other.IndexCacheHelper` does not match `IndexCache`, and `a.Session` does
    ## not match `b.Session`, because a boundary character is still required on the joining
    ## side.
    return any(scope.endswith(sep + klass) or klass.endswith(sep + scope) for sep in ("::", "."))


## @brief Candidates whose signature actually bears the qualified name written at the call site.
## @param qualified The qualified callee text, e.g. 'Ns::Class::method'.
## @param candidates Same-named memberdef rowids.
## @param definition_of Maps a rowid to its doxygen `definition` signature.
## @return The subset whose signature contains the qualified name at identifier boundaries.
## @version 1
## @utility
def _narrow_by_qualifier(
    qualified: str,
    candidates: list[int],
    definition_of: dict[int, str] | None,
) -> list[int]:
    """Uses `query._common._qualified_match`, which is the SAME boundary-checked comparison
    `rowids_for_name` already relies on — so `CoLinkOwner::run` cannot satisfy a search for
    `LinkOwner::run`. Reusing it rather than writing a second matcher is the point: two
    implementations of "does this signature bear this qualified name" would drift.

    Without a `definition_of` map the caller cannot narrow anything, so every candidate
    survives and the normal fan-out applies. That keeps the two sibling callers
    (`callback_edges`, `dispatch_edges`) working unchanged — neither has qualified call
    sites to narrow.

    @brief Filter same-named candidates by the qualified name at the call site.
    @return Matching rowids, possibly empty.
    @version 1
    """
    if not definition_of:
        return list(candidates)
    from .query._common import _qualified_match

    return [c for c in candidates if _qualified_match(definition_of.get(c, ""), qualified)]


## @brief Candidates a JS/TS member call can reach, and those its receiver names as owner.
## @param candidates Same-named candidate rowids.
## @param receiver The receiver's trailing name.
## @param via_import Whether the receiver is a module the calling file imports.
## @param definition_of rowid → definition.
## @param class_scopes Dotted names of every class and interface.
## @param caller_definition The caller's definition (ownership needs the object's module).
## @return (reachable candidates, non-method candidates owned by the receiver).
## v2 (agent C's W4): an object is owned only by a caller in its own module.
## @version 2
## @utility
def _member_reachable(
    candidates: list[int],
    receiver: str,
    via_import: bool,
    definition_of: dict[int, str],
    class_scopes: frozenset[str],
    caller_definition: str = "",
) -> tuple[list[int], list[int]]:
    """A METHOD IS ALWAYS REACHABLE by a member call — the receiver's type is unknown, which is
    not evidence against it. A NON-METHOD (a module function, a closure, an object's property) is
    reachable only through what holds it. A doxygen-built candidate is kept unchanged: its
    `definition` is not a dotted path and this rule says nothing about it.

    OWNERSHIP NEEDS THE OBJECT IN SCOPE (v2, agent C's W4): a receiver spelled like an object
    literal owns it only when the caller is defined in that object's own module. A parameter
    `api` in another file resolved to `src/api.ts`'s `api.get` by its name alone. An imported
    object takes the `via_import` branch above, which keeps it without claiming ownership.

    @brief Filter by member-call reachability.
    @return Reachable and receiver-owned rowids.
    @version 2
    """
    kept: list[int] = []
    owned: list[int] = []
    for rowid in candidates:
        definition = definition_of.get(rowid, "")
        if not _DOTTED.fullmatch(definition):
            kept.append(rowid)
            continue
        scope = definition.rsplit(".", 1)[0]
        if scope in class_scopes:
            kept.append(rowid)
        elif via_import:
            ## THROUGH AN IMPORTED MODULE: reachable, never "owned" — an alias that happens to
            ## equal the module's file name would otherwise resolve by coincidence.
            kept.append(rowid)
        elif scope.rsplit(".", 1)[-1] == receiver and _same_module(scope, caller_definition):
            kept.append(rowid)
            owned.append(rowid)
    return kept, owned


## @brief Whether a caller is defined in the module that holds an object.
## @param owner_scope The object's dotted path (`src.api.api`).
## @param caller_definition The caller's dotted definition (`src.api.useIt`), or "".
## @return True when the caller sits in the object's module.
## @version 1
## @utility
def _same_module(owner_scope: str, caller_definition: str) -> bool:
    """AN UNKNOWN CALLER FAILS CLOSED: ownership is the one path that makes a member call
    resolved, so without the caller's module there is no evidence the object is in scope.

    @brief Same module.
    @return Bool.
    """
    module = owner_scope.rsplit(".", 1)[0]
    return (
        bool(caller_definition)
        and "." in owner_scope
        and caller_definition.startswith(module + ".")
    )


## @brief Bare names of every interface the index holds.
## @param conn Open index connection.
## @return Interface names.
## @version 1
## @utility
def _interfaces(conn: sqlite3.Connection) -> frozenset[str]:
    """@brief Interface names. @return The set."""
    if not _table_exists(conn, "compounddef"):
        return frozenset()
    return frozenset(
        re.split(r"::|\.", str(name))[-1]
        for (name,) in conn.execute("SELECT name FROM compounddef WHERE kind = 'interface'")
    )


## @brief Each interface's implementors, transitively.
## @param bases_of Class name → direct base names.
## @param interfaces Interface names.
## @return Interface name → every class implementing it, directly or through a subclass.
## @version 1
## @utility
def _interface_implementors(
    bases_of: dict[str, set[str]], interfaces: frozenset[str]
) -> dict[str, set[str]]:
    """@brief Interface → implementors. @return The map."""
    below: dict[str, set[str]] = {}
    for derived, bases in bases_of.items():
        for base in bases:
            below.setdefault(base, set()).add(derived)
    out: dict[str, set[str]] = {}
    for iface in interfaces:
        seen: set[str] = set()
        stack = [iface]
        while stack:
            for sub in below.get(stack.pop(), ()):
                if sub not in seen:
                    seen.add(sub)
                    stack.append(sub)
        out[iface] = seen
    return out


## @brief The family an interface-typed receiver's call can reach, or None.
## @param receiver The receiver's trailing name.
## @param candidates Same-named candidate rowids.
## @param receiver_types Member-variable name → declared classes.
## @param implementors Interface → its implementors.
## @param definition_of rowid → definition.
## @return The candidates on the interface or an implementor; None when the rule does not apply.
## @version 1
## @utility
def _interface_family(
    receiver: str,
    candidates: list[int],
    receiver_types: dict[str, set[str]],
    implementors: dict[str, set[str]],
    definition_of: dict[int, str],
) -> list[int] | None:
    """AN INJECTED INTERFACE REACHES ITS IMPLEMENTATIONS, and nothing else. `this.svc` declared
    `UserService` can run the `getUser` of any class implementing `UserService` — which one is
    bound is container configuration the source does not state. So the call is narrowed to that
    family and recorded as a FUZZY edge to each: bounded by the declared type, never picked, and
    never reaching an unrelated class that merely has a `getUser` too.

    ONE DECLARATION ONLY. A receiver name declared with several types is the ambiguity
    `_narrow_by_receiver` already refuses, and it is left to that path unchanged; so is any
    class-typed receiver, which keeps C++ base-pointer resolution as it was.

    @brief Narrow to an interface's implementation family.
    @return Family rowids or None.
    @version 1
    """
    declared = receiver_types.get(receiver or "", set())
    if len(declared) != 1:
        return None
    (iface,) = declared
    if iface not in implementors:
        return None
    family = {iface} | implementors[iface]
    hits = [c for c in candidates if _owner_tail(definition_of.get(c, "")) in family]
    return hits or None


## @brief Dotted names of every class and interface the index holds.
## @param conn Open index connection.
## @return e.g. `app.client.rest.base.ClientBase`.
## @version 1
## @utility
def _class_scopes(conn: sqlite3.Connection) -> frozenset[str]:
    """@brief Class scope names. @return The set."""
    if not _table_exists(conn, "compounddef"):
        return frozenset()
    return frozenset(
        str(name).replace("::", ".")
        for (name,) in conn.execute(
            "SELECT name FROM compounddef WHERE kind IN ('class', 'interface', 'struct')"
        )
    )


## @brief The candidate a bare call names by lexical scope, or None.
## @param caller_rowid The calling function's rowid.
## @param name The bare callee name.
## @param candidates Every indexed function bearing the name.
## @param definition_of rowid → definition signature.
## @return The rowid declared in the innermost enclosing scope, or None.
## @param file_of rowid → file: the caller's own file wins a dotted-key collision (W8).
## v2 (W8): same-file preference.
## @version 2
## @utility
def _lexical(
    caller_rowid: int,
    name: str,
    candidates: list[int],
    definition_of: dict[int, str],
    file_of: dict[int, str] | None = None,
) -> int | None:
    """SCOPE BY SCOPE, INNERMOST FIRST: the caller's own body (`outer.helper.inner`), then each
    enclosing function or class, then the module. The first scope declaring exactly one candidate
    wins; a scope declaring two (an overload, a redeclaration) refuses rather than picks.

    PARSE-BUILT DEFINITIONS ONLY. Their `definition` is the dotted scope path
    (`src.a.outer.inner`); a doxygen definition carries a type and spaces (`int foo`), never
    matches the shape, and is resolved exactly as before.

    @brief Lexical resolution of a bare call.
    @return Rowid or None.
    @version 2
    """
    caller = definition_of.get(caller_rowid, "")
    if not _DOTTED.fullmatch(caller):
        return None
    parts = caller.split(".")
    for depth in range(len(parts), 0, -1):
        want = ".".join(parts[:depth]) + "." + name
        hits = [c for c in candidates if definition_of.get(c) == want]
        if len(hits) > 1 and file_of:
            ## TWO FILES, ONE DOTTED KEY (agent C's W8: `a.test.ts` and `a/test.ts` are both
            ## `src.a.test`): the caller's own file is its lexical scope.
            mine = file_of.get(caller_rowid)
            hits = [c for c in hits if file_of.get(c) == mine] or hits
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


## A parse-built definition: a dotted path of identifiers, no type, no spaces.
_DOTTED = re.compile(r"[\w$#]+(?:\.[\w$#]+)+")


## @brief The class a definition signature belongs to: `Base` for `a.b.Base.run` / `ns::Base::run`.
## @param definition A memberdef `definition` string.
## @return The owning class's bare name, or "".
## @version 1
## @utility
def _owner_tail(definition: str) -> str:
    """@brief Owning class of a definition. @return Bare class name or ""."""
    head = definition.split("(", 1)[0].strip().split(" ")[-1]
    parts = [p for p in re.split(r"::|\.", head) if p]
    return parts[-2] if len(parts) >= 2 else ""


## @brief Candidates defined on the NEAREST declared base of the qualified call's class.
## @param qualified The call site's `Class.method` / `Class::method`.
## @param candidates Every indexed function bearing the method's name.
## @param definition_of rowid → definition signature.
## @param bases_of Class name → direct base names.
## @return The candidates on the nearest base defining the method; empty when none or a tie.
## @version 1
## @utility
def _inherited(
    qualified: str,
    candidates: list[int],
    definition_of: dict[int, str],
    bases_of: dict[str, set[str]],
) -> list[int]:
    """NEAREST FIRST, AND A TIE IS NOT A CHOICE. Breadth-first over DECLARED bases, so a method
    defined on the direct base wins over one further up, as the language's lookup does. When two
    bases at the same distance both define it — a diamond — nothing is returned rather than one
    picked, and the call stays unresolved.

    @brief Resolve an inherited method through declared bases.
    @return Candidate rowids at the nearest defining base.
    @version 1
    """
    parts = [p for p in re.split(r"::|\.", qualified) if p]
    if len(parts) < 2:
        return []
    owners = {c: _owner_tail(definition_of.get(c, "")) for c in candidates}
    seen = {parts[-2]}
    level = set(bases_of.get(parts[-2], ()))
    while level:
        found = [c for c in candidates if owners[c] in level]
        if found:
            return found if len({owners[c] for c in found}) == 1 else []
        seen |= level
        level = {b for k in level for b in bases_of.get(k, ()) if b not in seen}
    return []


## @brief Class name → direct base class names, from the inheritance the index recorded.
## @param conn Open index connection.
## @return Bare derived name → bare base names.
## @version 1
## @utility
def _class_bases(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """BARE NAMES, because a call site's qualifier is bare. Two classes sharing a bare name merge
    their bases, which can only add candidates to the nearest level — and `_inherited` refuses a
    level whose candidates belong to more than one class, so a merge cannot pick wrongly.

    @brief Read declared inheritance.
    @return The map.
    @version 1
    """
    if not _table_exists(conn, "compoundref"):
        return {}
    out: dict[str, set[str]] = {}
    for derived, base in conn.execute(
        "SELECT d.name, b.name FROM compoundref r "
        "JOIN compounddef d ON d.rowid = r.derived_rowid "
        "JOIN compounddef b ON b.rowid = r.base_rowid"
    ):
        d = re.split(r"::|\.", str(derived))[-1]
        b = re.split(r"::|\.", str(base))[-1]
        if d and b:
            out.setdefault(d, set()).add(b)
    return out


# A call's `function` node is only a bare `identifier` for a free function.
# Every C++ member call, qualified call and template call wraps that identifier,
# and requiring the bare form dropped two thirds of a C++ codebase's call_expressions
# — field_expression 1006, qualified_identifier 995, template_function 406. C is
# barely affected on C codebases, which is why the gap read as "C++ is
# just sparse". Unwrapping yields the UNQUALIFIED tail, which is what
# `memberdef.name` stores; names that belong to stdlib/vendored code simply fail
# to resolve later, exactly as an unknown free function already does.
_CALLEE_TERMINAL = ("identifier", "field_identifier", "destructor_name", "operator_name")
_CALLEE_UNWRAP = {
    "field_expression": "field",  # obj.method() / ptr->method() / rust: obj.method()
    "qualified_identifier": "name",  # Ns::Class::method()
    # tree-sitter-rust's node for a qualified path call (`Type::method()`,
    # `module::func()`, `std::thread::spawn()`) — the direct Rust analogue of
    # C++'s qualified_identifier, and it happens to use the SAME field name
    # ("name"), so this is the only entry Rust's call-site harvest needed: the
    # walk below is driven entirely by tree-sitter node TYPE names, not by a
    # language flag, and `call_expression`/`field_expression`/`identifier` are
    # spelled identically in both grammars.
    "scoped_identifier": "name",  # rust: Type::method() / module::func()
    "template_function": "name",  # f<T>()
    "template_method": "name",  # obj.f<T>()
    "parenthesized_expression": None,  # (f)() — unwrap the sole child
}
_MAX_CALLEE_UNWRAP = 8


## @brief Reduce a call's `function` node to the identifier naming the callee.
## @param callee The call_expression's `function` child (may be None).
## @return The naming identifier node, or None when the callee is not a static name.
## @version 1
## @utility
def _callee_name_node(callee: Any) -> Any:
    """Peel member/qualified/template wrappers off a callee.

    Bounded iteration rather than recursion: a pathological chain cannot spin,
    and anything still unresolved after a few peels (a call through a function
    POINTER, a lambda, a functor's operator()) is correctly refused — those have
    no static callee name and belong to the fnptr layer, not here.
    """
    node = callee
    for _ in range(_MAX_CALLEE_UNWRAP):
        # None and a terminal are both final answers: None means the chain
        # dead-ended, a terminal is the name we were peeling towards.
        if node is None or node.type in _CALLEE_TERMINAL:
            return node
        if node.type not in _CALLEE_UNWRAP:
            return None
        field = _CALLEE_UNWRAP[node.type]
        node = node.child_by_field_name(field) if field else _sole_child(node)
    return None


## @brief The single named child of a wrapper node, if it has exactly one.
## @param node Parent node.
## @return The lone named child, or None.
## @version 2
## @utility
def _sole_child(node: Any) -> Any:
    """@brief Return the only named child, else None (ambiguous to unwrap)."""
    named = [c for c in node.children if c.is_named]
    return named[0] if len(named) == 1 else None


## @brief Harvest one file's rowid-free (callee_name, call_line, source) call sites.
## @return List of [callee_name, call_line, source] triples in walk order.
## v11: passes the `jsx` source tag to the JS/TS harvester, so a component rendered in
## JSX becomes a call edge rather than a component with no inbound edge at all.
## v12 (round 5): a member call on a typed local or parameter carries `Type::method` (agent C's W1).
## v13: #79: C++ declarations, new T, T{..} and init-list entries are construction sites
## @version 13
## @utility
def _ast_harvest_calls(tree: Any, src_bytes: bytes) -> list[list[Any]]:
    """Walk the parse tree iteratively, recording every direct call's callee
    identifier, source line, and whether the callee had to be UNWRAPPED from a
    member/qualified/template form. Deliberately rowid-free so the result can be
    cached against the file's content sha and re-resolved on a later build
    against that build's (different) memberdef rowids.

    A Python tree is handed to `pyast.harvest_calls`, which emits the SAME
    `[name, line, source]` shape and the SAME two provenance tags. The dialects
    are split rather than merged because Python names different nodes for the
    same concepts (`call`/`attribute` against `call_expression`/`field_expression`)
    — one walker serving both would make every branch conditional on a language
    the C path never needs to know about, and the C path's output is pinned by
    test precisely so this addition cannot perturb it.

    RUST NEEDS NO SEPARATE BRANCH. tree-sitter-rust spells calls/method-calls/
    identifiers identically to C++ (`call_expression`, `field_expression` with a
    `field` field, bare `identifier`) — the one node type it names differently is
    a qualified path (`scoped_identifier` where C++ has `qualified_identifier`),
    which `_CALLEE_UNWRAP` already maps to the same "name" field. So this walker
    falls through to the C/C++ path below for a Rust tree and produces the same
    `[name, line, source]` shape with no Rust-specific code here at all.

    JAVASCRIPT / TYPESCRIPT DO NEED ONE. On the C path only `f()` is a call: `this.m()`,
    `obj.m()` (a `member_expression`) and `new C()` were silently dropped. Their sites come
    from `jsast.harvest_calls` in Python's payload shape.

    @brief Per-file call-site harvest (C/C++/Rust here, Python via pyast, JS/TS via jsast).
    @version 9
    """
    if is_python_tree(tree):
        return harvest_calls(tree, src_bytes, SOURCE_AST, SOURCE_AST_MEMBER, SOURCE_BINDING)
    if is_js_tree(tree):
        return harvest_js_calls(
            tree, src_bytes, SOURCE_AST, SOURCE_AST_MEMBER, SOURCE_BINDING, jsx=SOURCE_JSX
        )
    sites: list[list[Any]] = []
    ## #79: declarations, `new T`, `T{..}` and init-list entries construct a class, in C++ only
    ## (`CPP_EVIDENCE`); they are appended after the walk once the tree has shown it is C++.
    built: list[list[Any]] = []
    cpp = False
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        cpp = cpp or node.type in CPP_EVIDENCE
        built.extend(construction_sites(node, src_bytes))
        if node.type != "call_expression":
            continue
        raw_callee = node.child_by_field_name("function")
        callee_node = _callee_name_node(raw_callee)
        if callee_node is None:
            continue
        source = SOURCE_AST if callee_node is raw_callee else SOURCE_AST_MEMBER
        callee_name = src_bytes[callee_node.start_byte : callee_node.end_byte].decode(
            "utf-8", errors="replace"
        )
        ## KEEP THE QUALIFIER (#75). Peeling `Ns::Class::method()` to its tail is what lets
        ## it match `memberdef.name` — and it also discards the one piece of evidence that
        ## could say WHICH `method`. Measured on the entropic index: 2,301 of 10,723
        ## member-ish call sites (21%) are qualified, so the class is written right there and
        ## was being thrown away. `_common._qualified_match` already knows how to use it.
        ##
        ## A FOURTH payload element rather than a reshape: `_fold_call_sites` already reads
        ## `site[2] if len(site) > 2`, so a shorter cached payload from an older build stays
        ## readable instead of raising.
        ## FIFTH AND SIXTH elements, appended for #482 rather than reshaping, exactly as the
        ## qualifier was: `_fold_call_payload` reads each index defensively, so a payload
        ## cached by an older build stays foldable. The stage_version bump makes that cold.
        ##
        ## These two are what turn an unverified member call into a verified one. The
        ## receiver's declared type is already in the index — `handle->engine` is a member
        ## variable of type `std::unique_ptr< entropic::AgentEngine >` — so scoping the callee
        ## to that class eliminates same-named functions in unrelated files outright. Arity
        ## then separates surviving overloads.
        qualifier = _qualifier_text(raw_callee, src_bytes)
        receiver = _receiver_tail(raw_callee, src_bytes)
        if not qualifier:
            ## A LOCAL OR PARAMETER WHOSE DECLARATION STATES ITS TYPE (agent C's W1): the call is
            ## a call on that class, written as `Type::method` so the qualified path resolves it
            ## or fails closed — never a same-named member's type.
            local_class = _local_receiver_class(raw_callee, src_bytes)
            qualifier = f"{local_class}::{callee_name}" if local_class else ""
        ## gh#15. `std::make_unique<T>(...)` unwraps to `make_unique`, a name no repository
        ## index holds, so the construction emitted nothing — and on entropic that hid the SOLE
        ## production construction of every MCP server, leaving `dossier` to offer a test helper
        ## as the only caller. The constructed class is written outright in the template
        ## argument, so this reads a stated fact rather than inferring a type.
        constructed = _construction_type(callee_name, raw_callee, src_bytes)
        if constructed:
            callee_name, qualifier, receiver = _class_tail(constructed), constructed, ""
        sites.append(
            [
                callee_name,
                node.start_point[0] + 1,
                source,
                qualifier,
                receiver,
                _call_argc(node),
                bool(constructed),
            ]
        )
    return sites + built if cpp else sites


## The standard-library factories that construct a T named in their template argument. Kept
## to the two that name the class OUTRIGHT: `std::make_unique<T>` and `std::make_shared<T>`.
## `std::make_pair` and friends are deliberately absent — they deduce from the arguments, so the
## call site does not state a class and there is nothing here to read.
_CONSTRUCTING_TEMPLATES = ("make_unique", "make_shared")


## @brief The class a factory-template call constructs, as the call site wrote it.
## @param callee_name The unwrapped callee tail, e.g. 'make_unique'.
## @param raw_callee The call_expression's `function` child.
## @param src_bytes The file's bytes, for slicing.
## @return e.g. 'entropic::BashServer', or '' when this is not a construction.
## @version 1
## @utility
def _construction_type(callee_name: str, raw_callee: Any, src_bytes: bytes) -> str:
    """READS THE TEMPLATE ARGUMENT, WHICH IS NOT AN INFERENCE. `std::make_unique<T>` states T
    at the call site as plainly as `T(...)` does, so recovering the edge needs no type analysis
    — only the argument the source already carries. That is why this is cheap where general
    receiver resolution is not.

    `std::make_unique` parses as a `qualified_identifier` whose `name` is the
    `template_function`, so the scope is peeled first; a bare `make_unique<T>` is the
    `template_function` outright. Anything else returns '' and the call is harvested unchanged.

    @brief The constructed class's text, or '' when the call constructs nothing.
    @return The first template argument as written.
    @version 1
    """
    if callee_name not in _CONSTRUCTING_TEMPLATES or raw_callee is None:
        return ""
    node = raw_callee
    if node.type == "qualified_identifier":
        node = node.child_by_field_name("name")
    if node is None or node.type != "template_function":
        return ""
    args = node.child_by_field_name("arguments")
    if args is None or not args.named_children:
        return ""
    first = args.named_children[0]
    return src_bytes[first.start_byte : first.end_byte].decode("utf-8", errors="replace")


## One definition, shared with the construction forms (#79).
_class_tail = class_tail


## @brief The candidate map without the functions C++ forbids calling (`= delete`).
## @param conn Open connection to the database being built.
## @param name_to_rowids name → candidate rowids.
## @return The same map, deleted functions removed (a name left with none is dropped).
## @version 1
## @req REQ-DDB-PIPE-003
def _without_deleted(
    conn: sqlite3.Connection, name_to_rowids: dict[str, list[int]]
) -> dict[str, list[int]]:
    """A CALL TO A DELETED FUNCTION DOES NOT COMPILE, so no edge to one is ever true. doxygen
    records the `=delete` in `argsstring`; an index without the column is returned unchanged.

    @brief Drop deleted functions from the candidates.
    @return Map.
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(memberdef)")}
    if "argsstring" not in columns:
        return name_to_rowids
    deleted = {
        int(r)
        for (r,) in conn.execute(
            "SELECT rowid FROM memberdef WHERE kind = 'function' "
            "AND REPLACE(COALESCE(argsstring, ''), ' ', '') LIKE '%=delete'"
        )
    }
    if not deleted:
        return name_to_rowids
    kept = {n: [r for r in rs if r not in deleted] for n, rs in name_to_rowids.items()}
    return {n: rs for n, rs in kept.items() if rs}


## @brief The trailing member name of a member call's receiver.
## @param raw_callee The call_expression's `function` child.
## @param src_bytes The file's bytes, for slicing.
## @return e.g. 'engine' for `handle->engine->run_turn()`, or '' when there is no receiver.
## v2 (round 5): a bare receiver the function declares is recorded empty (agent C's W1).
## @version 2
## @utility
def _receiver_tail(raw_callee: Any, src_bytes: bytes) -> str:
    """THE TAIL, not the whole expression. For `handle->engine->run_turn(input)` the callee is
    a `field_expression` whose `argument` is itself `handle->engine`; the piece that has a
    DECLARED TYPE in the index is that inner expression's own `field`, `engine`. Taking the
    outer text (`handle->engine`) would match no memberdef, and taking the root (`handle`)
    would resolve to the handle's type rather than the engine's.

    A BARE-IDENTIFIER RECEIVER the enclosing function declares — a parameter or a local —
    yields ''. v1 assumed such a name "simply fails to resolve later"; agent C's audit (W1)
    showed it does not: member typing is keyed by NAME, so a local `EngB *engine` was resolved to
    `EngA::run` because some class has a member `EngA *engine`. A bare name no local declares
    (`engine->run()` inside a method of the class that owns it) still means the member.

    @brief Extract the receiver's trailing member name.
    @return The name, or ''.
    @version 2
    """
    if raw_callee is None or raw_callee.type != "field_expression":
        return ""
    recv = raw_callee.child_by_field_name("argument")
    if recv is None:
        return ""
    node = recv.child_by_field_name("field") if recv.type == "field_expression" else recv
    if node is None or node.type not in ("identifier", "field_identifier"):
        return ""
    name = src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
    if recv.type == "identifier" and name in _c_locals(_enclosing_c_function(recv), src_bytes):
        return ""
    return name


## @brief The class a bare local or parameter receiver is declared as, or "".
## @param raw_callee The call's `function` node.
## @param src_bytes The file's raw bytes.
## @return The class name (smart pointers peeled), or "" when not a typed local.
## @version 1
## @utility
def _local_receiver_class(raw_callee: Any, src_bytes: bytes) -> str:
    """@brief Typed local receiver. @return Class or ''."""
    if raw_callee is None or raw_callee.type != "field_expression":
        return ""
    recv = raw_callee.child_by_field_name("argument")
    if recv is None or recv.type != "identifier":
        return ""
    name = src_bytes[recv.start_byte : recv.end_byte].decode("utf-8", errors="replace")
    type_text = _c_locals(_enclosing_c_function(recv), src_bytes).get(name, "")
    return _receiver_class(type_text) if type_text else ""


## @brief The function definition a node sits in, or None.
## @param node A node.
## @return The `function_definition`, or None at file scope.
## @version 1
## @utility
def _enclosing_c_function(node: Any) -> Any:
    """@brief Enclosing function. @return Node or None."""
    cur = node.parent
    while cur is not None and cur.type != "function_definition":
        cur = cur.parent
    return cur


## @brief Names a C/C++ function declares — parameters and variables — with their declared types.
## @param func A `function_definition`, or None.
## @param src_bytes The file's raw bytes.
## @return {name: declared type text, "" when the declaration does not name one}.
## @version 1
## @utility
def _c_locals(func: Any, src_bytes: bytes) -> dict[str, str]:
    """ONLY DECLARATOR NAMES, never initialisers: `EngB *engine = new EngB()` declares `engine`;
    the `new EngB()` names nothing — except as the TYPE of an `auto` declaration (`auto e = new
    EngB()`, `auto e = std::make_unique<EngB>()`), where it is what the declaration states. A
    lambda's own declarations are included, which can only withhold a member type, never invent
    one.

    @brief Local names and types.
    @return Names to types.
    """
    if func is None:
        return {}
    names: dict[str, str] = {}
    stack = [func.child_by_field_name("declarator"), func.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if node.type in ("parameter_declaration", "declaration", "optional_parameter_declaration"):
            type_node = node.child_by_field_name("type")
            stated = _text_of(type_node, src_bytes)
            for decl in node.children_by_field_name("declarator"):
                for name in _c_declarator_name(decl, src_bytes):
                    names.setdefault(
                        name, _auto_type(decl, src_bytes) if stated == "auto" else stated
                    )
        ## INTO INITIALISERS TOO: a lambda's own locals (`auto fn = [](void *ud) { auto *o = ...;`)
        ## are locals of the function it sits in, as far as a receiver there is concerned.
        stack.extend(node.children)
    return names


## @brief A node's text, or "".
## @param node A node, or None.
## @param src_bytes The file's raw bytes.
## @return The text.
## @version 1
## @utility
def _text_of(node: Any, src_bytes: bytes) -> str:
    """@brief Text. @return Str."""
    if node is None:
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


## @brief The class an `auto` declaration's initialiser constructs, or "".
## @param decl The `init_declarator`.
## @param src_bytes The file's raw bytes.
## @return `T` for `new T(...)`, `std::make_unique<T>()` / `make_shared<T>()`, or a
##         `static_cast<T>` / `dynamic_cast<T>` / `reinterpret_cast<T>` / `const_cast<T>`, else "".
## @version 1
## @utility
def _auto_type(decl: Any, src_bytes: bytes) -> str:
    """ONLY A STATED CONSTRUCTION: `auto x = make_thing()` names no type here, and a guess would
    be the coincidence this replaces.

    @brief Auto type.
    @return Type text.
    """
    value = decl.child_by_field_name("value") if decl is not None else None
    if value is None:
        return ""
    if value.type == "new_expression":
        return _text_of(value.child_by_field_name("type"), src_bytes)
    if value.type == "call_expression":
        callee = value.child_by_field_name("function")
        name = _text_of(callee, src_bytes)
        ## THE NAME BEFORE ITS TEMPLATE ARGUMENT: `static_cast<ns::Orch *>` holds a `::` of its own.
        bare = name.split("<", 1)[0].rsplit("::", 1)[-1].strip()
        if bare in _CASTS and "<" in name and ">" in name:
            ## `static_cast<HookRegistry*>(p)` STATES the type as plainly as `new T` does
            ## (found vetting entropic: `auto* reg = static_cast<HookRegistry*>(...)`).
            return name[name.index("<") + 1 : name.rindex(">")]
        return _construction_type(bare, callee, src_bytes) or ""
    return ""


## The C++ casts whose template argument is the result's type.
_CASTS = frozenset({"static_cast", "dynamic_cast", "reinterpret_cast", "const_cast"})


## @brief The identifier a declarator declares (through pointers, references, arrays, inits).
## @param decl A declarator node.
## @param src_bytes The file's raw bytes.
## @return Zero or one name.
## @version 1
## @utility
def _c_declarator_name(decl: Any, src_bytes: bytes) -> list[str]:
    """@brief Declared name. @return Names."""
    cur = decl
    while cur is not None and cur.type != "identifier":
        cur = cur.child_by_field_name("declarator")
    if cur is None:
        return []
    return [src_bytes[cur.start_byte : cur.end_byte].decode("utf-8", errors="replace")]


## @brief How many arguments a call site passes.
## @param call_node The call_expression node.
## @return The count, or -1 when the argument list cannot be read.
## @version 1
## @utility
def _call_argc(call_node: Any) -> int:
    """Counts NAMED children of the `arguments` node, so punctuation is not counted. Returns -1
    rather than 0 when the list is unreadable, because 0 is a real arity and conflating "no
    arguments" with "unknown" would make arity narrowing pick a nullary overload for a call
    whose arguments were simply not parsed.

    @brief Count a call's arguments.
    @return Count, or -1 when unknown.
    @version 1
    """
    args = call_node.child_by_field_name("arguments")
    if args is None:
        return -1
    return sum(1 for child in args.children if child.is_named)


## @brief The full qualified callee text, when the call site wrote one.
## @param raw_callee The call_expression's `function` child.
## @param src_bytes The file's bytes, for slicing.
## @return e.g. 'Ns::Class::method', or '' when the callee carries no qualifier.
## @version 3
## @utility
def _qualifier_text(raw_callee: Any, src_bytes: bytes) -> str:
    """Only a `qualified_identifier` (or, for Rust, its `scoped_identifier`
    analogue — `Type::method`/`module::func`) is reported. A `field_expression`
    (`obj.method()`) names a RECEIVER, not a type — resolving those needs the
    receiver's declared type, which is 79% of the member-ish sites and a much
    larger job.

    A `template_function` is unwrapped one level first, because `Class::method<T>()` puts
    the qualified name inside the template node.

    @brief Extract the qualified callee text when present.
    @return Qualified name, or ''.
    @version 3
    """
    node = raw_callee
    if node is not None and node.type == "template_function":
        node = node.child_by_field_name("name")
    if node is None or node.type not in ("qualified_identifier", "scoped_identifier"):
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


## @brief Layer 3's cacheable per-file call-site harvester.
## @version 1
class _CallSiteHarvester(Harvester):
    """Records `(callee_name, call_line)` per file for Layer 3.

    @brief Layer 3 per-file harvester.
    @version 1
    """

    stage = STAGE_AST_CALLS
    # Bump when _ast_harvest_calls' extraction changes.
    # 2: sites carry provenance (ast vs ast_member)
    # 3: Python files are parsed at all, so a `.py` path that previously cached
    #    nothing now yields real sites.
    # 4: gh#1 — a Python keyword-argument function binding is harvested as an extra
    #    site tagged 'binding', so a `.py` payload cached at 3 is missing those rows.
    # 5: #482 — a site now carries the receiver's trailing member name and the call's
    #    argument count, which is what lets a member call resolve to ONE method instead
    #    of none. A payload cached at 4 lacks both and would silently keep the old
    #    behaviour, so the bump is what makes the fix take effect on an existing index.
    # 6: gh#15 — a `std::make_unique<T>` / `make_shared<T>` site is harvested as a call to
    #    T's CONSTRUCTOR rather than to the factory template, and carries a seventh element
    #    saying so. A payload cached at 5 still names `make_unique`, which resolves to
    #    nothing, so without the bump the construction edges never appear on an existing
    #    index.
    # 7: gh#21 — a PYTHON site now carries a qualifier and a receiver, which it never did.
    #    A payload cached at 6 has three elements, so `_fold_call_payload` reads empty
    #    strings for both and every Python member call keeps refusing exactly as before —
    #    the bump is what makes the fix take effect on an existing index.
    ## 8: JS/TS sites come from jsast (they used to take the C path and lose every
    ## member call), so a payload cached for a JS file must be re-harvested.
    ## 9: JS/TS payloads now carry `jsx` sites for components rendered in JSX, so a payload
    ## cached before them would leave every component without the callers that render it.
    ## 10: `this.m()` inside a TypeScript mixin class carries the mixin's name as its qualifier;
    ## a payload cached at 9 carries none, and the inherited lookup could never engage.
    ## 11: JS/TS member sites carry whether the receiver is an imported module (8th element).
    ## 12: a bash script is no longer mistaken for JavaScript (`is_js_tree` v2), so its payload
    ## changes path; a payload cached at 11 would keep the JS reading.
    ## 13: Python member sites carry the module their receiver is imported as (9th element),
    ## and keyword bindings naming a local are dropped; a payload cached at 12 has neither.
    ## 14 (round 5): `from .. import x` records `..x`, not `...x`; a payload cached at 13 climbs
    ## one package too far.
    ## 15 (round 5, agent C's W2/W3): a bare call or bare argument naming a parameter or local
    ## value is no longer emitted (Python and JS/TS); a payload cached at 14 still carries them.
    ##     And (W1) a C/C++ receiver the calling function declares as a parameter or local is
    ##     recorded empty, so it can no longer take a same-named member's type.
    ## 16 (agent C's W6): a JS/TS `super.m()` is qualified by the enclosing class's first base.
    ## 17 (2.0.0, R5-CORE D1): a Python method's receiver is its first parameter, so
    ##    `this.helper()` is class-qualified; a payload cached at 16 carries it as a receiver.
    ## 18 (#79): C++ declarations, `new T`, `T{..}` and init-list entries are construction sites.
    stage_version = 18
    label = "tree-sitter"

    ## @brief Harvest one file's call sites.
    ## @return List of [callee_name, call_line] pairs.
    ## @version 1
    ## @req REQ-DDB-PIPE-003
    def harvest(self, tree: Any, src_bytes: bytes) -> Any:
        return _ast_harvest_calls(tree, src_bytes)


## @brief Layer 3's per-file harvester.
## @return A Harvester whose cache key this stage will look for.
## @version 2
## @req REQ-DDB-PIPE-003
def call_site_harvester() -> Harvester:
    """Public factory for gh#358's shared parse pass. Only the PARSE is shared: the
    self-edge guard this layer runs after resolution still runs from inside the
    stage, after resolution, never from the shared pass.

    @brief Build this stage's harvester.
    @version 2
    """
    return _CallSiteHarvester()


## @brief The one candidate a call through an imported module names, or None.
## @param module The dotted module the receiver is imported as ("" for none).
## @param caller_file The calling file, repo-relative (a relative import starts there).
## @param candidates Same-named candidate rowids.
## @param file_of rowid → repo-relative file.
## @return The rowid, or None when the module names no file or not exactly one candidate.
## v2 (round 5, 4d-0): an alias of a PACKAGE — `from .. import query as q; q.dossier()` — names
## the one candidate defined inside that package (its `__init__` re-exports it).
## v3 (agent C's audit, W5): only for a RELATIVE import or an absolute package at the repository
## root — v2 matched `/<stem>/` anywhere, so `import json` landed in `vendor/json/`.
## @param py_roots (package directories, global import roots) from `_py_import_roots`, or None.
## v4 (W5): an ABSOLUTE module resolves on an import root only — the repository root, a
## top-level package's parent, or the caller's own script directory — never by path suffix.
## @version 4
## @req REQ-DDB-PIPE-003
def _via_module(
    module: str,
    caller_file: str,
    candidates: list[int],
    file_of: dict[int, str] | None,
    py_roots: tuple[frozenset[str], frozenset[str]] | None = None,
) -> int | None:
    """THE IMPORT NAMES THE FILE, so this is resolution, not a guess: `from ..query import export
    as _export` makes `_export.f()` a call of `f` in `<pkg>/query/export.py` — not of a namesake
    elsewhere. A path no candidate's file bears (an alias of a FUNCTION, not a module) resolves
    nothing and the site falls through to the ordinary member rules.

    @brief Resolve through a module.
    @return Rowid or None.
    """
    if not module or not file_of:
        return None
    paths = _module_paths(module, caller_file)
    if py_roots is not None:
        paths = _rooted(module, caller_file, paths, py_roots)
    hits = [
        c
        for c in candidates
        if any(_names_module(file_of.get(c, ""), p, py_roots is not None) for p in paths)
    ]
    if not hits:
        ## A PACKAGE ALIAS (found by the round-5 wiki: every MCP flow stopped at `q.dossier`):
        ## `q.f` is the package's attribute, which its `__init__` imported from one of its
        ## modules. Exactly one candidate inside the package is that function; two are refused.
        relative = module.startswith(".")
        hits = [
            c for c in candidates if any(_inside(file_of.get(c, ""), p, relative) for p in paths)
        ]
    return hits[0] if len(hits) == 1 else None


## @brief Where Python can import an absolute module from, for this build's files.
## @param rels Every indexed repo-relative path.
## @return (directories holding an `__init__.py`, global import roots).
## @version 1
## @utility
def _py_import_roots(rels: Any) -> tuple[frozenset[str], frozenset[str]]:
    """THE REPOSITORY ROOT AND EACH TOP-LEVEL PACKAGE'S PARENT (a `src/` layout's `src`). A
    package is a directory with `__init__.py`; a top-level one is a package whose parent is not.

    @brief Import roots.
    @return (package dirs, roots).
    """
    packages = frozenset(r[: -len("/__init__.py")] for r in rels if str(r).endswith("/__init__.py"))
    roots = {""} | {
        d.rsplit("/", 1)[0] if "/" in d else "" for d in packages if _parent(d) not in packages
    }
    return packages, frozenset(roots)


## @brief A path's parent directory ("" at the root).
## @param rel A repo-relative path.
## @return The parent.
## @version 1
## @utility
def _parent(rel: str) -> str:
    """@brief Parent. @return Dir."""
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


## @brief An absolute module's stems, anchored on the import roots this caller sees.
## @param module The dotted module.
## @param caller_file The calling file.
## @param paths The unanchored stems from `_module_paths`.
## @param py_roots (package dirs, global roots).
## @return Root-anchored stems (a relative module's stems unchanged).
## @version 1
## @utility
def _rooted(module: str, caller_file: str, paths: list[str], py_roots: tuple) -> list[str]:
    """A RELATIVE stem is anchored at the caller's package already. An absolute one is joined to
    each root: the global ones and the caller's own script directory — the nearest ancestor that
    is not a package, which Python (and pytest) put on `sys.path` for that file.

    @brief Anchor stems.
    @return Stems.
    """
    if module.startswith("."):
        return paths
    packages, roots = py_roots
    base = _parent(caller_file)
    while base in packages:
        base = _parent(base)
    anchors = sorted(roots | {base})
    return [f"{a}/{p}" if a else p for a in anchors for p in paths]


## @brief Whether a file lies inside the package a module stem names.
## @param rel A repo-relative file.
## @param stem A module stem (`pkg/query`).
## @param relative Whether the import was relative (the stem is then already anchored).
## @return True when the file is under that directory, anchored at the stem's start.
## v2 (W5): never a tree-wide suffix — an absolute stem must start at the repository root.
## @version 2
## @utility
def _inside(rel: str, stem: str, relative: bool = False) -> bool:
    """A RELATIVE stem is the caller's own package path, so it is anchored; an absolute one is
    anchored at the root. A same-named directory deep in the tree (`vendor/json/`) is not the
    package `import json` names.

    @brief Inside a package.
    @return Bool.
    """
    del relative  # both forms are root-anchored paths by the time they reach here
    return bool(stem) and rel.startswith(stem + "/")


## @brief The file stems a dotted module may live at.
## @param module `..query.export` (relative) or `pkg.query.export` (absolute).
## @param caller_file The calling file, repo-relative.
## @return Candidate stems without suffix (`pkg/query/export`).
## @version 1
## @utility
def _module_paths(module: str, caller_file: str) -> list[str]:
    """A RELATIVE module climbs from the caller's package (one dot = its own package); an absolute
    one is matched as a path suffix, so a `src/` layout or a nested package root still finds it.

    @brief Module stems.
    @return Stems.
    """
    dots = len(module) - len(module.lstrip("."))
    rest = module[dots:].replace(".", "/")
    if not dots:
        return [rest]
    base = caller_file.split("/")[:-1]
    base = base[: len(base) - (dots - 1)] if dots - 1 <= len(base) else []
    return ["/".join([*base, rest]) if rest else "/".join(base)]


## @brief Whether a file is the module a stem names.
## @param rel A repo-relative file.
## @param stem A module stem (`pkg/query/export`).
## @return True for `<stem>.py` / `<stem>/__init__.py`, at the root or as a path suffix.
## @version 1
## @utility
def _names_module(rel: str, stem: str, exact: bool = False) -> bool:
    """@brief Match. @return Bool."""
    for form in (f"{stem}.py", f"{stem}/__init__.py"):
        if rel == form or (not exact and rel.endswith("/" + form)):
            return True
    return False


## @brief rowid → repo-relative file of every function the fold can land on.
## @param file_funcs path rowid → functions in it.
## @param rel_of path rowid → repo-relative path.
## @return The map.
## @version 1
## @utility
def _file_of(file_funcs: dict, rel_of: dict) -> dict[int, str]:
    """@brief Invert. @return Map."""
    return {int(f[0]): rel_of.get(p, "") for p, funcs in file_funcs.items() for f in funcs}


## @brief Resolve one file's harvested call sites into call_edges rows.
## v6: a Python member call through an imported module resolves to that module's function
## (`caller_file`, `file_of`).
## v7 (agent C's W5): `py_roots` — absolute modules resolve on import roots only.
## v8 (W8): passes `file_of` to each call's resolution.
## v9: #79: init-list entries and bare T(args) resolve as constructions; implicit field construction per constructor
## v10: clew#91: candidates limited to languages the caller can call
## v11: clew#92: ctypes bindings
## @version 11
## @utility
def _fold_call_payload(
    payload: list[list[Any]],
    funcs_in_file: list[tuple[int, str, int, int]],
    name_to_rowids: dict[str, list[int]],
    edges_resolved: list[tuple[int, int, str]],
    edges_fuzzy: list[tuple[int, int, str]],
    definition_of: dict[int, str] | None = None,
    receiver_types: dict[str, set[str]] | None = None,
    scope_of: dict[int, str] | None = None,
    argc_of: dict[int, int] | None = None,
    unresolved: list[list[int]] | None = None,
    bases_of: dict[str, set[str]] | None = None,
    class_scopes: frozenset[str] | None = None,
    implementors: dict[str, set[str]] | None = None,
    one_function: dict[tuple[int, ...], int] | None = None,
    caller_file: str = "",
    file_of: dict[int, str] | None = None,
    py_roots: tuple[frozenset[str], frozenset[str]] | None = None,
    fields_of: dict[str, dict[str, str]] | None = None,
    ffi: dict[str, str] | None = None,
) -> None:
    """Map each harvested call line back to its enclosing function's rowid and
    the callee name to candidate rowids — the rowid-dependent half of Layer 3,
    always recomputed against the current build.

    Sites are `[name, line, source]`; a two-element site is tolerated so a
    payload cached by an older extraction still folds (as plain 'ast') instead
    of raising. The stage_version bump makes that path cold in practice.

    @brief Fold a cached call-site payload into call edges.
    @version 6
    """
    ## clew#92: a Python call to a ctypes binding reaches the C function its symbol names, read from
    ## the UNFILTERED map; only for a Python caller, and only through `ffi`.
    ffi_targets = _ffi_targets(ffi, caller_file, name_to_rowids, file_of, one_function)
    ## clew#91: a candidate in a language this file cannot call is not a candidate.
    name_to_rowids = _callable_from(name_to_rowids, caller_file, file_of)
    construction_maps = (
        name_to_rowids,
        definition_of or {},
        scope_of or {},
        fields_of or {},
        bases_of or {},
    )
    named_in_init: dict[int, set[str]] = {}
    for site in payload:
        callee_name, call_line = site[0], site[1]
        source = site[2] if len(site) > 2 else SOURCE_AST
        ## Fourth element added for #75; absent in a payload cached by an older build.
        qualified = site[3] if len(site) > 3 else ""
        ## Fifth and sixth added for #482; absent in a payload cached before stage_version 5.
        receiver = site[4] if len(site) > 4 else ""
        argc = site[5] if len(site) > 5 else -1
        ## Seventh added for gh#15; absent in a payload cached before stage_version 6.
        construction = bool(site[6]) if len(site) > 6 else False
        ## Eighth added in 1.3.0 for JS/TS: the receiver is a module the file imports.
        via_import = bool(site[7]) if len(site) > 7 and site[7] is not None else None
        ## Ninth added in round 3 for Python: the module the receiver is imported as.
        module = str(site[8]) if len(site) > 8 and site[8] else ""
        caller_rowid = _ast_caller_at_line(funcs_in_file, call_line)
        if caller_rowid is None:
            continue
        ## #79: an init-list entry, or a bare `T(args)` naming a class, is a construction.
        callee_name, qualified, construction = _as_construction(
            site,
            (callee_name, qualified, construction, source),
            caller_rowid,
            named_in_init,
            construction_maps,
        )
        if not callee_name:
            continue
        if callee_name in ffi_targets:
            edges_resolved.append((caller_rowid, ffi_targets[callee_name], CALL_SOURCE_FFI))
            continue
        target = _via_module(
            module, caller_file, name_to_rowids.get(callee_name, []), file_of, py_roots
        )
        if target is not None:
            edges_resolved.append((caller_rowid, target, source))
            continue
        _ast_record_call_edge(
            caller_rowid,
            callee_name,
            name_to_rowids,
            edges_resolved,
            edges_fuzzy,
            source,
            qualified=qualified,
            definition_of=definition_of,
            receiver=receiver,
            argc=argc,
            receiver_types=receiver_types,
            scope_of=scope_of,
            argc_of=argc_of,
            construction=construction,
            unresolved=unresolved,
            bases_of=bases_of,
            via_import=via_import,
            class_scopes=class_scopes,
            implementors=implementors,
            one_function=one_function,
            file_of=file_of,
        )
    for caller_rowid, written in _implicit_constructions(
        funcs_in_file, named_in_init, construction_maps
    ):
        _ast_record_call_edge(
            caller_rowid,
            class_tail(written),
            name_to_rowids,
            edges_resolved,
            edges_fuzzy,
            SOURCE_AST,
            qualified=constructor_qualifier(written),
            definition_of=definition_of,
            construction=True,
            unresolved=unresolved,
        )


## @brief The C function each bound name reaches from one Python file (clew#92).
## @param ffi Binding name -> C symbol, or None.
## @param caller_file The calling file.
## @param name_to_rowids The unfiltered candidate map.
## @param file_of rowid -> file.
## @param one_function A declaration/definition pair -> its one function.
## @return {bound name: C function rowid}; empty for a non-Python file.
## @version 1
## @req REQ-DDB-PIPE-003
def _ffi_targets(
    ffi: dict[str, str] | None,
    caller_file: str,
    name_to_rowids: dict[str, list[int]],
    file_of: dict[int, str] | None,
    one_function: dict[tuple[int, ...], int] | None,
) -> dict[str, int]:
    """ONE C FUNCTION OR NONE: the symbol's C/C++ candidates, a declaration and its definition counted
    as one. Two unrelated C functions of that name link neither, and the call falls through to the
    ordinary (filtered) resolution, which refuses it.

    @brief FFI targets.
    @return Mapping.
    """
    if not ffi or not file_of or _family(caller_file) != "python":
        return {}
    found: dict[str, int] = {}
    for name, symbol in ffi.items():
        rows = tuple(
            sorted(r for r in name_to_rowids.get(symbol, []) if _family(file_of.get(r, "")) == "c")
        )
        one = rows[0] if len(rows) == 1 else (one_function or {}).get(rows)
        if one is not None:
            found[name] = one
    return found


## The language family of each tree-sitter grammar: C and C++ are one family (a C++ file calls C
## functions directly), and Rust may call it through FFI. Python, JS/TS, shell and CMake call only
## their own. A file whose grammar is unknown is compatible with everything.
_FAMILY = {
    "c": "c",
    "cpp": "c",
    "rust": "rust",
    "python": "python",
    "javascript": "js",
    "typescript": "js",
    "tsx": "js",
    "bash": "bash",
    "cmake": "cmake",
}
_CALLS_INTO = {"rust": {"rust", "c"}, "c": {"c", "rust"}}


## @brief The language family of a repo-relative file, from the grammar the router gives it.
## @param rel The file.
## @return The family, or "" when no grammar is routed.
## @version 1
## @utility
def _family(rel: str) -> str:
    """@brief Language family. @return Str."""
    from .harvest import _ts_language_for

    grammar = _ts_language_for(rel) if rel else None
    return _FAMILY.get(str(getattr(grammar, "__name__", "")).rsplit(":", 1)[-1], "")


## @brief The candidate map restricted to functions a file's language can call (clew#91).
## @param name_to_rowids name → candidate rowids.
## @param caller_file The calling file, repo-relative.
## @param file_of rowid → file.
## @return A filtered view, or the map itself when the caller's family is unknown.
## @version 1
## @req REQ-DDB-PIPE-003
def _callable_from(
    name_to_rowids: dict[str, list[int]], caller_file: str, file_of: dict[int, str] | None
) -> Any:
    """FOUND MEASURING #91 on clew itself: indexing tests/data/rustsample put a Rust `helper` beside
    pysample's Python `helper`, and two Python calls stopped resolving, because a bare name with
    two candidates is ambiguous. A Python call cannot reach a Rust function. A rowid with no known
    file (a bodiless declaration) stays a candidate.

    @brief Callable candidates.
    @return Mapping.
    """
    family = _family(caller_file)
    if not family or not file_of:
        return name_to_rowids
    return _CallableNames(name_to_rowids, _CALLS_INTO.get(family, {family}), file_of)


## @brief A read-only view of name → rowids keeping only callable languages, filtered once per name.
## @version 1
class _CallableNames(dict):
    """@brief Filtered candidate map."""

    ## @brief Wrap the map.
    ## @param base The full map.
    ## @param allowed The callable families.
    ## @param file_of rowid → file.
    ## @version 1
    ## @utility
    def __init__(self, base: dict, allowed: set[str], file_of: dict[int, str]) -> None:
        super().__init__()
        self._base, self._allowed, self._file_of = base, allowed, file_of
        self._families: dict[str, str] = {}

    ## @brief The filtered candidates of a name, computed once.
    ## @param name The callee name.
    ## @return Rowids.
    ## @version 1
    ## @utility
    def __missing__(self, name: str) -> list[int]:
        rows = [r for r in self._base.get(name, []) if self._callable(r)]
        self[name] = rows
        return rows

    ## @brief Like dict.get, through the filter.
    ## @param name The callee name.
    ## @param default Returned when nothing callable bears the name.
    ## @return Rowids or the default.
    ## @version 1
    ## @utility
    def get(self, name: Any, default: Any = None) -> Any:
        rows = self[name] if name in self._base else None
        return rows if rows else default

    ## @brief Membership through the filter.
    ## @param name The callee name.
    ## @return True when something callable bears it.
    ## @version 1
    ## @utility
    def __contains__(self, name: object) -> bool:
        return bool(self.get(name))

    ## @brief Whether a rowid's language is callable here.
    ## @param rowid A candidate.
    ## @return True when its file's family is allowed or unknown.
    ## @version 1
    ## @utility
    def _callable(self, rowid: int) -> bool:
        rel = self._file_of.get(rowid, "")
        if rel not in self._families:
            self._families[rel] = _family(rel)
        family = self._families[rel]
        return not family or family in self._allowed


## @brief Rewrite one harvested site as a construction when it is one (#79).
## @param site The harvested site.
## @param parts (callee_name, qualified, construction, source) as read from it.
## @param caller_rowid The enclosing function.
## @param named_in_init Mutated: caller rowid → the init-list names it gives.
## @param maps (name_to_rowids, definition_of, scope_of, fields_of, bases_of).
## @return (callee_name, qualified, construction); callee '' when the site resolves nothing.
## @version 1
## @req REQ-DDB-PIPE-003
def _as_construction(
    site: list[Any],
    parts: tuple[str, str, bool, str],
    caller_rowid: int,
    named_in_init: dict[int, set[str]],
    maps: tuple,
) -> tuple[str, str, bool]:
    """AN INIT-LIST ENTRY names a field, a base or the class itself; its class comes from the
    constructor's own scope (`init_entry_class`). A BARE CALL whose every candidate is a
    constructor of the named class is a temporary. Anything else passes through unchanged.

    @brief Construction rewrite.
    @return Parts.
    """
    callee_name, qualified, construction, source = parts
    name_to_rowids, definition_of, scope_of, fields_of, bases_of = maps
    if len(site) > 9 and site[9] == FIELD_SITE:
        named_in_init.setdefault(caller_rowid, set()).add(callee_name)
        written = init_entry_class(callee_name, scope_of.get(caller_rowid, ""), fields_of, bases_of)
        return (
            (class_tail(written), constructor_qualifier(written), True)
            if written
            else ("", "", False)
        )
    if not construction and not qualified and source == SOURCE_AST:
        temporary = bare_construction(
            callee_name, name_to_rowids.get(callee_name, []), definition_of
        )
        if temporary:
            return callee_name, temporary, True
    return callee_name, qualified, construction


## @brief The default constructions each constructor in a file performs implicitly (#79).
## @param funcs_in_file (rowid, name, start, end) of the file's functions.
## @param named_in_init caller rowid → names its init list gives.
## @param maps (name_to_rowids, definition_of, scope_of, fields_of, bases_of).
## @return (constructor rowid, written field type) pairs.
## @version 1
## @req REQ-DDB-PIPE-003
def _implicit_constructions(
    funcs_in_file: list[tuple[int, str, int, int]],
    named_in_init: dict[int, set[str]],
    maps: tuple,
) -> list[tuple[int, str]]:
    """A CONSTRUCTOR is a function whose name is its scope's tail (`AgentEngine` in
    `entropic::AgentEngine`); a destructor's `~` keeps it out.

    @brief Implicit field constructions.
    @return Pairs.
    """
    _, _, scope_of, fields_of, _ = maps
    pairs = []
    for rowid, name, _start, _end in funcs_in_file:
        owner = scope_of.get(rowid, "")
        if owner and name == class_tail(owner):
            pairs.extend(
                (rowid, w)
                for w in implicit_fields(owner, named_in_init.get(rowid, set()), fields_of)
            )
    return pairs


## @brief Class membership and inheritance, for telling a dispatch family from a shared name.
## @version 1
class _DispatchFamilies:
    """WHAT MAKES SEVERAL CANDIDATES EVIDENCE RATHER THAN A NAME. A call site whose candidates are
    one method across classes sharing a base genuinely dispatches to one of them — that is what an
    interface-typed property, an injected service or a C++ virtual call IS. Several candidates that
    merely share a name across unrelated classes are not, and stay unattributed.

    Built once per build from `member` (which class owns a function) and `compoundref` (which
    class derives from which). Either table missing yields no families, so attribution falls back
    to the one-identity rule exactly as before.

    @brief Member-to-class and class-to-base maps.
    @version 1
    """

    __slots__ = ("_ancestry", "class_of", "parents")

    ## @brief Hold the two maps.
    ## @param class_of memberdef rowid -> owning class compound rowid.
    ## @param parents class compound rowid -> its direct base compound rowids.
    ## @version 1
    ## @utility
    def __init__(self, class_of: dict[int, int], parents: dict[int, set[int]]) -> None:
        """@brief Store the maps.
        @version 1
        """
        self.class_of = class_of
        self.parents = parents
        self._ancestry: dict[int, frozenset[int]] = {}

    ## @brief Read the maps from a database under construction.
    ## @param conn Open connection.
    ## @return The families, empty when either table is absent.
    ## @version 1
    ## @utility
    @classmethod
    def load(cls, conn: sqlite3.Connection) -> _DispatchFamilies:
        """@brief Load membership and inheritance.
        @return Families.
        @version 1
        """
        present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"member", "compoundref"} <= present:
            return cls({}, {})
        class_of = dict(conn.execute("SELECT memberdef_rowid, scope_rowid FROM member"))
        parents: dict[int, set[int]] = {}
        for base, derived in conn.execute("SELECT base_rowid, derived_rowid FROM compoundref"):
            parents.setdefault(derived, set()).add(base)
        return cls(class_of, parents)

    ## @brief A class together with every class it derives from, transitively.
    ## @param klass Class compound rowid.
    ## @return The class and all of its ancestors.
    ## @version 1
    ## @utility
    def ancestry(self, klass: int) -> frozenset[int]:
        """CYCLE-SAFE, because a malformed index can record a class as its own ancestor and an
        unbounded walk would hang the build on it.

        @brief Transitive ancestry, memoised.
        @return Ancestor set including the class itself.
        @version 1
        """
        if klass in self._ancestry:
            return self._ancestry[klass]
        seen: set[int] = set()
        stack = [klass]
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            stack.extend(self.parents.get(node, ()))
        result = frozenset(seen)
        self._ancestry[klass] = result
        return result

    ## @brief Whether candidate functions are one method across one inheritance family.
    ## @param candidates Candidate memberdef rowids.
    ## @return True when every candidate's class shares a common ancestor.
    ## @version 1
    ## @utility
    def is_family(self, candidates: list[int]) -> bool:
        """A CANDIDATE WITH NO KNOWN CLASS DISQUALIFIES THE SET, for the reason `_attributable`
        gives about an unknown identity: a set only partly known cannot be shown to be a family.

        @brief Test for a dispatch family.
        @return True for a family.
        @version 1
        """
        classes = [self.class_of.get(c) for c in candidates]
        if not classes or any(k is None for k in classes) or len(set(classes)) < 2:
            return False
        common = self.ancestry(classes[0])
        for klass in classes[1:]:
            common = common & self.ancestry(klass)
            if not common:
                return False
        return True


## @brief The rowids a refused call site is evidence about.
## @param candidates The candidate rowids the site refused between.
## @param identity_of rowid -> (name, definition, argsstring).
## @param families Class membership and inheritance.
## @return One rowid per identity credited; empty when the site is evidence about nothing.
## @version 1
## @utility
def _credited(
    candidates: list[int],
    identity_of: dict[int, tuple[str, str, str]],
    families: _DispatchFamilies,
) -> list[int]:
    """ONE IDENTITY, OR ONE DISPATCH FAMILY, OR NOTHING. The first is `_attributable`, unchanged.
    The second is new and narrow: several identities are credited only when they are one method
    across classes sharing a base, because then the site genuinely calls one of them and each
    reading `callers_unresolved: 0` was a false measurement. Reproduced: an interface with a real
    implementation and a test double — the shape dependency injection produces — read zero on both.

    ONE ROWID PER IDENTITY, for the reason `_insert_unresolved_inbound` gives: the query layer
    sums over an identity's whole decl/def pair, so crediting both rows would double it.

    @brief Credit a refused site to one function or to a dispatch family.
    @return Credited rowids.
    @version 1
    """
    single = _attributable(candidates, identity_of)
    if single is not None:
        return [single]
    if not candidates or any(identity_of.get(c) is None for c in candidates):
        return []
    if not families.is_family(candidates):
        return []
    by_identity: dict[tuple[str, str, str], int] = {}
    for rowid in candidates:
        identity = identity_of[rowid]
        by_identity[identity] = min(rowid, by_identity.get(identity, rowid))
    return sorted(by_identity.values())


## @brief The one function a refused call site is evidence about, if there is one.
## @param candidates The candidate rowids the site refused between.
## @param identity_of rowid → (name, definition, argsstring).
## @return The rowid to credit, or None when the site names several functions.
## @version 2
## @utility
def _attributable(
    candidates: list[int], identity_of: dict[int, tuple[str, str, str]]
) -> int | None:
    """ONE IDENTITY OR NOTHING. `_collapse_duplicate_targets` uses the same test to decide when
    several rows are one function; here it decides when a refusal is evidence about a symbol
    rather than about a name. An unknown identity disqualifies the whole set rather than being
    skipped, because a set that is only PARTLY known cannot be shown to name one function.

    SHORT-CIRCUITS RATHER THAN BUILDING THE SET (gh#34), which is the same answer reached
    sooner: "every identity is equal" and "the set of identities has one member" agree exactly
    once every candidate is known, and the loop below establishes both in one pass. The set
    version walked every candidate twice — once for membership, once to hash a 3-string tuple
    into a set — and a call site whose name matches 200 rows paid all 400 to learn what the
    second candidate already settled. Measured at 87 microseconds per refused site across 6,019
    of them, 526 ms of a 2,968 ms stage.

    @brief The rowid a refused site is attributable to.
    @return The rowid, or None.
    @version 2
    """
    if not candidates:
        return None
    first = identity_of.get(candidates[0])
    for rowid in candidates:
        ## `first is None` is caught here on the opening iteration, so an unknown identity
        ## disqualifies the set exactly as it did before — the whole set, not just that row.
        identity = identity_of.get(rowid)
        if identity is None or identity != first:
            return None
    return min(candidates)


## @brief The rowids of parse-built TYPE SIGNATURES: interface methods, with no body.
## @param conn Open connection to the database being built.
## @return Their rowids; empty when the index has none.
## @version 1
## @utility
def _signature_rowids(conn: sqlite3.Connection) -> frozenset[int]:
    """PARSE-BUILT ONLY. A doxygen prototype also has no body, but a C/C++ declaration shares its
    definition's identity already, so it never split attribution and is left exactly as it was.

    @brief Signature rowids.
    @return The set.
    @version 1
    """
    from .vocabulary import SYMBOL_SOURCE_COLUMN, SYMBOL_SOURCE_PARSE

    try:
        rows = conn.execute(
            f"SELECT rowid FROM memberdef WHERE kind = 'function' AND bodystart = -1 "
            f"AND {SYMBOL_SOURCE_COLUMN} = ?",
            (SYMBOL_SOURCE_PARSE,),
        )
    except sqlite3.OperationalError:
        return frozenset()
    return frozenset(int(r) for (r,) in rows)


## @brief A refused site's candidates with type signatures set aside, unless only they remain.
## @param candidates The candidate rowids.
## @param signatures Rowids of type signatures.
## @return The implementations, or the candidates unchanged when nothing else is left.
## @version 1
## @utility
def _without_signatures(candidates: list[int], signatures: frozenset[int]) -> list[int]:
    """A SIGNATURE IS THE CONTRACT, NOT A COMPETING CALLEE. `BaseDataOperatorType` re-declares
    `batchRecords`; counting it as a second identity made every refused `batchRecords` site
    unattributable, and mattermost-mobile's `BaseDataOperator.batchRecords` fell from 153
    unresolved sites to a zero — a measured "nothing else calls this" that was false.

    @brief Drop signatures from a candidate set.
    @return Rowids.
    @version 1
    """
    kept = [c for c in candidates if c not in signatures]
    return kept or list(candidates)


## @brief Record, per callee, how many call sites named it and did not resolve.
## @param conn Open connection to the database being built.
## @param unresolved Candidate rowids, one entry per (site, candidate) pair.
## @return How many distinct callees carry a nonzero count.
## v2: credits a DISPATCH FAMILY as well as a single identity (see `_credited`). Measured
## before shipping against the 87% blanket-credit failure this docstring records: entropic
## 0.8% -> 5.6% of inbound-less functions, self 2.4% -> 3.2%, mbedtls 3.3% -> 3.5%.
## v3: TypeScript signature rows are set aside before crediting (`_without_signatures`).
## @version 3
## @utility
def _insert_unresolved_inbound(
    conn: sqlite3.Connection,
    unresolved: list[list[int]],
    identity_of: dict[int, tuple[str, str, str]] | None = None,
) -> int:
    """REBUILT, NOT APPENDED. `import_ast_call_edges` folds the WHOLE cached payload set on
    every build rather than only the changed files, so the measurement is recomputed in full
    each time; appending would let a symbol's count grow with the number of refreshes, which is
    a number about this repository's build history wearing the costume of a number about the
    code.

    ATTRIBUTION IS EARNED, NOT ASSUMED, AND A MEASUREMENT FORCED THIS. The first version credited
    every candidate of every refused site. On entropic that recorded 1,716,524 site-candidate
    pairs and would have qualified 2,290 of the 2,620 functions with no inbound edge — 87%, a
    permanent banner. That is precisely the blanket hedge `mcp_server/emptiness.py` records
    gh#393 withdrawing: an annotation on almost every reply trains a reader to ignore it, which
    is worse than no annotation, and it would have hedged the honest negatives to excuse the
    dishonest ones.

    It was also wrong on its own terms. A site whose callee name matches 200 rows is a site this
    layer genuinely cannot attribute, and crediting each of the 200 is the name-as-evidence
    fallacy `_ast_record_call_edge` refuses one function up — a NAME is not evidence of linkage,
    so it cannot be evidence of a MISSING linkage either.

    So a refusal counts only where the candidate set names ONE function: every candidate is a
    row of the same identity, which is doxygen's declaration/definition pair. There the refusal
    really is about that function — the call site named it and resolution declined for want of a
    verified receiver, which is exactly gh#15's reported case — and nothing about the name is
    being taken for evidence.

    CREDITED TO ONE ROWID of the identity, because the query layer sums over the identity's
    whole decl/def pair; crediting both would double every count.

    @brief Rebuild the unresolved-inbound counts from attributable refusals only.
    @return Number of distinct callees recorded.
    @version 2
    """
    conn.execute("DROP TABLE IF EXISTS unresolved_inbound")
    ## NO IDENTITIES, NO TABLE, AND THAT IS THE POINT. Without `memberdef.definition` /
    ## `argsstring` nothing can be shown to name one function, so every symbol would record a
    ## zero — and a zero here MEANS "measured, nothing was refused", which would be a clean bill
    ## of health issued by a detector that could not look. Leaving the table absent makes the
    ## query layer answer None: "this index cannot say", which is the truth.
    if not identity_of:
        return 0
    conn.execute(
        "CREATE TABLE unresolved_inbound ("
        "  callee_rowid INTEGER PRIMARY KEY,"
        "  sites        INTEGER NOT NULL)"
    )
    families = _DispatchFamilies.load(conn)
    signatures = _signature_rowids(conn)
    counts = Counter(
        rowid
        for c in unresolved
        for rowid in _credited(_without_signatures(c, signatures), identity_of or {}, families)
    )
    conn.executemany(
        "INSERT INTO unresolved_inbound (callee_rowid, sites) VALUES (?, ?)",
        sorted(counts.items()),
    )
    return len(counts)


## @brief Insert harvested AST edges, carrying each edge's own provenance.
## @param conn Open connection to the database being built.
## @param edges_resolved (caller, callee, source) triples with a single match.
## @param edges_fuzzy (caller, callee, source) triples with several matches.
## @return (resolved inserted, fuzzy inserted).
## @version 2
## @utility
def _ast_insert_edges(
    conn: sqlite3.Connection,
    edges_resolved: list[tuple[int, int, str]],
    edges_fuzzy: list[tuple[int, int, str]],
) -> tuple[int, int]:
    """`source` now rides on each edge rather than being a literal, so an edge
    recovered by unwrapping a member/qualified/template callee is separable
    from one seen as a bare identifier — see SOURCE_AST_MEMBER.
    """
    inserted_resolved = conn.executemany(
        """
        INSERT OR IGNORE INTO call_edges
            (caller_rowid, callee_rowid, source, confidence)
        VALUES (?, ?, ?, 'resolved')
        """,
        edges_resolved,
    ).rowcount
    inserted_fuzzy = conn.executemany(
        """
        INSERT OR IGNORE INTO call_edges
            (caller_rowid, callee_rowid, source, confidence)
        VALUES (?, ?, ?, 'fuzzy')
        """,
        edges_fuzzy,
    ).rowcount
    return inserted_resolved, inserted_fuzzy


## The cache tag under which one file's RESOLVED EDGES are stored, and the version of the
## resolution logic that produced them. Bump the version whenever `_fold_call_payload` or
## anything it reads changes shape, exactly as a harvest `stage_version` is bumped: a cached
## fold from older logic is not merely stale, it is a different answer wearing this key.
_FOLD_STAGE = "ast_fold"
## 2: qualified calls resolve inherited methods through declared bases (`_inherited`).
## 3: bare calls resolve lexically first (`_lexical`).
## 4: JS/TS member calls reach free functions only through what holds them (`_member_reachable`).
## 5: an interface-typed receiver reaches its implementation family (`_interface_family`).
## 6: a Python call through an imported module resolves to that module's function (`_via_module`).
## 7 (round 5): package aliases resolve inside a root-anchored package (`_via_module` v3).
## 8 (agent C's W1/W4): local receivers carry no member type; ownership needs the module.
## 9 (W8): a dotted-key collision prefers the caller's own file.
## 10 (#79): construction forms (init lists, temporaries, implicit field construction).
## 11 (#91): a candidate in a language the caller cannot call is not a candidate.
## 12: clew#92, a bound Python name folds to its C function as `ffi`.
_FOLD_STAGE_VERSION = 12


## @brief Digest of every INDEX-WIDE input the fold reads, so a change to any invalidates all.
## @param name_to_rowids Name to candidate rowids.
## @param definition_of Rowid to its definition rowid.
## @param receiver_types Receiver variable types by scope.
## @param scope_of Rowid to declaring scope.
## @param argc_of Rowid to parameter count.
## @param one_function Candidate sets that name one function.
## @return Hex digest over all of them.
## v3: #79: covers the field-type map
## @version 3
## @utility
def _resolution_digest(
    name_to_rowids: dict,
    definition_of: dict,
    receiver_types: dict,
    scope_of: dict,
    argc_of: dict,
    bases_of: dict | None = None,
    class_scopes: frozenset | None = None,
    implementors: dict | None = None,
    one_function: dict | None = None,
    fields_of: dict | None = None,
) -> str:
    """THE PAYLOAD SHA IS NOT ENOUGH, and this digest is the whole reason caching a fold is
    safe. Resolution reads the WHOLE index: one edited file can add an overload to a candidate
    set, move a definition, or change a receiver's declared type — and thereby change how an
    UNCHANGED file's call sites resolve. Keying on the file alone would serve last build's
    answer for this build's index, which is a stale edge presented as a measurement.

    ALL-OR-NOTHING ON PURPOSE. A change to any of these invalidates every file's cached fold
    rather than some computed subset, because "which files could this have affected" is exactly
    the reasoning that gets a cache wrong: a name-to-rowid map is global, and a caller in a file
    nobody touched is one of the things it decides.

    LINE-INDEPENDENT BY CONSTRUCTION, which is what makes the common edit cheap. Every map here
    is keyed by rowid or by name, never by line, so editing a function BODY — the ordinary
    incremental edit — leaves this digest unchanged and every other file's fold valid. A signature
    change, a new function or a moved definition all move it, and then nothing is served.

    THE ONE-FUNCTION MAP IS AN INPUT TOO. It decides whether a bare call to a decl/def pair
    resolves, and it moves when a definition is recovered or a signature changes, so a fold
    cached before it moved must not be served after.

    @brief Hash the index-wide resolution inputs.
    @return Hex digest.
    @version 2
    """
    hasher = hashlib.sha256()
    for label, mapping in (
        ("names", name_to_rowids),
        ("definitions", definition_of),
        ("receivers", receiver_types),
        ("scopes", scope_of),
        ("argc", argc_of),
        ("bases", bases_of or {}),
        ("classes", {s: 1 for s in (class_scopes or ())}),
        ("implementors", implementors or {}),
        ("one_function", one_function or {}),
        ## #79: a field's declared type decides what an init list constructs.
        ("fields", fields_of or {}),
    ):
        hasher.update(label.encode("utf-8"))
        for key in sorted(mapping, key=repr):
            hasher.update(repr(key).encode("utf-8"))
            value = mapping[key]
            rendered = sorted(value, key=repr) if isinstance(value, (set, frozenset)) else value
            hasher.update(repr(rendered).encode("utf-8"))
    return hasher.hexdigest()


## @brief Every indexed file's repo-relative path, by `path` rowid.
## @param conn Open connection to the index.
## @return Mapping of path rowid to its recorded name.
## @version 1
## @utility
def _rel_paths(conn: sqlite3.Connection) -> dict[int, str]:
    """@brief Read the path table.
    @return rowid -> relative path.
    @version 1
    """
    return {int(r): str(n) for r, n in conn.execute("SELECT rowid, name FROM path") if n}


## @brief Restore a cached fold's rows, which JSON round-tripped to lists.
## @param cached The three stored slices.
## @param edges_resolved Accumulator for resolved edges.
## @param edges_fuzzy Accumulator for fuzzy edges.
## @param unresolved Accumulator for unresolved inbound rows.
## @return None.
## @version 1
## @utility
def _extend_from_cache(
    cached: list,
    edges_resolved: list,
    edges_fuzzy: list,
    unresolved: list,
) -> None:
    """TUPLES, NOT THE LISTS JSON HANDS BACK. `_collapse_duplicate_targets` groups fuzzy edges
    by identity and `_ast_insert_edges` feeds them to `executemany`; a list where every other
    row is a tuple is the kind of difference that shows up as an unhashable-type crash on one
    code path and silently different grouping on another.

    @brief Append a cached fold's rows in their original shapes.
    @return None.
    @version 1
    """
    stored_resolved, stored_fuzzy, stored_unresolved = cached
    edges_resolved.extend(tuple(edge) for edge in stored_resolved)
    edges_fuzzy.extend(tuple(edge) for edge in stored_fuzzy)
    unresolved.extend(list(row) for row in stored_unresolved)


## Version 4: threads the interface-implementor map into the fold and its digest.
##
## Version 3: threads the class-scope map into the fold and its digest.
##
## Version 2: threads the declared-inheritance map (`bases_of`) into the fold and its cache digest.
##
## @brief Fold every harvested file into call edges, serving unchanged files from the cache.
## @param harvested The per-file call payloads, as `run_harvest` yielded them.
## @param maps The index-wide resolution inputs the fold reads.
## @param context (conn, repo_root, cache) — where the paths and the cache come from.
## @return (resolved edges, fuzzy edges, unresolved inbound rows).
## Version 5: merges PR #59 — `one_function` (a bare call naming one decl/def pair).
## Version 6: passes each file's path and the rowid → file map (module-alias resolution); both
## are folded into the cache key.
## v7 (round 5): passes the Python import roots and digests them (agent C's W5).
## v8: #79: passes the field-type map to the fold
## v9: clew#92: ctypes bindings
## @version 9
## @utility
def _fold_all_files(harvested: list, maps: dict, context: tuple) -> tuple[list, list, list]:
    """gh#34. THE 59%. Measured on a 6.8 GB repository refreshing after one touched file: the
    whole refresh cost 8.6 s with ZERO payloads recomputed, of which this stage was 3,255 ms
    and this loop 2,699 ms — 67,677 call sites re-resolved, 790,306 `_scope_is` calls, to
    produce the rows the previous build had already produced. `import_ast_call_edges`' docstring
    stated it as a design choice: the parse is cached, "the line->rowid and name->rowid
    resolution always reruns". That was a fair trade while the parse dominated.

    THE ROWS CANNOT SIMPLY BE KEPT, which is why this caches rather than skips. The build
    writes into a fresh staging database and `_ast_insert_edges` only ever INSERTs, so
    `call_edges` starts EMPTY on every build; a file that is not folded contributes nothing
    unless its edges are served from somewhere. So the cache stores what the fold appended.

    PARITY IS STRUCTURAL. Every post-pass — `_collapse_duplicate_targets`,
    `_insert_unresolved_inbound`, `_ast_insert_edges`, `prune_fabricated_self_edges` — runs
    over the FULL lists after this returns, so a cached slice that equals what folding would
    have appended yields identical final rows by construction rather than by argument.

    THE KEY IS THE FILE PLUS THE WHOLE INDEX. `_resolution_digest` covers every index-wide
    input; this adds the file's own function list, which is per-file and line-dependent, so a
    file whose functions moved is re-folded while its neighbours are not.

    @brief Fold or serve each file's call edges.
    @return The three accumulators.
    @version 2
    """
    conn, repo_root, cache = context
    edges_resolved: list = []
    edges_fuzzy: list = []
    unresolved: list = []
    digest = _resolution_digest(
        maps["name_to_rowids"],
        maps["definition_of"],
        maps["receiver_types"],
        maps["scope_of"],
        maps["argc_of"],
        maps.get("bases_of", {}),
        maps.get("class_scopes", frozenset()),
        maps.get("implementors", {}),
        maps.get("one_function"),
        maps.get("fields_of"),
    )
    ## clew#92: the binding map is an index-wide input, so it is in the fold cache key.
    digest = hashlib.sha256(
        (digest + repr(sorted(maps.get("ffi", {}).items()))).encode()
    ).hexdigest()
    rel_of = _rel_paths(conn)
    file_of = _file_of(maps["file_funcs"], rel_of)
    py_roots = _py_import_roots(rel_of.values())
    digest = hashlib.sha256(
        (digest + repr(sorted(file_of.items())) + repr(py_roots)).encode("utf-8")
    ).hexdigest()
    served = 0
    folded = 0
    for path_rowid, payload in harvested:
        funcs_in_file = maps["file_funcs"].get(path_rowid, [])
        if not funcs_in_file:
            continue
        rel = rel_of.get(path_rowid, "")
        sha = cache.sha_for(rel, repo_root / rel) if (cache is not None and rel) else None
        key = f"{digest}:{hashlib.sha256(repr(funcs_in_file).encode('utf-8')).hexdigest()}"
        cached = (
            cache.extract_get(sha, _FOLD_STAGE, _FOLD_STAGE_VERSION, key)
            if (cache is not None and sha)
            else None
        )
        if cached is not None:
            _extend_from_cache(cached, edges_resolved, edges_fuzzy, unresolved)
            cache.record_pair(sha, _FOLD_STAGE, _FOLD_STAGE_VERSION, key, True)
            served += 1
            continue
        marks = (len(edges_resolved), len(edges_fuzzy), len(unresolved))
        folded += 1
        _fold_call_payload(
            payload,
            funcs_in_file,
            maps["name_to_rowids"],
            edges_resolved,
            edges_fuzzy,
            maps["definition_of"],
            receiver_types=maps["receiver_types"],
            scope_of=maps["scope_of"],
            argc_of=maps["argc_of"],
            unresolved=unresolved,
            bases_of=maps.get("bases_of"),
            class_scopes=maps.get("class_scopes"),
            implementors=maps.get("implementors"),
            one_function=maps.get("one_function"),
            caller_file=rel,
            file_of=file_of,
            py_roots=py_roots,
            fields_of=maps.get("fields_of"),
            ffi=maps.get("ffi"),
        )
        if cache is not None and sha:
            cache.extract_put(
                sha,
                _FOLD_STAGE,
                _FOLD_STAGE_VERSION,
                key,
                [
                    edges_resolved[marks[0] :],
                    edges_fuzzy[marks[1] :],
                    unresolved[marks[2] :],
                ],
            )
            cache.record_pair(sha, _FOLD_STAGE, _FOLD_STAGE_VERSION, key, False)
    ## COUNTED, NEVER DERIVED FROM THE TOTAL. The first version of this line said
    ## `len(harvested) - served`, which counts the files carrying no functions at all — they
    ## are skipped, not folded — and reported 253 folds on a build that folded nothing. It read
    ## as a cache serving 72% of files when it was serving all of them, which is the shape this
    ## repository treats as worse than no measurement: a number that means something other than
    ## what it says.
    logger.info(
        "call_edges: folded %d file(s), served %d from the resolved-edge cache, "
        "%d file(s) carried no functions to fold",
        folded,
        served,
        len(harvested) - folded - served,
    )
    return edges_resolved, edges_fuzzy, unresolved


## Version 17: builds the interface-implementor map injected receivers narrow with.
##
## Version 16: builds the class-scope map member-call reachability reads.
##
## Version 15: builds the declared-inheritance map the fold resolves inherited methods with.
##
## @brief Layer 3: parse C/C++ source with tree-sitter to capture call edges.
## @param db_path Path to the clew.db being built.
## @param repo_root Repository root (for resolving indexed relative paths).
## @param cache Optional incremental index cache; None disables caching.
## Version 18: merges PR #59 — `one_function` (a bare call naming one decl/def pair).
## Version 19 (round 5, owner-approved): ends with `veto_unimportable_doxygen_python`.
## v20: #79: builds the field-type map
## v21: #79: deleted functions are not call targets
## v22: clew#92: ctypes bindings
## @version 22
## @req REQ-DDB-PIPE-003
def import_ast_call_edges(
    db_path: Path,
    repo_root: Path,
    cache: IndexCache | None = None,
) -> None:
    """Layer 3: parse C/C++ source with tree-sitter to capture call edges
    doxygen misses (static helpers, indirect callers via macros, calls
    inside nested/lambda scopes, and calls in source files that lack
    doxygen-formatted docstrings entirely).

    The per-file parse is cached by content sha (see `harvest`); the
    line→rowid and name→rowid resolution always reruns.

    Ends by running `prune_fabricated_self_edges` over Layers 1-3, which is
    placed here rather than in the pipeline driver because this is the only
    stage that holds the AST evidence the guard needs.

    @brief Populate call_edges from tree-sitter AST walk, then guard self-edges.
    @version 15
    """
    conn = sqlite3.connect(str(db_path))
    name_to_rowids, file_funcs = _build_function_indexes(conn)
    ## #79: a deleted function is never a call target (measured on entropic 0e16557: 112 deleted
    ## functions, and every construction of a class with a deleted copy constructor went fuzzy).
    name_to_rowids = _without_deleted(conn, name_to_rowids)
    ## THE RECEIVER-TYPE MAPS (#482). Built once per build, from rows doxygen already
    ## wrote: `memberdef.type` for member variables, and `scope` plus parameter count for
    ## the functions a call might land on. Nothing is inferred — the receiver's class is a
    ## declared fact that this layer previously did not read.
    receiver_types = _receiver_types(conn)
    ## Both maps are only meaningful when `receiver_types` found anything, and both read
    ## columns a minimal fixture may not have — so they are skipped together rather than each
    ## carrying its own guard.
    scope_of: dict[int, str] = {}
    argc_of: dict[int, int] = {}
    ## NOT GATED ON `receiver_types`, unlike the two maps below. Those only matter when a
    ## receiver can be resolved at all; this one decides whether a REFUSAL is attributable, and
    ## an index with no member variables still refuses calls. Left empty here, nothing would be
    ## attributable, every symbol would record a zero, and a zero is read as a measured negative
    ## — so the degrade would manufacture confidence rather than withhold it.
    identity_of, defined = _function_identities(conn)
    body_of, homes = _function_bodies(conn)
    if receiver_types:
        scope_of = {
            int(r): str(sc or "")
            for r, sc in conn.execute("SELECT rowid, scope FROM memberdef WHERE kind = 'function'")
        }
        if _table_exists(conn, "memberdef_param"):
            argc_of = {
                int(r): int(n)
                for r, n in conn.execute(
                    "SELECT memberdef_id, COUNT(*) FROM memberdef_param GROUP BY memberdef_id"
                )
            }

    harvested = run_harvest(conn, repo_root, call_site_harvester(), cache)

    definition_of = _definition_index(conn)
    edges_resolved, edges_fuzzy, unresolved = _fold_all_files(
        list(harvested),
        {
            "name_to_rowids": name_to_rowids,
            "file_funcs": file_funcs,
            "definition_of": definition_of,
            "receiver_types": receiver_types,
            "scope_of": scope_of,
            "argc_of": argc_of,
            "bases_of": _class_bases(conn),
            "class_scopes": _class_scopes(conn),
            "implementors": _interface_implementors(_class_bases(conn), _interfaces(conn)),
            "one_function": _one_function_targets(
                name_to_rowids, identity_of, body_of, homes=homes
            ),
            "fields_of": field_types(conn),
            ## clew#92: binding name -> C symbol, from the `ffi_bindings` stage that ran first.
            "ffi": ffi_map(conn),
        },
        (conn, repo_root, cache),
    )

    ## gh#15. The receiver narrowing is the ONLY writer of `edges_fuzzy`, so every row here is
    ## already pinned to one class — which is what makes it safe to ask whether the group names
    ## one function or several. Run as a post-pass rather than inside the narrowing so it needs
    ## no further argument threaded through `_fold_call_payload`, and so its input is the whole
    ## build's fuzzy set rather than one call site's view of it.
    collapsed, edges_fuzzy = _collapse_duplicate_targets(edges_fuzzy, identity_of, defined)
    edges_resolved.extend(collapsed)
    ## gh#15. Recorded whether or not anything refused: a measured ZERO is the whole point of
    ## the table — it is what lets `callers: []` keep its full confidence — so the rows are
    ## written even on a build where every call resolved.
    understated = _insert_unresolved_inbound(conn, unresolved, identity_of)
    inserted_resolved, inserted_fuzzy = _ast_insert_edges(
        conn,
        edges_resolved,
        edges_fuzzy,
    )
    prune_fabricated_self_edges(conn, repo_root, file_funcs, cache=cache)
    veto_unimportable_doxygen_python(conn, repo_root)
    logger.info(
        "call_edges: %d call site(s) named a function and did not resolve, understating the "
        "callers of %d symbol(s) — recorded, so an empty `callers` can be graded",
        len(unresolved),
        understated,
    )
    conn.commit()
    conn.close()
    logger.info(
        "call_edges: harvested %d files, added %d resolved + "
        "%d fuzzy edges from tree-sitter (of %d resolved-raw + %d fuzzy-raw)",
        len(harvested),
        inserted_resolved,
        inserted_fuzzy,
        len(edges_resolved),
        len(edges_fuzzy),
    )


## build_meta key: how many doxygen Python edges the import veto removed (recorded even at zero).
DOXYGEN_PY_VETOED_META_KEY = "doxygen_python_import_vetoed"


## @brief Drop doxygen Python edges an import contradicts (owner-approved targeted veto).
## @param conn Open connection to the index being built.
## @param repo_root The repository.
## @return How many edges were removed.
## @version 1
## @req REQ-DDB-PIPE-003
def veto_unimportable_doxygen_python(conn: sqlite3.Connection, repo_root: Path) -> int:
    """DOXYGEN KEEPS NO IMPORTS. Its Python xref linked `import json; json.loads()` to a repo file
    `tests/fakes/json.py` as `exact` (agent C's W5, owner ruling 2026-11-17: targeted veto, not a
    blanket drop — doxygen alone asserts ~31% of clew's Python edges, mostly correct same-file
    calls). An edge is removed only when ALL hold: it is doxygen's, it crosses files, the caller
    imports a module whose last segment names the callee's file, and none of the caller's imports
    resolves — on the import roots the AST layer uses — to that file. Counted and recorded.

    @brief Veto contradicted doxygen Python edges.
    @return Rows removed.
    """
    rows = conn.execute(
        "SELECT ce.rowid, pa.name, pb.name FROM call_edges ce "
        "JOIN memberdef a ON a.rowid = ce.caller_rowid JOIN memberdef b ON b.rowid = ce.callee_rowid "
        "JOIN path pa ON pa.rowid = COALESCE(NULLIF(a.bodyfile_id, 0), a.file_id) "
        "JOIN path pb ON pb.rowid = COALESCE(NULLIF(b.bodyfile_id, 0), b.file_id) "
        "WHERE ce.source = 'doxygen_sqlite' AND pa.name LIKE '%.py' AND pb.name LIKE '%.py' "
        "AND pa.name != pb.name"
    ).fetchall()
    py_roots = _py_import_roots(str(r) for (r,) in conn.execute("SELECT name FROM path"))
    imports: dict[str, list[str]] = {}
    doomed = []
    for rowid, caller, callee in rows:
        if caller not in imports:
            imports[caller] = _py_import_modules(Path(repo_root) / caller)
        if _import_contradicts(imports[caller], caller, callee, py_roots):
            doomed.append((rowid,))
    conn.executemany("DELETE FROM call_edges WHERE rowid = ?", doomed)
    if _table_exists(conn, "build_meta"):
        conn.execute(
            "INSERT OR REPLACE INTO build_meta (key, value) VALUES (?, ?)",
            (DOXYGEN_PY_VETOED_META_KEY, str(len(doomed))),
        )
    logger.info(
        "call_edges: vetoed %d doxygen Python edge(s) an import contradicts (of %d cross-file)",
        len(doomed),
        len(rows),
    )
    return len(doomed)


## @brief The modules a Python file's imports name (each binding's module and its parent).
## @param path The file.
## @return Dotted module names, relative ones keeping their dots; [] when unreadable.
## @version 1
## @utility
def _py_import_modules(path: Path) -> list[str]:
    """@brief Import modules. @return Names."""
    ## THROUGH THE SUBSTRATE, as every other parse here: clew declares `lang_parsing_substrate`,
    ## never the raw grammars (`test_every_third_party_import_is_declared` caught the first cut).
    from .pyast import import_bindings
    from .tsnode import Parser

    try:
        src = path.read_bytes()
        tree = Parser("python").parse(src)
    except OSError as exc:
        logger.warning("call_edges: import veto could not read %s (%s)", path, exc)
        return []
    out: set[str] = set()
    for value in import_bindings(tree, src).names.values():
        out.add(value)
        if "." in value.lstrip("."):
            out.add(value.rsplit(".", 1)[0])
    return sorted(out)


## @brief Whether a caller's imports name the callee's file's module yet resolve elsewhere.
## @param modules The caller's import modules.
## @param caller The caller's file.
## @param callee The callee's file.
## @param py_roots (package dirs, import roots).
## @return True when the edge is contradicted.
## @version 1
## @utility
def _import_contradicts(modules: list[str], caller: str, callee: str, py_roots: tuple) -> bool:
    """@brief Contradicted. @return Bool."""
    stem = callee[: -len("/__init__.py")] if callee.endswith("/__init__.py") else callee[:-3]
    leaf = stem.rsplit("/", 1)[-1]
    named = [m for m in modules if m.lstrip(".").rsplit(".", 1)[-1] == leaf]
    if not named or any(m.startswith(".") for m in named):
        return False
    for module in modules:
        paths = _rooted(module, caller, _module_paths(module, caller), py_roots)
        if any(_names_module(callee, p, exact=True) for p in paths):
            return False
    return True


# ─── Self-edge guard: genuine recursion vs fabricated self-loop ─────────────
#
# A row with caller_rowid == callee_rowid is NOT automatically noise, and the
# discriminator is NOT name-uniqueness. Measured on two real indexes:
#
#   clew (70 self rows / 37 callers)
#   ------------------------------------  ---------------------------------
#   genuine recursion       10 rows        genuine recursion         6 rows
#   `obj.name()` on ANOTHER 27 rows        anonymous-namespace     442 rows
#     object                                 doxygen artifact
#   `super().__init__()`    12 rows        `::close()` / `::open()`  10 rows
#   `__main__`-guard        21 rows          shadowing a member of
#     mis-scoping                            the same name
#
# `close`/`commit` are UNIQUE names and fabricated; `_classify` is unique and
# genuine — so uniqueness decides nothing. The CALL SHAPE does:
#
#   bare        `name(...)`        in name's body  ->  recursion, KEEP
#                                                       EXCEPT in a Python
#                                                       METHOD — see gh#30
#   self-rooted `this->name(...)`  in name's body  ->  recursion, KEEP
#               `self.name(...)`                       (the ONLY way a Python
#                                                        method recurses)
#   anything else, or NO same-named call site at all ->  fabricated, DROP
#
# gh#30 — THE BARE RULE IS LANGUAGE-CONDITIONAL, and only for methods. C++ has an
# implicit `this`, so a bare `compact(n - 1)` inside `Buffer::compact` really is
# recursion. Python has none: a bare `cull(registry)` inside a method named `cull`
# resolves to a module-level or imported `cull` and CANNOT reach the method. The
# measured instance is `DocsDbServer.cull`, whose body calls the `cull` it imports
# from `state`; it was the eighth of eight names this guard reported as genuine
# recursion, and the only fabricated one of the eight.
#
# The condition is (Python AND the enclosing function is a method), evaluated PER
# CALL SITE. Not per file: a module-level `descend(child)` is still recursion, so
# keying on the language alone would delete every recursive free function in every
# Python codebase. Not per function either: a method may make both a bare call and
# a real `self.name(...)` call, and the second still proves recursion.
#
# The two dominant fabrication mechanisms are pure doxygen artifacts —
# `warn_failure` in an anonymous namespace and `main()` invoked from a
# `if __name__ == "__main__":` guard both get a self `xrefs` row with
# context='inline' although neither function names itself anywhere — so the fix
# cannot live in the AST extractor. It has to be a post-pass that judges the
# doxygen-derived layers against AST evidence.

## The layers this guard has jurisdiction over: every layer that resolves a
## callee BY NAME from an observed call site. Their self-edge asserts "a call
## site inside F names F", which is exactly what a call-shape check can falsify.
## `fnptr` and `declared_dispatch` are DELIBERATELY absent: they assert an
## INDIRECTION (a stored function pointer, an author-declared virtual seam) that
## no call site names, so there is no shape to check and dropping them would be
## dropping on absence of evidence that could never exist. Neither produced a
## single self-edge on either codebase, so the exclusion costs nothing
## measured — it is a statement about jurisdiction, not a carve-out.
GUARDED_SELF_EDGE_SOURCES: tuple[str, ...] = (
    CALL_SOURCE_DOXYGEN_SQLITE,
    CALL_SOURCE_AST,
    CALL_SOURCE_AST_MEMBER,
)

## Receiver expressions that denote the object whose method is executing, so a
## call through them reaches the SAME function. `self`/`cls` come from
## `pyast.SELF_NAMES` rather than being respelled — one definition, so the
## Python dialect and this guard cannot drift apart.
_SELF_RECEIVERS: tuple[str, ...] = ("this", "*this", "(*this)", *SELF_NAMES)

## Both grammars' call node. The C/C++ walkers and the Python walker are kept
## apart elsewhere because their node NAMES differ throughout; here the only
## divergence is two table entries, so one walk serves both.
_CALL_NODES = ("call_expression", "call")
## Callee node type -> (receiver field, tail field). `field_expression` is
## C/C++'s `a->m()` / `a.m()`; `attribute` is Python's `a.m`.
_RECEIVER_FIELDS = {
    "field_expression": ("argument", "field"),
    "attribute": ("object", "attribute"),
    ## JavaScript / TypeScript `this.m()`.
    "member_expression": ("object", "property"),
}

## JavaScript / TypeScript function nodes, and the ones that are METHODS: a method, or a
## function bound to a class field (`m = () => ...`). JS has no implicit `this` either, so
## gh#30's rule applies to it unchanged: a bare `m()` inside method `m` names some other
## `m`, never the method.
_JS_FUNCTION_NODES = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "generator_function",
        "arrow_function",
        "method_definition",
    }
)
_JS_CLASS_FIELDS = ("public_field_definition", "field_definition")

## Python's class-body node, and the node Python's own grammar uses for a function.
## Their spelling is what makes gh#30's rule language-conditional WITHOUT a language
## parameter: tree-sitter-cpp spells a class `class_specifier` and never emits
## `class_definition`, so this walk cannot fire on C or C++ and the bare-name rule
## there is untouched by construction rather than by a flag someone must pass
## correctly. Verified against both grammars by `test_bare_call_in_a_cpp_method_is_kept`.
_PY_CLASS_NODE = "class_definition"
_PY_FUNCTION_NODE = "function_definition"
## Nodes Python interposes between a definition and the scope that owns it. A
## decorated method is `class_definition > block > decorated_definition >
## function_definition`, so both must be stepped over or every `@property` and
## `@staticmethod` would read as module-level and gh#30's rule would miss it.
_PY_SCOPE_SKIPS = ("block", "decorated_definition")


## @brief True when a node sits inside the body of a Python METHOD.
## @param node Any node, typically a `call` whose callee is a bare identifier.
## @return True if the nearest enclosing function is owned by a class definition.
## @version 1
## @utility
def _inside_python_method(node: Any) -> bool:
    """gh#30's discriminator. Finds the NEAREST enclosing `function_definition` and
    asks whether a `class_definition` owns it, which keeps the two over-reach cases
    apart: a nested closure's parent is another `function_definition`, so a bare
    recursive call inside it is still recursion, and a module-level function has no
    owning class at all.

    Returns False for every C and C++ tree, since neither grammar emits
    `class_definition` — the language condition is the node spelling itself.

    @brief Report whether a bare call here could reach the enclosing function.
    @return True when the enclosing function is a Python method.
    @version 1
    """
    fn = node.parent
    while fn is not None and fn.type not in (_PY_FUNCTION_NODE, _PY_CLASS_NODE):
        fn = fn.parent
    if fn is None:
        return False
    if fn.type == _PY_CLASS_NODE:
        return True
    scope = fn.parent
    while scope is not None and scope.type in _PY_SCOPE_SKIPS:
        scope = scope.parent
    return scope is not None and scope.type == _PY_CLASS_NODE


## @brief The callee name of a call that is unambiguously directed at itself.
## @param node A `call_expression` (C/C++) or `call` (Python) node.
## @param src_bytes The file's raw bytes.
## @return The callee's name when the call is bare or self-rooted, else None.
## @version 4
## @utility
def _self_directed_callee(node: Any, src_bytes: bytes) -> str | None:
    """Refuses every qualified form that is NOT rooted at the running object,
    including `A::m()` and `::close()`. `::close()` inside a member named
    `close` is the motivating case: the global-scope operator makes it a call
    to POSIX `close`, and accepting a qualified shape would have kept all ten of
    those rows as "recursion".

    The bare-identifier branch is refused inside a Python method (gh#30): with no
    implicit `this`, `cull(...)` in a method named `cull` names something else
    entirely, so accepting it fabricated recursion for `DocsDbServer.cull`. A
    JavaScript / TypeScript method is the same case.

    @brief Name a call's callee when the call targets the enclosing object.
    @return Callee name, or None when the shape is not self-directed.
    @version 5
    """
    callee = node.child_by_field_name("function")
    if callee is None:
        return None
    if callee.type == "identifier":
        if _inside_python_method(node) or _inside_js_method(node):
            return None
        return node_text(callee, src_bytes)
    return _self_rooted_name(callee, src_bytes)


## @brief True when a node sits inside the body of a JavaScript / TypeScript METHOD.
## @param node Any node, typically a call whose callee is a bare identifier.
## @return True if the nearest enclosing function is a method or a class-field function.
## @version 1
## @utility
def _inside_js_method(node: Any) -> bool:
    """The nearest enclosing function decides, as for Python: a closure inside a method
    is its own function, so a bare recursive call there is still recursion.

    @brief Report whether a bare call here sits in a JS method.
    @return True inside a method body.
    """
    fn = node.parent
    while fn is not None and fn.type not in _JS_FUNCTION_NODES:
        fn = fn.parent
    if fn is None:
        return False
    if fn.type == "method_definition":
        return True
    return fn.parent is not None and fn.parent.type in _JS_CLASS_FIELDS


## @brief The tail name of a member call whose receiver is `this`/`self`/`cls`.
## @param callee The call's `function` child.
## @param src_bytes The file's raw bytes.
## @return The tail name, or None when the receiver is another object.
## @version 1
## @utility
def _self_rooted_name(callee: Any, src_bytes: bytes) -> str | None:
    """The receiver is compared as EXACT text, so `self.conn.close()` — whose
    receiver is `self.conn`, a different object — is refused while
    `self.close()` is accepted. That one comparison is what separates the two
    largest classes in the measurement above.

    @brief Read a self-rooted member call's tail name.
    @return Tail name, or None.
    @version 1
    """
    spec = _RECEIVER_FIELDS.get(callee.type)
    if spec is None:
        return None
    receiver = callee.child_by_field_name(spec[0])
    tail = callee.child_by_field_name(spec[1])
    if receiver is None or tail is None or node_text(receiver, src_bytes) not in _SELF_RECEIVERS:
        return None
    return node_text(tail, src_bytes)


## @brief Every self-directed call site in one parsed file.
## @param tree The file's tree-sitter tree (C, C++, Rust or Python).
## @param src_bytes The file's raw bytes.
## @return (callee name, 1-based line) for each bare or self-rooted call.
## @version 2
## @utility
def _self_directed_sites(tree: Any, src_bytes: bytes) -> list[tuple[str, int]]:
    """@brief Collect a file's bare and self-rooted call sites.

    @return List of (name, line).
    @version 2
    """
    sites: list[tuple[str, int]] = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.type not in _CALL_NODES:
            continue
        name = _self_directed_callee(node, src_bytes)
        if name is not None:
            sites.append((name, node.start_point[0] + 1))
    return sites


## @brief Every function carrying a self-edge in a guarded layer.
## @param conn Open connection to the database being built.
## @return (rowid, name, body file rowid) per distinct self-edge caller.
## @version 2
## @utility
def _self_edge_callers(conn: sqlite3.Connection) -> list[tuple[int, str, int]]:
    """Keyed on `bodyfile_id` (falling back to `file_id`) to match
    `_build_function_indexes`, so a function declared in one file and defined in
    another is looked for in the file its BODY lives in.

    @brief List the callers of every guarded self-edge.
    @return Distinct (rowid, name, file rowid) triples.
    @version 2
    """
    placeholders = ", ".join("?" for _ in GUARDED_SELF_EDGE_SOURCES)
    return conn.execute(
        "SELECT DISTINCT m.rowid, m.name, COALESCE(NULLIF(m.bodyfile_id, 0), m.file_id) "
        "FROM call_edges e JOIN memberdef m ON m.rowid = e.caller_rowid "
        "WHERE e.caller_rowid = e.callee_rowid "
        f"AND e.source IN ({placeholders})",
        GUARDED_SELF_EDGE_SOURCES,
    ).fetchall()


## The cache tag for one file's SELF-ROOTED call sites, and the version of the detector that
## found them. Its OWN tag on purpose (gh#34): widening the shared `ast_calls` payload would
## invalidate every file's cached extraction on every repository for a question that concerns
## under 1% of call sites — the objection `_gather_self_call_evidence` already recorded — while a
## separate tag leaves that key untouched and still spares an unchanged file the parse.
_SELF_SITES_STAGE = "self_sites"
## 2: JS/TS `this.m()` is self-rooted, and a bare call in a JS method is refused.
_SELF_SITES_STAGE_VERSION = 2


## @brief One file's self-rooted call sites, cached by content so an unchanged file is read once.
## @param rel_path The file's repo-relative path, as the index records it.
## @param abs_path Where to read it from.
## @param parser_cache Per-run parser reuse, as `_ast_parse_one_file` expects.
## @param cache Live index cache, or None to always parse.
## @return The (name, line) sites, or None when the file could not be parsed at all.
## @version 1
## @utility
def _self_sites_for(
    rel_path: str,
    abs_path: Path,
    parser_cache: dict,
    cache: IndexCache | None,
) -> list[tuple[str, int]] | None:
    """NONE MEANS UNPARSEABLE AND AN EMPTY LIST MEANS NO SELF-ROOTED CALLS, and conflating them
    would break the guard's fail-closed contract: a file that could not be read leaves its
    callers UNVERIFIABLE, while a file that genuinely contains no self-rooted call proves its
    self-edges fabricated. An empty list is a measurement, so it is cached like any other.

    TUPLES ON THE WAY BACK, because JSON returns the pairs as lists and
    `_file_self_edge_verdicts` unpacks them — a list of two works there today, and relying on
    that is how a cached path starts behaving differently from a fresh one.

    @brief Serve or compute one file's self-rooted call sites.
    @return The sites, or None when the file did not parse.
    @version 1
    """
    sha = cache.sha_for(rel_path, abs_path) if cache is not None else None
    if cache is not None and sha:
        stored = cache.extract_get(sha, _SELF_SITES_STAGE, _SELF_SITES_STAGE_VERSION, "")
        if stored is not None:
            cache.record_pair(sha, _SELF_SITES_STAGE, _SELF_SITES_STAGE_VERSION, "", True)
            return [(str(name), int(line)) for name, line in stored]
    parsed = _ast_parse_one_file(rel_path, abs_path, parser_cache)
    if parsed is None:
        return None
    sites = list(_self_directed_sites(parsed[0], parsed[1]))
    if cache is not None and sha:
        cache.extract_put(sha, _SELF_SITES_STAGE, _SELF_SITES_STAGE_VERSION, "", sites)
        cache.record_pair(sha, _SELF_SITES_STAGE, _SELF_SITES_STAGE_VERSION, "", False)
    return sites


## @brief Split one file's self-edge callers into proved-recursive and unverifiable.
## @param sites The file's self-rooted call sites as (name, line).
## @param funcs_in_file The file's (rowid, name, bodystart, bodyend) ranges.
## @param members This file's self-edge callers as (rowid, name).
## @return (rowids proved recursive, rowids with no usable body range).
## @version 2
## @utility
def _file_self_edge_verdicts(
    sites: list[tuple[str, int]],
    funcs_in_file: list[tuple[int, str, int, int]],
    members: list[tuple[int, str]],
) -> tuple[set[int], set[int]]:
    """A caller with no entry in `funcs_in_file` has no body range recorded
    (doxygen gives a declaration-only row no usable one), so there is nowhere to
    look for its call sites — that is UNVERIFIABLE, not fabricated, and the
    difference is the whole fail-closed contract: a claim about the DETECTOR
    must never be reported as a claim about the code.

    Attribution uses `_ast_caller_at_line`, the SAME line->rowid mapping Layer 3
    uses to build its edges, so the evidence is consistent with the edges it
    judges rather than being a second, differently-wrong opinion.

    TAKES THE SITE LIST RATHER THAN THE PARSE TREE (gh#34), which is all it ever read from it —
    `_self_directed_sites` was the only use — and is what lets the sites be cached and the parse
    skipped for a file nothing changed.

    @brief Judge one file's self-edge callers against its call shapes.
    @return (proved, unverifiable).
    @version 2
    """
    with_ranges = {rowid for rowid, _n, _bs, _be in funcs_in_file}
    unverifiable = {rowid for rowid, _name in members if rowid not in with_ranges}
    names = dict(members)
    proved: set[int] = set()
    for name, line in sites:
        rowid = _ast_caller_at_line(funcs_in_file, line)
        if rowid is not None and names.get(rowid) == name:
            proved.add(rowid)
    return proved, unverifiable


## @brief Gather self-call evidence for every self-edge caller, file by file.
## @param conn Open connection to the database being built.
## @param repo_root Repository root, for resolving indexed paths.
## @param file_funcs bodyfile_id -> function ranges, from _build_function_indexes.
## @param by_file file rowid -> that file's self-edge callers.
## @param cache Live index cache, or None to parse every file.
## @return (rowids proved recursive, rowids that could not be checked).
## @version 4
## @utility
def _gather_self_call_evidence(
    conn: sqlite3.Connection,
    repo_root: Path,
    file_funcs: dict[int, list[tuple[int, str, int, int]]],
    by_file: dict[int, list[tuple[int, str]]],
    cache: IndexCache | None = None,
) -> tuple[set[int], set[int]]:
    """Looks at ONLY the files that own a self-edge (37 of clew's 81, 106 of a large one's)
    rather than widening the cached `ast_calls` payload with a per-site flag. Two reasons, both
    still true: the payload is shared by a stage whose cache key is a content sha, so growing it
    would invalidate every file's cached extraction on every repo for a question that concerns
    well under 1% of call sites; and a receiver is needed here that no other consumer of that
    payload wants.

    IT NO LONGER RE-PARSES THEM (gh#34). Those two objections rule out widening the SHARED
    payload; they say nothing against this pass having its OWN. Measured on a 6.8 GB repository
    with every call payload served from cache, this was 1,225 ms of a 2,968 ms stage — the last
    parser running in a refresh that parses nothing else — re-reading 138 unchanged files to
    re-derive a `(name, line)` list it had already derived. `_self_sites_for` caches that list
    under its own tag, so the shared key stays untouched and an unchanged file is read once ever.

    @brief Collect recursion evidence for the self-edge files.
    @return (proved, unverifiable).
    @version 4
    """
    parser_cache: dict = {}
    paths = dict(conn.execute("SELECT rowid, name FROM path").fetchall())
    proved: set[int] = set()
    unverifiable: set[int] = set()
    for file_id, members in by_file.items():
        rel_path = paths.get(file_id)
        sites = (
            _self_sites_for(rel_path, repo_root / rel_path, parser_cache, cache)
            if rel_path
            else None
        )
        if sites is None:
            unverifiable.update(rowid for rowid, _name in members)
            continue
        hit, missing = _file_self_edge_verdicts(sites, file_funcs.get(file_id, []), members)
        proved.update(hit)
        unverifiable.update(missing)
    return proved, unverifiable


## @brief Delete the guarded self-edge rows of the given callers.
## @param conn Open connection to the database being built.
## @param rowids Callers whose self-edges were judged fabricated.
## @return Number of `call_edges` rows actually deleted.
## @version 2
## @utility
def _delete_self_edges(conn: sqlite3.Connection, rowids: list[int]) -> int:
    """Counted from `total_changes` rather than `cursor.rowcount`, which is
    documented per-statement and is not a reliable aggregate across an
    `executemany`. Rows are deleted one caller at a time so the statement never
    approaches SQLite's bound-variable ceiling on a repo with thousands of them.

    @brief Remove fabricated self-edges and report how many rows went.
    @version 2
    """
    placeholders = ", ".join("?" for _ in GUARDED_SELF_EDGE_SOURCES)
    before = conn.total_changes
    conn.executemany(
        "DELETE FROM call_edges WHERE caller_rowid = ? AND callee_rowid = ? "
        f"AND source IN ({placeholders})",
        [(rowid, rowid, *GUARDED_SELF_EDGE_SOURCES) for rowid in rowids],
    )
    return conn.total_changes - before


## @brief Render self-edge callers as `name#rowid`, sorted, for a log line.
## @param names rowid -> function name for every self-edge caller.
## @param rowids The subset to render.
## @return Comma-joined `name#rowid` tokens, or "none" when the subset is empty.
## @version 1
## @utility
def _self_edge_labels(names: dict[int, str], rowids: Iterable[int]) -> str:
    """gh#30. A BARE name in this log is ambiguous exactly where the guard is most
    likely to be doubted: three unrelated `_classify` functions exist in this repo,
    so `KEPT ... _classify` named a symbol the reader could not locate and was read
    as evidence for gh#26 — a DIFFERENT defect in a different layer — costing real
    investigation time. The rowid is the identity the guard actually judged, and it
    is what makes the claim checkable against `memberdef`.

    Sorted by (name, rowid) so two same-named callers appear adjacent rather than
    scattered, which is the case the bare name hid.

    @brief Label self-edge callers unambiguously for the verdict log.
    @return Comma-joined `name#rowid` tokens.
    @version 1
    """
    return (
        ", ".join(f"{names[r]}#{r}" for r in sorted(rowids, key=lambda r: (names[r], r))) or "none"
    )


## @brief Report what the self-edge guard kept, dropped and could not judge.
## @param names rowid -> function name for every self-edge caller.
## @param proved Callers with a genuine self-call in their own body.
## @param unverifiable Callers whose body could not be read.
## @param doomed Callers whose self-edges were deleted.
## @param deleted Number of rows deleted.
## @version 3
## @utility
def _log_self_edge_verdict(
    names: dict[int, str],
    proved: set[int],
    unverifiable: set[int],
    doomed: list[int],
    deleted: int,
) -> None:
    """The dropped COUNT is at INFO because a silent truncation reads as
    "covered everything"; the full dropped NAME list is at DEBUG, untruncated,
    because on a large codebase it runs to hundreds of names and would drown the INFO
    stream. Kept and unverifiable names stay at INFO — both are small, and both
    are exactly what a reader needs to challenge the guard.

    Every caller is named `name#rowid` rather than by bare name — see
    `_self_edge_labels` for the incident that rule comes from.

    @brief Log the guard's verdict, counts at INFO and full drops at DEBUG.
    @version 3
    """
    logger.info(
        "call_edges: self-edge guard over layers %s — %d callers examined; "
        "KEPT %d as genuine recursion (%s); DROPPED %d as fabricated (%d rows deleted); "
        "left %d UNVERIFIABLE, body unreadable (%s)",
        ", ".join(GUARDED_SELF_EDGE_SOURCES),
        len(names),
        len(proved),
        _self_edge_labels(names, proved),
        len(doomed),
        deleted,
        len(unverifiable),
        _self_edge_labels(names, unverifiable),
    )
    if doomed:
        logger.debug(
            "call_edges: self-edge guard dropped these callers in full: %s",
            _self_edge_labels(names, doomed),
        )


## @brief Drop self-edges that no self-directed call site in the caller supports.
## @param conn Open connection to the database being built (not committed here).
## @param repo_root Repository root, for resolving indexed paths.
## @param file_funcs bodyfile_id -> function ranges, from _build_function_indexes.
## @version 1
## @req REQ-DDB-PIPE-003
def prune_fabricated_self_edges(
    conn: sqlite3.Connection,
    repo_root: Path,
    file_funcs: dict[int, list[tuple[int, str, int, int]]],
    cache: IndexCache | None = None,
) -> None:
    """The self-edge guard. A `caller_rowid == callee_rowid` row survives only
    when the caller's own body contains a BARE or SELF-ROOTED call naming it;
    every other self-edge in a name-resolving layer is deleted. See the block
    comment above `GUARDED_SELF_EDGE_SOURCES` for the measured mechanisms and
    why the shape, not name-uniqueness, is the discriminator.

    Runs at the end of Layer 3 because that is the first moment every layer in
    its jurisdiction has run AND the AST evidence exists in the same process. It
    therefore also runs BEFORE Layer 6, which reads `call_edges` to synthesize
    declared-dispatch edges and would otherwise propagate a fabricated self-loop
    into edges that carry an author's name.

    Fail-closed in BOTH directions: a caller whose file will not parse, or that
    has no recorded body range, is reported as UNVERIFIABLE and its edges are
    LEFT ALONE — an unreadable body is a fact about this detector, not about the
    code. Correspondingly, if tree_sitter is unavailable the guard never runs at
    all (`import_ast_call_edges` returns first) and says so.

    @brief Delete self-edges unsupported by a self-directed call site.
    @version 1
    """
    callers = _self_edge_callers(conn)
    if not callers:
        logger.info("call_edges: self-edge guard — no self-edges in the guarded layers")
        return
    by_file: dict[int, list[tuple[int, str]]] = {}
    for rowid, name, file_id in callers:
        by_file.setdefault(file_id, []).append((rowid, name))
    proved, unverifiable = _gather_self_call_evidence(
        conn, repo_root, file_funcs, by_file, cache=cache
    )
    doomed = [r for r, _n, _f in callers if r not in proved and r not in unverifiable]
    deleted = _delete_self_edges(conn, doomed)
    _log_self_edge_verdict({r: n for r, n, _f in callers}, proved, unverifiable, doomed, deleted)


## @brief rowid → doxygen `definition` signature, for #75's qualifier narrowing.
## @param conn Open connection to the database being built.
## @return Mapping of function rowid to its signature; {} when the column is absent.
## @version 1
## @utility
def _definition_index(conn: sqlite3.Connection) -> dict[int, str]:
    """Built ONCE per build rather than queried per call site — a qualified narrowing
    happens thousands of times and each one only needs a dict lookup.

    DEGRADES TO {} when `memberdef` has no `definition` column, and that is not a
    hypothetical: several test fixtures hand-build a minimal `memberdef` with just the
    columns their assertion needs, and a bare `SELECT definition` turned one of them into
    an `OperationalError` from a layer it was not testing. An empty map means
    `_narrow_by_qualifier` cannot narrow, so every candidate survives and the normal
    fan-out applies — the pre-#75 behaviour, which is the right thing to fall back to.

    Same graceful-degradation contract `query._common.has_columns` gives a stale database,
    applied on the write side.

    @brief Build the rowid→signature map, tolerating a schema without `definition`.
    @return {rowid: signature}, or {} when unavailable.
    @version 1
    """
    present = {r[0] for r in conn.execute("SELECT name FROM pragma_table_info('memberdef')")}
    if "definition" not in present:
        return {}
    return {
        rowid: (definition or "")
        for rowid, definition in conn.execute(
            "SELECT rowid, definition FROM memberdef WHERE kind = 'function'"
        )
    }
