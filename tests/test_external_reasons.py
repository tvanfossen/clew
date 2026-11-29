# SPDX-License-Identifier: MIT
"""Why an exported function nothing in the repository calls has no caller (clew#80, 2.4).

entropic: 9 of 52 unmapped include/ functions were `entropic_inference_*`, declared in an
`extern "C" {` block a backend plugin implements outside the repository. Each read "no @req caller
within 3 calls", the reason a missed edge gives. Owner Q/A 2026-11-29: two reasons, the rows stay
unmapped, and `extern "C"` alone marks a defined function a public entry point.

@brief Tests for the external-entry reasons.
@version 1
"""

from __future__ import annotations

from pathlib import Path

from clew.guard.external import DECLARED_ELSEWHERE, PUBLIC_ENTRY, extern_c_spans
from clew.guard.impact import ChangedFunction, build_report
from clew.guard.reach import NO_CALLER, Reach

IDIOM = """#pragma once
#ifdef __cplusplus
extern "C" {
#endif

typedef struct backend* backend_t;

/** @brief Plugin implements this. */
int backend_info(backend_t b);

#ifdef __cplusplus
}
#endif

int after_the_block(void);
extern "C" int single_line(void);
"""


def test_the_ifdef_idiom_spans_the_whole_block() -> None:
    """@brief `extern "C" {` and its `}` in separate `#ifdef __cplusplus` blocks are one span; a
    single-line `extern "C"` is a span of its own line; code after the block is outside.
    """
    spans = extern_c_spans(IDIOM)
    assert spans == [(3, 12), (16, 16)], spans


HEADER = """/// @file api.h
/// @brief The C API.
/// @version 1
#ifdef __cplusplus
extern "C" {
#endif

/// @brief A plugin implements this.
/// @version 1.0
/// @utility
int backend_info(int handle);

/// @brief Exported for consumers.
/// @version 1.0
/// @utility
int api_version(void);

#ifdef __cplusplus
}
#endif

/// @brief Internal, nothing calls it.
/// @version 1.0
/// @utility
int lonely(void);
"""

SOURCE = """#include "api.h"

/// @brief Exported for consumers.
/// @version 1.0
/// @utility
int api_version(void) { return 3; }

/// @brief Internal, nothing calls it.
/// @version 1.0
/// @utility
int lonely(void) { return 0; }
"""


def _reasons(tmp_path: Path, names: list[str], wiki_api: str = "") -> dict[str, str]:
    """@brief Build a real index of the fixture, report the names. @return name -> reason."""
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    (repo / "include").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "include" / "api.h").write_text(HEADER)
    (repo / "src" / "api.cpp").write_text(SOURCE)
    if wiki_api:
        (repo / ".clew.yaml").write_text(f"wiki:\n  api: [{wiki_api}]\n")
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    reach = Reach(db, repo_root=repo)
    changed = [ChangedFunction(name=n, file_path="include/api.h") for n in names]
    _, extras = build_report(changed, {}, reach=reach)
    return {u["name"]: u["reason"] for u in extras.unmapped}


def test_a_declaration_with_no_definition_is_declared_here_defined_outside(tmp_path: Path) -> None:
    """@brief `backend_info`: no body anywhere in the index, no caller."""
    assert _reasons(tmp_path, ["backend_info"]) == {"backend_info": DECLARED_ELSEWHERE}


def test_a_defined_function_in_extern_c_with_no_caller_is_a_public_entry(tmp_path: Path) -> None:
    """@brief `api_version`: defined in src/api.cpp, declared inside the extern "C" block."""
    assert _reasons(tmp_path, ["api_version"]) == {"api_version": PUBLIC_ENTRY}


def test_outside_extern_c_and_the_api_globs_the_reason_is_unchanged(tmp_path: Path) -> None:
    """@brief `lonely`: defined, uncalled, but neither C linkage nor declared public."""
    assert _reasons(tmp_path, ["lonely"]) == {"lonely": NO_CALLER}


def test_a_declared_public_header_marks_its_functions_public_entries(tmp_path: Path) -> None:
    """@brief With `wiki.api: [include/**]`, `lonely` (declared in include/api.h) is public too."""
    assert _reasons(tmp_path, ["lonely"], wiki_api="include/**") == {"lonely": PUBLIC_ENTRY}


