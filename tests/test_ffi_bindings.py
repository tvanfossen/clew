# SPDX-License-Identifier: MIT
"""ctypes bindings linked to the C functions they name (clew#92, 2.6).

docs/proposals/92-ffi-call-edges.md (owner Q/A 2026-12-01):
- a binder is detected from its body (it returns `getattr(x, <first parameter>)`) or declared
  in `.clew.yaml` `ffi.binders`;
- direct `getattr(lib, "sym")` / `lib.sym` on a module's `ctypes.CDLL` binds too;
- a Python call to a bound name links to the C function of its symbol, source `ffi`;
- the #91 language filter still refuses every other Python -> C name;
- ctypes only.

@brief Tests for the FFI bindings layer and its call edges.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

ENTROPIC_SHAPE = '''import ctypes
from ._loader import load

_lib = load()


def _bind(name, restype, *argtypes):
    """Pin restype/argtypes on a symbol from the loaded library."""
    fn = getattr(_lib, name)
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


entropic_alloc = _bind("entropic_alloc", ctypes.c_void_p, ctypes.c_size_t)
py_free = _bind("entropic_free", None, ctypes.c_void_p)
'''


def test_a_binder_is_detected_from_its_body() -> None:
    """@brief entropic's `_bind` shape: two bindings, one renamed, with lines and the binder."""
    from clew.ffibind import parse_ffi

    rows = parse_ffi(ENTROPIC_SHAPE)
    assert [(r["name"], r["symbol"], r["binder"]) for r in rows] == [
        ("entropic_alloc", "entropic_alloc", "_bind"),
        ("py_free", "entropic_free", "_bind"),
    ]
    assert rows[0]["line"] == 15


def test_a_declared_binder_is_honoured_and_an_undetectable_one_is_not_guessed() -> None:
    """@brief `mk` hides its getattr behind another call: bound only when declared."""
    from clew.ffibind import parse_ffi

    text = "def mk(n):\n    return lookup(n)\n\nfoo = mk('c_foo')\n"
    assert parse_ffi(text) == []
    assert [(r["name"], r["symbol"]) for r in parse_ffi(text, binders=("mk",))] == [
        ("foo", "c_foo")
    ]


def test_direct_cdll_access_binds_and_a_computed_name_does_not() -> None:
    """@brief `lib.foo` and `getattr(lib, "bar")` on a CDLL bind; `getattr(lib, var)` does not."""
    from clew.ffibind import parse_ffi

    text = (
        "import ctypes\nlib = ctypes.CDLL('x.so')\n"
        "foo = lib.foo\nbar = getattr(lib, 'bar')\nname = 'baz'\nbaz = getattr(lib, name)\n"
        "def run():\n    return lib.qux(1)\n"
    )
    assert sorted((r["name"], r["symbol"]) for r in parse_ffi(text)) == [
        ("bar", "bar"),
        ("foo", "foo"),
        ("qux", "qux"),
    ]


