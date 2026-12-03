# SPDX-License-Identifier: MIT
"""Per-file tree-sitter parse plumbing + the cached harvest driver.

ELEVEN pipeline stages walk EVERY indexed C/C++ file's AST (kconfig gates,
recovered symbols, call edges Layer 3, callback/fnptr Layer 4, locks, declared
dispatch tables, thread spawns, inferred shared-key Layer 5a, MQTT subscribe
sites, Python `__main__` guards, macro references). That per-file work is the
pipeline's dominant cost and the only part that is genuinely incrementable: each
file's harvest depends on that file's bytes alone.

**ONE PARSE FEEDS ALL ELEVEN (gh#358).** Each stage used to drive its own
full-tree `run_harvest`, and `parser_cache` memoizes tree-sitter *Parser*
objects, not parsed trees — so a cold build parsed every file once per stage and
a release-blocking three minutes was overwhelmingly redundant.
`run_shared_parse` walks the tree ONCE before the stages, parses each file once,
and warms each stage's OWN cache row from that single tree; every stage then
finds its payload already there.

**MEMBERSHIP IS THE WHOLE MECHANISM, AND IT IS EASY TO MISS.** `macro_refs` was
absent from the plan for as long as the plan existed, so it kept driving its own
full-tree parse while every sibling read cached rows — `1 payload(s) from cache,
1548 parsed here` against the inverse everywhere else, costing 29.5 s of a 130 s
cold build. Nothing failed; the only symptom was the time. A stage outside the
plan is correct and slow, which is why the guard for this is structural
(`test_every_harvester_subclass_is_reachable_from_the_plan`) rather than a list
someone has to remember to extend.

The cache KEY IS NOT MERGED, deliberately. Each stage keeps its own
`(content_sha, stage, stage_version, extra_key)` row, so bumping one stage's
version still invalidates exactly that stage. A single combined key would be
either all-or-nothing (every routine stage edit forcing a whole-tree re-parse)
or LOSSY — a changed component the combine omitted would hash the same, serve a
merged blob, and emit one layer from stale logic while reporting a cache hit.

`Harvester` is the strong base class holding all of the shared machinery —
cache lookup, parse, store, progress, statistics — leaving each concrete stage
with a single `harvest(tree, src_bytes)` method.

**Payloads must be rowid-FREE.** doxygen assigns `memberdef.rowid` afresh on
every run, so a cached payload records source LINE numbers and identifier text;
every stage re-resolves those to rowids against the current database on every
build (via `call_edges._ast_caller_at_line` / the name indexes). Cross-file
stages — reachability, thread membership, boundary annotation, requirements —
are never cached: they depend on the whole assembled graph and are cheap.

@brief Per-file AST parse + content-addressed harvest driver.
@version 3
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ._common import logger, make_progress
from .cuda import is_cuda, mask_cuda
from .indexcache import IndexCache

## Expression wrappers unwrapped when asking "is this argument a bare name?". `&fn`, `(fn)` and
## `(entry_t)fn` all name a function as plainly as `fn` does.
##
## SHARED BECAUSE TWO PATHS ASKED THE SAME QUESTION AND ANSWERED IT DIFFERENTLY (gh#45).
## `propose/astdefs.py` carried this set while `threads._named_entry` unwrapped
## `pointer_expression` alone, so the PROPOSE path understood a cast entry argument and the
## HARVEST path dropped it — fail-closed, silently. On rtabmap that cost every thread the
## repository has: all five spawn sites funnel through `UThreadC::Create`, all five write
## `(pthread_fn)ThreadMainHandler`, and the index reported one thread (an Android logger whose
## argument happens to be bare) out of 1,439 files.
##
## Lives here rather than in either caller because `harvest` is the tree-sitter plumbing both
## sit on, and because a set that decides what an argument MAY look like must have one answer.
ENTRY_UNWRAP_TYPES = frozenset(
    {"pointer_expression", "parenthesized_expression", "cast_expression"}
)

# EVERY C++ SUFFIX DOXYGEN INDEXES (R5-CORE C2, 2.0.0): `.ipp` (Boost), `.inl` (header-only
# libraries), the module suffixes `.ixx .cppm .cxxm .c++m` and preprocessed `.ii .i++` are in
# `DOXYGEN_DEFAULT_FILE_PATTERNS`, so they carried doxygen rows while every AST layer (calls,
# locks, threads, blocking, macro refs) returned None for them and saw no file.
_CPP_EXTS = (
    ".cpp",
    ".cc",
    ".cxx",
    ".c++",
    ".hpp",
    ".hh",
    ".hxx",
    ".h++",
    ".ipp",
    ".inl",
    ".ixx",
    ".cppm",
    ".cxxm",
    ".c++m",
    ".ii",
    ".i++",
    ## #81 (2.4): C++ dialects doxygen does not index by default. `.tcc` is libstdc++'s template
    ## implementation suffix, `.ino` an Arduino sketch, `.cu`/`.cuh` CUDA (masked: clew/cuda.py).
    ".tcc",
    ".ino",
    ".cu",
    ".cuh",
)
_C_EXTS = (".c", ".h")
# doxygen indexes Python too, so a Python codebase already had memberdefs, prose and
# doxygen call_edges — but NO tree-sitter layer, because this router returned
# None for `.py` and every AST stage silently skipped the file. Measured on
# clew's own 81-file index before routing: 1082 call_edges, of which 0 were
# `ast`/`ast_member`, and 0 threads. `.pyi` is included because a stub carries
# real signatures; it contributes no call sites, which is correct rather than a
# gap.
_PY_EXTS = (".py", ".pyi")
# Doxygen has no Rust parser at all, so `.rs` files get zero doxygen coverage
# regardless of this router — clew/rustdoc.py fills that gap from rustdoc JSON
# instead (see its module docstring). This grammar entry is what gives a Rust
# repo the SAME tree-sitter richness layers (call edges, threads, locks) a
# doxygen-sourced C/C++/Python repo already gets.
_RUST_EXTS = (".rs",)
# JavaScript and TypeScript have no doxygen front end at all: clew/synth.py writes their
# rows from this same parse. `.tsx` needs the JSX-aware grammar, which the substrate keeps
# under its own key; JSX in plain JavaScript is handled by the javascript grammar.
# Shell holds a repository's deploy, release and CI logic — the only code in an
# indexed tree that had no rows at all before 1.1.0. clew/shast.py harvests it.
_SH_EXTS = (".sh", ".bash")
# CMake is matched by FILE NAME as well as by extension, and the name is matched as a whole
# PATH COMPONENT. Expressing it in the suffix table as `endswith("cmakelists.txt")` was
# shorter and wrong: it also claims `oldcmakelists.txt` and `vendor-CMakeLists.txt`.
# Routing `.txt` itself would be worse again — every `requirements.txt` and `notes.txt` in
# the tree handed to a build-script grammar.
_CMAKE_EXTS = (".cmake",)
_CMAKE_NAMES = ("cmakelists.txt",)
_JS_EXTS = (".js", ".mjs", ".cjs", ".jsx")
_TS_EXTS = (".ts", ".mts", ".cts")
_TSX_EXTS = (".tsx",)
# Extension group → grammar module, in PRECEDENCE order: the C++ suffixes are
# tried first so `.hpp`/`.h++` never fall through to the C grammar. A table
# rather than an if-chain because the house limit is three returns per function
# and adding Python made the fourth.
#
# A `substrate:<key>` entry is parsed by lang-parsing-substrate (clew/tsnode.py) rather
# than by a py-tree-sitter grammar package: same Node API, the grammars knots, moldy and
# aurora-lint share, and no per-language Python package pinned to py-tree-sitter's ABI.
# Every grammar is a substrate one now, so py-tree-sitter is not a dependency at all.
_TS_GRAMMARS: tuple[tuple[tuple[str, ...], str], ...] = (
    (_CPP_EXTS, "substrate:cpp"),
    (_C_EXTS, "substrate:c"),
    (_PY_EXTS, "substrate:python"),
    (_RUST_EXTS, "substrate:rust"),
    (_JS_EXTS, "substrate:javascript"),
    (_TS_EXTS, "substrate:typescript"),
    (_TSX_EXTS, "substrate:tsx"),
    (_SH_EXTS, "substrate:bash"),
    (_CMAKE_EXTS, "substrate:cmake"),
)

## Grammars selected by a file's whole NAME rather than by a suffix, checked first. Keyed
## lower-cased, because `CMakeLists.txt` is also written `CMakeLists.TXT` on a
## case-insensitive filesystem and the router has always lower-cased the path.
_NAME_GRAMMARS: dict[str, str] = {name: "substrate:cmake" for name in _CMAKE_NAMES}

_SUBSTRATE_PREFIX = "substrate:"

## Grammars that MAY BE ABSENT from the installed substrate, so a route to one is checked
## before it is taken. `parse_tree` raises `ValueError: unknown language key` for a grammar
## the wheel was not built with, which on an unchecked route is a build that dies partway
## through a parse pass instead of simply not covering those files.
##
## The other keys are deliberately NOT gated: a substrate without C or Python is a broken
## install, and a loud failure is the right answer there rather than an index that quietly
## holds nothing.
_OPTIONAL_KEYS = frozenset({"bash", "cmake"})


## @brief A grammar served by the substrate, standing in for a grammar module.
## @version 1
## @utility
class _SubstrateGrammar:
    """Only `__name__` is read off a grammar module outside this file (it keys the
    parser cache and `propose/scanning.py`'s grammar filter), so that is all this
    carries.

    @brief Grammar handle for a substrate language key.
    """

    __slots__ = ("__name__", "key")

    ## @brief Record the grammar name and its substrate key.
    ## @param name A `substrate:<key>` grammar name.
    ## @version 1
    ## @utility
    def __init__(self, name: str) -> None:
        self.__name__ = name
        self.key = name[len(_SUBSTRATE_PREFIX) :]


## @brief The grammar handle for a `substrate:<key>` name, or None for any other name.
## @return The substrate grammar handle, or None.
## @version 3
## @utility
def _try_import_ts_module(modname: str):
    if modname.startswith(_SUBSTRATE_PREFIX):
        return _SubstrateGrammar(modname)
    return None


## @brief Select the C, C++, Python or Rust tree-sitter language by extension.
## @return The grammar module for the path's extension, or None if unhandled.
## v6 (agent C's W9): `.C` / `.H` are C++.
## @version 6
## @utility
def _ts_language_for(path: str):
    """Select the tree-sitter grammar for one path's extension.

    Python is routed here rather than at each stage so that EVERY cacheable AST
    stage sees `.py` files at once — the per-file harvest driver gates on this
    function twice (`_harvest_one_file`'s early-out and `_ast_parse_one_file`),
    so a stage cannot opt in on its own.

    Order matters and is carried by `_TS_GRAMMARS`: `.h` is checked after the C++
    list so an ambiguous header still lands on C first and is retried per
    `_AMBIGUOUS_EXTS`.

    `.C` AND `.H` ARE C++ (agent C's W9): the traditional Unix C++ suffixes, which GCC reads as
    C++; lowering the path first sent them to the C grammar. Checked case-sensitively, first.

    @brief Grammar module for one path.
    @version 4
    """
    if path.endswith((".C", ".H")):
        path = path[:-2] + ".hpp"
    lower = path.lower()
    modname = _NAME_GRAMMARS.get(PurePosixPath(lower).name)
    if modname is None:
        modname = next((m for exts, m in _TS_GRAMMARS if lower.endswith(exts)), None)
    if modname is None or not _grammar_available(modname):
        return None
    return _try_import_ts_module(modname)


## @brief Whether a routed grammar is actually compiled into the installed substrate.
## @param modname A `substrate:<key>` grammar name.
## @return True unless the key is optional and absent.
## @version 1
## @utility
def _grammar_available(modname: str) -> bool:
    """Only the optional keys are measured, and only they can be missing — see
    `_OPTIONAL_KEYS`. `clew/substrate.py` caches the answer, so this costs one set lookup
    per file after the first.

    @brief Optional-grammar capability check.
    """
    key = modname[len(_SUBSTRATE_PREFIX) :]
    if key not in _OPTIONAL_KEYS:
        return True
    from . import substrate

    return substrate.has_language(key)


# `.h` says nothing about the language: C uses it, and so does every C++ project
# following the Google style guide. Routing it to C unconditionally does not
# merely fail on a C++ header — it FABRICATES structure. Measured on a header
# with a namespace + class + mutable std::mutex member + template function:
# the C grammar yields 7 ERROR/MISSING nodes and reports TWO function
# definitions where one exists; the C++ grammar yields 0 errors and one.
_AMBIGUOUS_EXTS = (".h",)

## How many files the shared parse may process before flushing payload rows to the sidecar.
##
## A DURABILITY INTERVAL, NOT A BATCH SIZE — nothing accumulates in memory waiting for it, and
## raising it buys no throughput. It bounds how much parsing a killed build throws away: at 500
## files a kill loses at most the tail, against the whole pass before #505. Low enough that a
## large corpus banks steadily, high enough that the commits are lost in the noise of parsing
## (one fsync per 500 tree-sitter parses).
_FLUSH_EVERY = 500


## @brief Memoized substrate parser for one grammar name.
## @param mod_name Grammar name to load ("substrate:c", "substrate:cpp", ...).
## @param parser_cache Mutated in place to memoize parsers per grammar.
## @return A Parser, or None for a name that is not a substrate grammar.
## @version 4
## @utility
def _cached_parser(mod_name: str, parser_cache: dict):
    """Every grammar is parsed by clew/tsnode.py's substrate parser.

    @brief Build (once) and return the parser for a grammar name.
    @return A parser, or None when the grammar is unknown.
    @version 4
    """
    parser = parser_cache.get(mod_name)
    if parser is None:
        mod = _try_import_ts_module(mod_name)
        if mod is not None:
            from .tsnode import Parser as SubstrateParser

            parser = SubstrateParser(mod.key)
        parser_cache[mod_name] = parser
    return parser


## @brief Whether a file may be parsed: it exists and is not binary.
## @param abs_path Absolute path of the candidate file.
## @return True for a regular file that classify_file does not call binary.
## @version 1
## @req REQ-DDB-PIPE-011
def _parseable_file(abs_path: Path) -> bool:
    """The doxygen stage already drops binaries from the scanned tree, but `path` rows
    also come from doxygen's followed includes and from rustdoc, outside that scan. This
    is the gate in front of every harvest read, and it sits before the content hash so a
    2 GB archive named `.c` is never read whole.

    @brief Existence plus binary check ahead of a parse.
    @return Whether to parse the file.
    """
    from .filetypes import binary_file

    return abs_path.is_file() and binary_file(abs_path) is None


## @brief Count ERROR/MISSING nodes in a parsed tree.
## @param root Tree-sitter root node.
## @return Number of ERROR or missing nodes in the subtree.
## @version 1
## @utility
def _parse_error_count(root) -> int:
    """@brief Total ERROR/MISSING nodes, used to compare two candidate grammars."""
    errors = 0
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_missing:
            errors += 1
        stack.extend(node.children)
    return errors


## @brief Re-parse an erroring ambiguous header as C++ and keep the cleaner tree.
## @param c_tree The tree produced by the C grammar.
## @param src_bytes Raw file bytes.
## @param parser_cache Parser memo.
## @return Whichever tree has fewer parse errors.
## @version 3
## @utility
def _disambiguate_header(c_tree, src_bytes: bytes, parser_cache: dict):
    """Only reached for a `.h` whose C parse ALREADY errored, so a genuine C
    header never pays for this. Comparing error counts (rather than demanding
    zero) keeps the right grammar for a C++ header that also trips on macros.
    Ties keep C, so nothing changes unless C++ is strictly better.
    """
    cpp = _cached_parser("substrate:cpp", parser_cache)
    if cpp is None:
        return c_tree
    cpp_tree = cpp.parse(src_bytes)
    if _parse_error_count(cpp_tree.root_node) < _parse_error_count(c_tree.root_node):
        return cpp_tree
    return c_tree


## @brief Parse one file with the appropriate tree-sitter grammar.
## @return (tree, src_bytes), or None for an unhandled/unreadable file.
## v6: #81: .cu/.cuh are masked (clew/cuda.py) before the parse
## @version 6
## @utility
def _ast_parse_one_file(
    rel_path: str,
    abs_path: Path,
    parser_cache: dict,
) -> tuple[Any, bytes] | None:
    """Parse one file with the appropriate tree-sitter grammar.

    Returns (tree, src_bytes) on success or None when the file's extension
    isn't recognized, the file isn't a regular file, or the read failed.
    `parser_cache` is mutated in place to memoize per-language parsers.

    A `.h` that fails to parse as C is retried as C++ (see _AMBIGUOUS_EXTS).

    @brief Parse one source file into a tree-sitter tree.
    @version 5
    """
    lang_mod = _ts_language_for(rel_path)
    parser = _cached_parser(lang_mod.__name__, parser_cache) if lang_mod is not None else None
    if parser is None or not _parseable_file(abs_path):
        return None
    try:
        src_bytes = abs_path.read_bytes()
    except OSError:
        return None
    ## #81: CUDA's launches and qualifiers blanked at equal length, so offsets and lines hold.
    if is_cuda(rel_path):
        src_bytes = mask_cuda(src_bytes)
    tree = parser.parse(src_bytes)
    if rel_path.lower().endswith(_AMBIGUOUS_EXTS) and tree.root_node.has_error:
        tree = _disambiguate_header(tree, src_bytes, parser_cache)
    return tree, src_bytes


## @brief Nearest enclosing node of one of the given types.
## @param node Starting node (its own type is NOT considered).
## @param types Node types to look for.
## @return The nearest matching ancestor, or None.
## @version 1
## @req REQ-DDB-PIPE-003
def enclosing(node: Any, types: tuple[str, ...]) -> Any:
    """Walks the PARENT chain, so a node is never its own ancestor — the section
    walk relies on that to find the block a `compound_statement` release sits
    inside rather than the release's own body.

    @brief Walk up to the first ancestor of a wanted type.
    @version 1
    """
    current = node.parent
    while current is not None and current.type not in types:
        current = current.parent
    return current


## @brief Base class for a cacheable per-file AST extraction stage.
## @version 1
class Harvester:
    """One per-file AST extraction stage.

    Subclasses set `stage` (the `extract_cache` stage tag), bump
    `stage_version` whenever their extraction LOGIC changes (the version is
    part of the cache key, so a bump invalidates that stage and nothing else),
    optionally pass an `extra_key` folding a manifest's content hash into the
    key, and implement `harvest`.

    @brief Cacheable per-file AST extraction stage.
    @version 1
    """

    stage: str = ""
    stage_version: int = 1
    label: str = "ast harvest"

    ## @brief Store the manifest-derived extra cache-key component.
    ## @version 1
    ## @utility
    def __init__(self, extra_key: str = "") -> None:
        self.extra_key = extra_key

    ## @brief Extract this stage's rowid-free facts from one parsed file.
    ## @return A JSON-serializable payload for this file.
    ## @version 1
    ## @req REQ-DDB-PIPE-003
    def harvest(self, tree: Any, src_bytes: bytes) -> Any:
        """Subclass hook. MUST return JSON-serializable, rowid-free data.

        @brief Per-file extraction hook.
        @version 1
        """
        raise NotImplementedError


## @brief Per-stage record of how a whole-index harvest was served.
## @version 1
@dataclass
class HarvestTally:
    """How many of a stage's per-file payloads came from cache and how many were
    computed here, plus how many files this pass actually PARSED.

    `cached` + `computed` counts payloads (one per file per stage); `parsed`
    counts files that reached the tree-sitter parser. On a shared pass the two
    differ by design — one parse can produce several stages' payloads — and that
    gap IS the gh#358 saving, so it is reported rather than inferred.

    @brief Cache-hit / parse accounting for one harvest pass.
    @version 1
    """

    cached: int = 0
    computed: int = 0
    parsed: int = 0


## @brief Serve one file's payload from cache, or parse + harvest + store it.
## @return The file's payload, or None when the file isn't parseable.
## @version 4
## @utility
def _harvest_one_file(
    rel_path: str,
    abs_path: Path,
    harvester: Harvester,
    parser_cache: dict,
    cache: IndexCache | None,
    tally: HarvestTally,
) -> Any | None:
    """Cache lookup is keyed on the file's content sha, so an unchanged file
    never re-parses and a modified file always does. A file whose sha can't be
    computed simply parses (fail toward the MISS).

    @brief Cached single-file harvest.
    @version 3
    """
    # Non-source paths and paths doxygen recorded but that don't exist under
    # the repo root (system headers it followed) never reach the parser, so
    # they never reach the cache either.
    if _ts_language_for(rel_path) is None or not _parseable_file(abs_path):
        return None
    sha = cache.sha_for(rel_path, abs_path) if cache is not None else None
    hit = _cached_payload(harvester, cache, sha)
    if hit is not None:
        tally.cached += 1
        return hit
    tally.computed += 1
    return _parse_and_store(rel_path, abs_path, harvester, parser_cache, cache, sha)


## @brief This file's cached payload for this harvester stage, if any.
## @param harvester The stage being served.
## @param cache Live index cache, or None.
## @param sha The file's content sha, or None when it could not be computed.
## @return The cached payload, or None on a miss.
## @version 2
## @utility
def _cached_payload(harvester: Harvester, cache: IndexCache | None, sha: str | None) -> Any | None:
    """A file whose sha cannot be computed always misses — fail toward
    re-parsing rather than serving a payload that may describe other bytes.

    Accounting goes through `record_pair`, which counts each (file, stage) pair
    ONCE per build. Since gh#358 a payload is usually computed by the shared
    parse pass and then read back here, and counting both would report a cold
    build as thousands of cache HITS — the reading a user would take as "nothing
    was reprocessed".

    @brief Look up one file's cached stage payload.
    @return Payload or None.
    @version 2
    """
    if cache is None or not sha:
        return None
    hit = cache.extract_get(sha, harvester.stage, harvester.stage_version, harvester.extra_key)
    if hit is not None:
        cache.record_pair(sha, harvester.stage, harvester.stage_version, harvester.extra_key, True)
    return hit


## @brief Parse one file, run the harvester, and store the result.
## @param rel_path Repo-relative path (selects the grammar).
## @param abs_path Absolute path to read.
## @param harvester The stage to run.
## @param parser_cache Per-language parser memo.
## @param cache Live index cache, or None.
## @param sha The file's content sha, or None.
## @return The harvested payload, or None when the file is not parseable.
## v3: a too-deep file is skipped and named, not fatal (2.9, #93 X8)
## @version 3
## @utility
def _parse_and_store(
    rel_path: str,
    abs_path: Path,
    harvester: Harvester,
    parser_cache: dict,
    cache: IndexCache | None,
    sha: str | None,
) -> Any | None:
    """@brief Parse, harvest, and cache one file's payload.

    @version 2
    """
    parsed = _ast_parse_one_file(rel_path, abs_path, parser_cache)
    if parsed is None:
        return None
    try:
        payload = harvester.harvest(parsed[0], parsed[1])
    except RecursionError:
        _too_deep(rel_path)
        return None
    if cache is not None and sha:
        _store_payload(cache, harvester, sha, payload)
    return payload


## @brief Write one stage payload to the cache and account for the miss once.
## @param cache Live index cache.
## @param harvester The stage whose payload this is.
## @param sha The file's content sha.
## @param payload The rowid-free payload to store.
## @version 1
## @utility
def _store_payload(cache: IndexCache, harvester: Harvester, sha: str, payload: Any) -> None:
    """Single write path shared by the per-stage driver and the shared parse pass,
    so a payload stored by either is keyed and counted identically.

    @brief Store + account for one computed stage payload.
    @version 1
    """
    cache.extract_put(sha, harvester.stage, harvester.stage_version, harvester.extra_key, payload)
    cache.record_pair(sha, harvester.stage, harvester.stage_version, harvester.extra_key, False)


## @brief Run one harvester over every indexed file, cache-first.
## @return List of (path_rowid, payload) in `path`-table order.
## @version 3
## @req REQ-DDB-PIPE-003
def run_harvest(
    conn: sqlite3.Connection,
    repo_root: Path,
    harvester: Harvester,
    cache: IndexCache | None = None,
) -> list[tuple[int, Any]]:
    """Iterate the `path` table in rowid order (so edge insertion order — and
    therefore the INSERT OR IGNORE dedup outcome — is identical whether the
    payloads came from a fresh parse or the cache) and collect each file's
    harvest payload.

    Since gh#358 the payloads are normally already in the cache, put there by
    `run_shared_parse` off ONE parse of each file, so this walk is a sequence of
    sqlite reads. It still parses whatever it cannot find, which is what makes
    the shared pass an optimization rather than a dependency: a stage whose
    harvester the shared pass never saw (or a build with no cache at all) is
    slower and identical.

    The per-stage `cached`/`computed` split is LOGGED, because it is the only
    direct evidence that invalidating one stage recomputed one stage.

    Payloads this stage had to parse for itself are flushed before it returns, so an
    abort in a later stage does not discard them (#505).

    @brief Drive one cacheable per-file stage across the whole index.
    @version 3
    """
    parser_cache: dict = {}
    results: list[tuple[int, Any]] = []
    tally = HarvestTally()
    all_paths = conn.execute("SELECT rowid, name FROM path").fetchall()
    with make_progress(known_total=True) as progress:
        task = progress.add_task(harvester.label, total=len(all_paths))
        for path_rowid, rel_path in all_paths:
            progress.advance(task)
            payload = _harvest_one_file(
                rel_path,
                repo_root / rel_path,
                harvester,
                parser_cache,
                cache,
                tally,
            )
            if payload is not None:
                results.append((path_rowid, payload))
    ## Whatever THIS stage had to parse for itself is banked before the next one starts (#505).
    ## Normally near-free: since the shared pass most payloads are already cached and already
    ## flushed, so this commits nothing. It earns its place on the stages the shared pass does
    ## not cover, and on a build with no shared pass at all (`--no-index-cache` aside).
    if cache is not None:
        cache.flush()
    logger.info(
        "harvest %s: %d payload(s) from cache, %d parsed here",
        harvester.stage,
        tally.cached,
        tally.computed,
    )
    return results


## @brief Content sha of one file, or None when it cannot take part in caching.
## @param rel_path Repo-relative path (selects the grammar).
## @param abs_path Absolute path to read.
## @param cache Live index cache.
## @return The file's content sha, or None to leave it to the per-stage driver.
## @version 2
## @utility
def _shareable_sha(rel_path: str, abs_path: Path, cache: IndexCache) -> str | None:
    """None means "not shareable", for either of the two reasons the per-stage
    driver already skips on: the path is not a parseable source file, or its sha
    could not be computed. In the second case the stages will each parse it for
    themselves — the pre-gh#358 behaviour, which is slow and correct.

    @brief Sha for a file the shared pass can warm, else None.
    @version 2
    """
    if _ts_language_for(rel_path) is None or not _parseable_file(abs_path):
        return None
    return cache.sha_for(rel_path, abs_path)


## @brief Warm every stage that has no payload yet for one file, from one parse.
## @param rel_path Repo-relative path.
## @param abs_path Absolute path to read.
## @param harvesters Every stage the build will run.
## @param parser_cache Per-language parser memo.
## @param cache Live index cache.
## @param tally Mutated in place with the cached/computed/parsed counts.
## v2: a too-deep file is skipped and named, not fatal (2.9, #93 X8)
## @version 2
## @utility
def _shared_parse_one_file(
    rel_path: str,
    abs_path: Path,
    harvesters: list[Harvester],
    parser_cache: dict,
    cache: IndexCache,
    tally: HarvestTally,
) -> None:
    """The parse is CONDITIONAL on at least one stage missing, which is what keeps
    an incremental refresh cheap: a file every stage already has stays ten sqlite
    existence checks and no parse.

    `extract_has` rather than `extract_get` on purpose — the shared pass only needs
    to know whether a row exists, and decoding ten payloads it is not going to use
    would make a warm refresh pay for the optimization.

    @brief Parse one file at most once and warm each stage that needs it.
    @version 1
    """
    sha = _shareable_sha(rel_path, abs_path, cache)
    if sha is None:
        return
    pending = [
        h for h in harvesters if not cache.extract_has(sha, h.stage, h.stage_version, h.extra_key)
    ]
    tally.cached += len(harvesters) - len(pending)
    if not pending:
        return
    parsed = _ast_parse_one_file(rel_path, abs_path, parser_cache)
    if parsed is None:
        return
    tally.parsed += 1
    try:
        payloads = [(h, h.harvest(parsed[0], parsed[1])) for h in pending]
    except RecursionError:
        _too_deep(rel_path)
        return
    for harvester, payload in payloads:
        _store_payload(cache, harvester, sha, payload)
        tally.computed += 1


## @brief Name a file skipped because its syntax tree is too deep to walk (2.9, #93 X8).
## @param rel_path The file.
## @return None.
## @version 1
## @utility
def _too_deep(rel_path: str) -> None:
    """ONE FILE, NOT THE BUILD. The AST walkers recurse in Python, and a file nested tens of
    thousands deep (hostile or generated) raised RecursionError out of the harvest, ending the
    whole build. That file is skipped, as an unparseable one already is, and named here, so its
    absence is never silent. Every other error still fails the build, as before.

    @brief Report a too-deep file.
    @return None.
    """
    logger.warning(
        "harvest: %s nests too deeply to walk (RecursionError); it is not indexed by the "
        "syntax-tree layers",
        rel_path,
    )


## Per-worker state for the parallel shared parse, populated by `_worker_init` in each child.
##
## A MODULE GLOBAL BECAUSE THAT IS THE ONLY CHANNEL A POOL INITIALIZER HAS. The alternative —
## shipping the harvesters with every job — would pickle 3 KB per file instead of once per worker,
## which on a large corpus is the same order as the work being parallelised.
_WORKER: dict[str, Any] = {}


## @brief Prepare one pool worker: keep the harvesters, own a parser cache.
## @param harvesters The plan's harvesters, pickled once per worker rather than once per file.
## @return None.
## @version 2
## @utility
def _worker_init(harvesters: list[Harvester]) -> None:
    """THE PARSER CACHE IS BUILT HERE, NOT SENT: it memoizes live parser objects, which belong
    to the process that made them. Per-worker by necessity, which costs one parser construction
    per worker rather than per file.

    @brief Initialise one shared-parse worker.
    @version 2
    """
    _WORKER["harvesters"] = harvesters
    _WORKER["parser_cache"] = {}


## @brief Parse one file in a worker and harvest every stage that asked for it.
## @param job (rel_path, absolute path as str, indices of the harvesters still needed).
## @return (rel_path, {harvester index: payload}) or (rel_path, None) when unparseable.
## v3: a too-deep file is skipped and named, not fatal (2.9, #93 X8)
## @version 3
## @utility
def _worker_parse(job: tuple[str, str, tuple[int, ...]]) -> tuple[str, dict[int, Any] | None]:
    """RETURNS PAYLOADS RATHER THAN WRITING THEM. Every cache write stays in the parent, so there
    is exactly one writer to the sidecar and none of the sqlite contention that N writers would
    need locking to survive. Payloads are JSON-serialisable by the harvest contract, so they
    cross the boundary without any new constraint on what a harvester may return.

    NOTHING IS CAUGHT HERE. An exception propagates through the future and fails the build, which
    is the intended behaviour: a worker that swallowed its error would silently drop one file's
    payloads and leave a quietly under-populated index — the failure shape this repository has
    recorded more than any other.

    ONE EXCEPTION, NAMED (2.9, #93 X8): a RecursionError from a file too deep to walk is that
    file's property, not a defect in the pipeline. It is skipped and named by `_too_deep`, as an
    unparseable file already is, so one file cannot end the whole build.

    @brief Parse and harvest one file inside a pool worker.
    @version 2
    """
    rel_path, abs_path, pending = job
    parsed = _ast_parse_one_file(rel_path, Path(abs_path), _WORKER["parser_cache"])
    if parsed is None:
        return rel_path, None
    harvesters = _WORKER["harvesters"]
    try:
        return rel_path, {i: harvesters[i].harvest(parsed[0], parsed[1]) for i in pending}
    except RecursionError:
        _too_deep(rel_path)
        return rel_path, None


## @brief Decide which files need parsing and for which stages, without parsing anything.
## @param conn Open connection to the database being built.
## @param repo_root Repository root the indexed paths are relative to.
## @param harvesters Every per-file stage this build will run.
## @param cache Live index cache.
## @param tally Updated in place with the cache hits this planning pass observes.
## @return List of (rel_path, abs_path str, pending harvester indices) and the shas keyed by path.
## @version 1
## @utility
def _plan_shared_jobs(
    conn: sqlite3.Connection,
    repo_root: Path,
    harvesters: list[Harvester],
    cache: IndexCache,
    tally: HarvestTally,
) -> tuple[list[tuple[str, str, tuple[int, ...]]], dict[str, str]]:
    """THE CACHE IS READ ONLY IN THE PARENT, which is what lets the workers be cache-free. It also
    keeps a warm refresh cheap in the same way the serial path does: a file every stage already
    holds contributes no job at all, so parallelism costs nothing when there is nothing to parse.

    @brief Build the parallel work list from cache state.
    @return The jobs, and each job path's content sha.
    @version 1
    """
    jobs: list[tuple[str, str, tuple[int, ...]]] = []
    shas: dict[str, str] = {}
    ## DEDUPED BY CONTENT, and the serial path gets this for free in a way this one cannot.
    ## Payloads are keyed by `content_sha`, so two paths with identical bytes need ONE parse.
    ## Walking file-by-file, the second copy simply finds the first's row already stored; but
    ## planning happens entirely BEFORE any result comes back, so without this every duplicate
    ## is queued and parsed again. Caught by the invariance check against the serial path —
    ## which found identical output and 9 extra payload computations, i.e. exactly one
    ## duplicated file across the target. A vendored tree full of copied headers would pay
    ## considerably more than that.
    queued: set[str] = set()
    for _rowid, rel_path in conn.execute("SELECT rowid, name FROM path").fetchall():
        abs_path = repo_root / rel_path
        sha = _shareable_sha(rel_path, abs_path, cache)
        if sha is None:
            continue
        pending = tuple(
            i
            for i, h in enumerate(harvesters)
            if not cache.extract_has(sha, h.stage, h.stage_version, h.extra_key)
        )
        tally.cached += len(harvesters) - len(pending)
        if pending and sha not in queued:
            queued.add(sha)
            jobs.append((rel_path, str(abs_path), pending))
            shas[rel_path] = sha
    return jobs, shas


## @brief Run the shared parse across a process pool.
## @param jobs The work list from `_plan_shared_jobs`.
## @param shas Content sha per job path.
## @param harvesters Every per-file stage this build will run.
## @param cache Live index cache; the ONLY writer, and it lives here in the parent.
## @param tally Updated in place with parses and payloads computed.
## @param workers How many worker processes to run.
## @return None.
## @version 1
## @utility
def _shared_parse_pooled(
    jobs: list[tuple[str, str, tuple[int, ...]]],
    shas: dict[str, str],
    harvesters: list[Harvester],
    cache: IndexCache,
    tally: HarvestTally,
    workers: int,
) -> None:
    """`chunksize` matters more than it looks: one IPC round trip per file would dominate a
    corpus of tens of thousands of small headers, so files are handed over in batches. It is
    derived from the work rather than fixed, so a small repo does not get one worker doing
    everything.

    @brief Drive the shared parse across N processes, writing results in the parent.
    @version 1
    """
    from concurrent.futures import ProcessPoolExecutor

    chunk = max(1, min(64, len(jobs) // (workers * 4) or 1))
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_worker_init, initargs=(harvesters,)
    ) as pool:
        with make_progress(known_total=True) as progress:
            task = progress.add_task(f"shared ast parse ({workers} jobs)", total=len(jobs))
            for done, (rel_path, payloads) in enumerate(
                pool.map(_worker_parse, jobs, chunksize=chunk), start=1
            ):
                progress.advance(task)
                if payloads is None:
                    continue
                tally.parsed += 1
                for idx, payload in payloads.items():
                    _store_payload(cache, harvesters[idx], shas[rel_path], payload)
                    tally.computed += 1
                if done % _FLUSH_EVERY == 0:
                    cache.flush()


## @brief Parse every indexed file ONCE, warming all eleven stages' cache rows.
## @param conn Open connection to the database being built.
## @param repo_root Repository root the indexed paths are relative to.
## @param harvesters Every per-file stage this build will run.
## @param cache Live index cache; None disables the pass entirely.
## @param jobs Worker processes for the parse; 1 keeps the serial path.
## @return The tally of payloads cached/computed and files parsed.
## @version 3
## @req REQ-DDB-PIPE-003
def run_shared_parse(
    conn: sqlite3.Connection,
    repo_root: Path,
    harvesters: list[Harvester],
    cache: IndexCache | None = None,
    jobs: int = 1,
) -> HarvestTally:
    """gh#358. Nothing here EMITS: it only fills the per-stage cache rows the
    stages are about to read, so stage ordering — `ast_symbols` before every
    endpoint-resolving layer, `prune_fabricated_self_edges` inside call_edges,
    callback_edges applying its `PreprocessorConfig` after its own harvest — is
    untouched and stays the stages' business. That is why one pass can serve all
    ten despite an ordering constraint that forbids merging their EMITS:
    `Harvester.harvest(tree, src_bytes)` reads only the file, and payloads are
    rowid-free by contract.

    With no cache (`--no-index-cache`) there is nowhere to put the payloads, so
    this no-ops and every stage parses for itself exactly as it did before —
    slower, identical output.

    Payload rows are flushed every `_FLUSH_EVERY` files and once more at the end, so a
    build killed part-way through keeps what it has already parsed (#505).

    `jobs > 1` RUNS THE PARSE ACROSS PROCESSES and takes a different code path, but the
    serial one is kept rather than reimplemented in terms of the pool: `jobs=1` must stay
    the exact code that has been shipping, so the parallel path can be switched off in one
    flag and the two compared as independent implementations of the same contract. The
    invariance test asserts they produce identical indexes.

    THE PARENT REMAINS THE ONLY CACHE WRITER either way. Workers receive files and return
    payloads; nothing in a worker touches the sidecar. That is what keeps the parallel path
    free of sqlite locking rather than merely careful about it.

    @brief One parse per file, feeding every stage's own cache row.
    @version 3
    """
    if cache is None or not harvesters:
        logger.info("shared ast parse: skipped (no index cache or no per-file stages)")
        return HarvestTally()
    if jobs > 1:
        tally = HarvestTally()
        work, shas = _plan_shared_jobs(conn, repo_root, harvesters, cache, tally)
        if work:
            _shared_parse_pooled(work, shas, harvesters, cache, tally, jobs)
        cache.flush()
        logger.info(
            "shared ast parse: %d file(s) parsed once across %d worker(s) for %d stage "
            "payload(s); %d payload(s) already cached across %d stage(s)",
            tally.parsed,
            jobs,
            tally.computed,
            tally.cached,
            len(harvesters),
        )
        return tally
    parser_cache: dict = {}
    tally = HarvestTally()
    all_paths = conn.execute("SELECT rowid, name FROM path").fetchall()
    with make_progress(known_total=True) as progress:
        task = progress.add_task("shared ast parse", total=len(all_paths))
        for done, (_path_rowid, rel_path) in enumerate(all_paths, start=1):
            progress.advance(task)
            _shared_parse_one_file(
                rel_path,
                repo_root / rel_path,
                harvesters,
                parser_cache,
                cache,
                tally,
            )
            ## FLUSHED PART-WAY THROUGH, not merely at the end, and on a large target that is
            ## the whole value. This pass is the single longest stage there — a kill fifteen
            ## minutes into a twenty-minute parse banked NOTHING when the only flush was after
            ## the loop, which is the shape that made a big corpus unbuildable no matter how
            ## many times it was retried.
            if done % _FLUSH_EVERY == 0 and cache is not None:
                cache.flush()
    ## The tail the periodic flush above did not reach. `flush` persists payload rows only; the
    ## "this tree was indexed" claim stays with `commit`, after the swap.
    cache.flush()
    logger.info(
        "shared ast parse: %d file(s) parsed once for %d stage payload(s); "
        "%d payload(s) already cached across %d stage(s)",
        tally.parsed,
        tally.computed,
        tally.cached,
        len(harvesters),
    )
    return tally
