# #85 Variants, section-dropping audiences, a product table, Sphinx extensions, Ceedling coverage

status: landed (2.7)
milestone: v2.7.0

## Problem
The pilot behind #67 and #72 ships a partner-facing and an internal site for each product variant.
`clew wiki` 2.6 builds one site per repository:
- with one requirement set;
- with audiences that only REDACT (`exclude_bodies`, `exclude_requirement_text`, `exclude_owners`);
- with no in-repository product table;
- with a fixed Sphinx extension list;
- with measured per-test coverage only from LCOV with a `TN:` per test, which Ceedling's gcov
  plugin does not write.

## Change (five items, each its own commit)
1. **Variants (#72 item 4).**
   - A catalog entry may carry `variant: pro` (or a list); absent means every variant.
   - `clew wiki build --variant pro` shows only that variant's requirements and writes its own
     site (`<out>/<variant>/`).
   - `tests:` may name per-variant evidence, e.g. `junit: {pro: [build/pro/junit.xml]}`; a plain
     list applies to all.
   - `clew guard coverage --variant pro` counts that variant's requirements only.
2. **Audiences that select content (#72 item 5).**
   - `audiences.<name>.drop: [requirements, trace, impact, tests, api, sbom, architecture]` removes
     whole sections and their nav entries.
   - Prose gains an internal-only block (`::: {only} internal` in MyST, `.. only:: internal` in
     rst), kept only for an audience with `internal: true`.
   - A `wiki.flows` entry or a declared flow may say `internal: true`.
3. **An in-repository product table (#72 item 6, `requirements.master`).**
   - `requirements.master: {file: docs/product.csv, id: Section, columns: [Scope, Owner]}` (CSV or
     YAML), kept as its own table, with its own columns shown on a "Product" page.
   - Library requirements map to it by `satisfies` (already 2.1) or by a catalog field naming the
     master row (`master: <id>`).
   - A per-row disposition file (`requirements.master.dispositions`) adds a status and note per row.
4. **Sphinx extensions (#72 item 7).**
   - `wiki.sphinx: {extensions: [...], conf: {...}, paths: [...]}` is appended to the generated
     conf.py; paths resolve inside the repository.
   - An extension is the repository's own code running at build time, the same trust as
     `clew index` (docs/SECURITY.md), and is documented as such.
5. **Ceedling per-test coverage (#72 item 9).**
   - A documented recipe: one gcov run per test runner, each written as its own LCOV `TN:`.
   - Plus `tests.coverage_granularity: file`, which accepts per-test-FILE coverage and labels it
     "measured at file level" wherever a per-test claim would otherwise be made.

## Not changed
Without these keys every site builds exactly as in 2.6.

## Tests
Each item is RED first:
- variant filtering on a catalog with three variants;
- a dropped section absent from pages, nav and search;
- an internal block present and absent per audience;
- master rows with their own columns, mapped both ways;
- a Sphinx extension loaded from the repository, and one outside it refused;
- Ceedling-shaped per-file LCOV labelled at file level.

## Measurement
- The clew site builds byte-identical with none of the keys set.
- Variant and audience builds measured on a fixture modelled on the pilot (page and search counts).

## Decisions for the owner
1. Variant output: one site per variant under `<out>/<variant>/` (recommended), or one site with a
   variant switcher.
2. Internal prose syntax: MyST `{only}` / rst `.. only::` (recommended; Sphinx's own), or a
   clew-specific marker.
3. Sphinx extensions: allowed with the trust stated (recommended), or a migration note off Breathe
   only (the issue's alternative).
4. Ceedling: a recipe plus file granularity (recommended), or a Ceedling plugin that writes
   per-test `TN:`.

Owner Q/A 2026-12-01: 1. a site per variant under `<out>/<variant>/`; 2. Sphinx's own `only` directive; 3. `wiki.sphinx.extensions` allowed, with the trust stated; 4. a Ceedling recipe plus `tests.coverage_granularity: file`.

## As built
- 1, variants (77f8b289):
  - `requirements.variants` (build version 17);
  - `clew wiki build --variant` builds from a variant-filtered copy of the index into
    `<out>/<variant>/`, Markdown too;
  - `tests.junit` per variant;
  - `clew guard coverage --variant`, where another variant's tags are neither covered nor orphans.
- 2, audiences (a84d9c7c):
  - `drop`: the pages are removed before the render (site and search) and leave the nav;
  - links into a dropped section are unwrapped, including MyST's `#x.md` form for an unresolved
    link;
  - `internal: true` adds the Sphinx `internal` tag and shows internal flows.
- 3, the product table (77dcc3f6):
  - `requirements.master` gets a "Product table" page and `clew wiki check` problems;
  - the gate accepts a master row as a `satisfies` target, found by a test written for it.
- 4, Sphinx (this commit): `wiki.sphinx {extensions, conf, paths}`. A key clew sets is refused,
  paths stay in the repository, and the trust is stated in SECURITY.md.
- 5, Ceedling (this commit): the recipe plus `tests.coverage_granularity: file`. Measured links
  read "measured at file level".
