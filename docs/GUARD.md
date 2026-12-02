# The doxygen gate (`clew guard`)

`clew guard` is the pre-commit gate formerly published as
[doxygen-guard](https://github.com/tvanfossen/doxygen-guard), absorbed into clew at
doxygen-guard's own 1.4.2 release. It **enforces** doxygen documentation and reports the **change impact** of a commit.
It is optional: nothing in the index pipeline runs it, and a repo that does not declare the
hook is unaffected.

What did not change: the config schema, the tag vocabulary, and every subcommand. What changed:
the command is `clew guard` (console script `clew-guard`), the package is `clew.guard`, **the
pre-commit hook id is now `clew-guard`** rather than `doxygen-guard`, Rust is supported on request — see
[Rust](#rust) — and **the config is the `guard:` section of the repo's `.clew.yaml`**, the
same file that carries clew's index declarations. `.doxygen-guard.yaml` is no longer read;
see [Migrating from doxygen-guard](#migrating-from-doxygen-guard).

```mermaid
flowchart LR
  commit[git commit] --> hook[clew-guard hook<br/>staged files]
  hook --> presence[every function documented<br/>@brief · @param · @return]
  hook --> version[a changed body bumps<br/>its @version]
  hook --> req["every @req names a requirement<br/>in the catalog"]
  presence & version & req --> verdict{all pass?}
  verdict -- yes --> ok[commit proceeds]
  verdict -- no --> refuse[refused, each violation named]
  hook -. clew guard impact .-> impact[impact.json<br/>requirements whose code changed]
  impact -.-> wiki[the wiki's Change impact page]
```

## Why it lives here

clew already read every target's guard config — for the `@req` id pattern and the
requirements catalog — and it imported doxygen-guard to do it. The target's gate and clew's
index were therefore parsing one file with two independently pinned releases, and clew
carried a version-skew salvage layer to survive the disagreements. With the gate inside clew
and its config inside `.clew.yaml`, the gate and the index read one section with one schema,
from one release. They read it at different severities: the gate refuses an invalid `guard:`
section, while the index warns and runs on its defaults rather than failing a build.

## Quick start

### 1. Add the hook

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/tvanfossen/clew
    rev: <clew release tag>
    hooks:
      - id: clew-guard
        types_or: [c, c++, python]   # add rust / javascript / ts once declared — see below
```

Installing the hook installs clew; there is no lighter gate-only distribution.

### 2. Add a `guard:` section to `.clew.yaml`

```yaml
# .clew.yaml
requirements:                    # the catalog — one section the gate, the index and the wiki read
  file: docs/requirements.yaml
  format: yaml

guard:
  validate:
    exclude:
      - "tests/**"
      - ".venv/**"
    tags:
      req:
        pattern: "^REQ-[A-Z]+-[0-9]{3}$"

  impact:
    report_dir: docs/generated/impact/   # the default
```

The gate reads `.clew.yaml` from the directory it runs in (the repo root, under pre-commit);
`args: [--config, path/to/file.yaml]` points it at another file of the same shape. A file with
no `guard:` section, or no file at all, runs the gate on its built-in defaults. Everything
outside `guard:` is clew's index declaration (`index_scope:`, `locks:`, …), which the gate
never reads.

### 3. Document your functions

```c
/**
 * @brief Read temperature from sensor hardware.
 * @version 1.0
 * @req REQ-SENSE-001
 * @return Raw ADC value
 */
int Sensor_ReadTemperature(void) {
    return hw_read_adc(TEMP_CHANNEL);
}
```

`pre-commit run --all-files` prints violations to stderr and writes the impact report
(`impact.md`, `impact.json`) to `guard.impact.report_dir`. It is the same report
`clew guard impact` prints: each requirement's covering tests, `via` for an untagged change
reached through its callers (read from the repository's existing index; a declaration whose
definition carries `@req`, or the reverse, is linked by those requirements directly, as coverage
counts the two as one function), and `unmapped` /
`unmapped_files` for changes that reach no requirement. A deleted path and a submodule bump are
listed under `unmapped_files`; neither is opened.

The caller walk also starts from every method a changed function overrides (production code
calls the base), naming the base in `via` as `Scope::name`, and follows shared-key writer→reader
edges above low confidence. Each changed function lists `direct_tests`: the tests that call it,
directly or through one test helper (a Catch2 case by its title). A change no requirement reaches
but a test calls goes under `direct_tested`, not `unmapped`. A Catch2 case whose line doxygen
misplaces by more than three lines keeps its macro name rather than borrow a neighbour's title.

In C++ a constructor's callers are the places that construct its class. Those are: a member
initialiser list entry (by the field's declared type, a declared base, or the class itself), a
local declaration (`T x(..)`, `T x{..}`, `T x;`), a temporary (`T(..)`, `T{..}`), `new T(..)`,
`std::make_unique<T>` / `make_shared<T>`, and each constructor of a class whose by-value field
its init list leaves to default construction. A destructor has no caller edge, because it runs
at scope exit or with its owner. A changed destructor that reaches no requirement is unmapped
as `destroyed implicitly (scope or owner)`, not `no @req caller`.

A changed function that NOTHING in the repository calls or starts as a thread says why it has no
caller. Every edge confidence counts here, and doxygen's cross-references between a declaration
and its definition, or from a bodiless declaration, do not count:

| reason | when |
|---|---|
| `declared here, defined outside the repository` | no row of the function has a body (a plugin ABI, for example) |
| `public entry point, called from outside the repository` | defined, declared public, and declared inside an `extern "C"` span or in a `wiki.api` file |

Neither applies to a virtual method overridden in the repository, because its calls arrive
through the overrides. A private or protected method is never a public entry point. These rows
stay under `unmapped`: they explain the absence of a caller, they do not cover the requirement.

## Migrating from doxygen-guard

1. Change the hook's `repo:` and `rev:` lines to point here, and the id from
   `doxygen-guard` to `clew-guard`. This IS a breaking change and it is deliberate: the
   old id was being held in place by a code comment naming a file that no longer exists,
   and nothing resolves the string programmatically. One tool, one name.
2. Move the contents of `.doxygen-guard.yaml` under a `guard:` key in `.clew.yaml`, indented
   one level, and delete `.doxygen-guard.yaml`. clew does not read it. Three keys then move, and
   each is refused, naming where it went, until it does:
   - `output_dir` (and `impact.output`) → `guard.impact.report_dir`;
   - `impact.requirements` → the top-level `requirements:` section, beside `guard:`;
   - a `validate.exclude` regex such as `^gen/` → a glob (`gen/**`), or the `re:` prefix
     (`re:^gen/`) to keep it a regex.
   `clew guard validate` lists every refusal in one run, so one pass fixes them all.
3. If the old file carried an `x-clew:` section, move its sections to the top level of
   `.clew.yaml` (beside `guard:`, not inside it). The `x-` passthrough is gone.
4. If the hook passed `--config conf/doxygen-guard.yaml`, drop the argument (the gate reads
   `.clew.yaml` at the root) or point it at the moved file.
5. The gate refuses to run while `.doxygen-guard.yaml` exists, or while
   `.pre-commit-config.yaml` still names the `doxygen-guard` hook id, naming each leftover.
   2.0.0 is the hard cut: nothing doxygen-guard wrote is read. (`clew index` only warns, since
   it indexes repositories it must not change.)
6. Replace every `@dg_internal` with `@utility` (a plain text replace; the gate refuses the old
   tag, naming the new one). Where a member's doc block sits inside a class body, the class may
   then ask for its own `@version` bump, because its body text changed.

## What it checks

Every function in a staged file is checked for:

- **Presence**: `@brief`, the revision tag (`@version`), and `@return` on non-void functions.
- **Version staleness**: when the function body changed against git `HEAD`, the revision tag
  must have been incremented.
- **Tag syntax**: tag values match the configured patterns. Every doxygen built-in command
  (`@p`, `@c`, `@code`, `@sa`, `@retval` ...) is a known tag; an unknown one is a typo or a
  project tag, which `validate.extra_tags` declares (and `clew guard doxyfile` aliases).
- **Requirement coverage**: `@req`, or an exemption tag.

**A C/C++ declaration and its definition are one function.** A prototype that carries its own
doc block, in a header or in a class body, has that block checked like a definition's:
`@brief`, `@version`, `@return`, every `@req` resolving to the catalog, unknown and removed tags,
and `@version` staleness of its own text. A prototype with no doc block is skipped, because its
definition carries the documentation. The "`@req` or an exemption" rule stays with the
definition, so a header never needs its `@req` written twice. `clew guard coverage` matches the
two sides by `Class::name(params)`, so a requirement tagged on either side counts once.

| Exemption tag | Effect |
|---|---|
| `@utility` | Exempt from `@req`, and left out of the coverage report's unmapped list: a helper with no requirement behind it |
| `@callback` | Exempt from `@req`, and left out of the unmapped list: a function a framework calls |

`@dg_internal`, doxygen-guard's tag, was removed in 2.0.0 and is refused with a pointer to
`@utility`. It is not `@internal` on purpose: doxygen's `\internal` hides every tag after it in
the block when `INTERNAL_DOCS` is off, which is doxygen's default.

These are tool vocabulary, not doxygen commands; `clew guard doxyfile` emits the `ALIASES`
that keep doxygen quiet about them. `@internal` is recognised but grants no exemption (it
hides the rest of the block from doxygen when `INTERNAL_DOCS` is off).

**Change impact.** The `impact` subcommand, and the pre-commit run when a catalog is declared,
cross-reference the diff with parsed functions and report which requirements the change
touches, as markdown and JSON under `guard.impact.report_dir`. `clew guard impact` prints the
report (`--format markdown|json|text`); `--write` writes both files there instead.

**Requirement coverage.** `clew guard coverage` reports covered, uncovered and orphan
requirements, plus documented functions carrying no `@req`. Exit code 1 when gaps exist.

## Languages

| Language | Extensions | Block | Gated |
|---|---|---|---|
| C | `.c`, `.h` | `/** ... */` | by default |
| C++ | `.cpp`, `.cc`, `.cxx`, `.hpp`, `.hxx` | `/** ... */` | by default |
| Python | `.py` | the docstring (PEP 257), **or** a `##` block above the `def` | by default |
| Rust | `.rs` | `///` lines or one `/** ... */`, above the item | when declared |
| JavaScript | `.js`, `.mjs`, `.cjs`, `.jsx` | JSDoc `/** ... */` above the function | when declared |
| TypeScript | `.ts`, `.tsx` | JSDoc `/** ... */` above the function | when declared |

Which extension is which language comes from
[lang-parsing-substrate](https://github.com/brandon-arrendondo/lang_parsing_substrate)'s
registry, shared with knots, moldy and aurora-lint. A `.h` that contains C++ constructs is
parsed as C++. A language's `extensions:` list in the config decides which files are checked.

### Python

PEP 257 leads. A function's docstring is its documentation, with or without tags. Its
summary line (the first line, up to a blank line) stands in for `@brief`, and the tags the
gate needs go inside it:

```python
def apply_patch(repo_path: str, patch: str) -> int:
    """Apply a unified-diff patch to a project directory.

    @version 1
    @req REQ-PATCH-001
    @return 0 on success, non-zero on failure.
    """
```

A doxygen `##` block above the `def` is accepted too, and takes precedence when both exist,
so a codebase already documented for doxygen keeps working unchanged. An empty docstring is
not a block.

> **Changed from doxygen-guard:** a docstring with no `@brief`/`@version` used to be ignored,
> so an idiomatic docstring reported "no doxygen comment". It now counts as the block, and
> only the missing tag (usually `@version`) is reported.

doxygen itself renders a docstring as preformatted text. clew's index reads the summary line
and `@version` out of it where doxygen left the function undocumented (see
[Python integration](languages/PYTHON_INTEGRATION.md)). If you also generate docs with
doxygen, prefer the `##` form or open the docstring with `"""!`.

### JavaScript and TypeScript

JSDoc, opt-in like Rust (`validate.languages.javascript: {}` / `typescript: {}`):

```ts
/**
 * Trim and normalise a label.
 * @version 2
 * @req REQ-UI-004
 */
export const cleanLabel = (s: string): string => s.trim();
```

- A function is a function declaration, a method, or a name bound to an arrow function or
  function expression (`const f = () => ...`, a class field `f = () => ...`). Anonymous
  callbacks are not gated; neither are bodiless TypeScript signatures.
- The JSDoc block sits above the function, or above the `export` / `const` around it.
- Its summary stands in for `@brief`, as for Rust.
- `@return` (or `@returns`) is not required unless the language entry sets
  `require_return: true`, and then only where a TypeScript return annotation says the
  function returns a value: not `void`, `never`, `undefined` or `Promise` of those. Plain
  JavaScript has no annotation, so it never requires one.
- `.tsx` is parsed with the JSX-aware grammar and governed by the `typescript` entry.

### Rust

doxygen has no Rust parser, so this is the gate applying its policy to **rustdoc** comments.
rustdoc has no tag vocabulary of its own: a doc comment is markdown, and only its first
paragraph has a defined meaning (the summary). The convention is therefore the same tags, in
`///` lines, with three adjustments for how rustdoc is written:

```rust
/// Read the raw temperature.
///
/// Longer markdown prose, examples, `# Panics` sections — none of it is parsed.
///
/// @version 2
/// @req REQ-SENSE-001
#[inline]
pub fn read_temperature(channel: u8) -> u16 {
    u16::from(channel) * 2
}
```

1. **The summary paragraph is the brief.** Without an explicit `@brief`, the first paragraph
   counts as the brief. This is rustdoc's rule, and doxygen's `JAVADOC_AUTOBRIEF`. An explicit
   `@brief` wins.
2. **`@return` is not required.** rustdoc has no return tag and documents the result in prose.
   Set `require_return: true` on the `rust` entry to require it anyway. A function with no
   `->` or `-> ()` counts as void either way.
3. **Test code is not gated.** Functions marked `#[test]`, `#[tokio::test]`, `#[rstest]` or
   `#[bench]`, and the `#[cfg(test)]` module, are skipped. Inline unit tests are idiomatic, so
   a path exclude cannot separate them from the code they test.

The block is the **outer** doc comment: `///` lines (not `////`, which rustdoc treats as a
plain comment) or one `/** */` block. It is found across any `#[...]` attributes between it
and the `fn`, and a blank line inside a run of `///` lines ends the block. Inner doc comments
(`//!`, `/*!`) document the module. They never document a function, and they are what
`require_file_doxygen` looks for in a `.rs` file, where `@file` is not required. A trait
method with no body is a declaration and is skipped, as a C prototype is. Methods are
identified by their `impl` type (`impl<T> Trait for Foo<T>` → `Foo`), so two `new`s in two
impls do not share a revision history.

Rust is **opt-in**:

```yaml
guard:
  validate:
    languages:
      rust: {}            # completed from the built-in defaults
```

and add `rust` to the hook's `types_or`. Undeclared, `.rs` files are skipped. That way a repo
that adopted the gate for its C does not start failing on its Rust the first time it bumps
`rev:`. The defaults a declaration is completed from are published by
`clew guard config --schema` under `opt_in_language_defaults`.

What this does not do: check that the tags are meaningful to rustdoc (to rustdoc, `@version 2`
is literal text), parse markdown sections such as `# Errors`, check `macro_rules!` macros or
closures, or require docs on structs, enums and traits (the gate checks functions in every
language).

## Files the gate skips

- **Binary files**, whatever their extension: a zip or object file named `.c` is never
  parsed. Detection is lang-parsing-substrate's `classify_file` (magic numbers and byte
  statistics from the first 8 KiB).
- **The repository's shared toolchain config**, the files knots, moldy and aurora-lint
  also read (lang-parsing-substrate's `docs/unified-config-spec.md`), at the repo root:

  ```toml
  # toolchain.toml
  [ignore]
  paths = ["vendor/**", "third_party/**"]   # every tool, including clew's index
  [clew.ignore]
  paths = ["legacy/**"]                     # clew's gate only

  # suppress.toml
  [[suppress]]
  name = "generated"
  tool = "*"                                # every tool ("clew" = the gate only)
  file_glob = "gen/**"
  ```

  An entry that names a `rule` suppresses that rule only and excludes no file. These apply
  after `validate.exclude`, and `clew guard files` reports them (`toolchain_config`,
  `toolchain_ignores`).

## Configuration reference

Every key below lives under the `guard:` section of `.clew.yaml`.

### `validate`

| Key | Type | Default | Description |
|---|---|---|---|
| `languages` | dict | C, C++, Python | Per-language extensions, comment styles and excludes; `rust`, `javascript`, `typescript` on request |
| `languages.<lang>.require_return` | bool | — | Overrides `presence.require_return` for one language (`false` for Rust, JavaScript, TypeScript) |
| `presence.require_doxygen` | bool | `true` | Require a block on every function |
| `presence.require_return` | bool | `true` | Require `@return` on non-void functions |
| `presence.require_file_doxygen` | bool | `false` | Require a file-level block |
| `version.tag` | string | `@version` | Tag used as the per-function revision counter |
| `version.require_present` | bool | `true` | Require the revision tag |
| `version.require_increment_on_change` | bool | `true` | Require a bump when the body changes |
| `exclude` | list | `[]` | Globs for files to skip (`tests/**`, `vendor/`), the syntax every other path filter uses; a regex is written `re:<regex>` (2.0.0 — a 1.x `^tests/` is refused with both forms). `clew guard files` shows the result |
| `duplicate_tags_error` | bool | `true` | Flag a repeated `@brief`/`@version`/`@return`/`@file` |
| `extra_tags` | list | `[]` | Further tag names to accept as known |
| `known_tags_warn` | bool | `true` | Report a tag no rule knows (`false` silences the unknown-tag check) |
| `exemption_reason` | `optional` \| `required` | `optional` | `required`: every `@utility` / `@callback` carries a one-line reason (`@utility parses the header for X`), the standards' "justified exception" form. Off by default; turn it on once a repository's reasons are written |
| `bus.handlers` | list | — | Name globs of functions that cross a bus, which must carry a bus tag |
| `bus.senders` | list | — | Calls that choose a topic; a function calling one must carry a bus tag |
| `bus.vocabulary` | list | — | Allowed first words of a bus tag |
| `paths` | dict | — | Glob to profile, the first match winning: `doxygen` (every file's default), `kernel-doc`, `patch`, `none` (2.8) |
| `patches.fields` | dict | — | The `patch` profile's header fields, `{Key: regex}` (2.8) |
| `patches.catalog_field` | str | — | The header field whose value must be a catalog requirement (2.8) |

The **bus tags are the event vocabulary** — the top-level `event_tags:` the index reads, or the
index's built-in one when none is declared (2.0.0; `validate.bus.tags` is refused with that
pointer). Those words are also known tags everywhere, and `@node` is known when `wiki.sources` is
declared, so a convention one part of clew asks for is never an unknown tag to another.

**`tags.<tag>`** — per-tag rules, for `req` or any tag you name (each key is checked):

| Key | Type | Description |
|---|---|---|
| `pattern` | string | Regex the tag's value must match |
| `require_prefix` | list | The value must start with one of these |
| `require_contains` | string | The value must contain this |
| `cross_reference` | bool | `req` only: ids must exist in the catalog |

**`languages.<lang>`** — per-language parsing (each key is checked):

| Key | Type | Description |
|---|---|---|
| `extensions` | list | File extensions of the language |
| `function_pattern` | string | Regex locating a function definition |
| `exclude_names` | list | Function names never required to carry a block |
| `comment_style` | mapping | `start` / `end` regexes of a doc comment |
| `require_return` | bool | Overrides `presence.require_return` |
| `tags.req.cross_reference` | bool | `true` | `@req` ids must exist in the catalog |
| `current_version` | string | — | The release the version gate compares against: `auto:git`, `auto:cmake`, or an explicit version (with `requirements.version_field`) |

`version.tag` exists because the gate treats the tag as a **revision counter**, where doxygen
documents `\version` as prose. A project using `\version` idiomatically can point the gate at
another tag and alias it: `version: {tag: "@revision"}` plus `extra_tags: ["revision"]`.

#### Per-path profiles (2.8)

One repository can mix gated tooling, kernel-style C and a patch series:

```yaml
guard:
  validate:
    paths:
      "drivers/legacy/**": none        # not checked, but named in the skip report every run
      "drivers/**": kernel-doc
      "patches/*.patch": patch
    patches:
      fields: {Upstream-Status: "^(Pending|Submitted|Accepted)$", Tracking-Id: "^REQ-[A-Z]+-[0-9]+$"}
      catalog_field: Tracking-Id
```

- **kernel-doc.** A C function needs a kernel-doc block naming it (`/** foo() - summary`), read by
  the same parser as the index's kernel-doc layer.
  - The block needs a description after `foo() -`.
  - Every parameter is documented (`@arg:`), and none is documented that does not exist.
  - It needs a `Return:` section when the function returns a value.
  - `@version` and `@req` are neither required nor refused, so upstream-bound code stays clean.
- **patch.** The header is every line before the first `---` or `diff --git` line, where
  `git format-patch` trailers and quilt headers live.
  - Each field must be present and match its regex.
  - `catalog_field`'s value must be a requirement in the catalog.
  - A field that appears only in a hunk does not count.
  - The hook's own `files:` must include the patch files (`types_or: [c, python, diff]` or a
    `files:` regex); the gate checks only what pre-commit hands it.
- **none.** The file is not checked, and the skip report names the glob that chose `none`.

**What a patch changes.** `clew guard impact` lists, for each changed `.patch` / `.diff`, the C
functions its hunks add, remove and modify. They are read from the patch alone, with no checkout:
each side of each hunk is parsed with the gate's C parser.

```json
{"patch_functions": [{"patch": "patches/0001.patch", "file": "drivers/x.c",
                      "added": ["foo"], "removed": ["bar"], "modified": ["baz"]}]}
```

It is reported, never gated. A hunk that shows only part of a function claims nothing about the
rest of it.

### `impact`

| Key | Type | Default | Description |
|---|---|---|---|
| `report_dir` | string | `docs/generated/impact/` | Where the pre-commit run and `clew guard impact --write` write `impact.md` and `impact.json`, and where the wiki reads them |
| `base` | string | `origin/main` | The branch the pre-commit impact report diffs against (merge-base to HEAD); a repository on `master`, `develop` or an `upstream` remote states its own |

### `coverage`

| Key | Type | Default | Description |
|---|---|---|---|
| `min_req_ratio` | number in (0, 1] | none (no floor) | Fail when the share of non-test functions carrying `@req`, among those carrying `@req` or an exemption (`@utility`, `@callback`), falls below this |

The ratio counts one function per identity (`Class::name(params)`), so a declaration and its
definition count once. Test code is the declared `tests.paths`, else the index's built-in test
paths. There is no built-in floor: no standard sets one (DO-178C, ISO 26262 and IEC 62304
require every function to trace to a requirement or be justified), and the right number is the
repository's. Every run prints the counts, pass or fail. clew's own, measured with
`clew guard coverage .` at the repository root on 2026-11-19 (feat/1.3.1, after the `@utility`
fold):

```
Traceability: 1016 with @req, 1629 exempt (@utility 1629) — ratio 0.3841 (no floor declared)
```

**Coverage runs in the hook.** When a catalog or a floor is declared, `clew guard <files>` (the
pre-commit entry) also runs the coverage gate over the repository. Uncovered catalog entries,
`@req` naming no entry, and a ratio below the floor fail the commit. `clew guard coverage`
reports the same, with the full lists.

### The top-level `requirements:` section

The catalog is the repository's, not the gate's: one top-level section that the gate, the index
and the wiki all read (2.0.0 — it was `guard.impact.requirements`, and the old location is
refused with a pointer here). One path is the short form of `{file: <path>}`.

| Key | Type | Default | Description |
|---|---|---|---|
| `file` | string | — | Path to the requirements catalog |
| `format` | string | `yaml` | `yaml`, `csv` or `json` |
| `id_column` | string | `id` | Id column (`csv`/`json` and the flat YAML list) |
| `name_column` | string | `name` | Name column or field |
| `external` | list | — | Catalogues this repository does not own: a path, or `{repo, rev, path, name}` read at that revision from a local clone or submodule. A URL is refused. Pinned entries are also the wiki's sub-catalogues |
| `status_field` | string | `status` | The catalogue field that holds a requirement's status |
| `exempt_status` | list | — | Statuses that exempt an untagged requirement from `clew guard coverage` (e.g. `planned`, `configuration`); each exemption is listed in the report, never dropped |
| `exempt_when` | map of field → list | — | Exempt by any catalogue field (2.1): `{responsibility: [App, Cloud]}` keeps "not ours" apart from "ours and untested". Any listed field matching exempts; the report and the wiki give each exemption its reason (`responsibility: Cloud`) |
| `version_field` | string | — | Catalog field naming the release a requirement becomes active in (with `guard.validate.current_version`) |
| `needs` | string | — | A Sphinx-needs `needs.json` whose needs join the wiki's requirement trace |

Moved in 2.0.0, each refused with where it went: `guard.impact.requirements` → `requirements:`,
`guard.output_dir` and `guard.impact.output` → `guard.impact.report_dir`,
`guard.validate.version_gate.current_version` → `guard.validate.current_version`,
`guard.validate.version_gate.version_field` → `requirements.version_field`, `wiki.catalogs` →
`requirements.external`, `wiki.needs` → `requirements.needs`, `wiki.impact` → the gate's
`report_dir`.

The preferred catalog is a mapping keyed by id:

```yaml
requirements:
  REQ-VAL-001:
    name: Doxygen presence check      # required
    subsystem: Validate               # optional
    min_version: v0.1.0               # optional
    description: >-                   # optional
      Every function must have a doxygen comment
    acceptance_criteria: >-           # optional
      Undocumented functions produce presence violations
    satisfies: [REQ-PRD-004]          # optional: requirements this one serves
    failure_modes:                    # optional (2.2): the ways it can fail
      FM-VAL-001-1: an undocumented function passes
```

`failure_modes` maps each id to a one-line meaning. The ids are declared here once. A test names
the ones it guards with `@fails_when FM-VAL-001-1` in its doc comment (for a Catch2 case, in the
comment block directly above it). The gate refuses an id no requirement declares, as it refuses
an unknown `@req`, and the requirement's `dossier` lists each mode with the tests that name it.
A CSV catalogue cannot nest the mapping, so it declares none.

`clew guard coverage --variant pro` (2.7) counts one build variant's requirements: entries naming `variant: pro`, or none. Tags of another variant's requirements are neither covered nor orphans.

`@context REQ-1 op:claim` (2.6) says which payload of a shared bus topic a handler serves, for the
wiki's declared flows (docs/WIKI.md). It is a known tag, so the gate accepts it.

`satisfies` names requirements in this catalogue, in an `external` one, as `<catalog>:<id>`, or a row of the product table `requirements.master` declares (2.7);
a link no catalogue holds is a violation. The index records each link, and a requirement's
`dossier` carries both directions, `satisfies` and `satisfied_by`. `serves` is read as the same link (2.1), so a
catalogue already written with `serves:` needs no rename; an entry may use either key, or both.

A module's catalogue usually links up to a product's, and the product's clone is not on every
machine the module's gate runs on. Mark that entry `parent: true` (2.1):

```yaml
requirements:
  external:
    - {name: product, repo: ../product, rev: <sha>, path: requirements.yaml, parent: true}
```

Where the clone is present, links into it are checked like any other. Where it is not, the gate
does not fail: each link it cannot resolve is a warning, "unchecked — parent catalogue(s) product
not present here". The product's own gate, where the clone is, still checks them. An entry not
marked `parent` still refuses when it cannot be read.

A product requirement that no product code implements, but a module's requirement satisfies, reads
UNCOVERED. To count those, opt in (2.1):

```yaml
guard:
  coverage:
    through_dependencies: true
```

`clew guard coverage` then counts such a requirement as covered through the dependency when that
dependency's satisfying requirement is either:

- **implemented** — its code carries the requirement tag at the pinned revision. This is checked
  with `git grep` in the local clone at that revision, never taken from the dependency's own
  status field; or
- **exempt** — exempt under this repository's `exempt_status` / `exempt_when`.

It is reported in its own list, "REQ-PRD-001 via lib:REQ-LIB-001 (implemented)", never merged into
`covered`. The option is off by default; without it, nothing changes and `covered_via` is absent.

A missing file, an unknown format, a wrong shape, a missing `name`, or an id failing
`validate.tags.req.pattern` raises `RequirementsError`. The run fails rather than continuing
with an empty catalog.

A library whose requirements are owned by the product that consumes it names the product's
catalogue under `external` and needs no `file` of its own:

```yaml
requirements:
  external:
    - product/requirements.yaml                                   # a path in this checkout
    - {repo: ../product, rev: v3.2.0, path: requirements.yaml}    # a local clone, at a pin
```

A pinned entry is read with `git show rev:path`, so it is the catalogue as of that revision, not
the clone's working tree. The gate never fetches: a URL is refused by name.

**No catalogue, a tag: a violation.** With `tags.req.cross_reference` on and no catalogue
declared anywhere, every `@req` tag is reported as one that cannot be checked. (Before 2.0.0 it
passed unchecked.) Declare a catalogue, or set `cross_reference: false`.

### Validation of the config itself

Unknown keys inside `guard:` are rejected, with a suggestion when one is close. There is no
`x-` passthrough: the rest of `.clew.yaml` is where anything that is not the gate's belongs.

### Escaping `@`

As in doxygen, `@word` is a command anywhere in a block, including mid-sentence. To mention a
tag in prose, write `\@req` or `@@req`.

## Using doxygen alongside the gate

```bash
clew guard doxyfile > clew-guard.doxyfile   # then: @INCLUDE = clew-guard.doxyfile
```

The fragment declares the gate's tags as `ALIASES` (`@req` becomes a cross-referenced
"Requirement Index") and enables `WARN_IF_DOC_ERROR`. **Division of authority:** doxygen
decides whether a comment is valid doxygen. The gate decides whether it satisfies your
policy: catalog membership, revision increments against `git diff`, per-file scoping.

## Consumer contract

```bash
clew guard config --schema       # schema, defaults, opt-in language defaults, contract_version
clew guard config --effective    # the merged config in force and what it resolved to
clew guard files src/            # the exact post-exclude file set the gate walks
```

All three emit JSON carrying `contract_version`: 3 added `opt_in_language_defaults`, 4
added the toolchain fields to `files`, and 5 moved the config into `.clew.yaml` (`config_file`,
`config_section`) and dropped the `x-` passthrough fields. Typed errors are importable from `clew.guard.errors`:
`GuardError`, with `ConfigError` and `RequirementsError`.

## CLI

```bash
clew guard [--config path] [files...]      # pre-commit mode (what the hook runs)
clew guard validate --no-git src/*.c
clew guard validate --format sarif src/*.c > guard.sarif
clew guard impact --staged src/*.c
clew guard coverage src/
clew guard config --schema | --effective
clew guard files src/
clew guard doxyfile
clew guard -v coverage src/                # log which config sections were declared vs defaulted
```

`clew-guard` is the same entry point as a console script.

### Machine-readable output

`clew guard validate --format sarif|gitlab|github` writes the violations to **stdout** for a
code host to annotate. The default, `text`, keeps the `file:line: [check] message` lines on
stderr. The exit code is the same in every format, and zero violations still produce a document
(an empty SARIF run, `[]`, or no lines).

| format | consumer | shape |
|---|---|---|
| `sarif` | GitHub code scanning and other SARIF 2.1.0 readers | one run, one rule per check class |
| `gitlab` | GitLab Code Quality (merge-request widget) | JSON array of issues |
| `github` | GitHub Actions annotations | one `::error file=…,line=…` line per violation |

**The fingerprint ignores line numbers.** SARIF `partialFingerprints` and the GitLab
`fingerprint` hash the check, the file, the function's qualified identity (class, name,
parameters) and the message. Inserting lines above a function keeps its fingerprint the same,
and two overloads get different ones.

**Complexity is not in these outputs.** Cognitive complexity and return counts are checked by a
separate pre-commit hook, not by `clew guard`, so the SARIF, GitLab and GitHub documents never
carry them.

## Adopting on an existing codebase

1. Start with presence and revision only. Add `@brief` and `@version` as you touch functions,
   and use `validate.current_version` with `requirements.version_field` to require `@req` only
   on requirements from a given version on.
2. Turn off `presence.require_return` during migration if needed.
3. Exclude what you are not ready to cover (`validate.exclude: ["vendor/**", "legacy/**"]`).

## Requirement ids in clew's own catalog

The gate's requirements are clew's `REQ-DDB-GUARD-001`–`025` in `requirements.yaml`. 001–023
are renumbered from doxygen-guard's catalog, and each entry keeps its old id as
`x-upstream-id`. 024 is the Rust support and 025 JavaScript/TypeScript. The shared toolchain
config is `REQ-DDB-CONFIG-009` and binary skipping `REQ-DDB-PIPE-011`, because the index
honours them too.
