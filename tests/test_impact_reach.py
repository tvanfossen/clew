# SPDX-License-Identifier: MIT
"""The impact report names the tests covering each requirement and the changes that reach none
(2.1, clew#74 items 2-4).

FOUND by entropic (v2.14.6): the whole fix was two `@utility` helpers, `gemma4_dropped_tool_spans`
and `keep_dropped_tool_text`, so `impact.json` named no requirement and a consumer selecting tests
from it would have run nothing. Now:

- each entry lists its covering tests as `{name, file}`: Catch2 cases by title (`clew.catch2`)
  and test functions carrying `@req`, read from the test tree with no index;
- a changed function with no `@req` is walked up its callers (the index's `call_edges`, at most
  `VIA_DEPTH` calls) to the nearest `@req` functions; the requirements reached list it with
  `via`, the chain of callers, so an inferred link reads differently from a direct one;
- a change that reaches no requirement is listed under `unmapped` with the reason, and a changed
  file holding no function under `unmapped_files`, never dropped.

ABSENT WHEN NOT COMPUTED: a report built without the reach step keeps its 2.0.0 shape exactly.

@brief Tests covering tests, `via` and unmapped changes in the impact report.
@version 1
"""

from __future__ import annotations

import json
from pathlib import Path

from clew.guard.impact import (
    ChangedFunction,
    build_impact_report,
    build_report,
    format_json,
    format_markdown,
)
from clew.guard.config import load_config
from clew.guard.reach import Reach, TestRef, covering_tests

CPP_TESTS = """#include <catch2/catch_test_macros.hpp>
TEST_CASE("adds two numbers", "[core][REQ-A-001]") { }
"""

PY_TESTS = '''"""@brief Tests."""


## @brief Checks the adder.
## @req REQ-A-001
def test_adds():
    """@brief Adds."""
'''

SRC = """/// @brief Helper.
/// @utility
static int helper(int x) { return x + 1; }

/// @brief Entry.
/// @req REQ-A-001
int entry(int x) { return helper(x); }

/// @brief Orphan.
/// @utility
int orphan(void) { return 0; }
"""


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "tests" / "add_test.cpp").write_text(CPP_TESTS)
    (repo / "tests" / "test_add.py").write_text(PY_TESTS)
    (repo / "src" / "a.cpp").write_text(SRC)
    return repo


def test_covering_tests_are_read_from_the_test_tree(tmp_path: Path) -> None:
    """@brief A Catch2 case by title and a Python test function by name, each with its file."""
    repo = _repo(tmp_path)
    found = covering_tests(
        repo,
        {"REQ-A-001"},
        catalog={"REQ-A-001"},
        files=["tests/add_test.cpp", "tests/test_add.py", "src/a.cpp"],
        ## The gate's defaults (its languages): an empty mapping enables no parser.
        config=load_config(tmp_path / "no-such.yaml"),
    )
    assert found["REQ-A-001"] == [
        TestRef(name="adds two numbers", file="tests/add_test.cpp"),
        TestRef(name="test_adds", file="tests/test_add.py"),
    ]


def _db(tmp_path: Path, repo: Path) -> Path:
    from clew.cli import _build_argparser, _run_pipeline

    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    return db


def test_an_untagged_change_reaches_a_requirement_through_its_callers(tmp_path: Path) -> None:
    """@brief `helper` → `entry` (REQ-A-001); `orphan` reaches nothing."""
    repo = _repo(tmp_path)
    reach = Reach(_db(tmp_path, repo))
    assert reach.via(ChangedFunction(name="helper", file_path="src/a.cpp")) == [
        ("REQ-A-001", ["entry"])
    ]
    assert reach.via(ChangedFunction(name="orphan", file_path="src/a.cpp")) == []


def test_the_report_lists_via_tests_and_unmapped(tmp_path: Path) -> None:
    """@brief One entry for REQ-A-001 with `helper` via `entry` and its tests; `orphan` unmapped."""
    repo = _repo(tmp_path)
    reach = Reach(_db(tmp_path, repo))
    reach.tests = {"REQ-A-001": [TestRef(name="adds two numbers", file="tests/add_test.cpp")]}
    changed = [
        ChangedFunction(name="helper", file_path="src/a.cpp"),
        ChangedFunction(name="orphan", file_path="src/a.cpp"),
    ]
    entries, extras = build_report(changed, {}, reach=reach, unmapped_files=["CMakeLists.txt"])
    (entry,) = entries
    assert entry.req_id == "REQ-A-001"
    assert [(f.name, f.via) for f in entry.functions] == [("helper", ["entry"])]
    doc = json.loads(format_json(entries, extras))
    assert doc["entries"][0]["tests"] == [
        {"name": "adds two numbers", "file": "tests/add_test.cpp"}
    ]
    assert doc["entries"][0]["functions"][0]["via"] == ["entry"]
    assert doc["unmapped"] == [
        {"name": "orphan", "file": "src/a.cpp", "reason": "no @req caller within 3 calls"}
    ]
    assert doc["unmapped_files"] == ["CMakeLists.txt"]
    md = format_markdown(entries, extras)
    assert "| Tests |" in md and "adds two numbers" in md and "orphan" in md


