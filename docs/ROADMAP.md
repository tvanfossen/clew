# Roadmap

The plan for clew's next releases. **This file is the source of truth**, and GitHub milestones
mirror it: each section below is a milestone, and each row is an issue in that milestone.
`scripts/roadmap_sync.py` reports any drift between the two (it is read-only, and needs `gh`):

```bash
.venv/bin/python scripts/roadmap_sync.py
```

Ruled by the owner on 2026-11-29. The whole line stays within 2.x, with a major release only where
one is unavoidable. 3.0.0 is the regrade release, named so by the owner.

## How an item moves

| status | meaning | who moves it |
|---|---|---|
| `planned` | on the roadmap, nobody working on it | — |
| `proposed` | `docs/proposals/<issue>-<slug>.md` written, waiting for the owner | the implementer |
| `approved` | the owner accepted the proposal; work may start (RED test first) | the owner |
| `landed` | committed and gate-green; the issue closes when its release ships | the implementer |
| `withdrawn` | dropped, with the reason in the proposal or issue | the owner |

1. **No code before an approved proposal.** The proposal says what changes, how it is measured,
   and what it does NOT do. See [proposals/README.md](proposals/README.md).
2. **One row per issue.** An item without an issue gets one before it gets a row.
3. **A release closes its milestone.** Every row is `landed` or `withdrawn`, the issues are
   closed with a link to the release, and `roadmap_sync.py` reports no drift.
4. **New scope enters as a row**, under the milestone the owner picks, never directly into a
   release branch.

## v2.4.0 — Correctness and OKLCH theming

Two of these are silent corruption of the index, which every later release builds on, so this
milestone comes first.

| issue | item | status | proposal |
|---|---|---|---|
| #77 | concurrent builds can exit 0 and leave a near-empty index. Fixed in 2.0.0 by c13b3636 (the build lock owns the shared cache); 18 of 18 runs of the regression tests passed under gate load on 2026-11-29, so the issue is closed | landed | — |
| #78 | a full build over an existing index differs from a fresh full build: (1) the splice's parameter fallback ignores NULL defnames; (2) Python parameters from the parse where doxygen's disagree; (3) references to namespaces and classes join the splice subset. The repro now gives 0 divergences | landed | [78](proposals/78-splice-invariance.md) |
| #79 | call edges to constructors: init lists, local declarations, temporaries, `new T`, implicit default construction of fields; destructors get a reason only; deleted functions are never call targets | landed | [79](proposals/79-constructor-call-edges.md) |
| #80 | guard impact: name why an exported function has no caller (declared here, defined outside; public entry point via `extern "C"` or `wiki.api`); rows stay unmapped | landed | [80](proposals/80-external-entry-reasons.md) |
| #81 | `.tcc` / `.ino` / `.cu` / `.cuh` as C++, on by default; CUDA launches and qualifiers masked to equal-length spaces | landed | [81](proposals/81-cpp-dialect-suffixes.md) |
| #82 | thread lifecycle for Rust (`value` receivers, dropped handles detach, scoped threads join) and Win32 (WaitFor* joins, CloseHandle alone and `_beginthread` detach) | landed | [82](proposals/82-thread-lifecycle-rust-win32.md) |
| #84 | a source listing per file (PAPI gap 4): line anchors, declaration lines linked to their entries and entries back; `wiki.source_listing: api` by default | landed | [84](proposals/84-source-listing.md) |
| #91 | Rust in a mixed repository is invisible (sassafras-class portal/: 47 .rs files, 0 rows): a parse-built Rust front end, as for JS/TS and shell/CMake; rustdoc-style names; call candidates kept to languages the caller can call | landed | [91](proposals/91-rust-front-end.md) |
| #73 | OKLCH theming: core colours plus contrast targets, roles and `*_bg` tints derived, explicit tokens still win; WCAG guaranteed and APCA reported; `warning` is non-text (3:1); modelled on greenwood-clock's `ui_theme` (closes #73) | landed | [73](proposals/73-oklch-theming.md) |

## v2.5.0 — Shared host (additive)

| issue | item | status | proposal |
|---|---|---|---|
| #71 | (repository, revision) targets with dedup; transport beyond loopback with per-repository access control; index lifecycle on the host; freshness contract (each reply names its revision). Builds on the 2.3 daemon. Five parts: A freshness contract, B (repo, revision) targets, D host lifecycle, C reverse-proxy transport with token ACLs (#89 between B and D) | landed | [71](proposals/71-shared-host.md) |
| #89 | the daemon counts its own use (requests, latency, reply bytes, errors per project and tool; refresh CPU per target), the field soak's primary data; `index(action='metrics')` + `clew host metrics`, 7 days of minute buckets | landed | [89](proposals/89-daemon-metrics.md) |