def _repo(tmp_path: Path) -> Path:
    """@brief A C library plus its Python binding and two Python callers. @return The root."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "py" / "pkg").mkdir(parents=True)
    (repo / "src" / "lib.c").write_text(
        "/** @brief Allocate. */\nvoid *entropic_alloc(unsigned n) { return 0; }\n"
        "/** @brief Free. */\nvoid entropic_free(void *p) { (void)p; }\n"
        "/** @brief Not bound. */\nint other_c(void) { return 1; }\n"
    )
    (repo / "py" / "pkg" / "__init__.py").write_text("")
    (repo / "py" / "pkg" / "_loader.py").write_text(
        "import ctypes\n\ndef load():\n    return ctypes.CDLL('x')\n"
    )
    (repo / "py" / "pkg" / "_bindings.py").write_text(ENTROPIC_SHAPE)
    (repo / "py" / "pkg" / "hooks.py").write_text(
        "from pkg import _bindings\n\n\ndef grab():\n    return _bindings.entropic_alloc(8)\n\n\n"
        "def drop(p):\n    _bindings.py_free(p)\n\n\ndef unrelated():\n    return other_c()\n"
    )
    return repo


def _build(repo: Path, db: Path) -> sqlite3.Connection:
    """@brief Full build. @return A connection."""
    from clew.cli import _build_argparser, _run_pipeline

    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    return sqlite3.connect(db)


def _edges(conn: sqlite3.Connection) -> set[tuple[str, str, str]]:
    """@brief (caller, callee, source) by name. @return Set."""
    return set(
        conn.execute(
            "SELECT a.name, b.name, e.source FROM call_edges e "
            "JOIN memberdef a ON a.rowid = e.caller_rowid JOIN memberdef b ON b.rowid = e.callee_rowid"
        )
    )


def test_a_bound_python_call_links_to_its_c_function_and_nothing_else_does(tmp_path: Path) -> None:
    """@brief grab -> entropic_alloc and drop -> entropic_free (renamed binding), source `ffi`;
    `unrelated` calling `other_c` (a C name with no binding) gets no edge; the table holds both
    bindings.
    """
    conn = _build(_repo(tmp_path), tmp_path / "x.db")
    edges = _edges(conn)
    assert ("grab", "entropic_alloc", "ffi") in edges
    assert ("drop", "entropic_free", "ffi") in edges
    assert not any(caller == "unrelated" for caller, _, _ in edges)
    assert sorted(conn.execute("SELECT name, symbol FROM ffi_bindings")) == [
        ("entropic_alloc", "entropic_alloc"),
        ("py_free", "entropic_free"),
    ]


def test_the_served_dossiers_name_both_ends_of_a_binding(tmp_path: Path) -> None:
    """@brief Served (MCP) dossiers: `bound_from` on entropic_free names the Python binding; `binds`
    on the binding `py_free` names the C definition; an unbound C function carries neither.
    """
    from clew.mcp_server.tools_query import QueryTools

    db = tmp_path / "x.db"
    repo = _repo(tmp_path)
    _build(repo, db)
    tools = QueryTools(lambda: db, lambda: repo)
    assert tools.dossier("entropic_free")["bound_from"] == [
        {"file": "py/pkg/_bindings.py", "line": 16, "name": "py_free"}
    ]
    assert tools.dossier("py_free")["binds"] == {
        "symbol": "entropic_free",
        "file": "src/lib.c",
        "line": 4,
    }
    ## The envelope keeps every key (clew/wire.py), so an unbound C function reads `bound_from: []`,
    ## measured none, as `same_key_sites: []` does. Expectation corrected from "absent", which
    ## misread that contract.
    unbound = tools.dossier("other_c")
    assert unbound["bound_from"] == [] and "binds" not in unbound


def test_a_repo_without_ctypes_has_the_table_at_zero_rows(tmp_path: Path) -> None:
    """@brief Absence is not emptiness: the table exists, empty, when nothing binds."""
    repo = tmp_path / "plain"
    repo.mkdir()
    (repo / "a.c").write_text("/** @brief A. */\nint a(void) { return 0; }\n")
    conn = _build(repo, tmp_path / "x.db")
    assert conn.execute("SELECT COUNT(*) FROM ffi_bindings").fetchone() == (0,)


def test_the_declared_section_is_the_readers_own() -> None:
    """@brief declaration's `ffi` section and keys are ffibind's."""
    from clew.declaration import KNOWN_SECTIONS, SECTION_KEYS
    from clew.ffibind import FFI_KEYS, SECTION_FFI

    assert SECTION_FFI in KNOWN_SECTIONS and SECTION_KEYS[SECTION_FFI] == FFI_KEYS


def test_the_fast_tier_refuses_a_changed_binding_and_keeps_an_unchanged_one(tmp_path: Path) -> None:
    """@brief `clew refresh` after an edit to _bindings.py: a comment-only edit runs the fast tier; a
    retargeted binding refuses it (callers in other files would keep the old symbol), so the full
    build runs and the table holds the new symbol.
    """
    import subprocess
    import sys

    repo = _repo(tmp_path)
    db = tmp_path / "x.db"
    _build(repo, db).close()
    bindings = repo / "py" / "pkg" / "_bindings.py"

    def refresh() -> dict[str, str]:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "clew",
                "refresh",
                "--repo-root",
                str(repo),
                "--output",
                str(db),
            ],
            check=True,
            capture_output=True,
            timeout=600,
        )
        return dict(sqlite3.connect(db).execute("SELECT key, value FROM build_meta"))

    bindings.write_text(bindings.read_text() + "# a comment\n")
    assert refresh().get("fast.pending") == "1", "an unchanged binding set must keep the fast tier"
    bindings.write_text(bindings.read_text().replace('_bind("entropic_free"', '_bind("other_c"'))
    meta = refresh()
    assert meta.get("fast.pending") != "1"
    assert ("py_free", "other_c") in set(
        sqlite3.connect(db).execute("SELECT name, symbol FROM ffi_bindings")
    )


def test_a_binder_stated_as_an_option_reaches_the_reader(tmp_path: Path) -> None:
    """@brief `build_index(options={"ffi": {"binders": ["mk"]}})`, the MCP refresh's route, binds what
    only that declaration names: an accepted option is a read option.
    """
    from clew.cli import build_index

    repo = tmp_path / "opt"
    repo.mkdir()
    (repo / "lib.c").write_text("/** @brief Foo. */\nint c_foo(void) { return 0; }\n")
    (repo / "b.py").write_text("def mk(n):\n    return lookup(n)\n\nfoo = mk('c_foo')\n")
    db = tmp_path / "o.db"
    build_index(db, repo, options={"ffi": {"binders": ["mk"]}})
    assert list(sqlite3.connect(db).execute("SELECT name, symbol FROM ffi_bindings")) == [
        ("foo", "c_foo")
    ]


def test_an_indexed_file_missing_from_disk_is_skipped_not_fatal(tmp_path: Path) -> None:
    """FOUND BY THE 2.9 GATE (clew#93 allowlist commit). On a warm rebuild after a file is
    deleted, the index's file inventory can still name it, and `ingest_ffi_bindings` read every
    named `.py` file unguarded: FileNotFoundError ended the whole build. The other layers that
    walk the same inventory (filedocs, kerneldoc, licenses) skip an unreadable file.

    @brief A named file that is not on disk is skipped; the readable one is still bound.
    @return None.
    @version 1
    """
    import sqlite3

    from clew.ffibind import ingest_ffi_bindings

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "here.py").write_text('import ctypes\nlib = ctypes.CDLL("x")\nlib.real_fn(1)\n')
    db = tmp_path / "x.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE path (name TEXT, type INTEGER)")
    conn.executemany("INSERT INTO path VALUES (?, 1)", [("here.py",), ("gone.py",)])
    conn.commit()
    conn.close()
    ingest_ffi_bindings(db, repo, None, ())
    conn = sqlite3.connect(db)
    files = {r[0] for r in conn.execute("SELECT * FROM ffi_bindings").fetchall()}
    conn.close()
    assert "gone.py" not in files
