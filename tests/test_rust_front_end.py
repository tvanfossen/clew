# SPDX-License-Identifier: MIT
"""Rust in a mixed repository is indexed by the parse-built front end (clew#91, 2.4).

Found measuring #82: the rustdoc tier runs only for a ROOT Cargo.toml with no Doxyfile, so a mixed
repository on the doxygen tier had no Rust rows at all (sassafras-class's portal/ crate: 47 .rs
files, 0 path rows) and no AST layer ever saw them. Owner Q/A 2026-11-30: a parse-built Rust front
end with rustdoc-style names (`crate::module::Type::method`, the crate from the nearest Cargo.toml),
for fn, methods, struct, enum, trait and mod. docs/proposals/91-rust-front-end.md.

@brief Tests for the parse-built Rust front end.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

CARGO = """[package]
name = "porter"
version = "0.1.0"
edition = "2021"
"""

LIB = """//! The porter crate.
pub mod net;

use std::thread;

/// Run the worker.
pub fn run() {
    let h = thread::spawn(net::serve);
    h.join().unwrap();
}

/// A configuration.
pub struct Config {
    pub port: u16,
}

impl Config {
    /// Build one.
    pub fn new(port: u16) -> Self {
        Config { port }
    }
}

/// Something that starts.
pub trait Start {
    fn start(&self);
}

impl Start for Config {
    fn start(&self) {
        run();
    }
}

/// A mode.
pub enum Mode {
    Fast,
    Slow,
}
"""

NET = """/// Serve forever.
pub fn serve() {}
"""


def _index(tmp_path: Path, doxyfile: bool = True) -> sqlite3.Connection:
    """@brief A mixed repository (Doxyfile + C) with a crate in tool/. @return Connection."""
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    (repo / "tool" / "src").mkdir(parents=True)
    if doxyfile:
        (repo / "Doxyfile").write_text("PROJECT_NAME = mixed\n")
        (repo / "main.c").write_text("/** @brief Main. */\nint main(void) { return 0; }\n")
    (repo / "tool" / "Cargo.toml").write_text(CARGO)
    (repo / "tool" / "src" / "lib.rs").write_text(LIB)
    (repo / "tool" / "src" / "net.rs").write_text(NET)
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    return sqlite3.connect(db)


def test_a_nested_crate_has_paths_and_rustdoc_style_symbols(tmp_path: Path) -> None:
    """@brief fn, method, struct, enum, trait and mod rows, named `crate::module::...`."""
    conn = _index(tmp_path)
    paths = {r[0] for r in conn.execute("SELECT name FROM path WHERE name LIKE '%.rs'")}
    assert paths == {"tool/src/lib.rs", "tool/src/net.rs"}
    functions = {
        (name, scope)
        for name, scope in conn.execute(
            "SELECT name, COALESCE(scope, '') FROM memberdef WHERE kind = 'function' "
            "AND file_id IN (SELECT rowid FROM path WHERE name LIKE '%.rs')"
        )
    }
    assert ("run", "porter") in functions
    assert ("serve", "porter::net") in functions
    assert ("new", "porter::Config") in functions
    compounds = {
        (name, kind)
        for name, kind in conn.execute(
            "SELECT name, kind FROM compounddef WHERE file_id IN "
            "(SELECT rowid FROM path WHERE name LIKE '%.rs')"
        )
    }
    assert {
        ("porter::Config", "struct"),
        ("porter::Mode", "enum"),
        ("porter::Start", "interface"),
    } <= compounds
    brief = conn.execute("SELECT briefdescription FROM memberdef WHERE name = 'run'").fetchone()[0]
    assert "Run the worker" in brief


def test_a_rust_spawn_in_the_crate_gets_its_lifecycle(tmp_path: Path) -> None:
    """@brief #82's Rust lifecycle on a real index at last: `h.join()` -> joined."""
    conn = _index(tmp_path)
    row = conn.execute(
        "SELECT t.lifecycle, t.lifecycle_line FROM threads t JOIN path p "
        "ON p.rowid = t.spawn_path_rowid WHERE p.name = 'tool/src/lib.rs'"
    ).fetchone()
    assert row == ("joined", 9)


def test_a_call_between_rust_functions_is_a_call_edge(tmp_path: Path) -> None:
    """@brief `Start::start` for Config calls `run`."""
    conn = _index(tmp_path)
    edges = conn.execute(
        "SELECT a.name, b.name FROM call_edges ce JOIN memberdef a ON a.rowid = ce.caller_rowid "
        "JOIN memberdef b ON b.rowid = ce.callee_rowid"
    ).fetchall()
    assert ("start", "run") in edges, edges


def test_on_the_rustdoc_tier_the_front_end_claims_no_rust(tmp_path: Path) -> None:
    """@brief rustdoc stays the one writer of a Rust repository's rows: without `rust=True`
    (the cli passes it only off the rustdoc tier) no `.rs` path is registered.
    """
    from clew.rustdoc import create_doxygen_schema
    from clew.synth import register_paths

    db = tmp_path / "x.db"
    create_doxygen_schema(db).close()
    files = ["src/lib.rs", "web/app.ts"]
    register_paths(db, files)
    names = {r[0] for r in sqlite3.connect(db).execute("SELECT name FROM path")}
    assert "src/lib.rs" not in names and "web/app.ts" in names
    register_paths(db, files, rust=True)
    names = {r[0] for r in sqlite3.connect(db).execute("SELECT name FROM path")}
    assert "src/lib.rs" in names


def test_a_python_call_never_resolves_against_a_rust_function(tmp_path: Path) -> None:
    """@brief Found measuring #91 on clew itself: once tests/data/rustsample was indexed, its
    `fn helper()` made the bare name ambiguous and two Python calls to pysample's own `helper`
    stopped resolving. A Python call cannot reach a Rust function, so a candidate in a language the
    caller cannot call is not a candidate.
    """
    from clew.cli import _build_argparser, _run_pipeline

    repo = tmp_path / "repo"
    (repo / "tool" / "src").mkdir(parents=True)
    (repo / "Doxyfile").write_text("PROJECT_NAME = mixed\n")
    (repo / "spawner.py").write_text(
        '"""@brief Spawner."""\n\n\n'
        "## @brief Helper.\n## @version 1\n## @utility\ndef helper():\n"
        '    """@brief H."""\n    return 1\n\n\n'
        "## @brief Caller.\n## @version 1\n## @utility\ndef caller():\n"
        '    """@brief C."""\n    return helper()\n'
    )
    (repo / "tool" / "Cargo.toml").write_text(CARGO)
    (repo / "tool" / "src" / "lib.rs").write_text("/// Helper.\npub fn helper() {}\n")
    db = tmp_path / "x.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    edges = (
        sqlite3.connect(db)
        .execute(
            "SELECT a.name, pb.name FROM call_edges ce JOIN memberdef a ON a.rowid = ce.caller_rowid "
            "JOIN memberdef b ON b.rowid = ce.callee_rowid JOIN path pb ON pb.rowid = b.file_id "
            "WHERE ce.confidence = 'resolved'"
        )
        .fetchall()
    )
    assert ("caller", "spawner.py") in edges, edges
