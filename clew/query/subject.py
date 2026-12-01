# SPDX-License-Identifier: MIT
"""Subject-agnostic lookup: point the composite dossier at ANYTHING the index holds.

THE DEFECT THIS MODULE EXISTS FOR, measured live against the public mbedtls index:
`dossier("mbedtls_mutex_lock")` answered `found: false` while `search("mutex")` listed
that exact name as `kind: variable`. The composite dossier resolved through
`function_candidates`, which filters `kind='function'`, so every subject that is not a
function was unreachable from the tool a model is told to call first — and mbedtls's
entire locking API is four function POINTERS, i.e. variables.

That single restriction is why the MCP surface had nineteen tools. `lookup_class`,
`req_trace`, `runs_under_lock`, `kconfig` and `thread_roster` are not five capabilities;
they are one capability — "tell me about this thing and what is adjacent to it" — split
five ways because the composite could not be pointed at their subjects. Give the
composite a subject KIND and the five collapse into it.

WHAT THIS MODULE IS NOT. It is not a new query layer. Every section it returns is built
by the R2 function that already built it (`dossier`, `lookup_class`, `req_trace`,
`runs_under_lock`, `kconfig_space`, `thread_roster`, `chain_trace`), and those functions
keep their signatures because the HTML view and the tests call them directly. What is
new is the CLASSIFIER — one cheap probe per corpus that says which of them to call.

@brief Resolve a name to its subject kind and build that kind's dossier.
@version 1
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ._common import (
    DbSource,
    connect,
    extract_version,
    function_candidates,
    has_columns,
    identity_rowids,
    qualified_name_of,
    resolve_selector,
    strip_xml,
    symbol_provenance,
    table_exists,
)
from .corpus import CLASS_KINDS, file_subject, is_indexed_file, lookup_class

## C7 reuses `recovery.bare_tail` rather than re-splitting the string here, so the
## rewrite this module performs and the one the recovery hint ADVERTISES cannot drift —
## the same discipline that made the `qualified` selector and its hint share one rule.
from .recovery import bare_tail
from .dossier import _dossier_conn, _macro_dossier
from .ffi import binds as _ffi_binds
from .kconfig import kconfig_space
from .locks import lock_roster, runs_under_lock
from .macros import MACRO_KIND, config_defaults_conn, macro_definitions_conn
from .models import (
    Chain,
    Dossier,
    EnumSubject,
    Enumerator,
    KconfigSpace,
    LockSubject,
    SUBJECT_KINDS,
    SubjectDossier,
    Thread,
    VariableSite,
    VariableSubject,
)
from .source import DEFAULT_BODY_LINES, body_excerpt, declaration_excerpt
from .symbols import CONFIG_SYMBOL_KIND, req_trace, thread_roster
from .traversal import chain_trace

## The deepest `depth` a subject dossier will traverse, and a REFUSAL rather than a
## clamp. Depth is the argument most able to turn a bounded payload into an unbounded
## one — `dossier('size')` on a real C++ index measured 125,559 bytes at depth ONE — and
## a silently clamped depth reports a 3-hop answer to a caller who asked for 6.
##
## Six matches `chain_trace`'s own default `max_depth`, so this bound narrows nothing
## that traversal already allows; it only stops `dossier` from becoming a second,
## unbounded route to the same walk.
MAX_SUBJECT_DEPTH = 6


## @brief True when a name is a function in this index.
## @param conn Open connection.
## @param name Bare symbol name.
## @return True when at least one `kind='function'` memberdef row carries the name.
## @version 1
## @utility
def _is_function(conn: sqlite3.Connection, name: str) -> bool:
    """Through `function_candidates` rather than its own SQL, so "what counts as a
    function here" has ONE definition. A second copy of that predicate is the drift
    condition that produced gh#26.

    @brief Probe the function corpus.
    @return True when the name names a function.
    @version 1
    """
    return bool(function_candidates(conn, name))


## @brief True when a name defines a macro in this index.
## @param conn Open connection.
## @param name Bare symbol name.
## @return True when the name has at least one `#define` row.
## @version 1
## @utility
def _is_macro(conn: sqlite3.Connection, name: str) -> bool:
    """@brief Probe the macro corpus.
    @return True when the name names a macro.
    @version 1
    """
    return bool(macro_definitions_conn(conn, name))


## Version 3: reads any one memberdef kind, so a typedef shares the variable's machinery.
##
## @brief Every memberdef row of one kind (default `variable`) for a name, definition-preferring.
## @param conn Open connection.
## @param name Bare symbol name.
## @param kind The memberdef kind to read: `variable` or `typedef`.
## @return Rows of (rowid, type, definition, file, line, static, extern, initializer, brief, detail).
## @version 3
## @utility
def _variable_rows(conn: sqlite3.Connection, name: str, kind: str = "variable") -> list[tuple]:
    """ORDERED DEFINITION-FIRST, by the same rule `function_candidates` uses and for the
    same reason: an `extern` declaration in a header and the definition in a translation
    unit are one variable seen twice, and the definition is the row that carries the
    binding. `extern DESC` puts the non-extern row first; the mbedtls function pointers
    record `extern=0` on both rows, so `file_id = bodyfile_id` is the tiebreak that
    actually separates them there.

    GUARDED ON COLUMNS, NOT ONLY ON THE TABLE, and this one bit immediately. Every other
    subject probe reads columns `memberdef` has always had; this reads six the schema
    grew (`type`, `initializer`, `static`, `extern`, and the two description columns), and
    because `resolve_subject` runs EVERY probe on EVERY dossier call, a database missing
    one took the whole tool down with `no such column: m.type` — not just its variable
    path. Verified against this suite's hand-built minimal indexes, which is the same
    graceful-degradation contract `has_columns` was written for after five tier-1 tools
    died on `s.dispatch_mode`.

    Degrades to the columns that ARE present rather than refusing, because "no variable
    of that name" and "this index cannot describe variables" are different facts and the
    second must not be reported as the first — the standing rule that no rows is a claim
    about the detector.

    @brief Fetch a name's variable rows, definition-preferring.
    @return Raw rows, definition first, with absent columns defaulted.
    @version 2
    """
    if not table_exists(conn, "memberdef"):
        return []
    optional = ("type", "initializer", "briefdescription", "detaileddescription")
    text = {
        c: (f"COALESCE(m.{c},'')" if has_columns(conn, "memberdef", c) else "''") for c in optional
    }
    flags = {
        c: (f"m.{c}" if has_columns(conn, "memberdef", c) else "0") for c in ("static", "extern")
    }
    line = "m.line" if has_columns(conn, "memberdef", "line") else "0"
    ## NULL, NOT `0`, for an absent ORDER BY term. A bare integer in an ORDER BY is an
    ## ORDINAL in SQLite — `ORDER BY 0` raises "1st ORDER BY term out of range" rather than
    ## sorting by a constant, which is a different failure from the missing column it was
    ## meant to paper over and reads nothing like it. The SELECT list keeps `0`, where an
    ## integer is an integer.
    body = (
        "(m.file_id = m.bodyfile_id)" if has_columns(conn, "memberdef", "bodyfile_id") else "NULL"
    )
    extern = flags["extern"] if flags["extern"] != "0" else "NULL"
    return conn.execute(
        f"SELECT m.rowid, {text['type']}, COALESCE(m.definition, m.name), "  # noqa: S608
        f"COALESCE(p.name,''), {line}, {flags['static']}, {flags['extern']}, "
        f"{text['initializer']}, {text['briefdescription']}, {text['detaileddescription']} "
        "FROM memberdef m LEFT JOIN path p ON p.rowid = m.file_id "
        "WHERE m.name=? AND m.kind=? "
        f"ORDER BY {extern} ASC, {body} DESC, m.rowid",
        (name, kind),
    ).fetchall()


## @brief True when a name is an indexed compound (class/struct/union).
## @param conn Open connection.
## @param name Bare or qualified compound name.
## @return True when a class/struct/union/interface matches exactly or as a qualified tail.
## @version 3
## @utility
def _is_compound(conn: sqlite3.Connection, name: str) -> bool:
    """EXACT OR QUALIFIED-TAIL, never `lookup_class`'s substring fallback. That fallback
    is right for a caller who has ASKED for a class and typed a fragment; it is wrong as
    a classifier, because `lock` would then classify as the class `spinlock` and the
    dossier would answer about a compound the caller never named.

    IT MUST FILTER ON `CLASS_KINDS`, and not doing so was a measured defect. doxygen puts
    more than classes in `compounddef`: it registers a row per FILE with `kind='file'`, and
    on mbedtls `resolve_subject("threading.c")` therefore came back `('class',)` while
    `dossier` returned nothing at all — because `lookup_class` DOES filter on
    `CLASS_KINDS` and found no class. Probe and builder must agree or the caller is told
    "this kind exists" and then handed an empty section, which is the same disagreement
    gh#390 produced for config symbols one commit ago.

    A WRONG KIND IS WORSE THAN A MISS. "threading.c is a class" is a confident
    misclassification, and the reply carries no hint that the classifier and the builder
    disagreed — the shape this repo's notes call an arbitrary pick reported as the answer.

    @brief Probe the compound corpus.
    @return True when the name names a class, struct, union or interface.
    @version 3
    """
    if not table_exists(conn, "compounddef"):
        return False
    placeholders = ",".join("?" * len(CLASS_KINDS))
    return (
        conn.execute(
            f"SELECT 1 FROM compounddef WHERE kind IN ({placeholders}) "  # noqa: S608
            "AND (name = ? OR name LIKE '%::' || ?) LIMIT 1",
            (*CLASS_KINDS, name, name),
        ).fetchone()
        is not None
    )


## @brief True when a name is a requirement id this index knows.
## @param conn Open connection.
## @param name Candidate requirement id.
## @return True when the id appears in the catalog or on any tag edge.
## @version 1
## @utility
def _is_requirement(conn: sqlite3.Connection, name: str) -> bool:
    """BOTH TABLES, because they populate independently and this repo has already been
    caught reading one of them: `req_edges` come from TAGS and the catalog comes from a
    declared YAML file, so a tagged-but-uncatalogued id is real and a catalogued-but-
    untagged one is a coverage finding. Either is a requirement subject.

    NO PATTERN MATCHING. The id shape is a per-repo declaration (`REQ-0621` in one repo,
    `REQ-PROJ-NAV-002` in another) and baking one in here is exactly what the
    no-hardcoding mandate forbids. Asking the tables costs one indexed lookup and cannot
    be wrong about a spelling it has never seen.

    @brief Probe the requirement corpus.
    @return True when the name names a requirement.
    @version 1
    """
    for table, column in (("requirements", "id"), ("req_edges", "req_id")):
        if not table_exists(conn, table):
            continue
        sql = f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1"  # noqa: S608
        if conn.execute(sql, (name,)).fetchone() is not None:
            return True
    return False


## @brief True when a name is a lock identity in this index.
## @param conn Open connection.
## @param name Lock name as written in the source.
## @return True when the locks table holds a row of that name.
## @version 1
## @utility
def _is_lock(conn: sqlite3.Connection, name: str) -> bool:
    """@brief Probe the lock corpus.
    @return True when the name names a lock.
    @version 1
    """
    if not table_exists(conn, "locks"):
        return False
    return conn.execute("SELECT 1 FROM locks WHERE name=? LIMIT 1", (name,)).fetchone() is not None


## @brief True when a name is a thread in this index.
## @param conn Open connection.
## @param name Thread name or entry-function name.
## @return True when the threads table holds a row of that name.
## @version 1
## @utility
def _is_thread(conn: sqlite3.Connection, name: str) -> bool:
    """@brief Probe the thread corpus.
    @return True when the name names a thread.
    @version 1
    """
    if not table_exists(conn, "threads"):
        return False
    return (
        conn.execute("SELECT 1 FROM threads WHERE name=? LIMIT 1", (name,)).fetchone() is not None
    )


## @brief True when a name is a declared configuration symbol.
## @param conn Open connection.
## @param name CONFIG symbol name.
## @return True when the symbol is declared, or gated on anywhere in the tree.
## @version 2
## @utility
def _is_config(conn: sqlite3.Connection, name: str) -> bool:
    """GATED-ON SYMBOLS ARE SUBJECTS TOO, since gh#390. This used to read "DECLARED
    symbols only ... a gate naming a symbol no Kconfig declares is not a subject, because
    there is nothing to describe", and that was right when a gate row was a bare name from
    a Kconfig-less corner of a Kconfig repo.

    It stopped being right when the gate harvest widened past the `CONFIG_` prefix. A gate
    row now says WHERE a symbol decides that code exists, in how many files, and in which
    form — `#ifndef MBEDTLS_ALLOW_PRIVATE_ACCESS` at `private_access.h:14` IS the answer to
    "why does this struct member have two names", and `MBEDTLS_THREADING_C` gating 151
    sites across 31 files IS the answer to "is the locking compiled in". Refusing those as
    subjects left `dossier` returning a definitive negative for the exact symbols two
    benchmark questions were about.

    An undeclared gate remains a FINDING — dead code behind a symbol nobody can set — and
    `origin` on each row says so. That is a label on the answer, not a reason to withhold it.

    @brief Probe the configuration corpus.
    @return True when the name is a declared config symbol or is gated on.
    @version 2
    """
    for table, column in (("kconfig_symbols", "name"), ("kconfig_gates", "symbol")):
        if not table_exists(conn, table):
            continue
        sql = f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1"  # noqa: S608
        if conn.execute(sql, (name,)).fetchone() is not None:
            return True
    return False


## One probe per subject kind, keyed by kind. A MAPPING and not a chain of `if`s so that
## `SUBJECT_KINDS` is the only place the order lives — a probe added without a kind, or a
## kind declared without a probe, fails the parity test rather than shipping a subject
## nothing can resolve.
_PROBES = {
    "function": _is_function,
    "enumeration": lambda conn, name: (
        bool(_enum_row(conn, name)) or bool(_declaring_enum(conn, name))
    ),
    "macro": _is_macro,
    "variable": lambda conn, name: bool(_variable_rows(conn, name)),
    "typedef": lambda conn, name: bool(_variable_rows(conn, name, "typedef")),
    "class": _is_compound,
    "requirement": _is_requirement,
    "lock": _is_lock,
    "thread": _is_thread,
    "config": _is_config,
    ## C1. `is_indexed_file` is an EXACT match on `path.name`, so no identifier can reach it
    ## and no bare name's existing resolution changes — see its own docstring for why a
    ## suffix match would have.
    "file": is_indexed_file,
}


## @brief Every subject kind one name resolves to, in probe order.
## @param db Path, str or open connection to a built index.
## @param name The name to classify.
## @return Kinds this name is, best-first; empty when the index holds no such subject.
## @version 1
## @req REQ-DDB-QUERY-001
def resolve_subject(db: DbSource, name: str) -> tuple[str, ...]:
    """ALL OF THEM, NOT THE FIRST. One string genuinely can be several subjects — a
    macro and the member it wraps, a lock and the variable that declares it — and a
    classifier that returned the first match would make the arbitrary pick invisible.
    That is the gh#26 failure one level up: an arbitrary resolution reported as the
    answer, with nothing on the wire saying a choice was made.

    EVERY PROBE IS ONE INDEXED LOOKUP against a table that is small or keyed, so
    classifying costs a handful of microseconds and the hot path — a name that is a
    function — is unchanged in what it then builds.

    @brief Classify a name across every subject corpus.
    @return The kinds it resolves to, in `SUBJECT_KINDS` order.
    @version 1
    """
    with connect(db) as conn:
        return tuple(k for k in SUBJECT_KINDS if _PROBES[k](conn, name))


## @brief Kinds this index holds for a name that `dossier` cannot yet describe.
## @param db Path, str or open connection to a built index.
## @param name The bare name that failed to resolve as a subject.
## @return The unsupported `memberdef` kinds present for it, sorted; empty when there are none.
## @version 2
## @req REQ-DDB-QUERY-004
def unresolved_kinds(db: DbSource, name: str) -> tuple[str, ...]:
    """WHY A MISS IS NOT ALWAYS AN ABSENCE (gh#6). `SUBJECT_KINDS` did not include
    `enumeration`, so a C enum type, its enumerators and a C++ `enum class` all resolved to
    NOTHING through `dossier` — while `SEARCHED_MEMBERDEF_KINDS` did include it, so `search`
    found the very same names. A reporter asked for four enum symbols they knew existed and got
    "Not indexed in this repository. A definitive negative from the database" on all four.

    THE ENUM CASE IS FIXED AND THIS FUNCTION IS NOT OBSOLETE. `enumeration` is a subject kind
    now, so it no longer reaches here — but `typedef` and `file` still do, and the reason this
    exists is the SHAPE rather than the one kind that motivated it. A surface that describes
    some memberdef kinds and not others will always have a gap, and the gap must read as a gap.

    THE DAMAGE IS THE CONFIDENCE, NOT THE GAP. A missing row worded as a limitation costs a
    follow-up call; a missing row worded as a definitive negative reads as "this tool is wrong
    about my repo", and on a codebase whose authoritative definitions are C enums it is wrong
    about the thing that matters most. Their words: the negative "reads as 'this tool isn't
    right about my repo' rather than 'this kind isn't indexed yet'".

    So this answers the question the miss note needs: is the name ABSENT, or merely of a kind
    this surface does not describe? Those are different answers and only one of them is a
    negative.

    ONE INDEXED LOOKUP over `memberdef`, and it runs only on the miss path — the hot path never
    reaches it.

    @brief The unsupported kinds an unresolvable name is nevertheless indexed under.
    @return Sorted kinds, or () when the name is genuinely not in the index.
    @version 2
    """
    with connect(db) as conn:
        if not table_exists(conn, "memberdef"):
            return ()
        rows = conn.execute(
            "SELECT DISTINCT kind FROM memberdef WHERE name = ? AND kind IS NOT NULL",
            (name,),
        ).fetchall()
    ## `macro definition` is the memberdef spelling of the `macro` SUBJECT kind, so it must not
    ## be reported as unsupported — it resolves fine and would send a reader chasing a phantom.
    supported = set(SUBJECT_KINDS) | {"macro definition"}
    return tuple(sorted({str(k) for (k,) in rows if str(k) not in supported}))


## @brief The enum that declares an enumerator of this name, if any.
## @param conn Open connection.
## @param name A candidate enumerator name.
## @return The declaring enum's name, or None.
## @version 1
## @utility
def _declaring_enum(conn: sqlite3.Connection, name: str) -> str | None:
    """`scope` carries the relation, because a C enum is a `memberdef` and not a
    `compounddef` — there is no compound for a `member` link to point at, so the recovery
    writes the declaring enum's name here and this reads it back.

    @brief The enum an enumerator belongs to.
    @return The enum's name, or None.
    @version 1
    """
    if not has_columns(conn, "memberdef", "kind", "scope"):
        return None
    row = conn.execute(
        "SELECT scope FROM memberdef WHERE name=? AND kind='enumvalue' AND scope != '' LIMIT 1",
        (name,),
    ).fetchone()
    return str(row[0]) if row and row[0] else None


## @brief Every value one enum declares, in declaration order.
## @param conn Open connection.
## @param enum_name The enum's name.
## @return Enumerator records; empty on an index built before they were recovered.
## @version 1
## @utility
def _enumerators_of_enum(conn: sqlite3.Connection, enum_name: str) -> tuple[Enumerator, ...]:
    """EMPTY IS A THIN ANSWER HERE, NOT A WRONG ONE, and that is unusually true for this
    surface: the enum's BODY still lists every value verbatim, so an index predating the
    recovery degrades to "read the body" rather than to "this enum has no values".

    @brief The enum's values.
    @return Enumerator records.
    @version 1
    """
    if not has_columns(conn, "memberdef", "kind", "scope", "initializer", "line"):
        return ()
    return tuple(
        Enumerator(name=str(r[0]), value=str(r[1] or ""), line=int(r[2]) if r[2] else None)
        for r in conn.execute(
            "SELECT name, initializer, line FROM memberdef "
            "WHERE kind='enumvalue' AND scope=? ORDER BY line, name",
            (enum_name,),
        )
    )


## @brief The memberdef row for an enum TYPE of this name, if the index holds one.
## @param conn Open connection.
## @param name The bare enum name.
## @return The row, or None.
## @version 1
## @utility
def _enum_row(conn: sqlite3.Connection, name: str) -> tuple | None:
    """`kind='enumeration'` is doxygen's OWN vocabulary value for an enum type, so this
    adds no column and no table. DEFINITION-PREFERRING like every other resolution here:
    a row carrying a body outranks one that does not, because the body is this subject's
    whole payload.

    @brief Read the enum type's row.
    @return The row, or None.
    @version 1
    """
    ## GUARDED ON COLUMNS, NOT ONLY THE TABLE, and this probe runs on EVERY dossier call —
    ## so an unguarded select does not merely miss an enum, it raises on any thin index and
    ## takes down subjects that were answerable. `has_columns` is the contract the rest of
    ## the query layer already keeps; caught by a minimal fixture whose `memberdef` has no
    ## `line`. A thin index genuinely cannot describe an enum, so None is the honest answer.
    if not has_columns(
        conn, "memberdef", "kind", "line", "briefdescription", "detaileddescription", "bodystart"
    ):
        return None
    return conn.execute(
        "SELECT m.rowid, COALESCE(p.name,''), m.line, COALESCE(m.briefdescription,''), "
        "COALESCE(m.detaileddescription,'') FROM memberdef m "
        "LEFT JOIN path p ON p.rowid = m.file_id "
        "WHERE m.name=? AND m.kind='enumeration' "
        "ORDER BY (COALESCE(m.bodystart,0) > 0) DESC, m.rowid LIMIT 1",
        (name,),
    ).fetchone()


## @brief An enum subject: identity, documentation and the declaration listing its values.
## @param conn Open connection.
## @param name The bare enum name.
## @param repo_root Working tree, or None to skip the body.
## @param max_body_lines Cap on the declaration excerpt.
## @return EnumSubject or None.
## @version 2
## @req REQ-DDB-QUERY-001
def _enum_subject(
    conn: sqlite3.Connection,
    name: str,
    repo_root: Path | str | None,
    max_body_lines: int,
) -> EnumSubject | None:
    """gh#6. `dossier` answered `found: false` for a name the index holds as `enumeration` — the
    reply said so honestly and routed to `search`, so the confident-false half was already
    gone, but a whole kind of symbol had no subject.

    THE BODY IS THE ANSWER. doxygen emits no `enumvalue` rows — zero on entropic against 35
    enum types — so the enumerators cannot be listed from the database. They are in the
    source span the enum's own row carries, and returning it answers the question verbatim
    rather than through a layer that would then have to be kept true.

    @brief Assemble an enum subject from its type row, values and declaration.
    @return EnumSubject or None.
    @version 2
    """
    ## A NAME MAY BE THE ENUM OR ONE OF ITS VALUES. `dossier("ENT_DECISION_ACCEPT")` was the
    ## reporter's actual call, and answering it means finding the enum that declares it —
    ## `matched_enumerator` is how the reply says the query named a value, without renaming
    ## the record to a string it does not describe.
    matched = ""
    enum_name = name
    row = _enum_row(conn, name)
    if row is None:
        declaring = _declaring_enum(conn, name)
        if declaring is None:
            return None
        matched, enum_name = name, declaring
        row = _enum_row(conn, declaring)
        if row is None:
            return None
    body = None if repo_root is None else body_excerpt(conn, int(row[0]), repo_root, max_body_lines)
    return EnumSubject(
        name=enum_name,
        matched_enumerator=matched,
        enumerators=_enumerators_of_enum(conn, enum_name),
        rowid=int(row[0]),
        file=row[1],
        line=int(row[2]) if row[2] else None,
        brief=strip_xml(row[3]),
        detail=strip_xml(row[4]),
        version=extract_version(row[4]),
        provenance=symbol_provenance(conn, int(row[0])),
        body=body,
    )


## Version 2: also builds a typedef's section — a type alias is read exactly as a variable is,
## by its declared type and the declaration statement at each site.
##
## @brief Build the variable (or typedef) section for a name.
## @param conn Open connection.
## @param name Bare variable name.
## @param repo_root Working tree, or None to skip the declaration excerpts.
## Version 3 (1.4.0 grid): `qualified` narrows `sites` to the declaration it names, or the reply
## says it was not applied — mattermost's `enhanced` returned one identical 48.9 KB all-sites list
## to three different selectors, silently.
##
## @param kind `variable`, or `typedef`.
## @param qualified Optional selector naming one declaration by its definition spelling.
## @return The VariableSubject, or None when the name names no such row.
## v4: clew#92: ctypes bindings: binds
## @version 4
## @utility
def _variable_subject(
    conn: sqlite3.Connection,
    name: str,
    repo_root: Path | str | None,
    kind: str = "variable",
    qualified: str | None = None,
) -> VariableSubject | None:
    """EVERY SITE, not the chosen one. The header's `extern` row and the translation
    unit's definition answer different questions, and on the case this exists for they
    are 10 lines apart in two different files: `include/mbedtls/threading.h:113` declares
    `mbedtls_mutex_lock` and `library/threading.c:103` binds it. A payload naming one
    file would have been wrong half the time and unfalsifiable either way.

    The BRIEF is taken from the first site that carries one, exactly as `_sibling_prose`
    does for a decl/def function pair: a variable documented in its header and bare at
    its definition is documented, and reading the chosen row alone would report
    otherwise.

    @brief Assemble a variable subject from all of a name's declaration sites.
    @return VariableSubject or None.
    @version 1
    """
    rows = _variable_rows(conn, name, kind)
    if not rows:
        return None
    rows, note = _select_variable_rows(rows, qualified)
    sites = tuple(
        VariableSite(
            file=r[3],
            line=int(r[4] or 0),
            signature=r[2],
            static=bool(r[5]),
            extern=bool(r[6]),
            initializer=r[7],
            declaration=(None if repo_root is None else declaration_excerpt(conn, r[0], repo_root)),
        )
        for r in rows
    )
    brief = next((strip_xml(r[8]) for r in rows if strip_xml(r[8])), "")
    version = next((extract_version(r[9]) for r in rows if extract_version(r[9])), "")
    return VariableSubject(
        name=name,
        rowid=rows[0][0],
        type=rows[0][1],
        brief=brief,
        version=version,
        provenance=symbol_provenance(conn, rows[0][0]),
        sites=sites,
        selector_note=note,
        ## clew#92: a ctypes binding names its C function (the first, definition-first, site).
        binds=_ffi_binds(conn, sites[0].file, sites[0].line, name) if sites else None,
    )


## @brief The rows a selector names, or every row with a note saying it named none.
## @param rows `_variable_rows` output; index 2 is the definition spelling.
## @param qualified The selector, or None.
## @return (rows, note); note is None when no selector was given or it applied.
## @version 1
## @utility
def _select_variable_rows(
    rows: list[tuple], qualified: str | None
) -> tuple[list[tuple], str | None]:
    """THE FUNCTION PATH'S RULE (`resolve_selector`: exact, else a unique boundary-aligned suffix,
    either separator) over each row's definition spelling. NEVER SILENT: a selector that names no
    declaration keeps every site — the caller still gets the answer — and the note says so.

    @brief Narrow variable rows by selector.
    @return Rows and note.
    """
    if not qualified:
        return rows, None
    spellings = {str(r[2] or "").strip() for r in rows} - {""}
    chosen = resolve_selector(spellings, qualified.strip())
    if chosen is None:
        note = (
            f"`qualified` {qualified!r} names none of the {len(rows)} declarations of this name "
            "(matched against each site's `signature`), so every site is listed."
        )
        return rows, note
    return [r for r in rows if str(r[2] or "").strip() == chosen], None


## @brief Build the lock section for a name.
## @param db Path, str or open connection to a built index.
## @param name Lock name as written in the source.
## @return The LockSubject, or None when no lock carries the name.
## @version 1
## @utility
def _lock_subject(db: DbSource, name: str) -> LockSubject | None:
    """Composed from `lock_roster` and `runs_under_lock`, the two functions that already
    answer the two halves — this adds no SQL. The roster row is what keeps the identity
    caveat attached: a bare lock name can denote several `(name, scope, kind)` rows, and
    `siblings` says so rather than letting the first one stand for the mutex.

    @brief Assemble a lock subject from the roster and its sections.
    @return LockSubject or None.
    @version 1
    """
    matches = [entry for entry in lock_roster(db).locks if entry.name == name]
    if not matches:
        return None
    return LockSubject(
        lock=matches[0],
        sections=tuple(runs_under_lock(db, name)),
        siblings=tuple(matches[1:]),
    )


## What `search` PUTS ON A ROW mapped to the subject kind that follows it (gh#404). `search`'s
## `kind` and `dossier`'s `kind` grew independently — the search label comes from four unlinked
## places (`SEARCHED_MEMBERDEF_KINDS`, the bare `file` literal, `CLASS_KINDS`, `CONFIG_SYMBOL_KIND`)
## while this module's vocabulary is `SUBJECT_KINDS` — and only `function`, `variable` and `class`
## happened to spell the same thing in both.
##
## MEASURED COST OF THE DIVERGENCE: a benchmark cell read `kind: "macro definition"` off a search
## row, passed it straight back exactly as `search`'s own description instructs, and got
## `Unknown subject kind`. One whole round trip, spent on our inconsistency, twice in three runs.
##
## ALIASED HERE RATHER THAN BY WIDENING `SUBJECT_KINDS`, deliberately: that tuple's ORDER is
## load-bearing (it is the best-first probe order for a bare name), every one of its values must
## appear in `dossier.json` and must own a `_PROBES` and a `_BUILDERS` entry. An alias is additive
## and touches none of that.
##
## `config symbol` -> `config` is the one pair the code already knew about: `CONFIG_SYMBOL_KIND`'s
## own comment says "NOT 'config', which is `resolve_subject`'s kind for the same thing". That
## deliberate split is preserved on the wire and reconciled only here, at the boundary.
## ORDERED CANDIDATES, NOT ONE TARGET (gh#27). `enum` mapped to `class` alone, which was right
## while the only enum-ish thing with a subject was a `compounddef` row — an enum that owns
## members (Rust's `impl EnumName { ... }`, a C++ scoped `enum class`). gh#6 gave `memberdef`'s
## `'enumeration'` its own subject, and a C enum is one of those and NOT a compound, so
## `kind='enum'` on a C enum resolved to a subject the name cannot be and returned a bare None
## for a symbol the index answers about under a slightly different string.
##
## `enum` is the word a human types; `enumeration` is doxygen's spelling, learned only by
## reading a `search` row's kind. The natural guess failing SILENTLY is the shape gh#6 was
## filed over.
##
## The first candidate the name ACTUALLY resolves to wins, so the compound reading still leads
## and the alias cannot smuggle in a kind the name is not — `_chosen_kind` falls back to the
## first candidate, which then fails its own membership test and returns None.
_KIND_ALIASES: dict[str, tuple[str, ...]] = {
    MACRO_KIND: ("macro",),
    "struct": ("class",),
    "union": ("class",),
    "interface": ("class",),
    "enum": ("class", "enumeration"),
    # A `memberdef` row with `kind='enumvalue'` — one VALUE of an enum. Its subject is the
    # enum that declares it, which `_enum_subject` resolves and reports through
    # `matched_enumerator`; the alias is what makes a `search` row's kind round-trip, which
    # is the promise `search`'s own description makes about that column.
    "enumvalue": ("enumeration",),
    CONFIG_SYMBOL_KIND: ("config",),
}

## Search kinds that name no subject at all, with what to do instead. These are NOT aliasable —
## there is no typedef subject to build — so the honest fix is a refusal that names the route
## rather than a mapping that pretends.
##
## `enumeration` WAS HERE AND IS NOT ANY MORE (gh#6). The refusal was accurate when written and
## became false when the subject was built; a vocabulary that says a kind is unbuildable, kept
## beside a builder for it, refuses the thing it can now answer.
##
## `file` WAS HERE AND IS NOT ANY MORE, for exactly the same reason one release later (C1 of the
## 1.1.0 acceptance review). Its refusal named `search(corpus='prose')`, and that route was real
## but wrong-shaped: a token conjunction, ranking a file hit against member and markdown hits,
## reached by guessing words that appear in the prose the caller is trying to read. MEASURED: 48
## of 237 missed `dossier` subjects were file paths, and five graded clusters carrying 31 weight
## lost marks that are file-level claims. The lesson the `enumeration` entry above records is
## that a refusal ages into a lie; this one aged into a lie that was also being measured.
##
## SAYING "unknown kind" AND STOPPING IS WHAT COST THE ROUND TRIP. A refusal that names the
## alternative costs the same message and ends the search.
##
## `typedef` WAS HERE AND IS NOT ANY MORE (1.3.0), the third time this list shrank: a TypeScript
## type alias is a typedef row, and "the `search` row already carries all the index holds" was
## false for every one of them — a search row has no type and no line.
_KIND_NO_SUBJECT: dict[str, str] = {}


## @brief The chosen subject kind, validated against what the name actually resolves to.
## @param kinds Every kind the name resolves to.
## @param wanted The caller's explicit kind, or None to take the best-first pick.
## @return The kind to build, or None when the name resolves to nothing usable.
## @version 3
## @utility
def _chosen_kind(kinds: tuple[str, ...], wanted: str | None) -> str | None:
    """AN EXPLICIT KIND IS A FILTER, NOT AN OVERRIDE. Asking for `kind='variable'` on a
    name that is only a function returns nothing, rather than the function relabelled —
    a caller that disambiguated deliberately must not be handed the thing it ruled out.

    A SEARCH ROW'S `kind` IS ACCEPTED HERE (gh#404), because `search`'s description promises it
    is: "READ `kind` ON EVERY ROW: it is what you pass back". `_KIND_ALIASES` makes that promise
    true for the five kinds that name a subject, and `_KIND_NO_SUBJECT` makes the refusal useful
    for the three that do not. The alias is applied BEFORE the filter, so aliasing cannot smuggle
    in a kind the name does not actually resolve to.

    @brief Select which resolved kind to build.
    @return The kind, or None.
    @version 3
    """
    if wanted is None:
        return kinds[0] if kinds else None
    ## THE FIRST CANDIDATE THE NAME IS, else the first candidate — which then fails the
    ## membership test below and returns None, preserving "a kind is a filter, not an override".
    candidates = _KIND_ALIASES.get(wanted, (wanted,))
    wanted = next((c for c in candidates if c in kinds), candidates[0])
    if wanted in _KIND_NO_SUBJECT:
        raise ValueError(
            f"Subject kind {wanted!r} names no dossier subject: {_KIND_NO_SUBJECT[wanted]}."
        )
    if wanted not in SUBJECT_KINDS:
        raise ValueError(
            f"Unknown subject kind {wanted!r}. Known kinds: {', '.join(SUBJECT_KINDS)}."
        )
    return wanted if wanted in kinds else None


## Python's enum bases, as doxygen spells the base compound of a class that subclasses one.
## A generated ctypes mirror derives from `enum::IntEnum`; so does a hand-written enum. That
## is deliberate — the rule below is about what the SYMBOL is, not where it came from.
_PY_ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum", "IntFlag", "Flag", "ReprEnum"})


## @brief True when a compound's immediate bases are all Python enum bases.
## @param conn Open connection.
## @param rowid A `compounddef` rowid.
## @return True when the compound has at least one base and every one is an enum base.
## @version 1
## @utility
def _derives_from_py_enum(conn: sqlite3.Connection, rowid: int) -> bool:
    """@brief Read one compound's bases and test them against `_PY_ENUM_BASES`.
    @return True when it subclasses a Python enum.
    @version 1
    """
    rows = conn.execute(
        "SELECT b.name FROM compoundref r JOIN compounddef b ON b.rowid = r.base_rowid "
        "WHERE r.derived_rowid = ?",
        (rowid,),
    ).fetchall()
    bases = [str(name).split("::")[-1].split(".")[-1] for (name,) in rows if name]
    return bool(bases) and all(base in _PY_ENUM_BASES for base in bases)


## @brief True when every class-side match for a name is a Python enum subclass.
## @param conn Open connection.
## @param name The bare name being resolved.
## @return True when there is at least one class-kind match and all of them subclass an enum.
## @version 1
## @utility
def _class_side_is_only_enum_mirrors(conn: sqlite3.Connection, name: str) -> bool:
    """MATCHES WHAT `_is_compound` MATCHED, exact-or-qualified-tail, so the set tested here
    is the set that made `class` resolve in the first place. A different match rule would
    let the tie-break fire on compounds the classifier never saw.

    EVERY match, not any: one hand-written class sharing the name is enough to keep the
    class reading, because then the name really does denote a class somebody wrote.

    @brief Test the whole class-side candidate set.
    @return True when the class reading is nothing but enum mirrors.
    @version 1
    """
    if not (table_exists(conn, "compounddef") and table_exists(conn, "compoundref")):
        return False
    placeholders = ",".join("?" * len(CLASS_KINDS))
    rows = conn.execute(
        f"SELECT rowid FROM compounddef WHERE kind IN ({placeholders}) "  # noqa: S608
        "AND (name = ? OR name LIKE '%::' || ?)",
        (*CLASS_KINDS, name, name),
    ).fetchall()
    return bool(rows) and all(_derives_from_py_enum(conn, rowid) for (rowid,) in rows)


## @brief Resolution order with a Python enum mirror ranked below the enum it mirrors.
## @param db Path, str or open connection to a built index.
## @param name The name being resolved.
## @param kinds The kinds the name resolves to, in `SUBJECT_KINDS` order.
## @return The same kinds, with `enumeration` moved directly above `class` when it applies.
## @version 1
## @utility
def _rank_enum_over_mirror(db: DbSource, name: str, kinds: tuple[str, ...]) -> tuple[str, ...]:
    """gh#29. `dossier("AgentState")` returned the generated ctypes `IntEnum` in
    `python/src/entropic/_bindings.py` and not the C++ `enum class` in
    `include/entropic/core/engine_types.h` — the derivative of the two, on a codebase whose
    architecture rule makes the C one authoritative.

    NOT THE RULE THAT WAS ASKED FOR, and the measurement is why. The request was to
    deprioritise the generated FILE, the way `SYNTHETIC_PATH` deprioritises `std::`
    compounds. Over the three indexed targets — 2,174 class-kind compounds, 308 enum names —
    the collision occurs TWICE and only one is a mirror; `_bindings.py` holds 15 compounds,
    so ranking by that file would re-rank 15 resolutions to correct 1, and the marker that
    identifies it also matches a hand-written `__init__.py` in the same package. That is the
    `macro_collision` objection exactly: the available structural rule fires on legitimate
    cases too.

    SO THE TRIGGER IS INHERITANCE, WHICH THE INDEX ALREADY HOLDS. `compoundref` says the
    mirror subclasses `enum::IntEnum`; all 8 of entropic's mirrors do and nothing else in any
    of the three indexes subclasses an enum base. It is a statement about the symbol, not a
    guess about its file, and it fires on exactly the one name measured.

    IT MUST STAY CONDITIONAL ON THE COLLISION. A plain `class Color(Enum)` produces no
    `memberdef kind='enumeration'` row, so the enumeration probe never fires for it — and
    declining its class reading outright would resolve `dossier("Color")` to NOTHING on
    every Python-only repository. A name only loses the class reading when a real enumeration
    reading is there to take it.

    ONLY `class` IS OUTRANKED. `enumeration` moves directly above it rather than to the
    front, so a name that is also a function or a lock keeps that reading first — this
    settles one ambiguity and must not silently settle the others.

    @brief Rank a real enumeration above a Python class that merely mirrors one.
    @return The reordered kinds.
    @version 1
    """
    if not ("class" in kinds and "enumeration" in kinds):
        return kinds
    with connect(db) as conn:
        if not _class_side_is_only_enum_mirrors(conn, name):
            return kinds
    order = [k for k in kinds if k != "enumeration"]
    at = order.index("class")
    return tuple(order[:at] + ["enumeration"] + order[at:])


## @brief The bounded traversal a depth>1 request asks for, when the subject has a seed.
## @param db Path, str or open connection to a built index.
## @param kind The resolved subject kind.
## @param name The subject name.
## @param depth Requested hop depth.
## @param direction 'forward' (downstream) or 'backward' (upstream).
## @param max_neighbors Fan-out cap at depth 1.
## @param qualified The caller's identity selector, or None for the name-scoped walk.
## @return The Chain, or None when depth is 1 or the subject has no traversal seed.
## v2 (1.4.0, W1): passes `qualified` to an identity-scoped walk.
## @version 2
## @utility
def _chain_for(
    db: DbSource,
    kind: str,
    name: str,
    depth: int,
    direction: str,
    max_neighbors: int,
    qualified: str | None = None,
) -> Chain | None:
    """REUSES `chain_trace` RATHER THAN WALKING AGAIN. Its fan-out taper, its cycle
    handling and its non-fuzzy-edges-only rule are the bounds that keep a depth-3 walk
    from returning a hub's whole component, and a second traversal here would be a
    second set of bounds to get wrong.

    ONLY A FUNCTION HAS A SEED. `chain_trace` starts from a function name and follows
    call and shared-key edges; a lock, a requirement and a config symbol are not
    endpoints of those edges, so there is nothing to walk from. Returning None is the
    honest answer and the MCP layer discloses it — a depth argument that silently did
    nothing would be worse than one that refused.

    @brief Traverse from the subject when it has a traversal seed.
    @return Chain or None.
    @version 1
    """
    if depth <= 1 or kind != "function":
        return None
    ## THE SELECTOR REACHES THE WALK (1.4.0, W1): with it the chain follows this identity's
    ## edges, not its namesakes'.
    return chain_trace(
        db,
        name,
        direction=direction,
        max_depth=depth,
        max_neighbors=max_neighbors,
        qualified=qualified,
    )


## @brief The full subject dossier for a name of ANY indexed kind.
## @param db Path, str or open connection to a built index.
## @param subject The name to describe.
## @param kind Restrict to one subject kind, or None to take the best-first resolution.
## @param qualified Optional identity selector: a function's `candidates.qualified`, or a variable's site `signature`.
## @param repo_root Working tree the index was built from; omit to skip every panel that reads bytes.
## @param max_body_lines Cap on the function body excerpt.
## @param depth Hops to traverse; 1 is adjacency only, up to MAX_SUBJECT_DEPTH.
## @param direction Traversal direction when depth > 1.
## @param max_neighbors Fan-out cap for the traversal.
## @return The SubjectDossier, or None when the index holds no subject of that name.
## v3 (C7): a qualified spelling that resolves to nothing as given is re-read as
## (bare tail, selector), because 93.6% of measured misses were spellings clew had served.
## v4: a SIGNATURE passed as `qualified` is recovered to the qualified name it contains — all
## twelve selectors the 1.1.0 agents passed were signatures, and all twelve resolved to nothing.
## v5 (1.4.0, W1): `qualified` also scopes the depth>1 walk.
## v6 (2.0.0, T6): the qualified re-read also runs when the spelling resolved only to kinds
## that are not a function, so a thread row named `Class::entry` no longer shadows the function.
## @version 6
## @req REQ-DDB-QUERY-004
## @req REQ-DDB-QUERY-009
## @req REQ-DDB-QUERY-010
def dossier(
    db: DbSource,
    subject: str,
    kind: str | None = None,
    qualified: str | None = None,
    repo_root: Path | str | None = None,
    max_body_lines: int = DEFAULT_BODY_LINES,
    depth: int = 1,
    direction: str = "forward",
    max_neighbors: int = 8,
) -> SubjectDossier | None:
    """ONE SUBJECT, ONE POPULATED SECTION, AND THE OTHER KINDS NAMED. See
    `SubjectDossier` for why absence rather than an empty field carries "does not apply".

    THE FUNCTION PATH IS THE OLD PATH, byte for byte: `_dossier_conn` is called with the
    same arguments the function-only `dossier` passed it, so nothing about the common
    case changes except that it now travels inside an envelope that says what kind of
    thing it described.

    `depth` IS REFUSED ABOVE `MAX_SUBJECT_DEPTH` rather than clamped, for the reason
    every cap on this surface refuses: a clamped depth answers three hops to a request
    for eight and reports no difference, which is the silent-degradation failure the
    `_limited` disclosures exist to convert into a measurement.

    @brief Describe one subject of any kind, with its adjacency.
    @return SubjectDossier or None.
    @version 6
    """
    if depth < 1 or depth > MAX_SUBJECT_DEPTH:
        raise ValueError(
            f"depth must be between 1 and {MAX_SUBJECT_DEPTH}; {depth} was requested. "
            "Depth 1 is the subject and its immediate adjacency; deeper walks are "
            "bounded because an unbounded one on a hub symbol returns its whole "
            "component."
        )
    ## A SIGNATURE PASSED AS THE SELECTOR is what every 1.1.0 agent passed, because the served
    ## text said to. Recovered before resolution so the rest of this function sees the selector
    ## it would have seen from a correct caller; `""` leaves it untouched.
    if qualified:
        with connect(db) as conn:
            if not identity_rowids(conn, subject, qualified):
                recovered = _selector_from_signature(subject, qualified)
                qualified = recovered or (None if "(" in qualified else qualified)
    kinds = _rank_enum_over_mirror(db, subject, resolve_subject(db, subject))
    ## C7: a QUALIFIED spelling is one clew serves and used to refuse. Re-read only when the
    ## caller supplied no selector of its own — a caller that passed `qualified=` has
    ## disambiguated deliberately and must not have its subject reinterpreted underneath it.
    if qualified is None:
        subject, qualified, kinds = _qualified_reread(db, subject, kinds, kind)
    chosen = _chosen_kind(kinds, kind)
    if chosen is None:
        return None
    with connect(db) as conn:
        section = _BUILDERS[chosen](
            _BuildContext(conn, db, subject, qualified, repo_root, max_body_lines)
        )
    ## A builder that came back empty after its probe fired is NOT a resolved subject.
    ## The probe and the builder can legitimately disagree — a compound whose ranked
    ## lookup rejected every match, a lock row whose sections were all excluded — and
    ## returning an envelope naming a kind with nothing under it would claim a
    ## description that was never produced.
    if next(iter(section.values())) is None:
        return None
    return SubjectDossier(
        subject=subject,
        kind=chosen,
        also=tuple(k for k in kinds if k != chosen),
        chain=_chain_for(db, chosen, subject, depth, direction, max_neighbors, qualified),
        **section,
    )


## @brief Re-read a qualified spelling as (bare tail, selector) when that finds the function.
## @param db Index.
## @param subject The subject as given.
## @param kinds What it resolved to as given.
## @param kind The caller's kind filter, or None.
## @return (subject, qualified, kinds): the re-read triple, or the input unchanged.
## @version 1
## @req REQ-DDB-QUERY-004
## @utility
def _qualified_reread(
    db: DbSource, subject: str, kinds: tuple[str, ...], kind: str | None
) -> tuple[str, str | None, tuple[str, ...]]:
    """TWO CASES, ONE TRANSFORMATION (C7, then T6).

    NOTHING RESOLVED (C7): the qualified spelling is re-read as bare tail plus selector.

    SOMETHING RESOLVED, BUT NOT A FUNCTION (T6, entropic F3): a `threads` row is NAMED by the
    qualified entry (`HealthMonitor::monitor_loop`), so that string resolved as a thread and the
    re-read never ran. The dossier was a 371-byte stub with no body and no `also`, while the
    function the thread runs, whose body and callers a reader came for, sat one re-read away.
    When the re-read finds a function, the function is the subject and the kinds the spelling
    matched as given are kept, after it, so `also` names them.

    NOT WHEN THE CALLER ASKED FOR ANOTHER KIND: `kind='thread'` with the qualified spelling must
    still reach the thread, which the original subject, not the tail, names.

    @brief Apply the qualified re-read.
    @return The triple.
    """
    settled = bool(kinds) and ("function" in kinds or kind not in (None, "function"))
    split = None if settled else _split_qualified(db, subject)
    reread = None
    if split is not None:
        tail_kinds = _rank_enum_over_mirror(db, split[0], resolve_subject(db, split[0]))
        if not kinds or "function" in tail_kinds:
            merged = tail_kinds + tuple(k for k in kinds if k not in tail_kinds)
            reread = (split[0], split[1], merged)
    return reread or (subject, None, kinds)


## @brief Recover the qualified name from a SIGNATURE passed as the selector.
## @param subject The bare subject the caller passed.
## @param selector The `qualified` value, which may be a full signature.
## @return The qualified name, or "" when nothing better than the bare name can be recovered.
## @version 1
## @req REQ-DDB-QUERY-010
## @utility
def _selector_from_signature(subject: str, selector: str) -> str:
    """EVERY `qualified` VALUE THE 1.1.0 AGENTS PASSED WAS A SIGNATURE — twelve distinct pairs
    across the frozen grid, all carrying a return type, every one resolving to nothing. They were
    obeying the served text, which then read *"The exact signature from a previous reply's
    `candidates`."* 655952c corrected that sentence; this accepts the string the surface spent a
    release advertising, because the wasted calls are already measured and the correction cannot
    reach a model that learned the old wording.

    THE ARGUMENT LIST IS STRIPPED FIRST, and that order is the whole implementation.
    `qualified_name_of` already scans tokens from the right for one whose tail is `name` at a
    `::` or `.` boundary — but an argument list contains spaces and colons, so it returns the bare
    name when one is present. Cutting at the first `(` leaves `<return type> <qualified name>`,
    which is the shape that function was written for. Trailing `const` / `override` / `noexcept`
    fall away with the parenthesis.

    REUSING THAT FUNCTION RATHER THAN PARSING A SIGNATURE HERE is deliberate: it is the rule the
    selector compares against, so a value recovered by it can only ever be a value the selector
    then accepts. Deriving advice from one rule and acceptance from another is how the served
    text came to advertise `signature` in the first place.

    EMPTY WHEN NOTHING IS RECOVERED, including when the result is just the bare subject — a free
    function has no qualification, so the honest outcome is to drop the selector rather than to
    pass the subject back as its own identity.

    @brief Extract a usable selector from a signature.
    @return The qualified name, or "".
    @version 1
    """
    head = selector.split("(", 1)[0].strip()
    if not head:
        return ""
    recovered = qualified_name_of(subject, head)
    return recovered if recovered and recovered != subject else ""


## @brief Re-read a subject that resolved to nothing as a QUALIFIED spelling.
## @param db Path, str or open connection to a built index.
## @param subject The subject as the caller passed it.
## @return (bare tail, the qualified spelling) when the split resolves, else None.
## @version 1
## @req REQ-DDB-QUERY-010
## @utility
def _split_qualified(db: DbSource, subject: str) -> tuple[str, str] | None:
    """clew SERVED THE SPELLING AND THEN REFUSED IT (C7).

    MEASURED by replaying all 48 frozen `index_only` transcripts from the 1.1.0 grid: of 157
    `dossier` subjects that came back `found: false`, **147 — 93.6% — were strings clew itself had
    put in front of the model in an earlier reply.** 75 were file paths (C1), 33 were qualified
    C++ names (this), and 49 were bare names with no row at all.

    The 33 sit in entropic Q1, Q3 and Q4 — three of the six worst clusters. The source is exact:
    `search(corpus="threads")` serves `{"name": "HealthMonitor::monitor_loop", "entry":
    "monitor_loop"}` and the tool's prose says a row's name is what goes back to `dossier`. The
    model obeyed, three cells of three, and spent two of six calls on refusals. Making the row's
    `name` bare is not available — `UNIQUE(name, entry, kind)` is what stops four distinct threads
    collapsing into one row — so this side gives.

    THE REWRITE IS NOT NEW JUDGEMENT. `recovery._hint_from` already tells the caller, in words, to
    pass `subject="<tail>", qualified="<whole>"`. This repo therefore already holds the
    transformation correct and was charging a round trip to have the model type it.

    LAST RESORT, AND THAT IS THE WHOLE SAFETY ARGUMENT. It runs only after `resolve_subject` has
    returned nothing for the string as given, so no subject that resolves today can change
    meaning — a file path still resolves as a file (C1), and a dotted name the index holds whole
    still wins. It also cannot invent a hit: `identity_rowids` must select at least one row for
    the ORIGINAL spelling as the qualified selector, so `Nonexistent::monitor_loop` stays a miss
    even though its tail is indexed.

    @brief Resolve a qualified spelling to (bare, selector).
    @return The pair, or None.
    @version 1
    """
    tail = bare_tail(subject)
    if tail == subject or not tail:
        return None
    with connect(db) as conn:
        ## THE EXACT SPELLING FIRST, which is the cheap case and the one `candidates[i].qualified`
        ## produces: the caller copied the selector verbatim and merely put it in the wrong slot.
        if identity_rowids(conn, tail, subject):
            return tail, subject
        matches = _qualified_suffix_matches(conn, tail, subject)
    ## EXACTLY ONE, OR NOTHING. A partial qualification matching two identities names neither, and
    ## answering it would be the arbitrary pick reported as the answer that `also` exists to
    ## prevent. The recovery hint remains the right reply for an ambiguous one.
    return (tail, matches[0]) if len(matches) == 1 else None


## @brief Indexed qualified names ending in a partially qualified spelling, at a separator.
## @param conn Open connection.
## @param tail The bare member name.
## @param subject The partially qualified spelling the caller passed.
## @return Every indexed qualified name the spelling identifies; usually zero or one.
## @version 1
## @utility
def _qualified_suffix_matches(conn: sqlite3.Connection, tail: str, subject: str) -> list[str]:
    """A SUFFIX MATCH, BECAUSE TWO QUALIFIED SPELLINGS ARE IN CIRCULATION AND ONLY ONE WAS
    ACCEPTED. Found by replaying C7's first version against the live entropic index, where it
    resolved 3 of the 12 measured misses:

        qualified_name_of  ->  entropic::HealthMonitor::monitor_loop   (what the index holds)
        threads[].name     ->  HealthMonitor::monitor_loop             (what clew SERVES)

    Nine of those twelve omitted the namespace. That is the spelling the thread corpus hands a
    reader and the spelling a reader writes unprompted, so accepting only the fully-qualified form
    fixes the minority of a defect whose majority is the form clew itself prints.

    ALIGNED TO A SEPARATOR, never a bare string suffix. `Monitor::monitor_loop` is a plain-string
    suffix of `entropic::HealthMonitor::monitor_loop` because `HealthMonitor` ends in `Monitor`,
    and resolving it would describe `HealthMonitor` under a class name this index does not hold —
    the confidently-wrong-symbol failure in its most literal form.

    DERIVED FROM `qualified_name_of`, the same function the `qualified` selector compares against,
    so this can only ever name a form the selector then accepts. Narrowed in SQL by the bare tail
    first: that column is indexed and the candidate set is the handful of rows sharing one member
    name, not the whole table.

    @brief Match a partial qualification against indexed identities.
    @return The qualified names it identifies.
    @version 1
    """
    if not table_exists(conn, "memberdef"):
        return []
    rows = conn.execute(
        "SELECT DISTINCT name, COALESCE(definition, name) FROM memberdef WHERE name = ?", (tail,)
    ).fetchall()
    out: list[str] = []
    for row_name, definition in rows:
        full = qualified_name_of(str(row_name), str(definition))
        if full == subject or not full.endswith(subject):
            if full == subject and full not in out:
                out.append(full)
            continue
        ## The character before the match must be the end of a separator, so the boundary falls
        ## between identifiers rather than inside one.
        boundary = full[: len(full) - len(subject)]
        if boundary.endswith(("::", ".")) and full not in out:
            out.append(full)
    return out


## @brief Subject dossiers for several names over ONE connection.
## @param db Path, str or open connection to a built index.
## @param subjects The names to describe, in the order the caller asked for them.
## @param kind Restrict every subject to one kind, or None for best-first resolution.
## @param repo_root Working tree the index was built from; omit to skip the byte-reading panels.
## @param max_body_lines Cap on each function body excerpt.
## @param depth Hops to traverse; 1 is adjacency only.
## @return One entry per requested name, positionally aligned, None where a name resolves to nothing.
## @version 1
## @req REQ-DDB-QUERY-004
def dossiers(
    db: DbSource,
    subjects: list[str],
    kind: str | None = None,
    repo_root: Path | str | None = None,
    max_body_lines: int = DEFAULT_BODY_LINES,
    depth: int = 1,
) -> list[SubjectDossier | None]:
    """ONE CONNECTION, N SUBJECTS, and the sharing is free rather than engineered:
    `connect` yields a caller-supplied `Connection` as-is, so passing the open connection
    down as `db` makes every nested `connect` inside `dossier` a no-op. Five
    subjects used to mean five sqlite opens and five sets of `table_exists` probes
    against the same file.

    POSITIONAL, INCLUDING THE MISSES, for the same reason `dossiers` is: a dropped miss
    silently re-labels every answer after it.

    NO `qualified`, for the same reason `dossiers` refuses it: one identity selector
    cannot say which of five names it disambiguates.

    @brief Describe several subjects of any kind in one pass.
    @return One SubjectDossier-or-None per requested name, in request order.
    @version 1
    """
    with connect(db) as conn:
        return [
            dossier(
                conn,
                name,
                kind=kind,
                repo_root=repo_root,
                max_body_lines=max_body_lines,
                depth=depth,
            )
            for name in subjects
        ]


## @brief The single thread row a name names, or None.
## @param conn Open connection.
## @param name Thread name.
## @return The Thread, or None when the roster holds no row of that name.
## @version 1
## @utility
def _thread_subject(conn: sqlite3.Connection, name: str) -> Thread | None:
    """Filters the roster rather than querying `threads` directly, so a thread subject
    carries the same `member_count`, origin tag and spawn site the roster reports. A
    second query would be a second definition of what a thread row IS.

    @brief Pick one thread out of the roster by name.
    @return Thread or None.
    @version 1
    """
    return next((t for t in thread_roster(conn).threads if t.name == name), None)


## @brief The configuration space, narrowed to one declared symbol's gates.
## @param conn Open connection.
## @param name CONFIG symbol name.
## @return The KconfigSpace, or None when the symbol is neither declared nor gated on.
## @version 2
## @utility
def _config_subject(conn: sqlite3.Connection, name: str) -> KconfigSpace | None:
    """Returns the WHOLE envelope, gates narrowed to this symbol, because
    `KconfigSpace`'s `found`/`source`/`error` fields are what separate "this repo has no
    Kconfig" from "its Kconfig would not parse" — and stripping them to return a bare
    symbol row would collapse exactly the three-way distinction that type exists to keep.

    ACCEPTS A GATE-ONLY SYMBOL (gh#390), matching `_is_config`. Requiring a declaration
    here would make the two disagree: the probe would classify the subject as `config` and
    the builder would then hand back None, which presents to a caller as "this kind exists
    but I have nothing" — the same confident emptiness the widened harvest exists to end.

    @brief Build the config subject for one declared or gated-on symbol.
    @return KconfigSpace or None.
    @version 2
    """
    space = kconfig_space(conn, name)
    if any(s.name == name for s in space.symbols):
        return space
    return space if space.gates else None


## @brief The macro dossier for a name, built from its definition sites.
## @param conn Open connection.
## @param name Bare macro name.
## @return The macro Dossier, or None when the name defines no macro.
##
## v3: a macro subject now carries `config_defaults` — where the macro is set or left
## commented out, shipped header first. `macros` is doxygen's ACTIVE definitions, so a
## commented-out shipped default could never appear there; the reply named a TFM profile
## header and omitted the shipped config, reading as enabled when the default is off.
## @version 3
## @utility
def _macro_subject(conn: sqlite3.Connection, name: str) -> Dossier | None:
    """THE EMPTY-LIST COUPLING MADE EXPLICIT (gh#404). `_macro_dossier` indexes `macros[0]`
    unguarded, and today it cannot be reached with an empty list because `_is_macro` gated the
    kind — a coupling that holds by luck of ordering rather than by construction. Returning None
    here instead is what lets `dossier`'s existing "section is None" branch report a clean
    miss, the same way every other builder does.

    NO `qualified` ARGUMENT, because a `#define` has no qualified spelling to disambiguate: the
    preprocessor has one flat namespace. A caller passing `qualified` with `kind='macro'` is
    already refused upstream.

    @brief Build the macro subject's dossier.
    @return The Dossier, or None.
    @version 2
    """
    macros = macro_definitions_conn(conn, name)
    if not macros:
        return None
    ## READ ON THE MACRO PATH ONLY, one indexed lookup once the subject is known to be a macro.
    ## `macros` above carries doxygen's ACTIVE definitions; a commented-out shipped default is
    ## not a definition and lives only in `config_defaults`, which is why the reply used to name
    ## a profile header and omit the shipped config entirely.
    return _macro_dossier(macros, config_defaults_conn(conn, name))


## One builder per subject kind, returning the KWARG that populates its section.
##
## A MAPPING, not a chain of branches, for the same reason `_PROBES` is: the kind list
## lives once in `SUBJECT_KINDS` and a kind with no builder fails the parity test instead
## of falling through to whatever the last branch happened to be.
##
## `macro` USED TO SHARE THE FUNCTION BUILDER and that was the bug (gh#404). The old comment
## justified it by saying `_dossier_conn` "already resolves a macro-only name to `_macro_dossier`",
## which is true and which quietly names its own exception: MACRO-ONLY. `dossier.py`'s guard is
## `if not cands`, so a name that is ALSO a function never reaches the macro path however
## explicitly the caller asked for one.
##
## MEASURED: `MBEDTLS_PRIVATE` has 473 `kind='function'` memberdef rows — doxygen writes one per
## struct field wrapped in the macro — and NONE has `file_id = bodyfile_id`, so
## `function_candidates`' `ORDER BY has_body DESC, rowid` degenerates to lowest rowid and returns
## `include/mbedtls/aes.h` with `bodystart NULL`. A caller that asked for `kind='macro'` got a
## struct FIELD, under an envelope labelled `subject_kind: macro`, and went and read the file.
##
## THE FILTER WAS NEVER BROKEN — `_chosen_kind` correctly returns `"macro"` — the BUILDER threw the
## answer away. So the fix is here and only here. It deliberately does NOT touch `dossier.py`'s
## guard: that would change what a BARE name resolves to and break the collision tests this repo
## pinned when it withdrew exactly that re-ranking (a note, not a demotion, is the standing
## disposition for the bare case).
_BUILDERS = {
    "function": lambda ctx: {"function": _dossier_conn(*ctx.function_args)},
    "macro": lambda ctx: {"function": _macro_subject(ctx.conn, ctx.subject)},
    "variable": lambda ctx: {
        "variable": _variable_subject(ctx.conn, ctx.subject, ctx.repo_root, qualified=ctx.qualified)
    },
    ## A TYPEDEF IS READ AS A VARIABLE IS: its type and each declaration statement. Measured on
    ## mattermost-mobile, `dossier("SearchRef")` was a definitive negative for a 1,341-strong
    ## kind of TypeScript definition; C typedefs had only a bare search row.
    "typedef": lambda ctx: {
        "variable": _variable_subject(
            ctx.conn, ctx.subject, ctx.repo_root, "typedef", ctx.qualified
        )
    },
    "class": lambda ctx: {"compound": lookup_class(ctx.conn, ctx.subject, ctx.repo_root)},
    "requirement": lambda ctx: {"requirement": req_trace(ctx.conn, ctx.subject)},
    "lock": lambda ctx: {"lock": _lock_subject(ctx.db, ctx.subject)},
    "thread": lambda ctx: {"thread": _thread_subject(ctx.conn, ctx.subject)},
    "config": lambda ctx: {"config": _config_subject(ctx.conn, ctx.subject)},
    "enumeration": lambda ctx: {
        "enumeration": _enum_subject(ctx.conn, ctx.subject, ctx.repo_root, ctx.max_body_lines)
    },
    "file": lambda ctx: {"file": file_subject(ctx.conn, ctx.subject)},
}


## @brief What every section builder needs, so the builders share one signature.
## @version 1
@dataclass(frozen=True)
class _BuildContext:
    """A RECORD RATHER THAN SEVEN POSITIONAL ARGUMENTS, because the builders are a
    mapping and a mapping's values must be callable the same way. Without it each kind
    would need its own adapter, which is the per-kind wrapper layer that
    `_memberdef_corpora` was written to delete one module over.

    @brief The arguments a section builder is called with.
    @version 1
    """

    conn: sqlite3.Connection
    db: DbSource
    subject: str
    qualified: str | None
    repo_root: Path | str | None
    max_body_lines: int

    ## @brief The positional arguments `_dossier_conn` takes, unchanged.
    ## @return The tuple to splat into `_dossier_conn`.
    ## @version 1
    ## @utility
    @property
    def function_args(self) -> tuple:
        """Spelled out here so the function path's call is VERBATIM what the
        function-only `dossier` passed — the one thing this refactor must not change.

        @brief The function builder's argument tuple.
        @return Arguments for `_dossier_conn`.
        @version 1
        """
        return (self.conn, self.subject, self.qualified, self.repo_root, self.max_body_lines)