def test_without_an_index_an_untagged_change_is_unmapped_and_says_why(tmp_path: Path) -> None:
    """@brief No index: no walk, and the reason names it."""
    reach = Reach(None)
    entries, extras = build_report(
        [ChangedFunction(name="helper", file_path="src/a.cpp")], {}, reach=reach
    )
    assert entries == []
    assert extras.unmapped == [
        {"name": "helper", "file": "src/a.cpp", "reason": "no index to walk callers"}
    ]


def test_a_report_without_the_reach_step_keeps_its_shape() -> None:
    """@brief No reach: the 2.0.0 object, no `tests`, `via` or unmapped keys."""
    entries = build_impact_report(
        [ChangedFunction(name="f", file_path="a.c", reqs=["REQ-A-001"])], {}
    )
    doc = json.loads(format_json(entries))
    assert set(doc) == {"schema_version", "entries"}
    assert "tests" not in doc["entries"][0] and "via" not in doc["entries"][0]["functions"][0]


def test_a_change_in_test_code_is_reported_as_test_code(tmp_path: Path) -> None:
    """FOUND RUNNING entropic's v2.14.6 fix: changed helpers in test files (`count_log_lines` in
    tests/model/model_test_context.h) read "no @req caller", as if product code had lost its
    trace. Test code implements no requirement; it is not walked, and the reason says so.

    @brief Test code is named as test code.
    """
    repo = _repo(tmp_path)
    reach = Reach(_db(tmp_path, repo))
    _entries, extras = build_report(
        [ChangedFunction(name="count_log_lines", file_path="tests/model/helpers.h")],
        {},
        reach=reach,
    )
    assert extras.unmapped == [
        {"name": "count_log_lines", "file": "tests/model/helpers.h", "reason": "test code"}
    ]


def test_a_submodule_in_the_range_is_an_unmapped_file_never_opened(
    tmp_path: Path, monkeypatch
) -> None:
    """clew#75 (entropic, v2.1.0): a range holding a submodule bump (`extern/llama.cpp`, a
    gitlink) crashed `guard impact --range` with IsADirectoryError — the path exists, as a
    directory, so it was diffed and then parsed as a source file. A gitlink changes the build
    without changing a function: it is listed under `unmapped_files` and no file is opened.

    @brief A gitlink is an unmapped file.
    """
    from clew.guard.impact import collect_changes

    monkeypatch.chdir(tmp_path)
    (tmp_path / "extern" / "llama.cpp").mkdir(parents=True)
    bump = "@@ -1 +1 @@\n-Subproject commit aaaa\n+Subproject commit bbbb\n"
    changed, unmapped = collect_changes(
        ["extern/llama.cpp"], {}, diff_range="A..B", run_command=lambda _argv: bump
    )
    assert (changed, unmapped) == ([], ["extern/llama.cpp"])


HEADER = """/// @brief A server.
class ServerManager {
public:
    /// @brief Run one call.
    /// @version 1.0
    int execute(int x);
};

/// @brief Another owner of the same method name.
class Other {
public:
    /// @brief Unrelated.
    /// @version 1.0
    /// @utility
    int execute(int x) { return x; }
};
"""

DEFINITION = """#include "server_manager.h"

/// @brief Run one call.
/// @version 1.0
/// @req REQ-A-001
int ServerManager::execute(int x) { return x + 1; }
"""


def test_a_changed_declaration_carries_its_definition_s_requirements(tmp_path: Path) -> None:
    """clew#76 (entropic, 4th gap): ServerManager::execute's definition in the .cpp carries its
    `@req`, and a change to its declaration in server_manager.h was reported unmapped — about 445
    of entropic's 960 unmapped functions are in include/. Coverage already counts a declaration
    and its definition as ONE function (PG2); impact now agrees: the declaration is linked by
    its definition's requirements directly (no `via`), even where the bare name is not unique.

    @brief A declaration inherits its definition's requirements.
    """
    repo = tmp_path / "repo"
    (repo / "include").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "include" / "server_manager.h").write_text(HEADER)
    (repo / "src" / "server_manager.cpp").write_text(DEFINITION)
    reach = Reach(_db(tmp_path, repo))
    entries, extras = build_report(
        [ChangedFunction(name="execute", file_path="include/server_manager.h")], {}, reach=reach
    )
    assert [(e.req_id, [(f.name, f.via) for f in e.functions]) for e in entries] == [
        ("REQ-A-001", [("execute", None)])
    ]
    assert extras.unmapped == []


