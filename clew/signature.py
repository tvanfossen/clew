# SPDX-License-Identifier: MIT
"""Build-version signature stamped into every built clew.db.

The pipeline owns the constant and the stamping (a `build_meta` row written
as the LAST stage, so a partial build never leaves a DB looking current).
Consumers own the freshness *check*: they compare `read_build_signature` against
the version they expect and treat a missing or older signature as stale — which
catches config and logic staleness that file mtimes cannot see.

THIS FILE IS THE ONLY HOME OF THE CONSTANT. It used to say a downstream consumer
kept its own copy in `core/docs_build.py` and that both had to be bumped
together; the 2026-07-23 pivot RETIRED that rule when this repo became
independent, and CLAUDE.md now states there is no dual-constant obligation and no
byte-alignment with any consumer. A consumer reconciles on its own timeline.

Bump it freely, and record WHY in the numbered comment below — a version whose
reason is unrecorded cannot tell anyone whether their index must be rebuilt,
which is the comment's whole job.

@brief clew.db build-version signature (constant + stamp + read).
@version 3
"""

from __future__ import annotations

from ._common import ro_uri

import sqlite3
from pathlib import Path

from .tiers import OPTIONS_META_PREFIX

## THE SCHEMA VERSION OF A BUILT INDEX. Bump it whenever a build produces different rows,
## columns or layers than the previous one did — a consumer detects a stale index by comparing
## this against the value stamped in `build_meta`, and that comparison is the only thing keeping
## an older index from being read as though it held layers it never had.
##
## It is deliberately OUTSIDE semver: the SQLite schema is not part of the covered surface, so a
## bump here is not a major version. `db_status` reports the two integers and `freshness` turns
## them into the schema staleness axis.
##
## A BUMP MAKES EVERY EXISTING INDEX STALE, and the pipeline's own cache honours that — the
## sidecar drops all entries when this changes, so a stale payload cannot answer a new question
## with silence.
##
## WHY EACH VERSION MOVED. The docstring above asks for this list and it did not exist until 2,
## because 1 was the value at 1.0.0 and nothing had changed build output since.
##
## 2 (clew 1.0.8) — TWO measured changes to build output, either of which alone would qualify:
##
##     * `test_scope` is a NEW TABLE, so a build now emits a layer earlier builds did not
##       (`clew/testscope.py`). Its reader degrades when the table is absent, which is what
##       makes the bump necessary rather than optional: without it a 1.0.7 index answers
##       ranking questions as though the repository had no test code at all, and nothing in the
##       reply says so. That is the "answer a new question with silence" case above.
##     * `call_edges` holds DIFFERENT ROWS for identical source, because a member call is now
##       resolved through the receiver's declared type. Measured on the pinned entropic target:
##       3073 resolved rows became 5040, plus 34 fuzzy overload sets.
##
##   NOT a reason, recorded so the next reader does not think it was: `source_fingerprint`
##   changed from hashing mtime to hashing content in the same release. That moves the CODE
##   staleness axis of a running server process and leaves build output untouched.
##
## 3 (clew 1.0.27) — the SAME TWO shapes as 2, which is why this bump was not optional:
##
##     * `unresolved_inbound` is a NEW TABLE (gh#15). It records, per callee, how many call
##       sites named it and did not resolve, and it is what lets `callers: []` say whether
##       resolution was ever attempted. Its reader degrades when the table is absent — by
##       design, answering None for "this index cannot say" — but a 1.0.26 index would then
##       report that on EVERY symbol, so without the bump nothing would prompt the rebuild
##       that makes the layer exist.
##     * `call_edges` holds DIFFERENT ROWS for identical source, for three independent
##       reasons: a receiver-narrowed call no longer refuses when doxygen spelled the
##       declaration's and definition's `scope` differently, a decl/def pair collapses to one
##       resolved edge rather than two fuzzy ones, and `std::make_unique<T>` / `make_shared<T>`
##       now reach T's constructor. Measured on the pinned entropic target: 4428 resolved rows
##       became 4873, and fuzzy went 24 to 64.
##
##   The AST harvest's own `stage_version` moved 5 to 6 in the same release, which makes the
##   CACHED PAYLOADS cold. That is a different mechanism from this integer and does not replace
##   it: the sidecar bump re-parses files, this one tells an existing DATABASE it is stale.
##
## 4 (clew 1.0.28) — `requirements` and `req_edges` hold DIFFERENT ROWS for identical source,
##   on two independent paths that compound (gh#13, gh#20):
##
##     * a catalog at `docs/requirements.yaml` was never looked for, so a repo that keeps it
##       there and declares nothing ingested no catalog at all;
##     * a `@req` following `@brief` with no blank line lands at the end of the brief
##       paragraph, where doxygen appends its own period — the id token became
##       `REQ-X.`, failed the pattern, and the edge was dropped.
##
##   NARROWER THAN 2 AND 3, and bumped anyway. Most repositories are unaffected: a catalog at
##   the root, or a tag in its own paragraph, produced identical rows before and after. The
##   bump is for the ones that were not, because the failure is invisible from inside a built
##   index — a 1.0.27 database simply holds no requirement rows, `dossier("REQ-...")` answers
##   with the definitive-negative wording, and NOTHING about the source changes to trigger the
##   query-time auto-refresh. Without this, an affected repo stays silently empty until it
##   happens to edit a file. That is the same "answer a new question with silence" case the
##   version-2 entry gives as the reason a degrading reader makes a bump necessary rather than
##   optional.
## 5 (clew 1.0.29) — FOUR independent changes to build output, across BOTH language families,
##   which is what makes this the widest bump so far:
##
##     * `memberdef` and `member` gain rows for Python class attributes doxygen never emitted
##       (gh#17). A bare annotation with a simple-identifier type — `name: str` — was dropped
##       by its parser; measured on this repository, 164 of 357 fields in
##       `clew/query/models.py` reached the index and now 359 do, with `LockNestingPair`
##       going from an EMPTY member list to its ten fields.
##     * `memberdef` gains `kind='enumvalue'` rows (gh#6). doxygen emits none at all — zero on
##       entropic against 35 enum types — so an enum VALUE was addressable by nothing. 197
##       recovered on entropic.
##     * `call_edges` holds different rows for identical PYTHON source (gh#21). Python call
##       sites carried no receiver and no qualifier, so `_narrow_by_receiver` had never fired
##       on a Python repository; `self.method()` now resolves through its enclosing class.
##       3634 -> 3738 resolved on this repository, no fuzzy rows.
##     * `unresolved_inbound` holds different counts (gh#18), because a refusal the receiver
##       CONTRADICTS is no longer credited. `IndexCache.close` went 403 -> 42.
##
##   The four compound rather than merely coinciding: gh#18's fix exposed that `_scope_is`
##   read `::` only, so gh#21's receiver half had been inert since it landed. An index built
##   by 1.0.28 therefore holds neither the recovered rows nor the corrected edges, and nothing
##   about its SOURCE changes to trigger the query-time auto-refresh — the same
##   answer-a-new-question-with-silence case versions 2 and 4 both record.
## 6 (clew 1.0.34) — gh#47's lock and interrupt-context work changes rows for identical source:
##
##     * `lock_acquisitions` holds a measured `end_line` and `confidence` for an OPERAND-LESS
##       hold, and `critical_section_calls` holds its members (gh#47 part 3, b11ffab). Measured
##       on RIOT at its pin: 23 of 37 `irq_disable` holds across `core/*.c` gained an extent,
##       against 0 of 37 before.
##     * `locks` and `lock_acquisitions` hold rows for the embedded critical sections with NO
##       declaration at all (gh#47 part 3): `irq_disable`, `irq_lock`, `taskENTER_CRITICAL` and
##       kin ship as built-in patterns at the new kind `interrupt_mask`, and an operand-less
##       hold now persists an identity. Measured at their pins: RIOT `core/**/*.c` 43 holds
##       (23 with a measured extent), FreeRTOS-Kernel 83 (78 with an extent), Zephyr `kernel/`
##       2 irq_lock plus 173 k_spin_lock — all of them zero before, because the spellings were
##       declarable-only and no declaration shipped.
##     * `threads` holds rows with `kind='isr'` and the two new `source` values `ast_isr_decl`
##       and `ast_isr_name` (gh#47 part 1): interrupt registrations, ISR-context driver
##       callbacks, and handlers recognised at their definition. Measured at their pins with no
##       declaration: RIOT (core + four cpu families + three drivers) 70 sites / 32 entries,
##       Zephyr (kernel + gpio/mfd/i3c + two samples) 47 / 37, FreeRTOS Zynq demo 22 / 13 —
##       all of them zero before, because nothing in the layer modelled interrupt context.
##
##   The stage cache is a separate mechanism and was bumped with it (`_LockHarvester`
##   stage_version 3 -> 4): that makes one stage's payloads cold, while this makes an already
##   BUILT index report itself stale. Both were owed by f037905/b11ffab and neither was paid,
##   so an index built by 1.0.33 holds the pre-change rows and nothing about its source changes
##   to trigger the query-time auto-refresh — the same answer-a-new-question-with-silence case
##   versions 2, 4 and 5 each record.
## 7 (clew 1.0.35) — gh#47's two follow-ups change rows for identical source, and an index
##   built by 1.0.34 reports itself current while holding the old ones:
##
##     * `threads` holds the handlers named by a board macro (`ISR_GPIOTE`, `TIMER_0_ISR`) and
##       the msp430 `ISR(VECTOR, name)` registrations, and a definition-form site now resolves
##       its entry by (path, line) rather than by name, so rows that carried no entry — and
##       therefore no closure — now carry one. Measured on RIOT at its pin: 104 interrupt rows
##       against 79, and 14 entry-less rows against 5.
##     * `context_conflicts` holds different `confidence` values and a qualified `detail`: a
##       path through a name this index defines more than once is reported `low` rather than
##       `medium`, which is 9 of RIOT's 12 conflicts.
## 8 (substrate PR 2b) — identical source now yields different rows, and an index built
##   before it would report itself current while missing them:
##
##     * JavaScript / TypeScript files have `path`, `memberdef` (dg_source='parse'),
##       `compounddef`, `member` and `compoundref` rows from the parse-built front end
##       (clew/synth.py), and their call sites come from jsast — before this they had no
##       rows at all, and a JS-only repo still ran doxygen for nothing.
##     * binary files and the repo's toolchain.toml / suppress.toml exclusions leave the index.
##     * C AND C++ ROWS MOVE TOO, which is the half of this bump a reader is most likely to be
##       surprised by: the languages that did not change front ends still report differently,
##       because the substrate's tree-sitter-c went to 0.24 and its ERROR RECOVERY changed.
##       Measured on the mbedtls acceptance target, 1.1.0 audit:
##
##         - 7 AST-recovered functions LOST. These were recovered from source doxygen never
##           emitted, so they are `provenance='ast'` rows, and the 0.24 parser declines to
##           recover where 0.23 guessed.
##         - two `ssl_parse_*` functions GAINED, for the same reason read the other way: the
##           new recovery resolves a construct the old one abandoned.
##         - three FABRICATED `if` functions removed, and roughly 30 leaked locals with them.
##           These were never real symbols — a mis-recovered `if (…)` presented as a function
##           definition — so this is the delta a consumer most wants and the one that looks
##           like a regression in a raw row count.
##
##       Net on that target the function count BARELY MOVES while the set changes in four
##       directions at once, which is why the v7 -> v8 comparison for this release diffs file
##       lists and symbol SETS before row counts: a net-zero count would hide a swapped set.
##
##       A SECOND TARGET, because mbedtls alone reads as a net LOSS and that is not the rule.
##       Measured on sassafras-class (C++ with a vendored doctest, 2,530 files) against a
##       baseline rebuilt by 1.0.39 from the same source minutes earlier, so the only variable
##       is this code:
##
##         - +190 symbols from `.js`, every one `dg_source='parse'` — the front end above.
##         - +115 from `.h`, +15 `.cpp`, +4 `.c`, of which 102 are `dg_source='ast'`. So the
##           0.24 recovery GAINED AST symbols here where mbedtls lost them. Error recovery
##           changed, not weakened: it recovers differently, and which way a given tree moves
##           is not predictable from the version alone.
##         - -4 symbols: `ArrayType`, `UT`, `beginPos`, `ret`. The last two are leaked locals
##           and the first two mis-recovered type names — the fabrication class above, removed.
##
##       And two targets where NOTHING moved: RIOT (1,258 files, 33,720 memberdefs) and
##       entropic (748 files, 13,068) were byte-identical across the bump. A C-heavy tree is
##       not evidence either way until it is measured; "expect RIOT to move" was predicted for
##       this release and was wrong.
## 9 (1.3.0) — two changes to rows an existing index already holds, taken as ONE bump because no
##   release separates them; an index built before either would report itself current and answer
##   from the old rows:
##
##     * `unresolved_inbound` credits a DISPATCH FAMILY — one method name across classes sharing a
##       base — where it used to credit only a single identity. A method reached through an
##       interface with two implementations (a real one and a test double, routine under
##       dependency injection) read `callers_unresolved: 0` on both, a false measurement. Measured
##       before shipping, share of inbound-less functions now carrying a count: entropic 0.8% ->
##       5.6%, self 2.4% -> 3.2%, mbedtls 3.3% -> 3.5% — against the 87% the withdrawn
##       credit-every-candidate rule produced.
##     * `call_edges` holds `source='jsx'` rows: a component rendered in JSX (`<Card />`) is a use
##       of it. Before this a component reached only through JSX had no inbound edge, so "where is
##       it used" answered nothing and liveness read it as dead. `stage_version` moved to 9 for the
##       same reason, since a JS/TS payload cached without these sites would otherwise be reused.
##     * `generated_files` holds `self-declared:` rows — a file whose own banner or path says it is
##       generated, recorded by its EXACT path (never the basename join CMake rows use), and
##       ranked below hand-written code in search. Precision measured first: 23 flagged across
##       ~10,000 tracked files in four repositories, zero false positives.
##     * a React component wrapped in `forwardRef` or `memo` is a function row. Found by the
##       mattermost-mobile real-tree check: `NavigationHeader`, rendered from eight files, had no
##       definition, so its `jsx` sites resolved to nothing. The JS/TS definitions stage moved to
##       `stage_version` 2 so a cached payload without these rows is not reused.
##     * TypeScript mixin classes (`const M = (s: T) => class extends s {...}`) are classes:
##       named for their binding, based on their declared `Constructor<X>` constraint, with their
##       members as definitions. Found by auditing mattermost-mobile, where all 330 such members —
##       its whole REST client and database operator — had no row.
##     * a qualified call the class cannot answer is looked up in its declared bases, nearest first
##       (`this.doFetch()` in a subclass of `ClientBase`), and refuses on a same-distance tie.
##     * a name bound to a wrapper around a function literal is that function, whatever the wrapper
##       is called (`typedMemo`, `debounce`, ...) — owner's ruling over an allowlist — and an IIFE
##       binds the function it returns. Excluded by construction, not by name lists: callbacks
##       CONSUMED by spec-defined calls (`.map`, `.then`, `setTimeout`), methods on local values
##       (`x.pipe(...)`, RxJS), and destructuring patterns.
##     * interface method and function-typed property signatures are bodiless DECLARATION rows,
##       so a call through an interface has the interface half of its dispatch family; and a
##       module-level object's function-valued properties are definitions of its binding.
##     * a named closure inside a function is a definition scoped under it (`outer.inner`), and a
##       bare call resolves lexically first — the innermost enclosing scope declaring the name —
##       for parse-built definitions; a `use[A-Z]` hook other than `useCallback` binds a value.
##     * a JS/TS member call reaches a non-method only through what holds it — an imported
##       module or the owning object; any other receiver is contrary evidence. On mattermost,
##       unresolved inbound sites 4,224 -> 2,259, built-in collisions like `latinise.map` gone.
##     * a typed TS class member (`svc: UserService`, `constructor(private svc: UserService)`)
##       is a variable row with its type; a call through one typed as an INTERFACE is a fuzzy edge
##       to each implementation — bounded by the declared type, never picking the bound one.
##     * every JS/TS file has a `__module__` function row spanning it, so a call in module-level
##       code (HOC wiring, `export default` chains) has a caller instead of being dropped. Found
##       by the 1.3.0 grid: `observeCanViewArchivedChannels` showed no callers on mattermost.
##     * a class composed by a heritage call (`extends mix(Base).with(A, B)`) has every argument
##       class as a base; mattermost's `ServerDataOperator` recorded none.
##     * a `code_text` FTS5 table holds every function's body terms (contentless — snippets are
##       read from the file), behind `search(corpus='code')`. An index without it says so.
##     * the code corpus also indexes compound identifiers' parts (`retryLimit` -> `retry limit`),
##       stems words (porter), and ranks test-scope code last; `e2e/` and `*.e2e.*` are test scope.
##     * a call site is credited to the INNERMOST function containing it, not the first in list
##       order, which was an accident of row order and credited a mixin's calls to its factory.
## 10 (2.0.0) — `requirement_links`: a catalogue entry's `satisfies:` ids, one row per link
##   (GH #68). An index built before it has no table, so a requirement's dossier would carry no
##   `satisfies` / `satisfied_by` while reporting itself current; the bump makes it rebuild.
## 11 (2.0.0, round 4 R9) — `req_test_edges` holds only functions in TEST CODE (the resolved
##   test scope). Before it, a production function whose path contained "test" or whose name
##   began `test_` was its requirement's covering test (`mark_test_scope`, `test_id` on clew), so
##   an index built at 10 keeps those rows; the bump makes it rebuild.
## 12 (2.0.0, round 5 4d-0) — a Python call through an alias of a PACKAGE (`from .. import query
##   as q; q.dossier()`) resolves to the one same-named function inside that package. Before it,
##   no edge was made, so clew's own MCP flows stopped at the query layer; an index built at 11
##   lacks those edges, and the bump makes it rebuild.
## 13 (2.0.0, the single index-row bump of the 2.0.0 plan, P2) — new layers and rows: `owners`
##   (CODEOWNERS / MAINTAINERS), and every further P2 layer landing under this same number
##   before the cut (file licences, kernel-doc, #if polarity, declared blocking primitives,
##   languages.extensions). Nothing ships between those commits, so an index built mid-way is
##   never published as current; an index built at 12 lacks the layers and rebuilds.
## 14 (2.1, the index pair, owner Q/A 2026-11-24): `generated_files.arg_resolved` (CMake arguments
##   expanded where the build file alone settles them) and thread lifecycle on `threads`. Nothing
##   ships between the two commits, so an index built between them is never published as current.
## 15 (2.6, clew#92): the `ffi_bindings` layer and `call_edges.source = 'ffi'` (a Python call to a
##   ctypes binding, linked to the C function its symbol names). An index built at 14 lacks both.
## 16 (2.6, clew#72 D4): `event_roles` (each function's own topic and role, one-sided topics
##   included) and `event_contexts` (`@context <REQ> key:value`), for declared-flow step resolution.
## 17 (2.7, clew#85 item 1): `requirements.variants`, the build variants a catalog entry names.
CLEW_BUILD_VERSION = 17


