# #92 FFI bindings linked to the C functions they name

status: landed (2.6)
milestone: v2.6.0

## Problem
#91's language filter (2.4) drops a call candidate in a language the caller cannot call. That
removed false edges (TS `fail` to a shell function, Python `list`/`all` to shell or C++). On
entropic it also dropped 3 edges that ARE real at runtime through ctypes:
python/src/entropic/hooks.py to C++ `entropic_alloc` / `entropic_register_hook`. They had resolved
only because the names coincide (owner Q/A 2026-11-30: keep the filter; FFI is its own item).

Measured (grep and ast over the 1.4.0-final pinned clones, 2026-12-01):

| target | ctypes binder calls | `ctypes.CDLL` loads | `ffi.cdef` | Rust `extern "C"` |
|---|---|---|---|---|
| entropic | 95 lines (94 bindings) | 2 | 0 | 0 |
| mattermost, mbedtls, self | 0 | 0 | 0 | 0 |
| sassafras-class (Rust) | — | — | — | 0 |

- entropic binds through its own helper: `NAME = _bind("NAME", restype, *argtypes)`
  (python/src/entropic/_bindings.py:35, `getattr(_lib, name)` on a `ctypes.CDLL`).
- All 94 bindings are named after their C symbol, and all 94 symbols exist in include/ or src/.
- Only 5 Python call sites (4 names) call a bound name directly; the rest reach the bindings
  through wrappers.

## Change
- A new index layer, `ffi_bindings`: file, line, binding name, C symbol, binder. It touches the 7
  places AGENTS.md lists. It reads Python:
  - `NAME = <binder>("sym", ...)`, where a binder is any function whose body returns
    `getattr(<x>, <its first parameter>)` (detected), or one named in `.clew.yaml`
    `ffi.binders: [...]` (declared);
  - `getattr(<lib>, "sym")` and `<lib>.sym`, where `<lib>` is assigned from `ctypes.CDLL(...)` /
    `cdll.LoadLibrary(...)` in the same module.
- call_edges: a Python call to a bound name links to the C/C++ function of its symbol, with
  confidence `ffi`. This bypasses the language filter for exactly those names, and none other.
- Served, additive:
  - on the C function's dossier, `bound_from: [{file, line, name}]`;
  - on the binding, `binds: {symbol, file, line}` of the C definition.
- Build version moves; no wire key changes except the two additive keys.

## Not changed
- The #91 language filter stays: a coincidental cross-language name never links.
- cffi and Rust `extern "C"` are NOT read: no measured repository uses them (counts above). Each
  can be added with its own fixture when one does.

## Tests
- The binder is detected from its body, and a declared binder is honoured.
- A binding links its Python caller to the C function (the entropic shape, as a fixture).
- A same-named Python function with no binding still does not link to C (the filter holds).
- An unbound `getattr(lib, var)` with a non-literal name produces no row.
- The served `bound_from` / `binds` keys; the `ffi_bindings` table created at zero rows.

## Measurement
`.claude/tmp/r5/measure_edges.sh` on all four repos (old vs new):
- entropic: the 3 hooks.py edges return as `ffi`, plus the other direct call sites (5 counted by
  ast), and 94 `ffi_bindings` rows with `bound_from` on 94 C functions;
- 0 edges change elsewhere.

## Decisions for the owner
1. Binder recognition: detected from the body plus `ffi.binders` declared (recommended), declared
   only, or detected only.
2. Scope: ctypes only, with cffi and Rust `extern "C"` deferred until a repository uses them
   (recommended, measured 0), or all three now.

Owner Q/A 2026-12-01: 1. detected from the body plus `ffi.binders` declared; 2. ctypes only (cffi and Rust `extern "C"` deferred until a repository uses them).

Owner Q/A 2026-12-01 (during the build): doxygen's own xrefs link by name across languages too,
and on a fixture they linked a Python call to an UNBOUND C function. The #91 filter therefore
applies to doxygen's rows as well (`call_edges._drop_uncallable`).

## As built
- `clew/ffibind.py` adds the `ffi_bindings` layer (file, line, name, symbol, binder).
  - Binders are detected from their body or declared in `ffi: {binders: [...]}`.
  - Direct `CDLL` attribute and `getattr` access binds too.
  - The table is created at zero rows; paths are read in-tree only (`within_repo`).
- The edge is `source = 'ffi'`, `confidence = 'resolved'`, rather than "confidence `ffi`" as
  drafted: confidence says how precisely an edge resolved, and how it was found is the
  `source` vocabulary.
  - It links to one C/C++ function per symbol, a declaration and its definition counted as
    one; otherwise nothing.
  - A name bound to two symbols binds neither.
- Fast tier: `ffi_bindings` is a FAST layer. An edit that changes a file's bindings refuses the
  fast tier (`FastRefusal`), because callers in other files would keep stale edges.
- Served, additive (docs/wire-keys.json):
  - `bound_from: list[FfiBinding]` on function dossiers (`[]` when unbound, since the envelope
    keeps every key);
  - `binds: FfiTarget | None` on variable dossiers.
- Build version 14 -> 15; `call_edges.source` gains `ffi` (tests/data/schema_vocabulary.json).

## Measured
`.claude/tmp/r5/measure_edges.sh`, 3f7e1c9f vs this change, on the 1.4.0-final clones:

| target | rows | pairs lost / gained | detail |
|---|---|---|---|
| entropic | 7,916 -> 7,916 | 0 / 0 | 5 doxygen Python->C++ rows replaced by 5 `ffi` rows, the same 5 pairs; 94 bindings |
| mattermost | 21,400 -> 21,400 | 0 / 0 | — |
| mbedtls | 9,971 -> 9,969 | 2 / 0 | Python `main()` -> C `main` (programs/aes/crypt_and_hash.c): false |
| self | 8,570 -> 8,547 | 23 / 0 | guard tests' `main()` -> tests/data/csample/src/main.c `main`: false |
