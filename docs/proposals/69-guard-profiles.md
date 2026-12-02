# #69 Guard profiles: per-path rules, kernel-doc, patch headers, and functions a patch changes

status: landed (2.8)
milestone: v2.8.0

## Problem
A repository that carries Linux kernel code cannot gate it as ordinary C, for three reasons:
- kernel C documents functions with kernel-doc (`/** name() - summary`, `@arg:` lines,
  `Return:`), and upstream refuses per-function `@version` / `@req` tags;
- a patch series (`patches/*.patch`, quilt or `git format-patch`) is the unit of work, and its
  traceability lives in the patch HEADER (a tracking id, an upstream status, a removal condition),
  not in function comments;
- the gate has no per-path profile, so such a repository exempts its C wholesale, removing the
  documentation gate where it matters most.

The index has parsed kernel-doc since 2.0 (S6, `clew.kerneldoc`, its own `kerneldoc` table); the
gate never learned it.

## Change
1. **Per-path profiles.** `guard.validate.paths: {"drivers/**": kernel-doc, "patches/*.patch":
   patch, "scripts/**": doxygen, "vendor/**": none}`. The first matching glob wins, in the order
   written, and an unmatched file keeps the default (`doxygen`). `none` is not checked, and is
   counted and named in the skip report like a `validate.exclude` match, never silent.
2. **The kernel-doc profile (C).** A function needs a kernel-doc block, read with the index's own
   parser (`clew.kerneldoc.parse_kerneldoc`), so the two never disagree:
   - its name matches the function;
   - it has a description;
   - every parameter is documented (`@name:`) and none documents a parameter that does not
     exist, so no `@arg:` is extra;
   - a `Return:` section when the function returns a value (not `void`).

   `@version` and `@req` are not required and not refused. The version-bump rule does not apply,
   because the profile carries no version.
3. **Patch-header validation (`patch` profile).**
   `guard.validate.patches: {fields: {Upstream-Status: "^(Pending|Submitted|Accepted|Backport)$",
   Tracking-Id: "^REQ-[A-Z]+-[0-9]+$", Remove-When: ".+"}, catalog_field: Tracking-Id}`.
   - Each field is a `Key: value` line in the header: everything before the first `---` /
     `diff --git` line, which is where `git format-patch` trailers and quilt headers live. Its
     value must match its regex.
   - A missing field and a value that does not match are each a violation, naming the patch and
     the field.
   - `catalog_field` names the field whose value must be a requirement in the catalog, as `@req`
     is checked.
4. **Functions a patch changes (item 4), REPORTED, NOT GATED.** `clew guard impact` gains, per
   patch file in the change set, the C functions its hunks ADD and REMOVE. They are read from the
   hunk text alone, with no checkout and no applied patch: a definition line among `+` lines is
   added, and among `-` lines is removed (tree-sitter on the hunk's side, the gate's own C
   parser). A function present on both sides is modified. It is listed under
   `patch_functions` in impact.json. This is additive, and the impact schema_version stays
   unless a key changes.

## Not changed
- Without `guard.validate.paths` every file is checked exactly as today.
- The index is unchanged: kernel-doc rows already exist.

## Tests
Each RED first:
- profile precedence: first match wins, unmatched is the default, `none` counted and named;
- kernel-doc: a good block passes; a missing description, an undocumented parameter, an extra
  `@arg:` and a missing `Return:` on a non-void function each fail, naming themselves;
  `@version` is not required;
- patch headers: every field present and matching passes; a missing field, a non-matching value,
  and a `catalog_field` naming no requirement each fail; the header ends at `---`;
- patch functions: a hunk adding `foo`, removing `bar` and modifying `baz` reports exactly those
  three, from the patch file alone.

## Measurement
A fixture modelled on the issue (a kernel driver directory, a quilt series, a tooling script),
plus a real public kernel-style tree if one is in reach (counts of each violation class).

## Decisions for the owner
1. `none`: counted and named in the skip report (recommended), or silently skipped like a
   dot-directory.
2. kernel-doc `Return:`: required for non-void functions (recommended; kernel-doc's own rule), or
   never required.
3. Patch header scope: lines before the first `---` / `diff --git` (recommended; the format-patch
   and quilt convention), or the whole file.
4. Item 4: reported in impact.json, not gated (recommended), or also a gate rule (a patch that
   adds a function must document it in the same patch).

Owner Q/A 2026-12-02: 1. `none` is counted and named in the skip report; 2. `Return:` is required for non-void functions; 3. the patch header is the lines before the first `---` / `diff --git`; 4. patch functions are reported in impact.json, not gated.

## As built
- Items 1-3 (4e4d6b6b):
  - `guard.validate.paths`, first match wins through the gate's own glob semantics; `none` is
    named in the skip report;
  - `kernel-doc` is read with the index's own parser. A summary-less head is reported as
    "no description", by the gate reading the comment above, without changing the parser;
  - `patch` checks the header before `---` / `diff --git`, with `catalog_field` checked against
    the same id set as `@req`.
- Item 4 (this commit): clew/guard/patchfuncs.py rebuilds each hunk's old side (context plus `-`)
  and new side (context plus `+`) and parses both with the gate's C parser, under the gate's
  defaults, not the repository's config. It reports a definition on a `+` line with no old
  counterpart as added, the reverse as removed, and a function on both sides with a changed line
  as modified. `patch_functions` is in impact.json, additive (schema_version 1;
  docs/wire-keys.json regenerated).