def _tiny_db(
    tmp_path: Path,
    edges: list[tuple[int, int, str]],
    thread_entry: int | None,
    prot: int = 0,
    virt: int = 0,
    overridden: bool = False,
) -> Path:
    """@brief An index with three functions, the given call edges and an optional thread entry.
    @return Its path.
    """
    import sqlite3

    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE memberdef(rowid INTEGER PRIMARY KEY, name TEXT, scope TEXT, kind TEXT,"
        " bodystart INTEGER, file_id INTEGER, bodyfile_id INTEGER, line INTEGER, prot INTEGER,"
        " virt INTEGER);"
        "CREATE TABLE reimplements(memberdef_rowid INTEGER, reimplemented_rowid INTEGER);"
        "CREATE TABLE path(rowid INTEGER PRIMARY KEY, name TEXT);"
        "CREATE TABLE call_edges(caller_rowid INTEGER, callee_rowid INTEGER, confidence TEXT);"
        "CREATE TABLE threads(entry_memberdef_rowid INTEGER);"
        "INSERT INTO path VALUES (1, 'include/api.h');"
        "INSERT INTO memberdef VALUES (2, 'caller', '', 'function', 9, 1, 1, 9, 0, 0),"
        " (3, 'other', '', 'function', 12, 1, 1, 12, 0, 0);"
    )
    conn.execute(
        "INSERT INTO memberdef VALUES (1, 'target', '', 'function', 5, 1, 1, 5, ?, ?)", (prot, virt)
    )
    if overridden:
        conn.execute("INSERT INTO reimplements VALUES (3, 1)")
    conn.executemany("INSERT INTO call_edges VALUES (?, ?, ?)", edges)
    if thread_entry is not None:
        conn.execute("INSERT INTO threads VALUES (?)", (thread_entry,))
    conn.commit()
    conn.close()
    return db


def test_a_fuzzy_caller_is_still_a_caller(tmp_path: Path) -> None:
    """@brief Found measuring #80 on entropic: ReconnectPolicy has fuzzy callers (two overloads)
    and was labelled a public entry point. "Nothing calls it" counts every edge confidence; the
    requirement walk is what ignores fuzzy edges, and it keeps doing so.
    """
    reach = Reach(_tiny_db(tmp_path, [(2, 1, "fuzzy")], None), repo_root=None)
    reach._api = ("include/**",)  # declared public, so only the callers decide
    assert reach.why_external(ChangedFunction(name="target", file_path="include/api.h")) is None


def test_a_thread_entry_is_started_inside_the_repository(tmp_path: Path) -> None:
    """@brief entropic's monitor_loop / sse_reader_loop are started by std::thread: they have a
    caller (the spawn site), so they are not entry points called from outside.
    """
    reach = Reach(_tiny_db(tmp_path, [], 1), repo_root=None)
    reach._api = ("include/**",)  # declared public, so only the callers decide
    assert reach.why_external(ChangedFunction(name="target", file_path="include/api.h")) is None


def test_the_tiny_index_without_either_is_external(tmp_path: Path) -> None:
    """@brief The control: no caller and no thread, in a declared-public header path."""
    reach = Reach(_tiny_db(tmp_path, [], None), repo_root=None)
    reach._api = ("include/**",)
    assert (
        reach.why_external(ChangedFunction(name="target", file_path="include/api.h"))
        == PUBLIC_ENTRY
    )


def test_a_private_method_is_never_a_public_entry(tmp_path: Path) -> None:
    """@brief Found vetting #80 on entropic: AuditLogger::utc_timestamp and
    PluginServer::resolve_one are private (prot 2) with no caller. Nothing outside can call
    them, so the reason stays "no @req caller" (a missed edge or dead code).
    """
    reach = Reach(_tiny_db(tmp_path, [], None, prot=2), repo_root=None)
    reach._api = ("include/**",)
    assert reach.why_external(ChangedFunction(name="target", file_path="include/api.h")) is None


def test_an_overridden_virtual_is_neither_external_reason(tmp_path: Path) -> None:
    """@brief Found vetting #80: ToolBase::execute is pure virtual with 49 overrides in the
    repository, and was labelled "declared here, defined outside". Its calls arrive through its
    overrides, so neither reason applies.
    """
    reach = Reach(_tiny_db(tmp_path, [], None, virt=2, overridden=True), repo_root=None)
    reach._api = ("include/**",)
    assert reach.why_external(ChangedFunction(name="target", file_path="include/api.h")) is None