def test_a_class_template_s_scope_matches_without_its_arguments() -> None:
    """FOUND MEASURING clew#76 on entropic: `SessionResidency::slots()` (the parser) is
    `entropic::SessionResidency< Tok >` in the index, so the scope filter dropped its row and
    a change that reached four requirements through its callers reached none.

    @brief Template arguments and outer namespaces are not part of the match.
    """
    from clew.guard.reach import _same_scope

    assert _same_scope("entropic::SessionResidency< Tok >", "SessionResidency")
    assert _same_scope("Map< K, Box< V > >", "Map")
    assert not _same_scope("Other", "ServerManager")


VIRTUAL_HEADER = """/// @brief A base.
class Base {
public:
    /// @brief Run it.
    /// @version 1.0
    /// @utility
    virtual int run(int x);
};

/// @brief A derived.
class Derived : public Base {
public:
    /// @brief Run it differently.
    /// @version 1.0
    /// @utility
    int run(int x) override;
};
"""

VIRTUAL_SRC = """#include "shapes.h"

/// @brief Base run.
/// @version 1.0
/// @utility
int Base::run(int x) { return x; }

/// @brief Derived run.
/// @version 1.0
/// @utility
int Derived::run(int x) { return x + 1; }

/// @brief Entry.
/// @version 1.0
/// @req REQ-A-001
int entry(Base& b) { return b.run(1); }
"""


def test_an_override_inherits_the_callers_of_the_method_it_overrides(tmp_path: Path) -> None:
    """clew#76 item 1 (entropic): production code calls the BASE, so an override's only recorded
    caller was a test, and the change read "no @req caller". The walk now also starts from the
    methods it reimplements; the chain names the base (`Base::run`), so a dispatch link reads
    differently from a direct call.

    @brief Derived::run reaches REQ-A-001 through Base::run's caller.
    """
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "shapes.h").write_text(VIRTUAL_HEADER)
    (repo / "src" / "shapes.cpp").write_text(VIRTUAL_SRC)
    reach = Reach(_db(tmp_path, repo))
    changed = ChangedFunction(
        name="run", file_path="src/shapes.cpp", qualified="Derived::run(int x)"
    )
    assert reach.via(changed) == [("REQ-A-001", ["Base::run", "entry"])]


def test_a_shared_key_writer_is_a_caller_of_its_reader(tmp_path: Path) -> None:
    """clew#76 item 2: a reader reached only through a shared key (`DataModel_Set_X` /
    `DataModel_Get_X`) walks to the writer, at medium or high confidence; a low one is not
    followed.

    @brief Shared-key edges join the caller walk.
    """
    import sqlite3

    from clew.guard.reach import _walk

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE memberdef (rowid INTEGER PRIMARY KEY, name TEXT, scope TEXT);"
        "CREATE TABLE call_edges (caller_rowid INT, callee_rowid INT, confidence TEXT);"
        "CREATE TABLE req_edges (memberdef_rowid INT, req_id TEXT);"
        "CREATE TABLE reimplements (memberdef_rowid INT, reimplemented_rowid INT);"
        "CREATE TABLE shared_key_edges (writer_rowid INT, reader_rowid INT, confidence TEXT);"
        "INSERT INTO memberdef VALUES (1, 'reader', ''), (2, 'writer', ''), (3, 'weak', '');"
        "INSERT INTO req_edges VALUES (2, 'REQ-A-001'), (3, 'REQ-A-002');"
        "INSERT INTO shared_key_edges VALUES (2, 1, 'medium'), (3, 1, 'low');"
    )
    assert _walk(conn, [1]) == [("REQ-A-001", ["writer"])]


PY_UTIL = '''"""@brief Util."""


## @brief Clamp.
## @utility
def clamp(x):
    """@brief Clamp."""
    return max(0, x)
'''

PY_UTIL_TEST = '''"""@brief Tests."""
from src.util import clamp


## @brief Clamps.
def test_clamp():
    """@brief Clamps."""
    assert clamp(-1) == 0
'''