## v2.6.0 — Declared cross-system flows

| issue | item | status | proposal |
|---|---|---|---|
| #72 | items 1-3: `*.flow.yaml` with system/actor lanes and `migrate-puml`; steps linked through bus tags with a `@context` discriminator; unresolved steps measured, plus a ratchet in `clew wiki check`; a guard rule that functions crossing a bus carry the tag | landed | [72](proposals/72-declared-flows.md) |
| #94 | CI by functional area: static checks once, the unit tier on the 3.10–3.12 matrix, the integration tier once sharded by area, the wiki reusing the evidence; release reuses main's green run (2.5.0's sha was tested 12 times) | landed | [94](proposals/94-ci-by-area.md) |
| #92 | FFI call edges: a ctypes/cffi binding (`_bind("name")`, `lib.name`) or a Rust `extern "C"` declaration linked to the C function it names. Found with #91's language filter, which drops 3 coincidental Python->C++ edges on entropic | landed | [92](proposals/92-ffi-call-edges.md) |

## v2.7.0 — Variants, audiences, product tables

| issue | item | status | proposal |
|---|---|---|---|
| #85 | #72 items 4-7 and 9: `--variant`; audiences that drop sections, plus internal-only prose; `requirements.master`; `wiki.sphinx.extensions`; Ceedling per-test coverage | landed | [85](proposals/85-variants-audiences.md) |
| #68 | item 4: export to an issue tracker as a sync target (items 1-3 landed in 2.x) | landed | [68](proposals/68-tracker-export.md) |

## v2.8.0 — Guard profiles

| issue | item | status | proposal |
|---|---|---|---|
| #69 | per-path profiles (`guard.validate.paths`); a kernel-doc profile in the guard (index support since 2.0); patch-header validation; how a patch hunk changes the set of documented functions without a working-tree checkout (item 4) | landed | [69](proposals/69-guard-profiles.md) |

## v2.9.0 — Security fixes

The fixes from the #93 security pass (owner Q/A 2026-12-02: fix every confirmed finding before the
grid; the grid runs on 2.9; the grid-fix reserve moves to v2.10.0). Each finding gets a RED test
that reproduces it, then its fix; the verified list goes into docs/SECURITY.md with its fix
commits.

| issue | item | status | proposal |
|---|---|---|---|
| #93 | security pass over the repository before the grid (owner 2026-12-01): every surface since the 1.1.0 audit (wiki hub, daemon, host tokens and transport, revision targets, 2.6–2.8 items), each SECURITY.md promise re-tested, supply chain and CI permissions; read-only independent reviewers, findings verified, fixes RED-first after owner review | landed | [93](proposals/93-security-pass.md) |

## v2.10.0 — Reserved: grid fixes

ONE grid is planned, run on 2.9. This milestone is used only IF that grid finds something that
must be fixed before 3.0.0, and a second grid then measures the fixed code. Rows enter only from
the #88 audit's findings. If it stays empty, the line goes straight from 2.9 to 3.0.0.

| issue | item | status | proposal |
|---|---|---|---|
| #83 | a script reader for code generators, moved out of 2.4 (owner, 2026-11-30): no Perl grammar in the substrate, mbedtls's generator has no subs, and `generated_by` already names the script and its inputs. Built only if #88's audit shows the generator question still loses marks | planned | — |

## v3.0.0 — Regrade

An extended acceptance grid, run on the shared host after 2.9.0, with every question below its
target audited. The method follows [acceptance/DESIGN.md](../acceptance/DESIGN.md): the arms'
briefs differ only in the tool sentence, both the judge and the graded model are pinned to dated
ids (`acceptance/modelpin.py`), figures are reported per repository at the hypothesis level, cost
is counted in tokens, and nothing is reported as a verdict.

| issue | item | status | proposal |
|---|---|---|---|
| #86 | pre-registration: Sonnet and Haiku as graded models; self's rubric re-pinned to the 2.9 release commit (owner 2026-12-04; it pinned clew 1.0.39); run to completion with N = 5 (owner 2026-12-04: no time bound), a one-replicate dry run measuring throughput and kept as replicate 1, everything recorded before generation | approved | [86](proposals/86-preregistration-3-0.md) |
| #87 | local-model arms, each with and without clew on the same model and driver: llama-server and entropic's engine (coordinated with that session, or sumac). Limited by time, not tokens. A stretch goal, feasibility spike first | planned | — |
| #88 | audit of every question below its target (owner 2026-12-04: a negative separation per question, tokens above baseline per repository; Sonnet and Haiku; index_only and index): question construction, the answer as executed, the judge's grading; self's marks re-verified at the 2.9 pin before the grid | approved | [88](proposals/88-grid-audit.md) |

