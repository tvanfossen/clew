# #78 A full build over an existing index differs from a fresh full build

status: landed (2.4)
milestone: v2.4.0

## Problem
Reproduced at HEAD e771557a (.claude/tmp/r5/repro78.py, `--shared` clones of clew, real CLI
builds). The edit appends one function to `clew/vocabulary.py`.
- D: full build, then the edit, then a full rebuild over that index.
- B: fresh full build of the edited tree.
- Control: two builds of the UNEDITED tree, the second over the first, against a fresh one.
  0 divergences, so the drift needs a changed file.

D against B, by `whole_db_diff`: `memberdef_param` 11,672 vs 11,671, `xrefs` 7,392 vs 7,402.
Compared by identity (name, file and line, plus parameter text) rather than rowid, those are
three separate things:

**(1) clew's splice relinks parameters to the WRONG rows.** The truth, from the source, is
`declaration_origin(source: object, section: str)` and `check(self, column: str)`. D gives
`declaration_origin(object site, str page)` and `check(self, str source)`: other functions'
parameter names. Cause: `doxygen_splice._insert_params`. When a parameter row's full tuple is
not in the working copy, it falls back to doxygen's unique key `(type, defname)`, compared with
`COALESCE(defname, '')`. SQLite treats NULLs as DISTINCT in a unique index. A Python parameter's
`defname` is NULL (raw doxygen db: 2,363 param rows, 514 distinct `(type, defname)` pairs), so
those rows can never collide, yet the COALESCE makes every NULL-defname `str` match the first
`str` row.

**(2) doxygen itself loses Python parameters, on a FRESH build too.** In its raw sqlite output
for the B tree, `check(self, str column)` has only `self`, and `declaration_origin`'s `section`
has no name. `argsstring` is correct. clew inherits the loss. `argc_of` (overload narrowing)
counts these rows, so `check` reads as one parameter.

**(3) Outbound references from the changed file are lost.** The 10 extra xrefs in B all run from
variables in `vocabulary.py` to namespaces defined in OTHER files (`clew.context`,
`clew.guard`, ...). The splice re-runs doxygen on the changed file plus the files that reference
it; files the changed file itself references are not in that subset, so doxygen cannot resolve
those names. This is the drift `splice_generation` already bounds (a full rebuild after N
splices) and documents as "doxygen resolving names against the files it can see".

## Change
- **(1), the defect:** the key fallback runs only when BOTH `defname`s are non-NULL, compared
  exactly (`type = ? AND defname = ?`): the only case doxygen's unique index can actually
  collide on, which is the gh#22 case it exists for. A NULL-defname miss inserts its own row, as
  doxygen's own output would.
- **(2), the decision is yours (below).**
- **(3), the decision is yours (below).**

## Not changed
The splice-generation ceiling.

## Tests (RED first)
- `_insert_params` with a working copy holding `str page` (defname NULL) and a subset row
  `str section` (defname NULL): `section` gets its own row. A `(type, defname)` collision with
  both non-NULL still reuses the row (gh#22's case, its test unchanged).
- The repro as a test: D against B on `memberdef_param` by identity, 0 differences.

## Measurement
- repro78 D vs B: (1) to 0. Report (2) and (3) as they stand after their decisions.
- The same repro on mbedtls and entropic (C/C++, where `defname` is often set).

## Decisions (owner Q/A 2026-11-29)
1. **(1) approved:** the key fallback runs only when both defnames are non-NULL, compared exactly.
2. **(2) recover from the syntax tree:** where doxygen's parameter rows for a Python function
   disagree with its signature, `memberdef_param` is written from the parsed `def`. The count is
   disclosed in `build_meta`.
3. **(3) measure, then decide:** prototype the wider subset (adding the files the changed file
   references), measure refresh cost on 4 repositories, and bring the figures back.

## As built
- **Part 1 (20d87b22):** the splice's key fallback is exact and skips NULL defnames.
  `declaration_origin` became right in the rebuilt index; `check` stayed wrong, because doxygen's
  own subset output mislinks it.
- **Part 2:** `clew/pyparams.py`, stage `py_params`. A Python function's parameter rows are
  rewritten from its `def` where doxygen's names disagree, and parameter rows no function links
  are removed. On clew: 861 functions rewritten. repro78 D vs B: `memberdef_param` and `param`
  are equal. Call edges on all 4 repositories: 0 lost, 0 gained. The fast tier leaves these rows
  under `doxygen_signatures` (named stale until a full refresh), as it did doxygen's.
- **Part 3:** the 10 xrefs ran to NAMESPACES (compounddef rows), and `_CLOSURE_EDGES` joined
  both xref ends to memberdef, so their files never entered the subset. One more closure edge
  (an xref to a compounddef) fixes it. Measured cost, full-tier refresh after a comment edit,
  median of 3, one run each: self -1.1%, mbedtls +1.1%, entropic +4.4%, mattermost +6.6%. The
  owner adopted it (Q/A 2026-11-29). repro78 with all three parts: 0 divergences, rebuilt
  against fresh, over the whole database.