def test_a_function_only_a_test_calls_is_direct_tested_not_unmapped(tmp_path: Path) -> None:
    """clew#76 item 3: `ThroughputTracker::reset` is called only by its unit test. A test that
    directly calls a changed function covers it, with or without a requirement tag: listed as
    `direct_tests`, and the function is no longer reported unmapped.

    @brief direct_tests and the direct_tested list.
    """
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "__init__.py").write_text("")
    (repo / "src" / "util.py").write_text(PY_UTIL)
    (repo / "tests" / "test_util.py").write_text(PY_UTIL_TEST)
    reach = Reach(_db(tmp_path, repo))
    _entries, extras = build_report(
        [ChangedFunction(name="clamp", file_path="src/util.py")], {}, reach=reach
    )
    assert extras.unmapped == []
    assert extras.direct_tested == [
        {
            "name": "clamp",
            "file": "src/util.py",
            "direct_tests": [{"name": "test_clamp", "file": "tests/test_util.py"}],
        }
    ]
    doc = json.loads(format_json(_entries, extras))
    assert doc["direct_tested"] == extras.direct_tested


CPP_CLAMP = """/// @brief Clamp.
/// @version 1.0
/// @utility
int clamp(int x) { return x < 0 ? 0 : x; }
"""

CPP_CLAMP_TESTS = """#include <catch2/catch_test_macros.hpp>
int clamp(int x);

/// @brief A rig the cases share.
static int rig(int x) { return clamp(x); }

TEST_CASE("clamps negatives", "[util]") { REQUIRE(clamp(-1) == 0); }

SCENARIO("through the rig", "[util]") { REQUIRE(rig(-2) == 0); }
"""


def test_direct_tests_name_catch2_cases_by_title_and_see_past_a_helper(tmp_path: Path) -> None:
    """FOUND MEASURING clew#76 item 3 on entropic: direct callers read `SCENARIO`/`TEST_CASE`,
    the macro rather than the case, and a test helper (`wire` in a rig header) was listed as if
    it were a test. A Catch2 case is named by its title; a helper in test code is not a test,
    and the cases calling it (one hop) are listed instead.

    @brief Case titles, and the tests behind a helper.
    """
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "util.cpp").write_text(CPP_CLAMP)
    (repo / "tests" / "util_test.cpp").write_text(CPP_CLAMP_TESTS)
    reach = Reach(_db(tmp_path, repo), repo_root=repo)
    names = [
        t.name for t in reach.direct_tests(ChangedFunction(name="clamp", file_path="src/util.cpp"))
    ]
    assert names == ["clamps negatives", "through the rig"], names


CTOR_SRC = """/// @brief Counts tokens.
class TokenCounter {
public:
    /// @brief Make one.
    /// @version 1.0
    /// @utility
    explicit TokenCounter(int max_tokens) : max_(max_tokens) {}
    /// @brief Not copyable: a deleted constructor is never a call target.
    /// @version 1.0
    /// @utility
    TokenCounter(const TokenCounter&) = delete;
    /// @brief Release it.
    /// @version 1.0
    /// @utility
    ~TokenCounter() {}
private:
    int max_;
};

/// @brief The engine.
class Engine {
public:
    /// @brief Build the engine.
    /// @version 1.0
    /// @req REQ-A-001
    explicit Engine(int n) : counter_(n) {}
private:
    TokenCounter counter_;
};
"""


def test_a_constructor_called_from_an_init_list_reaches_the_callers_requirement(
    tmp_path: Path,
) -> None:
    """clew#79 (entropic: 12 of the 52 unmapped include/ functions were constructors). Engine's
    constructor (REQ-A-001) constructs its field `counter_` in its init list, so a change to
    TokenCounter's constructor reaches REQ-A-001 via Engine. Through the real pipeline: doxygen
    supplies the field's declared type, tree-sitter the init-list entry.

    The deleted copy constructor (found measuring #79 on entropic: AuditLogger's
    `AuditLogger(const AuditLogger&) = delete` made every construction fuzzy, which the walk does
    not follow) must not dilute the real constructor into a fuzzy pair.

    @brief An init-list construction is a caller.
    """
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "engine.h").write_text(CTOR_SRC)
    reach = Reach(_db(tmp_path, repo))
    assert reach.via(ChangedFunction(name="TokenCounter", file_path="src/engine.h")) == [
        ("REQ-A-001", ["Engine"])
    ]


def test_a_changed_destructor_is_unmapped_as_destroyed_implicitly(tmp_path: Path) -> None:
    """clew#79, owner Q/A 2026-11-29: a destructor runs at scope exit or with its owner, so it
    gets no edge; the report says so instead of "no @req caller", which sends a reviewer
    looking for an edge that was never going to exist.

    @brief Destructor reason.
    """
    from clew.guard.reach import DESTROYED_IMPLICITLY

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "engine.h").write_text(CTOR_SRC)
    reach = Reach(_db(tmp_path, repo))
    _, extras = build_report(
        [ChangedFunction(name="~TokenCounter", file_path="src/engine.h")], {}, reach=reach
    )
    assert extras.unmapped == [
        {"name": "~TokenCounter", "file": "src/engine.h", "reason": DESTROYED_IMPLICITLY}
    ]