## @brief Stamp the build version, scope, coverage and preprocessor config into build_meta.
## @param db_path Path to the built clew.db.
## @param version Version to stamp (defaults to CLEW_BUILD_VERSION).
## @param scope Optional {key: value} provenance for WHY this file set was indexed.
## @param coverage Optional {key: value} measurement of how much of it yielded symbols.
## @param preprocessor Optional {key: value} record of WHICH VARIANT was indexed.
## @param kconfig Optional {key: value} record of WHICH VARIANTS EXIST, and how the parse went.
## @param refresh Optional {key: value} record of WHAT THIS BUILD COST to run.
## @param options Optional {key: value} record of WHICH TIER chose each layered setting.
## @param diagnostics Optional {key: value} record of WHAT THE BUILD LOOKED FOR AND DID NOT FIND.
## @param data_model Optional {key: value} record of the generated DATA MODEL the repository declares.
## @param declaration Optional {key: value} record of the DOCUMENT an operator stated for this build.
## v14: docstring names the real scope sources (2.0.0, PG4)
## v15: the `revision` section (clew#71 part A)
## @version 15
## @req REQ-DDB-PIPE-005
## @req REQ-DDB-CONFIG-006
## @req REQ-DDB-CONFIG-007
def write_build_signature(
    db_path: Path | str,
    version: int = CLEW_BUILD_VERSION,
    scope: dict[str, str] | None = None,
    coverage: dict[str, str] | None = None,
    preprocessor: dict[str, str] | None = None,
    kconfig: dict[str, str] | None = None,
    refresh: dict[str, str] | None = None,
    options: dict[str, str] | None = None,
    diagnostics: dict[str, str] | None = None,
    data_model: dict[str, str] | None = None,
    declaration: dict[str, str] | None = None,
    tool: dict[str, str] | None = None,
    revision: dict[str, str] | None = None,
) -> None:
    """WHY THE FILE SET IS WHAT IT IS, recorded rather than only logged.

    `scope.DerivedScope` already carries the source (`clew-declaration` /
    `doxyfile` / `whole-repo`), a human-readable reason, and the roots and excludes — and its own docstring
    says it exists "so the BUILD LOG can always say which scope was used and why". The log is
    gone by the time anyone queries the index, so a consumer could see WHAT was indexed and
    never WHY.

    Measured on the entropic acceptance grid: the raw arm scored 3/3 on "checks the Doxyfile
    and reports that its INPUT does not list examples/" and the index arm 1/3 — the only
    clearly actionable gap in 56 marks. An agent could not ask why a file was or was not
    indexed, because nothing in the database answered it. `build_meta` held exactly one key.

    Written under a `scope.` prefix so the namespace stays legible as build_meta grows, and
    absent rather than empty when no scope was derived — a missing key means "not recorded",
    which is honest, while `scope.source=""` would read as a decision that was made and was
    blank.

    COVERAGE rides along for the same reason, and against the same defect: index SIZE
    was reported and index COVERAGE was not, so a build could announce thousands of
    functions for a target whose index held almost none of the library (gh#6 — 184 of
    221 implementation files yielded at most one symbol, and nothing said so). A
    coverage number that lives only in a build warning is gone by query time exactly
    as the scope decision was.

    Every section is namespaced and written by the same prefixing pass, so a further
    section is a one-line change rather than another copy of this loop. gh#17 was that
    one line, and it is the third leg of the same argument: `scope.*` says WHICH FILES
    were indexed, `coverage.*` says how much of them yielded anything, and
    `preprocessor.*` says WHICH VARIANT of them the index describes. A multi-variant
    codebase — anything with a config header — produces a different set of FUNCTIONS per
    configuration, so without that last section two indexes of one repo can disagree
    about whether a symbol exists at all and nothing in either explains it.

    `kconfig.*` is the FOURTH leg and the one that is not about this build at all.
    `scope.*` says which files were indexed, `coverage.*` how much of them yielded
    anything, `preprocessor.*` which variant of them this index describes — and
    `kconfig.*` says which variants the repository HAS, which is a fact about the
    repository rather than about the index. It carries `kconfig.error` for the same
    reason `preprocessor` records a macro count of zero: a Kconfig that was found and
    could not be parsed is a finding, and it is the finding a Zephyr application
    indexed outside its west workspace produces.

    `refresh.*` is the FIFTH leg and the only one about the BUILD rather than about the
    repository or the index's contents: what this run cost in wall milliseconds, how many
    files it reprocessed, and how many it took from cache. Same argument as the other
    four, one step further — a cost that lives only in a log line is gone by the time an
    agent has to decide whether correcting a stale index is worth it, and an agent that
    cannot measure the correction estimates it badly (gh#9: two acceptance marks demanding
    a measured number, missed in 9 of 9 cells at every model tier).

    It is also the section most exposed to the falsy-drop rule below, because a fully
    cached build legitimately reprocesses ZERO files and a small build legitimately takes
    under a millisecond. Callers pass strings; `"0"` survives where `0` would not.

    `options.*` is the SIXTH leg and the first that records a DECISION rather than a
    measurement (gh#319). The other five say what was indexed, how much of it yielded
    anything, which variant it describes, which variants exist and what the run cost;
    this one says which precedence TIER supplied a layered setting — an operator's
    flag, the target's declaration, or our own provisional guesses. Without it a
    liveness split computed from a repo's declared dispatch vocabulary is
    indistinguishable from one computed from `%handler%`, and the whole point of
    resolving in tiers is lost the moment the winner is not written down.

    Its values come from `tiers.options_meta`, which accepts only `LayeredResolution` and
    `DocumentResolution` objects — so this section cannot be populated from values whose
    provenance was discarded on the way here. A `DocumentResolution` also carries the
    stated manifest itself, as canonical JSON, because a tier-1 statement is REPLAYED onto
    a later build (gh#364) and a policy that is applied but never recorded is discarded by
    the next refresh, which then reports success over a different one.

    `diagnostics.*` is the SEVENTH leg and the only one that records what is NOT in the
    index (gh#320). The other six describe rows that exist; this one names the accessor
    families and event alias tags the build searched for, did not claim, and therefore
    wrote no rows for. It carries its counts as STRINGS for the reason the falsy-drop rule
    above demands and `refresh` already illustrates — the zero is the measurement here, so
    dropping it would leave "searched and found nothing" indistinguishable from "never
    looked", which is the exact ambiguity the section exists to remove.

    `data_model.*` is the EIGHTH leg (gh#351) and, like `kconfig.*`, it describes the
    REPOSITORY rather than the index: which generated data model the repository declares, how
    many keys and classes it carries, and how many of those keys the code was observed to
    touch. Its refusals are the actionable half — `data_model.manifests_unlisted` says
    manifest documents were found and declined for want of a key list to vouch for them,
    which is the difference between a repository with no data model and one whose model
    nothing selects. Counts are STRINGS for the falsy-drop reason above.

    `declaration.*` is the NINTH leg, and it is the only one that records what an OPERATOR
    stated rather than what the repository contains. `options.*` records which TIER won per
    option, which is not the same claim: a document stated with `--declare` can be applied,
    recorded per-option, and then partly LOST on a later build, because only tier-1 statements
    replay and a section added to the document after that build never reaches the index at all.
    Measured 2026-08-14 on the mbedtls acceptance target, and it invalidated a graded run: the
    committed declaration declared `locks`, `vendored` and `preprocessor`; the graded index
    held `options.locks.tier=explicit` (replayed from an older build) and
    `options.predefined.tier=heuristic` with no `vendored` row anywhere. The measurement looked
    healthy from every angle a reader had, because nothing recorded WHICH DOCUMENT was stated.

    CONTENT-ADDRESSED, and no per-section knowledge. `stated_sha256` is over the document's
    bytes and `stated_sections` names its top-level keys, so a checker compares the file it
    holds against the build with no map from section name to the evidence that section leaves.
    That absence of a map is the point: `preprocessor:` lands as `options.predefined.*` and
    `vendored:` leaves no `options.*` row at all, so any such map is a second vocabulary free
    to drift as sections are added — and the section it forgot would be the silent one.

    NO PATH IS STORED. The stated document lives in the CONSUMER'S tree, not the target's, so a
    path here would publish the builder's machine layout over MCP — the disclosure that forced
    the build-version-9 bump, one key further out. A sha and a section list identify the
    document exactly without saying where on disk it sat.

    @brief Stamp the build version and optional scope, coverage, preprocessor, kconfig, refresh, options, diagnostics, data_model, declaration and tool sections.
    @version 14
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS build_meta (key TEXT PRIMARY KEY, value TEXT)")
        rows = [("build_version", str(version))]
        ## Falsy values are DROPPED, so an absent key honestly reads as "not recorded"
        ## rather than as a decision that was made and was blank. Coverage therefore
        ## passes its numbers as STRINGS — a measured zero must be recorded, and `"0"`
        ## is truthy where `0` is not.
        for prefix, section in (
            ("scope", scope),
            ("coverage", coverage),
            ("preprocessor", preprocessor),
            ("kconfig", kconfig),
            ("data_model", data_model),
            ("refresh", refresh),
            ## Imported rather than spelled again, because `cli` READS this section
            ## back to replay a recorded statement and a drifted prefix would replay
            ## nothing while the stamp still looked healthy. The four literals above
            ## predate the constant and are written once here and once in `cli`;
            ## churning them is unrelated work.
            (OPTIONS_META_PREFIX, options),
            ## A LITERAL, deliberately, though `diagnostics.META_PREFIX` exists. Importing
            ## it here would pull `shared_key_edges` and `event_edges` — and tree-sitter
            ## behind them — into every import of this near-leaf module. The drift that
            ## constant guards against is instead pinned by a ROUND-TRIP test, which
            ## catches a divergence in either spelling rather than only in this one.
            ("diagnostics", diagnostics),
            ## The NINTH leg (P0.1). Prefixed here rather than by its producer for the same
            ## reason every other section is: one prefixing pass means a further section is a
            ## one-line change, and a reader learns the whole namespace from this tuple.
            ("declaration", declaration),
            ## The TENTH leg (B4, 1.1.0 merge review), and the only one that is a fact about
            ## the BUILDER rather than about the repository, the boundary or this index's own
            ## rows. `lang-parsing-substrate` reads every byte of every target, and the
            ## build-version-8 note below is a measured record of one of its upgrades moving
            ## an index — so without this an index that changed because the PARSER changed
            ## was indistinguishable from one that changed because the code did, which is the
            ## ambiguity every other section here exists to remove.
            ("tool", tool),
            ## The ELEVENTH (clew#71 part A, 2.5): the commit the index was built from and whether
            ## the tree was dirty, so a reply can say what it answers from.
            ("revision", revision),
        ):
            rows += [(f"{prefix}.{k}", v) for k, v in sorted((section or {}).items()) if v]
        conn.executemany(
            "INSERT INTO build_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


## @brief Read the build version stamped into a DB, or None if absent/unreadable.
## @param db_path Path to a clew.db.
## @return Stamped version int, or None when missing or unreadable.
## @version 2
## @req REQ-DDB-PIPE-005
def read_build_signature(db_path: Path | str) -> int | None:
    row = None
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute(
                "SELECT value FROM build_meta WHERE key = 'build_version'"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        row = None
    if not row:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return None


## The table every built index has, whatever else is missing. Layer tables are
## conditional — a repo with no locks has no `lock_acquisitions` — but doxygen
## always produces `memberdef`, so it is the one honest "is this an index at all"
## probe.
_INDEX_SENTINEL_TABLE = "memberdef"


## @brief Why a path is not a usable index, or "" when it is one.
## @param db_path Path that is supposed to hold a built index.
## @return A human-readable reason, or "" when the database is usable.
## @version 2
## @req REQ-DDB-PIPE-005
def index_unusable_reason(db_path: Path | str) -> str:
    """ONE rule, in one place, because there were two behaviours and the wrong one
    shipped in the more visible surface.

    `sqlite3.connect` on a nonexistent path CREATES an empty database. Nothing
    raises; every `table_exists` guard downstream correctly answers False; and the
    HTML explorer emitted a structurally valid document describing zero functions.
    That is worse than a traceback: a traceback is a question, and a plausible
    empty report is a wrong answer. The proposer already refused a zero-byte
    `clew.db` for exactly this reason — this makes that the shared rule rather than
    one module's good habit.

    Deliberately NOT used by `query/_common.connect`. The query layer's contract is
    the opposite one and was settled on purpose: it DEGRADES on a partial database
    so a consumer gets empty results rather than an exception, since a stale index
    missing a later layer is a normal thing to query. This helper is for surfaces
    that PRODUCE something — an emitted document, a served page, a build — where
    proceeding means publishing a falsehood.

    Returns a reason rather than raising or returning a bool: the caller decides
    the exit code and gets a message it can print next to a rebuild command,
    without either restating the checks or losing which one failed.

    @brief Judge whether a path holds a usable index, and say why not.
    @return Reason string, empty when usable.
    @version 2
    """
    path = Path(db_path)
    return _filesystem_problem(path) or _sqlite_problem(path)


## @brief Why a path could not be a database at all, before opening it.
## @param path Candidate index path.
## @return Reason string, empty when the path is at least a non-empty file.
## @version 1
## @utility
def _filesystem_problem(path: Path) -> str:
    """Checked in this order because each step is the precondition for the next:
    `stat()` raises on a missing path, so the existence test cannot be folded in
    alongside the size test.

    Written as one assignment rather than early returns to stay inside the
    max-3-returns standard — which caught the first draft of this function at six.

    @brief Judge a candidate path without opening it as a database.
    @return Reason string, empty when the path could be a database.
    @version 1
    """
    problem = ""
    if not path.exists():
        problem = f"no database at {path}"
    elif not path.is_file():
        problem = f"{path} is not a file"
    elif path.stat().st_size == 0:
        problem = f"{path} is zero bytes — an earlier build almost certainly failed partway"
    return problem


## @brief Why an existing file is not a readable index, once opened.
## @param path A path already known to be a non-empty file.
## @return Reason string, empty when the file is a database holding the sentinel table.
## v2: read-only URI quoted (2.9, #93 I8)
## @version 2
## @utility
def _sqlite_problem(path: Path) -> str:
    """Opened READ-ONLY via a `file:` URI on purpose: the whole point of this
    helper is that the ordinary `sqlite3.connect(path)` CREATES a database, so
    probing with the same call that causes the bug would be self-defeating.

    @brief Probe an existing file for the index sentinel table.
    @return Reason string, empty when it is a usable index.
    @version 1
    """
    try:
        conn = sqlite3.connect(ro_uri(path), uri=True)
    except sqlite3.Error as exc:
        return f"{path} cannot be opened as a database ({exc})"
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (_INDEX_SENTINEL_TABLE,),
        ).fetchone()
    except sqlite3.Error as exc:
        return f"{path} is not readable as a database ({exc})"
    finally:
        conn.close()
    return "" if row else f"{path} has no {_INDEX_SENTINEL_TABLE} table — it is not an index"


## @brief Record the commit the index was built from, and whether the tree was dirty (clew#71 A).
## @param output The index.
## @param repo_root The repository.
## @return None; nothing is recorded outside a git checkout.
## @version 1
## @req REQ-DDB-INDEX-002
def stamp_revision(output: Path, repo_root: Path) -> None:
    """DIRTY INCLUDES UNTRACKED FILES: the index reads them, so an untracked file changes what it
    answers from as much as an edit does. Ignored files are not counted. Through `git_argv` and
    `git_env`, as every git call is, so the repository's own config runs nothing.

    ABSENT OUTSIDE A CHECKOUT, never an empty or invented commit: a reply then carries no
    `revision` at all.

    ONE FUNCTION FOR BOTH PATHS: the full build and the fast tier (which skips the pipeline)
    each call it, so the stamp always describes the tree the index last read.

    @brief Stamp the revision.
    @return None.
    """
    import subprocess

    from ._common import logger
    from .gitenv import GIT_TIMEOUT_SECONDS, git_argv, git_env

    def run(*args: str) -> str | None:
        ## BOUNDED, as every subprocess here is (test_security_surface): a huge or hostile tree
        ## must not hang the build. A timeout records no revision rather than a guessed one.
        try:
            done = subprocess.run(
                git_argv(*args),
                cwd=repo_root,
                env=git_env(),
                capture_output=True,
                text=True,
                check=False,
                timeout=GIT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            logger.warning("revision: git %s timed out after %ss", args[0], GIT_TIMEOUT_SECONDS)
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    commit = run("rev-parse", "HEAD")
    status = run("status", "--porcelain")
    if not commit or status is None:
        logger.info("revision: %s is not a git checkout with a commit; none recorded", repo_root)
        return
    write_build_signature(output, revision={"commit": commit, "dirty": "1" if status else "0"})
