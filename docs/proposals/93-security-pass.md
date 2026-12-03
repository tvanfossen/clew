# #93 Security pass before the 3.0.0 grid

status: approved (owner Q/A 2026-12-01, as written)
milestone: v3.0.0

## Problem
The 1.1.0 audit (docs/SECURITY.md, positions A–D, 39 findings) predates every surface added since:
- the wiki hub and its comment POSTs (2.1);
- the shared daemon and proxy (2.3);
- revision targets, host clones, `git_network_argv`, host tokens and the reverse-proxy transport (2.5);
- the 2.6–2.8 items still to land.

The 3.0.0 grid should measure hardened code, so the pass runs after 2.8 and before the grid (owner,
2026-12-01). Found and recorded already:
- a host-token client's dossier replies name the target's path on the host (2.5 part C), which
  reveals the host's state layout to a remote client;
- a remote client's `<name>@<rev>` can start a revision build. Eviction bounds the disk, but
  nothing bounds the CPU.

## Change
A read-only audit, then fixes, by area:

| area | what is checked |
|---|---|
| inputs a client controls | MCP arguments (`target`, `repo@rev`, `sub_index`, `options`), wiki hub POSTs, served text |
| indexing a hostile repository | git, doxygen, cargo, CMake/Kconfig, file and symlink scope (each SECURITY.md promise re-tested) |
| shared host (#71) | the gate's allow-list, token file and grants, reverse-proxy recipe, `clew host add/fetch`, revision clones, eviction paths, the two findings above |
| hooks and plugin | `clew_hook` output bound, pre-commit entry points, plugin pins |
| supply chain | dependency audit, CI and Release workflow permissions, pinned actions, PyPI publishing |
| state on disk | 0600 files, the daemon's loopback binding, `metrics.sqlite`, comment stores |

## Not changed
No change ships from the audit itself; fixes follow owner review.

## Tests
Each confirmed finding gets a RED test that reproduces it before its fix.

## Measurement
The finding list is published in docs/SECURITY.md under "Security-relevant changes": each finding
verified against the code, with its severity and its fix commit.

## Decisions for the owner
1. Reviewers: independent read-only agents briefed with the code and SECURITY.md, never with prior
   conclusions. Every finding is verified before it is presented. Recommended.
2. Fix scope: everything confirmed, or only high and critical before the grid with the rest after.
   Asked once the findings are in.

## Decisions taken (owner Q/A 2026-12-02)
1. Reviewers: as recommended. Four ran (client inputs and state; indexing a hostile repository;
   shared host; hooks, plugin and supply chain); every finding was verified before it was shown.
2. Fix scope: EVERY confirmed finding before the grid.
3. Placement: a v2.9.0 security release; the one grid runs on 2.9; the grid-fix reserve moves to
   v2.10.0. 2.6.0 and 2.7.0 release as approved, with a mitigations-only advisory.

## Findings (verified)
6 high, 9 medium, the rest low or info. Each is fixed in its own commit and listed in
docs/SECURITY.md "2.9.0" with its fix; the working ledger is not published (it holds the
reproductions).

## Decisions on the remaining findings (owner Q/A 2026-12-03)
- H8: a separate local listener in host mode (loopback port or unix socket) that the reverse proxy
  never reaches; the forwarded port accepts host tokens only.
- I4: every hub URL under a random per-session path prefix, with the cookie scoped to it.
- H6: under a grant, `target` and refusals name the repository (`name` / `name@sha`), never a path.
- H9: (a) the git-keys wording made exact; (b) `limit` / `max_body_lines` / `max_neighbors`
  clamped for host tokens; (c) tokens.json cached by modification time; (d) the unix socket
  bound under a 0077 umask; (e) eviction mid-read documented.
