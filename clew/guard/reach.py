# SPDX-License-Identifier: MIT
"""What a change reaches beyond its own tags: covering tests, and requirements through callers.

2.1, clew#74 items 2-4 (entropic, v2.14.6). `impact.json` named a changed function's own `@req`
tags and stopped. A consumer selecting tests from it needs the tests covering each requirement,
and a fix made entirely in `@utility` helpers named no requirement at all.

- COVERING TESTS are read from the test tree with no index: Catch2 cases by title
  (`clew.catch2`) and test functions carrying `@req`, by the gate's own parser.
- THE CALLER WALK uses the repository's existing index (`clew.indexlocate.find_index`), up its
  non-fuzzy `call_edges` at most `VIA_DEPTH` calls, stopping at the first `@req` function on each
  path. With no index nothing is walked, and the change is reported unmapped with that reason.

@brief Covering tests and caller reach for the impact report.
@version 1
"""

from __future__ import annotations

from .._common import ro_uri

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..catch2 import CASE_MACROS, cases_in, named_reqs
from ..testscope import TEST_PATH_FACTS, is_test_path

logger = logging.getLogger(__name__)

## How many calls up the walk goes from a changed function to a `@req` function.
VIA_DEPTH = 3
## Unmapped reasons, as the report states them.
NO_INDEX = "no index to walk callers"
NO_CALLER = f"no @req caller within {VIA_DEPTH} calls"
## Test code implements no requirement, so it is not walked (found running entropic's v2.14.6).
TEST_CODE = "test code"
## A destructor runs at scope exit or with its owner: no call edge names it (clew#79, owner Q/A
## 2026-11-29), so "no @req caller" would send a reviewer looking for an edge that cannot exist.
DESTROYED_IMPLICITLY = "destroyed implicitly (scope or owner)"
## How far doxygen's line for a Catch2 case macro may sit from the macro's own line.
_CASE_SLACK = 3
## The languages whose test files hold Catch2 cases.
_CATCH2_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh")


## @brief One covering test.
#  @version 1.0
#  @utility
@dataclass(frozen=True)
class TestRef:
    __test__ = False  # not a pytest class
    name: str
    file: str


## @brief The tests covering each requirement, read from the test tree.
#  @version 1.0
#  @req REQ-DDB-GUARD-010
#  @param repo_root The repository.
#  @param req_ids The requirements the report names.
#  @param catalog The catalog's ids; a Catch2 tag counts only when it is one.
#  @param files Repo-relative candidate files, or None for every tracked file.
#  @param config The guard configuration (`test_paths`, and the parser's languages).
#  @return {req_id: [TestRef]}, each list in file then line order.
def covering_tests(
    repo_root: Path,
    req_ids: set[str],
    catalog: set[str],
    files: list[str] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, list[TestRef]]:
    config = config or {}
    patterns = tuple(config.get("test_paths") or TEST_PATH_FACTS)
    out: dict[str, list[TestRef]] = {}
    for rel in files if files is not None else _tracked(repo_root):
        if not is_test_path(rel, patterns):
            continue
        for req_id, ref in _file_tests(repo_root, rel, catalog, config):
            if req_id in req_ids and ref not in out.setdefault(req_id, []):
                out[req_id].append(ref)
    return out


## @brief The (requirement, test) pairs one test file declares.
#  @version 1.0
#  @utility
#  @return Pairs, Catch2 cases first.
def _file_tests(
    repo_root: Path, rel: str, catalog: set[str], config: dict[str, Any]
) -> list[tuple[str, TestRef]]:
    pairs: list[tuple[str, TestRef]] = []
    path = repo_root / rel
    if rel.lower().endswith(_CATCH2_SUFFIXES):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            logger.warning("impact: cannot read %s for its test cases: %s", rel, exc)
            lines = []
        for case in cases_in(lines):
            pairs += [(r, TestRef(name=case.title, file=rel)) for r in named_reqs(case, catalog)]
    from .config import parse_source_file

    for func in parse_source_file(str(path), config) or []:
        ## A Catch2 macro the parser reads as a function is the case above, already named.
        if func.name in CASE_MACROS or not func.doxygen:
            continue
        pairs += [(r, TestRef(name=func.name, file=rel)) for r in func.doxygen.tags.get("req", [])]
    return pairs


