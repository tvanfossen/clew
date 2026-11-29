# #80 guard impact: name why an exported function has no caller

status: landed (2.4)
milestone: v2.4.0

## Problem
On entropic (clone 0e16557, whole history, at 2.3.0's C2 commit; scratchpad c2-after.json), 9 of
the 52 unmapped `include/` functions are `entropic_inference_*`, for example
`entropic_inference_info` (`include/entropic/interfaces/i_inference_backend.h:265`). Every one
reads "no @req caller within 3 calls", the same reason a missed edge gives.

They are not missed edges. They sit inside the header's `extern "C" {` block (line 35), which is
the C ABI a backend PLUGIN implements outside the repository. A grep of entropic 806c87e finds no
definition and no caller anywhere in the tree. Nothing in this repository can ever call them, so
"no caller within 3 calls" sends a reviewer hunting for an edge that does not exist.

A second case needs the same treatment: a function DEFINED here and exported for consumers outside
it, such as a library's public entry point, with no caller inside the repository.

## Change
Two new `reason` values on `unmapped` rows in impact.json and in the markdown report. The keys
are unchanged and schema_version stays 1, because `reason` is already free text.
- **`declared here, defined outside the repository`**: the function has a declaration row and
  no definition anywhere in the index, and nothing calls it.
- **`public entry point, called from outside the repository`**: the function is defined, has no
  caller within reach, and is either inside an `extern "C"` linkage block or in a file matched by
  the declared public-API globs (`wiki.api`, the PAPI scope since 2.0.0).

No macro is guessed: `ENTROPIC_EXPORT`-style macros vary by project. A repository without a
`wiki.api` declaration gets only the `extern "C"` signal, and that is disclosed in GUARD.md.

The rows STAY unmapped. This changes the explanation, not the verdict: a public entry point with
no `@req` is still untraced, and the guard keeps saying so.

## Not changed
- What counts as covered.
- The via walk.
- Callers outside the repository are never inferred.

## Tests (RED first)
- A C++ fixture with an `extern "C"` declaration-only function: the reason is
  `declared here, defined outside the repository`.
- A defined function in a `wiki.api` glob with no caller: `public entry point ...`.
- The same function outside the globs and outside `extern "C"`: the existing reason.
- A declaration-only function that IS called: not reported here at all; it follows the normal
  path.

## Measurement
- entropic, whole history: a count per reason (expected: 9 declared here, defined outside),
  with each row checked against the source.
- The same report on mbedtls, which has a large public C API.
- No index rebuild is needed: the extern "C" span is read from the syntax tree at report time,
  or from an existing layer if one already holds it. This is decided in the implementation and
  disclosed.

## Decisions (owner Q/A 2026-11-29)
1. **`extern "C"` alone counts.** A defined function inside a C linkage block, with no caller
   within reach, is a public entry point whether or not `wiki.api` is declared. The `wiki.api`
   globs add the C++ public surface.

## As built (2.4)
Vetting on entropic changed four details, none of them widening scope:
- Every edge confidence counts as a caller here. ReconnectPolicy's callers are fuzzy and it was
  first labelled a public entry point.
- A thread entry has a caller, its spawn site (monitor_loop and others).
- doxygen cross-references between a declaration and its definition, and from bodiless
  declarations, are not callers.
- A private or protected method is never a public entry point, and an overridden virtual gets
  neither reason (ToolBase::execute: pure virtual, 49 overrides).

The proposal said 9 `entropic_inference_*` functions; the count is 8.
