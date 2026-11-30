# SPDX-License-Identifier: MIT
"""The eleven per-file AST stages of one build, assembled before any of them runs.

gh#358. Every stage here walks the same file set and each used to drive its own
`run_harvest`, so a cold build parsed every file once per stage — eleven times, and
`parser_cache` could not help because it memoizes tree-sitter *Parser* objects,
not parsed trees. This module names the stages ONCE so `run_shared_parse` can
parse each file once and warm all eleven of their cache rows from that single tree.

**IT IS A PLAN OF HARVESTS, NOT OF EMITS.** Nothing here emits a row or decides
an order. The stages still run where the pipeline puts them, in the order their
data dependencies demand — `ast_symbols` before every layer that resolves an
endpoint to a memberdef rowid, the self-edge guard inside the call-edge stage,
callback_edges applying its `PreprocessorConfig` after its own harvest. Sharing
a parse is sound precisely because it shares nothing else:
`Harvester.harvest(tree, src_bytes)` reads only the file, and payloads are
rowid-free by contract.

**THE PARAMETRIZED HARVESTERS ARE PASSED ON, not rebuilt.** Five stages key on a
declaration's content hash, and those five take the same OBJECT this plan handed
the shared pass. Rebuilding an equal one inside the stage would be a second
chance to disagree about `(stage, stage_version, extra_key)` — and a
disagreement is invisible, because a stage that misses simply parses for itself
and produces the same rows, more slowly. It would also re-run each declaration
merge, including `resolve_shared_key_patterns`' shadowed-default warnings, twice
per build.

The other five take no arguments at all: their key is three class attributes and
an empty `extra_key`, so a separately-constructed instance is the same key by
construction and there is nothing to plumb. They are still built through public
factories, so that this module never reaches into another's privates and so each
class has exactly one construction site.

@brief The build's per-file AST stages, named once for the shared parse pass.
@version 2
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ast_symbols import function_definition_harvester
from .call_edges import call_site_harvester
from .blocking import blocking_harvester
from .callback_edges import callback_harvester
from .dispatch import DispatchManifest
from .dispatch_edges import dispatch_harvester
from .harvest import Harvester, HarvestTally, run_shared_parse
from .indexcache import IndexCache
from .kconfig_gates import gate_harvester
from .locks import lock_harvester
from .macro_refs import MacroRefHarvester
from .py_entrypoints import main_guard_harvester
from .pydocs import docstring_harvester
from .pyparams import param_harvester
from .shared_key_edges import shared_key_harvester, subscribe_harvester
from .ast_includes import includes_harvester
from .property_keys import property_key_harvester
from .config_defaults import defaults_harvester
from .synth import js_symbol_harvester, rust_symbol_harvester, script_symbol_harvester
from .threads import spawn_harvester


## @brief Every per-file AST stage of one build, each built exactly once.
## @version 1
@dataclass
class HarvestPlan:
    """The harvesters the pipeline is about to run, held so the shared parse pass
    and the stages themselves use the SAME object.

    `dispatch` and `subscribe` are None when their manifests declare nothing —
    those stages then do no AST work at all, and warming a payload no one will
    read would be pure cost. Every other stage always runs.

    @brief One build's per-file harvesters.
    @version 1
    """

    kconfig_gates: Harvester
    ast_symbols: Harvester
    call_edges: Harvester
    callback_edges: Harvester
    locks: Harvester
    threads: Harvester
    shared_key: Any
    py_entrypoints: Harvester
    ## MEASURED ABSENT, not designed absent. `macro_refs` drove its own full-tree `run_harvest`
    ## while every sibling read the shared pass's rows — `1 payload(s) from cache, 1548 parsed
    ## here` against the inverse everywhere else. It cost 29.5 s of a 130 s cold build on a
    ## 1,549-file target, very nearly a second copy of the 32.1 s shared pass it should have been
    ## reading. Membership here is the entire fix.
    macro_refs: Harvester
    ## gh#47 part 2: blocking-primitive call sites with their timeout argument. Always runs;
    ## its pattern set is built in, so there is no declaration to make it conditional.
    blocking: Harvester
    ## The parse-built front end's JS/TS definitions (clew/synth.py). Warmed here so
    ## `emit_definitions` reads cached payloads instead of parsing every JS/TS file again.
    js_symbols: Harvester
    ## PEP 257 docstrings for clew/pydocs.py, warmed with the rest for the same reason.
    py_docstrings: Harvester
    ## Python parameters for clew/pyparams.py (clew#78), warmed with the rest.
    py_params: Harvester
    ## Rust definitions for the parse-built front end (clew#91), warmed with the rest.
    rust_symbols: Harvester
    ## The parse-built front end's SHELL and CMAKE definitions (clew/shast.py,
    ## clew/cmakeast.py), 1.1.0. Warmed here for the same reason as `js_symbols`:
    ## `emit_definitions` then reads cached payloads instead of re-parsing every script.
    script_symbols: Harvester
    ## Configuration-option defaults (clew/config_defaults.py), 1.1.0 — which `#define`s a
    ## configuration header leaves commented out, i.e. off as the repository ships. Warmed with
    ## the rest so `import_config_defaults` reads cached payloads instead of re-walking.
    config_defaults: Harvester
    ## Every C/C++ `#include` (clew/ast_includes.py), 2.0.0 (T3): warmed so
    ## `import_ast_includes` reads cached payloads.
    includes: Harvester
    ## Every JS/TS property key (clew/property_keys.py), 2.0.0 (F1-mm): warmed so
    ## `import_property_keys` reads cached payloads.
    property_keys: Harvester
    dispatch: Harvester | None = None
    subscribe: Harvester | None = None

    ## @brief The stages the shared parse pass should warm.
    ## @return Every non-None harvester in this plan.
    ## v7 (2.0.0, T3): the include harvester.
    ## v8: the property-key harvester (2.0.0, F1-mm)
    ## v9: clew#78: py_params is warmed with the rest
    ## v10: clew#91: the parse-built Rust front end
    ## @version 10
    ## @req REQ-DDB-PIPE-003
    def active(self) -> list[Harvester]:
        """Order is irrelevant to the shared pass — it warms cache rows and emits
        nothing — so this is simply "all of them that will run".

        A HARVESTER OMITTED HERE STILL WORKS, and that is what makes the omission
        expensive rather than loud: it falls back to its own full-tree parse and
        produces identical rows, so the only symptom is the build getting slower.
        `test_every_harvester_subclass_is_reachable_from_the_plan` enumerates the
        package's `Harvester` subclasses instead of trusting this tuple.

        @brief The plan's live harvesters.
        @version 3
        """
        return [
            h
            for h in (
                self.kconfig_gates,
                self.ast_symbols,
                self.call_edges,
                self.callback_edges,
                self.locks,
                self.threads,
                self.shared_key,
                self.py_entrypoints,
                self.macro_refs,
                self.blocking,
                self.script_symbols,
                self.config_defaults,
                self.includes,
                self.property_keys,
                self.js_symbols,
                self.py_docstrings,
                self.py_params,
                self.rust_symbols,
                self.dispatch,
                self.subscribe,
            )
            if h is not None
        ]


## @brief Build the per-file harvester for every stage this build will run.
## @param lock_patterns Declared `locks:` section, a YAML path, or None.
## @param thread_patterns Declared `threads:` section, a YAML path, or None.
## @param shared_key_patterns Declared shared-key accessor manifest, or None.
## @param shared_key_wrappers The dispatch manifest's `shared_key_wrappers` half, or None.
## @param dispatch The parsed dispatch manifest.
## @param dispatch_key Manifest-derived cache-key component for the dispatch harvest.
## @param mqtt_dispatch The --mqtt-dispatch manifest, or None.
## @return The assembled plan.
## v7: the blocking declaration (2.0.0, C1)
## v8: the include harvester (2.0.0, T3)
## v9: the property-key harvester (2.0.0, F1-mm)
## v10: clew#78: the py_params harvester
## v11: clew#91: the parse-built Rust front end
## @version 11
## @req REQ-DDB-PIPE-003
def build_harvest_plan(
    lock_patterns: Path | dict | None = None,
    thread_patterns: Path | dict | None = None,
    shared_key_patterns: Path | dict | None = None,
    shared_key_wrappers: Path | dict | None = None,
    dispatch: DispatchManifest | None = None,
    dispatch_key: str = "",
    mqtt_dispatch: Path | dict | None = None,
    blocking: dict | None = None,
) -> HarvestPlan:
    """Every declaration is resolved HERE, once, and a `DeclarationError` in any of
    them now refuses the build before doxygen's output is augmented rather than
    part-way down the stage list. That is the right direction for a refusal, and it
    is a behaviour change worth naming: the same bad declaration used to fail later.

    @brief Resolve every declaration and construct all eleven harvesters.
    @version 3
    """
    return HarvestPlan(
        kconfig_gates=gate_harvester(),
        ast_symbols=function_definition_harvester(),
        call_edges=call_site_harvester(),
        callback_edges=callback_harvester(),
        locks=lock_harvester(lock_patterns),
        threads=spawn_harvester(thread_patterns),
        shared_key=shared_key_harvester(shared_key_patterns, shared_key_wrappers),
        py_entrypoints=main_guard_harvester(),
        ## Constructed with no arguments, exactly as `import_ast_macro_refs` constructs it, so
        ## the two agree on the (stage, stage_version, extra_key) half of the cache key and the
        ## stage genuinely finds the warmed row. A harvester built differently here would warm a
        ## row the stage then misses, and the only symptom would be the cost coming back.
        macro_refs=MacroRefHarvester(),
        blocking=blocking_harvester(blocking),
        js_symbols=js_symbol_harvester(),
        script_symbols=script_symbol_harvester(),
        config_defaults=defaults_harvester(),
        includes=includes_harvester(),
        property_keys=property_key_harvester(),
        py_docstrings=docstring_harvester(),
        py_params=param_harvester(),
        rust_symbols=rust_symbol_harvester(),
        dispatch=(dispatch_harvester(dispatch, dispatch_key) if dispatch is not None else None),
        subscribe=subscribe_harvester(mqtt_dispatch),
    )


## @brief Parse every indexed file once, warming all of the plan's stages.
## @param db_path The database being built (its `path` table names the file set).
## @param repo_root Repository root the indexed paths are relative to.
## @param plan The build's harvester plan.
## @param cache Live index cache; None disables the pass.
## @param jobs Worker processes for the parse; 1 keeps the serial path.
## @return The shared pass's tally.
## @version 3
## @req REQ-DDB-PIPE-003
def warm_harvest_plan(
    db_path: Path,
    repo_root: Path,
    plan: HarvestPlan,
    cache: IndexCache | None = None,
    jobs: int = 1,
) -> HarvestTally:
    """Opens its own connection because it runs between two stages that each own
    theirs, and READS ONLY — the `path` table, to enumerate the file set. Everything
    it writes goes to the sidecar cache, never to the index.

    @brief Drive the shared parse pass over one build's plan.
    @version 3
    """

    conn = sqlite3.connect(str(db_path))
    try:
        return run_shared_parse(conn, repo_root, plan.active(), cache, jobs)
    finally:
        conn.close()
