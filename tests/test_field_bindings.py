# SPDX-License-Identifier: MIT
"""C/C++ function pointers stored in struct fields become call edges (2.3, clew#76 item 2).

FOUND on entropic (clew#76): its inference interface is a struct of function pointers,
`iface.generate = iface_generate;` in a factory and `inference_.generate(...)` at the call sites.
The fnptr layer resolved a GLOBAL bound to a function or to a parameter and left a struct member
unresolved by design, so 3 fnptr edges existed in entropic's whole index and `guard impact` saw no
caller for any of the interface's implementations.

A field binding is keyed by the FIELD NAME, type-blind like the global layer: `x.f = fn`,
`x->f = &fn` and the designated initializer `{ .f = fn }` bind `.f`; `y.f(...)` and `y->f(...)` are
its call sites. A field name bound to ONE function anywhere is a resolved edge; bound to several
(two structs sharing a field name), every edge for it is fuzzy, which the walks do not follow.

@brief Tests for struct-field function-pointer bindings.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SRC = """/** @brief An interface. */
struct iface {
    int (*generate)(int);   /**< generate */
    int (*route)(int);      /**< route */
};

/** @brief A second interface sharing a field name. */
struct other {
    int (*route)(int);      /**< route */
};

/** @brief Generate. */
static int impl_generate(int x) { return x; }
/** @brief Route one. */
static int impl_route(int x) { return x + 1; }
/** @brief Route two. */
static int other_route(int x) { return x + 2; }

/** @brief Factory. */
void setup(struct iface* i, struct other* o) {
    i->generate = impl_generate;
    i->route = &impl_route;
    o->route = other_route;
}

static struct other table = { .route = other_route };

/** @brief Use. */
int use(struct iface* i) { return i->generate(1) + i->route(2); }
"""


def _edges(tmp_path: Path) -> set[tuple[str, str, str]]:
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "iface.c").write_text(SRC)
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    conn = sqlite3.connect(db)
    return set(
        conn.execute(
            "SELECT a.name, b.name, ce.confidence FROM call_edges ce "
            "JOIN memberdef a ON a.rowid = ce.caller_rowid "
            "JOIN memberdef b ON b.rowid = ce.callee_rowid WHERE ce.source = 'fnptr'"
        )
    )


def test_a_field_bound_to_one_function_is_a_resolved_edge_and_a_shared_one_is_fuzzy(
    tmp_path: Path,
) -> None:
    """@brief `.generate` binds one function: resolved. `.route` binds two: both fuzzy."""
    edges = _edges(tmp_path)
    assert ("use", "impl_generate", "resolved") in edges, edges
    assert ("use", "impl_route", "fuzzy") in edges and ("use", "other_route", "fuzzy") in edges
    assert not any(e[2] == "resolved" and e[1] in ("impl_route", "other_route") for e in edges)


CPP_FALSE = """#include <string>
/** @brief Config. */
struct Config {
    std::string path;   /**< a string, not a function */
};

/** @brief Shares its name with a local below. */
int gguf(int x) { return x; }

/** @brief Fill a config. */
void fill(Config& cfg) {
    std::string gguf = "model.gguf";
    cfg.path = gguf;
}

/** @brief Reads the path the C++ way. */
struct Entry {
    /** @brief The path. */
    std::string path() const { return ""; }
};

/** @brief Use. */
int use(const Entry& e) { return static_cast<int>(e.path().size()); }
"""


def test_a_field_that_is_not_a_function_pointer_never_binds(tmp_path: Path) -> None:
    """FOUND MEASURING ON entropic: `cfg.path = gguf;` assigns a local STRING that shares its
    name with an indexed function `gguf`, and `entry.path()` is a method call; together they
    emitted 70 resolved edges to `gguf`. A field binds only when the index declares a variable of
    that name typed as a function pointer (`int (*f)(...)`, a function-pointer typedef, or
    `std::function`).

    @brief Only function-pointer fields bind.
    """
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "cfg.cpp").write_text(CPP_FALSE)
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    rows = (
        sqlite3.connect(db)
        .execute(
            "SELECT COUNT(*) FROM call_edges ce JOIN memberdef b ON b.rowid = ce.callee_rowid "
            "WHERE ce.source = 'fnptr' AND b.name = 'gguf'"
        )
        .fetchone()
    )
    assert rows == (0,)


CPP_IFACE = """typedef int (*gen_fn)(int);

#ifdef __cplusplus
/** @brief An interface doxygen's preprocessor may drop. */
struct Iface {
    gen_fn generate = nullptr;   ///< generate
};
#endif

/** @brief Generate. */
int impl_generate(int x) { return x; }

/** @brief Factory. */
void wire(Iface& i) { i.generate = impl_generate; }

/** @brief Use. */
int use(Iface& i) { return i.generate(1); }
"""


def test_a_typedef_d_field_doxygen_never_indexed_is_read_from_the_syntax_tree(
    tmp_path: Path,
) -> None:
    """FOUND ON entropic: `InferenceInterface`'s members (`entropic_generate_fn generate =
    nullptr;`) are not in doxygen's index, so the type check alone dropped the very binding #76
    names. The field declaration is harvested too: its type names a function-pointer typedef the
    index does hold.

    @brief A typedef'd function-pointer field binds from the syntax tree.
    """
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "iface.cpp").write_text(CPP_IFACE)
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    edges = set(
        sqlite3.connect(db).execute(
            "SELECT a.name, b.name, ce.confidence FROM call_edges ce "
            "JOIN memberdef a ON a.rowid = ce.caller_rowid "
            "JOIN memberdef b ON b.rowid = ce.callee_rowid WHERE ce.source = 'fnptr'"
        )
    )
    assert ("use", "impl_generate", "resolved") in edges, edges


CPP_MOCK = """typedef int (*gen_fn)(int);
/** @brief Iface. */
struct Iface { gen_fn generate; /**< g */ };
/** @brief Real. */
int impl_generate(int x) { return x; }
/** @brief Wire. */
void wire(Iface& i) { i.generate = impl_generate; }
/** @brief Use. */
int use(Iface& i) { return i.generate(1); }
"""

CPP_MOCK_TEST = """#include <catch2/catch_test_macros.hpp>
struct Iface;
/** @brief Mock. */
int mock_generate(int x) { return 0; }
/** @brief Wire the mock. */
void wire_mock(Iface& i) { i.generate = mock_generate; }
"""


def test_a_test_s_mock_binding_does_not_make_a_production_call_ambiguous(
    tmp_path: Path,
) -> None:
    """FOUND ON entropic: tests bind mocks to the same fields (`mock.generate = mock_generate`),
    so every production `inference_.generate(...)` read fuzzy. A production call site does not
    see bindings made only in test code.

    @brief Production calls resolve against production bindings.
    """
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "iface.cpp").write_text(CPP_MOCK)
    (repo / "tests" / "iface_test.cpp").write_text(CPP_MOCK_TEST)
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    edges = set(
        sqlite3.connect(db).execute(
            "SELECT a.name, b.name, ce.confidence FROM call_edges ce "
            "JOIN memberdef a ON a.rowid = ce.caller_rowid "
            "JOIN memberdef b ON b.rowid = ce.callee_rowid WHERE ce.source = 'fnptr'"
        )
    )
    assert ("use", "impl_generate", "resolved") in edges, edges
    assert not any(e[0] == "use" and e[1] == "mock_generate" for e in edges), edges