## @brief Every tracked file, repo-relative.
#  @version 1.0
#  @utility
#  @return Paths; empty when git cannot list them.
def _tracked(repo_root: Path) -> list[str]:
    from .git import run_git

    listed = run_git(["git", "-C", str(repo_root), "ls-files"])
    return [line for line in (listed or "").splitlines() if line]


## @brief The index-backed caller walk, and the covering tests the report attaches.
#  @version 1.0
class Reach:
    ## @brief Hold the index (or None) and, optionally, precomputed covering tests.
    #  @version 1.0
    #  @utility
    #  @param db The repository's index, or None when it has none.
    #  @param tests Covering tests by requirement, or None to read them when asked.
    #  @param repo_root The repository, for reading tests; None reads none.
    #  @param config The guard configuration.
    def __init__(
        self,
        db: Path | None,
        tests: dict[str, list[TestRef]] | None = None,
        repo_root: Path | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.db = db
        self.tests = tests
        self.repo_root = repo_root
        self.config = config or {}

    ## @brief The covering tests for these requirements.
    #  @version 1.0
    #  @req REQ-DDB-GUARD-010
    #  @param req_ids The requirements.
    #  @param catalog The catalog's ids.
    #  @return {req_id: [TestRef]}.
    def tests_for(self, req_ids: set[str], catalog: set[str]) -> dict[str, list[TestRef]]:
        if self.tests is None:
            self.tests = (
                covering_tests(self.repo_root, req_ids, catalog, config=self.config)
                if self.repo_root is not None
                else {}
            )
        return self.tests

    ## @brief Whether a changed file is test code, by the gate's test paths.
    #  @version 1.0
    #  @utility
    #  @param file_path The changed file.
    #  @return Bool.
    def is_test(self, file_path: str) -> bool:
        patterns = tuple(self.config.get("test_paths") or TEST_PATH_FACTS)
        return is_test_path(_relative(file_path), patterns)

    ## @brief The requirements a function without `@req` reaches through its callers.
    #  v1.1: rows matched by identity (clew#76)
    #  v1.2: read-only URI quoted (2.9, #93 I8)
    #  @version 1.2
    #  @req REQ-DDB-GUARD-010
    #  @param changed The changed function.
    #  @return [(req_id, caller chain ending at the `@req` function)], by requirement id.
    def via(self, changed: Any) -> list[tuple[str, list[str]]]:
        if self.db is None:
            return []
        conn = sqlite3.connect(ro_uri(self.db), uri=True)
        try:
            return _walk(conn, _rowids(conn, changed))
        finally:
            conn.close()

    ## @brief Why a function NOTHING in the repository calls has no caller (clew#80).
    #  v1.1: read-only URI quoted (2.9, #93 I8)
    #  @version 1.1
    #  @req REQ-DDB-GUARD-010
    #  @param changed The changed function.
    #  @return external.DECLARED_ELSEWHERE / PUBLIC_ENTRY, or None (it has a caller, is neither,
    #          or there is no index).
    def why_external(self, changed: Any) -> str | None:
        from .external import external_reason

        if self.db is None:
            return None
        conn = sqlite3.connect(ro_uri(self.db), uri=True)
        try:
            rowids = _same_function(conn, _rowids(conn, changed))
            if not rowids or _outside_callers(conn, rowids) or _overridden(conn, rowids):
                return None
            marks = ",".join("?" * len(rowids))
            prot = "COALESCE(m.prot, 0)" if _has_column(conn, "memberdef", "prot") else "0"
            rows = conn.execute(
                f"SELECT COALESCE(m.bodystart, 0), COALESCE(p.name, ''), COALESCE(m.line, 0), {prot} "
                f"FROM memberdef m LEFT JOIN path p ON p.rowid = m.file_id WHERE m.rowid IN ({marks})",
                rowids,
            ).fetchall()
        finally:
            conn.close()
        has_body = any(int(row[0]) > 0 for row in rows)
        ## PUBLIC ONLY (found vetting entropic): a private or protected method cannot be called
        ## from outside, whatever header declares it.
        public = all(int(row[3]) == 0 for row in rows)
        path, line = _declaration([row[:3] for row in rows], _relative(changed.file_path))
        return external_reason(has_body, (path, self._text(path)), line, self._api_globs(), public)

    ## @brief A repo-relative file's text, '' when it cannot be read.
    #  @version 1.0
    #  @utility
    #  @param path Repo-relative path.
    #  @return Text.
    def _text(self, path: str) -> str:
        if self.repo_root is None or not path:
            return ""
        try:
            return (self.repo_root / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    ## @brief The repository's declared public-API globs (`wiki.api`), cached.
    #  @version 1.0
    #  @utility
    #  @return Globs; empty without a repository or a declaration.
    def _api_globs(self) -> tuple[str, ...]:
        if not hasattr(self, "_api"):
            self._api: tuple[str, ...] = ()
            if self.repo_root is not None:
                from ..wiki.config import load_wiki_config

                self._api = tuple(load_wiki_config(self.repo_root)[0].api)
        return self._api

    ## @brief The requirements the changed function's own index row carries.
    #  @details The index holds a declaration and its definition as ONE row, so a header
    #  prototype without `@req` gets its definition's tags here (2.2, clew#76).
    #  v1.1: read-only URI quoted (2.9, #93 I8)
    #  @version 1.1
    #  @req REQ-DDB-GUARD-010
    #  @param changed The changed function.
    #  @return Requirement ids, sorted; empty with no index or no tagged row.
    def own_reqs(self, changed: Any) -> list[str]:
        if self.db is None:
            return []
        conn = sqlite3.connect(ro_uri(self.db), uri=True)
        try:
            rowids = _rowids(conn, changed)
            marks = ",".join("?" * len(rowids))
            rows = (
                conn.execute(
                    f"SELECT DISTINCT req_id FROM req_edges WHERE memberdef_rowid IN ({marks})",
                    rowids,
                ).fetchall()
                if rowids
                else []
            )
        finally:
            conn.close()
        return sorted(str(r) for (r,) in rows)

    ## @brief The tests that call a changed function, directly or through one test helper.
    #  @details clew#76 item 3 (entropic: `ThroughputTracker::reset`, called only by its unit
    #  test): such a test covers the function with or without a requirement tag. A Catch2 case is
    #  named by its title; a caller in test code that is not itself a test (a rig, a fixture
    #  helper) is looked through ONE hop to the tests calling it.
    #  v1.2: read-only URI quoted (2.9, #93 I8)
    #  @version 1.2
    #  @req REQ-DDB-GUARD-010
    #  @param changed The changed function.
    #  @return [TestRef], by file then name; empty with no index.
    def direct_tests(self, changed: Any) -> list[TestRef]:
        if self.db is None:
            return []
        conn = sqlite3.connect(ro_uri(self.db), uri=True)
        try:
            refs: set[TestRef] = set()
            for rowid in _rowids(conn, changed):
                for caller in self._test_callers(conn, rowid):
                    refs |= self._as_tests(conn, caller)
        finally:
            conn.close()
        return sorted(refs, key=lambda r: (r.file, r.name))

    ## @brief A row's non-fuzzy callers that live in test code.
    #  @version 1.0
    #  @utility
    #  @return [(rowid, name, line, file)].
    def _test_callers(
        self, conn: sqlite3.Connection, rowid: int
    ) -> list[tuple[int, str, int, str]]:
        rows = conn.execute(
            "SELECT DISTINCT m.rowid, m.name, COALESCE(m.line, 0), p.name FROM call_edges ce "
            "JOIN memberdef m ON m.rowid = ce.caller_rowid "
            "JOIN path p ON p.rowid = COALESCE(NULLIF(m.bodyfile_id, 0), m.file_id) "
            "WHERE ce.callee_rowid = ? AND ce.confidence != 'fuzzy'",
            (rowid,),
        ).fetchall()
        return [(int(r), str(n), int(ln), str(f)) for r, n, ln, f in rows if self.is_test(str(f))]

    ## @brief The tests a test-code caller stands for: itself if a test, else its own test callers.
    #  @version 1.0
    #  @utility
    #  @return TestRefs.
    def _as_tests(
        self, conn: sqlite3.Connection, caller: tuple[int, str, int, str]
    ) -> set[TestRef]:
        test = self._test_ref(caller)
        if test is not None:
            return {test}
        return {t for c in self._test_callers(conn, caller[0]) if (t := self._test_ref(c))}

    ## @brief A caller as a test: a Catch2 case by title, or a function named as a test.
    #  @version 1.0
    #  @utility
    #  @return TestRef, or None for a helper.
    def _test_ref(self, caller: tuple[int, str, int, str]) -> TestRef | None:
        _rowid, name, line, file = caller
        if name in CASE_MACROS:
            case = self._case(file, line)
            return TestRef(name=case.title if case else name, file=file)
        return TestRef(name=name, file=file) if name.lower().startswith("test") else None

    ## @brief The Catch2 case opening at a line of a test file.
    #  @version 1.0
    #  @utility
    #  @return The case, or None when the file cannot be read.
    def _case(self, file: str, line: int) -> Any:
        from ..catch2 import read_case

        if self.repo_root is None:
            return None
        try:
            lines = (
                (self.repo_root / file).read_text(encoding="utf-8", errors="replace").splitlines()
            )
        except OSError:
            return None
        ## DOXYGEN'S LINE FOR A CASE MACRO CAN BE OFF BY ONE OR TWO (measured on entropic: the
        ## blank or comment line above it, or the second line of a multi-line macro), so the
        ## nearest case opening within `_CASE_SLACK` lines is taken; none there, no title.
        near = [c for c in cases_in(lines) if abs(c.line - line) <= _CASE_SLACK]
        return read_case(lines, line) or min(near, key=lambda c: abs(c.line - line), default=None)


## @brief A changed file's path as the index names it.
#  @version 1.0
#  @utility
#  @return The repo-relative POSIX path.
def _relative(file_path: str) -> str:
    path = Path(file_path)
    if path.is_absolute():
        try:
            path = path.relative_to(Path.cwd())
        except ValueError:
            return path.as_posix()
    return path.as_posix().removeprefix("./")


## @brief Walk callers breadth-first to the nearest `@req` functions.
#  v1.1: starts from the matched rows (2.2, clew#76: by identity, either of a row's two files)
#  v1.2: also from every method a row overrides, and across shared-key edges (2.3, clew#76)
#  @version 1.2
#  @utility
#  @return [(req_id, chain)], the first (shortest) chain per requirement.
def _walk(conn: sqlite3.Connection, start: list[int]) -> list[tuple[str, list[str]]]:
    """AN OVERRIDE INHERITS ITS BASE'S CALLERS (clew#76 item 1): production code calls the base
    method, so the walk also starts at each method a changed row reimplements (and theirs), with
    the base named in the chain as `Scope::name`, so a dispatch link reads differently from a
    direct call. A base that itself carries `@req` is reached at once.

    @brief Breadth-first caller walk.
    @return Pairs.
    """
    tagged: dict[int, list[str]] = {}
    for rowid, req_id in conn.execute("SELECT memberdef_rowid, req_id FROM req_edges"):
        tagged.setdefault(int(rowid), []).append(str(req_id))
    frontier = _with_bases(conn, start)
    seen = {rowid for rowid, _ in frontier}
    found: dict[str, list[str]] = {}
    for rowid, chain in frontier:
        for req_id in tagged.get(rowid, []) if chain else []:
            found.setdefault(req_id, chain)
    shared = _has_table(conn, "shared_key_edges")
    for _ in range(VIA_DEPTH):
        frontier = _step(conn, frontier, seen, tagged, found, shared)
    return sorted(found.items())


## @brief The start rows, plus every method they override, transitively.
#  @version 1.0
#  @utility
#  @return [(rowid, chain)]: [] for a start row, [`Scope::name`] for a base method.
def _with_bases(conn: sqlite3.Connection, start: list[int]) -> list[tuple[int, list[str]]]:
    frontier: list[tuple[int, list[str]]] = [(rowid, []) for rowid in start]
    if not _has_table(conn, "reimplements"):
        return frontier
    seen, todo = set(start), list(start)
    while todo:
        rowid = todo.pop()
        for base, name, scope in conn.execute(
            "SELECT r.reimplemented_rowid, m.name, COALESCE(m.scope, '') FROM reimplements r "
            "JOIN memberdef m ON m.rowid = r.reimplemented_rowid WHERE r.memberdef_rowid = ?",
            (rowid,),
        ).fetchall():
            if base not in seen:
                seen.add(base)
                todo.append(base)
                frontier.append((int(base), [f"{scope}::{name}" if scope else str(name)]))
    return frontier


## @brief Whether a table exists in the index.
#  @version 1.0
#  @utility
#  @return Bool.
def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


## @brief One level of the walk: each frontier function's callers.
#  v1.1: a shared-key writer is a caller of its reader, above low confidence (2.3, clew#76)
#  @version 1.1
#  @utility
#  @return The next frontier (callers that carry no `@req`).
def _step(
    conn: sqlite3.Connection,
    frontier: list[tuple[int, list[str]]],
    seen: set[int],
    tagged: dict[int, list[str]],
    found: dict[str, list[str]],
    shared: bool = False,
) -> list[tuple[int, list[str]]]:
    nxt: list[tuple[int, list[str]]] = []
    for rowid, chain in frontier:
        for caller, caller_name in _callers(conn, rowid, shared):
            if caller in seen:
                continue
            seen.add(caller)
            path = [*chain, str(caller_name)]
            for req_id in tagged.get(caller, []):
                found.setdefault(req_id, path)
            if caller not in tagged:
                nxt.append((caller, path))
    return nxt


## @brief A row's callers: non-fuzzy call edges, and shared-key writers when the table exists.
#  @version 1.0
#  @utility
#  @return [(caller rowid, caller name)], by name.
def _callers(conn: sqlite3.Connection, rowid: int, shared: bool) -> list[tuple[int, str]]:
    sql = (
        "SELECT ce.caller_rowid, m.name FROM call_edges ce JOIN memberdef m "
        "ON m.rowid = ce.caller_rowid WHERE ce.callee_rowid = ? AND ce.confidence != 'fuzzy'"
    )
    params: tuple[int, ...] = (rowid,)
    if shared:
        sql += (
            " UNION SELECT sk.writer_rowid, m.name FROM shared_key_edges sk JOIN memberdef m "
            "ON m.rowid = sk.writer_rowid WHERE sk.reader_rowid = ? AND sk.confidence != 'low'"
        )
        params = (rowid, rowid)
    return [(int(r), str(n)) for r, n in conn.execute(f"SELECT * FROM ({sql}) ORDER BY 2", params)]


## @brief The index rows for a changed function.
#  v1.1: matched in EITHER of a row's files, its declaration's or its body's, and narrowed by the
#  parser's scope (2.2, clew#76: a header prototype's row has the .cpp as its body file, so
#  `ServerManager::execute` in server_manager.h matched nothing, or a same-named `Other::execute`)
#  @version 1.1
#  @utility
#  @return Rowids: in the changed file and scope, else the one function of that name.
def _rowids(conn: sqlite3.Connection, changed: Any) -> list[int]:
    file_path = _relative(changed.file_path)
    rows = conn.execute(
        "SELECT m.rowid, m.scope, d.name, b.name FROM memberdef m "
        "LEFT JOIN path d ON d.rowid = m.file_id LEFT JOIN path b ON b.rowid = m.bodyfile_id "
        "WHERE m.kind = 'function' AND m.name = ?",
        (changed.name,),
    ).fetchall()
    scope = _scope(getattr(changed, "qualified", None))
    here = [
        int(r)
        for r, row_scope, decl, body in rows
        if file_path in (decl, body) and (scope is None or _same_scope(row_scope, scope))
    ]
    return here or ([int(rows[0][0])] if len(rows) == 1 else [])


## @brief Every row of the same function: the declaration and its definition (same name, scope).
#  @version 1.0
#  @utility
#  @param rowids The changed function's rows.
#  @return Those rows plus their same-name, same-scope siblings.
def _same_function(conn: sqlite3.Connection, rowids: list[int]) -> list[int]:
    out = set(rowids)
    for r in rowids:
        out.update(
            int(x)
            for (x,) in conn.execute(
                "SELECT s.rowid FROM memberdef m JOIN memberdef s ON s.name = m.name "
                "AND COALESCE(s.scope, '') = COALESCE(m.scope, '') AND s.kind = 'function' "
                "WHERE m.rowid = ?",
                (r,),
            )
        )
    return sorted(out)


## @brief Whether anything outside the function calls or starts it (clew#80).
#  @version 1.0
#  @utility
#  @param rowids Every row of the function.
#  @return True when a caller with a body, a shared-key writer, or a thread start reaches it.
def _outside_callers(conn: sqlite3.Connection, rowids: list[int]) -> bool:
    """EVERY CONFIDENCE COUNTS. The requirement walk ignores fuzzy edges, rightly, but "nothing
    calls it" must not: measured on entropic, ReconnectPolicy's callers are fuzzy (two
    overloads) and it was labelled a public entry point. A THREAD ENTRY is started inside the
    repository, at its spawn site.

    NOT callers: doxygen cross-references a declaration and its definition to each other, and a
    bodiless declaration to functions near it (on the #80 fixture, `backend_info`, which has no
    body, "called" `api_version`). Recursion is not a caller from outside either.
    """
    marks = ",".join("?" * len(rowids))
    if (
        _has_table(conn, "threads")
        and conn.execute(
            f"SELECT 1 FROM threads WHERE entry_memberdef_rowid IN ({marks}) LIMIT 1", rowids
        ).fetchone()
    ):
        return True
    sources = ["SELECT caller_rowid FROM call_edges WHERE callee_rowid IN ({m})"]
    if _has_table(conn, "shared_key_edges"):
        sources.append("SELECT writer_rowid FROM shared_key_edges WHERE reader_rowid IN ({m})")
    query = (
        "SELECT 1 FROM memberdef WHERE COALESCE(bodystart, 0) > 0 AND rowid NOT IN ({m}) "
        "AND rowid IN (" + " UNION ".join(sources) + ") LIMIT 1"
    ).format(m=marks)
    return conn.execute(query, rowids * (1 + len(sources))).fetchone() is not None


## @brief Whether a virtual function is overridden inside the repository (clew#80).
#  @version 1.0
#  @utility
#  @param rowids Every row of the function.
#  @return True when a `reimplements` row names it. Its calls then arrive through the overrides
#          (entropic: ToolBase::execute, pure virtual, 49 overrides), so neither reason applies.
def _overridden(conn: sqlite3.Connection, rowids: list[int]) -> bool:
    if not _has_table(conn, "reimplements"):
        return False
    marks = ",".join("?" * len(rowids))
    return (
        conn.execute(
            f"SELECT 1 FROM reimplements WHERE reimplemented_rowid IN ({marks}) LIMIT 1", rowids
        ).fetchone()
        is not None
    )


## @brief Whether a table has a column.
#  @version 1.0
#  @utility
#  @return Bool.
def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(str(row[1]) == column for row in conn.execute(f"PRAGMA table_info({table})"))


## @brief The declaration to judge: the changed file's own row, else the first.
#  @version 1.0
#  @utility
#  @param rows (bodystart, declaration file, line) per row.
#  @param changed_file The changed file, repo-relative.
#  @return (file, line).
def _declaration(rows: list[tuple[int, str, int]], changed_file: str) -> tuple[str, int]:
    for _, path, line in rows:
        if path == changed_file:
            return path, int(line)
    return (str(rows[0][1]), int(rows[0][2])) if rows else ("", 0)


## @brief The class or namespace part of the parser's `Scope::name(params)`.
#  @version 1.0
#  @utility
#  @return The scope, or None for an unscoped name.
def _scope(qualified: str | None) -> str | None:
    head = (qualified or "").split("(", 1)[0]
    return head.rsplit("::", 1)[0] if "::" in head else None


## @brief Whether an index row's scope is the parser's, which may omit outer namespaces.
#  v1.1: template arguments are dropped from both (`SessionResidency< Tok >`; entropic, clew#76)
#  @version 1.1
#  @utility
#  @return Bool.
def _same_scope(row_scope: str | None, scope: str) -> bool:
    row, want = _untemplated(str(row_scope or "")), _untemplated(scope)
    return row == want or row.endswith(f"::{want}")


## @brief A scope with every `<...>` argument list removed, nested ones included.
#  @version 1.0
#  @utility
#  @return The bare scope.
def _untemplated(scope: str) -> str:
    out, depth = [], 0
    for ch in scope:
        depth += (ch == "<") - (ch == ">")
        if depth == 0 and ch != ">":
            out.append(ch)
    return "".join(out).replace(" ", "")
