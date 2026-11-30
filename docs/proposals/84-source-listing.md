# #84 A source listing per file in the wiki (PAPI gap 4)

status: approved (owner Q/A 2026-11-29)
milestone: v2.4.0

## Problem
entropic's PAPI gap report (2.0.0), gap 4: "SOURCE_BROWSER gave a code view per file. That's
lower priority, since the `sym` pages and `dossier` cover most of what it was used for." Gaps
1-3 landed in 2.0.0 (19f439fb). After dropping doxygen's HTML, entropic has no whole-file view of
a header: the API page shows declarations one at a time, and the sym pages show bodies inside
`<details>`.

## Change
- A **listing page** per file in scope: the whole file with line numbers, highlighted by the
  same Pygments lexer the sym pages use, and an anchor on every line (`#L42`).
- **Links both ways**:
  - each declaration line in the listing links its name to the symbol's API entry (or sym
    section);
  - each API entry and sym section gains "source", linking to `listing#L<line>`.
- **Audiences**: `exclude_bodies` withholds listings, as it withholds bodies today.
- **Scope**, set by `wiki.source_listing`: `api` (the `wiki.api` files), `all` (every indexed
  file) or `none`. The default is your decision (below).
- Not in the main search index, like test pages, to keep `searchindex.js` small.

## Not changed
- No cross-referencing of every identifier in the listing (doxygen's hyperlinked source); only
  declaration lines link.
- `.md` / prose files.

## Tests (RED first)
- A `wiki.api` header gets a listing with line anchors, and its API entry links to the
  declaration's line.
- `exclude_bodies` produces no listing.
- `none` produces no pages.
- `all` covers a non-API source file too.
- Listing pages are absent from the search index.

## Measurement
Site size and file count before and after on clew, entropic (86 API headers) and
sassafras-class. Build time. One browser check at 1440 and 390 px.

## Decisions (owner Q/A 2026-11-29)
1. **Default scope `api`**: the declared `wiki.api` files. `all` and `none` are available through `wiki.source_listing`.
