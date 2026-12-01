# #71 A shared host: indexes served to agents on a shared machine, by repository and revision

status: landed (2.5)
milestone: v2.5.0

## Problem
clew serves one developer on one machine. 2.3 made that one daemon per machine, behind a stdio
proxy per session, with targets addressed by checkout path. A shared inference host has needs
that model does not cover:
- several users, and several revisions of one repository, queried at the same time;
- server-side agents (CI- or PR-triggered) with no developer client;
- answers that must say which revision they are from, since a host sees only pushed state;
- access limited to the repositories a token is allowed.

## Change, in five parts, each landing on its own
- **A. The freshness contract.** Every reply names the revision its index answers from: the
  commit the index was built at, and whether the working tree was dirty. It is an additive key,
  useful locally at once, and the base the other parts stand on.
- **B. (repository, revision) targets.** `target: <repo>@<rev>` serves that revision. The daemon
  keeps a worktree per commit under its state directory, from a registered repository, and
  builds its index on first use. Indexes are deduplicated by commit, so every session asking for
  the same revision shares one, and evicted by age and count (both configurable, the
  `index(action='cull')` rules extended). A repository's identity is its normalised remote URL
  when it has one, else its path.
- **#89 (its own issue).** The daemon counts its own use, the primary data for D and the 3.0.0
  field soak.
- **D. Host lifecycle.** `clew host add <remote>` registers a repository, `clew host fetch`
  brings it current and builds new revisions on demand (CI or a cron calls it; no webhook
  listener in clew), and eviction runs on the same rules as B.
- **C. Network transport.** clew keeps binding loopback, or a unix socket. A reverse proxy
  (caddy or nginx, configuration documented) provides TLS and the public listener. Every request
  carries a bearer token from a 0600 host token file, which maps each token to the repositories
  it may query (issued with `clew host token`). A query for any other repository is refused, by
  name, as unknown, so the refusal reveals nothing.

## Not changed
- Local stdio use is unchanged: one developer with a local agent works exactly as in 2.3.
- No TLS or certificate handling inside clew.
- No identity provider.
- Served keys are additive only (a major release only if unavoidable, owner).

## Tests (RED first, per part)
- A: a reply carries `revision {commit, dirty}`; an index built from a dirty tree says so; an
  index from before 2.5 has no key (absent, not empty).
- B: two sessions asking for `repo@<sha>` share one index; a second revision gets its own;
  eviction leaves the newest N; an unknown revision is refused by name.
- C: a token outside a repository's ACL is refused as unknown; the token file must be 0600.
- D: `host add` / `host fetch` on a local bare repository builds the new head; nothing is
  fetched for an unchanged head.

## Measurement
- Per part, through the real daemon.
- B: index reuse across two clients; build time per new revision on a 4-repo set.
- C: the reverse-proxy recipe exercised end to end on loopback (caddy in a container).

## Decisions (owner Q/A 2026-11-30)
1. **One daemon, many targets**: the 2.3 daemon is extended, not a router.
2. **Builds on the host.** Importing a CI-built index as a cache can come later.
3. **TLS from a reverse proxy**; clew stays on loopback or a unix socket with bearer tokens.
4. **A token file with per-repository ACLs.**
5. (2026-12-01) **Host authentication**: only clone and fetch keep the operator's ssh and
   credential settings (`gitenv.git_network_argv`). A clone whose own config sets a command-valued
   key is refused before every fetch. Through plain `git_argv`, an ssh remote failed to run at all
   ("cannot run : ... unable to fork", measured against git@github.com).

## As built
- A (f82708bf): every reply names `revision: {commit, dirty}`, stamped at build and fast refresh.
- B (cbf917ef): `target: <repo>@<rev>` (`clew/mcp_server/revisions.py`). A `--shared` clone per
  commit, dedup by commit, 5 newest kept, 14 days max.
- D: `clew host add <remote> [--name]`, `clew host fetch [name]`, `clew host metrics`
  (`clew/hostrepos.py`, `clew/host_command.py`).
  - Clones live under `<state>/host/<name>`.
  - `fetch` checks out the remote's default branch (`origin/HEAD`) detached, and builds that
    commit's index when it moved or none exists, so the first query after a fetch is warm. Then
    part B's eviction runs.
  - One remote's failure is its own row, and the exit status is 1.
  - Only clone roots are listed: a stray directory, which git would climb out of into an
    enclosing checkout, never is. Found by hand, when it fetched in the clew checkout itself.
  - The build's progress goes to stderr, so stdout is one JSON document.
- C: `clew-mcp --daemon --host --port N [--unix PATH]`, plus `clew host token add LABEL --repo
  NAME... | list | revoke LABEL` (`clew/hosttokens.py`, `daemon.Gate`, `server._granted`).
  Owner Q/A 2026-12-01: dossier and search only, tokens stored as SHA-256, a `--host` flag.
  - Loopback TCP on a fixed port, with an optional 0660 unix socket. No idle exit.
  - The local token stays unrestricted. A host token is read per request, so add and revoke take
    effect without a restart.
  - The gate takes one POSTed JSON-RPC message (64 KiB limit), buffered and replayed to MCP. It
    must be on an ALLOW-LIST: initialize, notifications/initialized, notifications/cancelled,
    ping, tools/list, and tools/call of dossier or search. Anything else is 403 before MCP:
    `index`, resources, prompts, batches, GET, and every method added later.
  - `resolve_target` holds a grant to its host repositories, by name or `name@rev`. Anything else
    gets ONE refusal shape naming only the granted repositories: another host repository, a path,
    a slug, or no target at all.
  - A token file readable by group or others refuses every host token.
  - Metrics count a token's calls under `token:<label>`.
  - Measured through caddy:2.8.4 in a container (`tls internal`, `.claude/tmp/r5/caddy/host_e2e.py`):
    - dossier(alpha): 200, answered, 308.5 ms (first query);
    - dossier(beta): refused as unknown, 46.9 ms;
    - index: 403, 4.3 ms;
    - bad token: 401, 3.7 ms.
  - Recorded for #93: dossier replies name the target's host path, and a remote `name@rev` can
    start a revision build.