Release criteria (owner, 2026-11-29). Each is measured and reported as a figure, and the owner
decides; there are no invented pass bands.

| criterion | measured by |
|---|---|
| no heavy CPU load from stale processes across repositories | cpu-s over an idle window with several sessions on several repositories (the 2.3 quiet-bench method) |
| updates cleanly, quickly, efficiently | `refresh_bench` fast and full tiers on 4 repositories; upgrade from a 2.x index or daemon with no manual step |
| indexes efficiently | full and cold build time and peak RSS on 4 repositories |
| excellent grid figures with Sonnet and Haiku | per repository, at the hypothesis level, in tokens |
| stretch: local models | each local model with and without clew, on entropic and/or llama-server (ideally both) |

Order of work for 3.0.0:
1. Pre-registration.
2. Feasibility spike for the local arms. Can a local endpoint drive the agent's tool use with the
   same tool set as the cloud arms?
3. Throughput dry run: one replicate of every cell, kept as replicate 1 (N = 5, no time bound;
   owner 2026-12-04).
4. Generation.
5. Grading, with repair passes across usage windows until judge errors are under 2%.
6. The audit.
7. The report.

The 2.0.0 grid, for scale: 315 answers were generated in about 14 hours, and judging needed four
repair passes, from 90.50% judge errors down to 0.00%, because the usage windows ran out.

## v3.1.0 — Field use

After 3.0.0 (owner 2026-12-04): clew in actual use rather than in an acceptance grid.

| issue | item | status | proposal |
|---|---|---|---|
| #90 | live multi-session field soak on the release candidate (telemetry, never hypothesis figures): idle, moderate, heavy, cool-down; per session a real task run by Haiku with clew only, Haiku blended and Sonnet with shell only, each in its own worktree; one templated, sha-stamped document per session; self-judged notes plus a pinned judge | approved | [90](proposals/90-field-soak.md) |

## Released

| version | headline |
|---|---|
| 2.9.2 | an empty code search says what the code corpus covers (function bodies) and where else to look, instead of claiming a definitive absence; found while re-pinning the self rubric, fixed before the 3.0.0 grid |
| 2.9.1 | the state root is created private where it is born, closing the one gap the 2.9.0 release smoke test found in #93's I5 fix |
| 2.9.0 | security fixes from the pre-3.0.0 security pass (#93): every verified finding fixed, or accepted on the owner's decision; see docs/SECURITY.md "2.9.0" |
| 2.8.0 | guard profiles: per-path rules (`guard.validate.paths`), a kernel-doc profile, patch-header validation, and the C functions a patch adds, removes and modifies, read from the patch alone |
| 2.7.0 | build variants (`requirements.variants`, `--variant`, per-variant sites and evidence); audiences that drop sections, internal-only prose; an in-repository product table (`requirements.master`); a repository's own Sphinx extensions; Ceedling coverage at file level; the requirement catalog exported to GitHub issues or Azure DevOps work items |
| 2.6.0 | declared cross-system flows (`*.flow.yaml`, pages, `migrate-puml`, steps resolved through bus tags, the unresolved-steps ratchet); ctypes FFI edges; CI by functional area (the suite once per need; release reuses main's green run) |
| 2.5.0 | shared host: every reply names its revision, `target: repo@rev`, `clew host add/fetch`, host tokens behind a reverse proxy (dossier and search only); the daemon counts its own use |
| 2.4.0 | correctness: constructor edges, a rebuild equals a fresh build, C++ dialects and CUDA, Rust/Win32 thread lifecycle, Rust in mixed repositories, reasons for exported functions with no caller, source listings, OKLCH theming |
| 2.3.0 | one shared MCP daemon per machine behind a thin per-session proxy; LSP-style quiet refresh; impact follows overrides, shared keys and function pointers in struct fields |
| 2.2.0 | test flowchart with declared failure modes; submodule gitlinks in impact (#75); the declaration gap (#76) |
| 2.1.0 | wiki comment tool; #72/#73 small items; CMake variables; thread lifecycle; Catch2 cases (#74) |
| 2.0.0 | config reshape, guard centralisation, wiki round 5, acceptance grid |
