# Security model

What clew promises, what it does not, and what to report.

clew points a parser, a documentation generator and a build tool at a repository, then serves
what they found to a model that acts on it. Both halves of that sentence carry risk, and this
document states where the boundaries actually are rather than implying there are more of them
than there are.

The audit behind the 1.1.0 release worked from four positions: **A** — the indexed repository
is hostile; **B** — the MCP caller is hostile, or is an agent carrying a prompt injection;
**C** — the operator's configuration is wrong; **D** — the supply chain. The fixes it produced
are in the change log at the bottom. The non-guarantees below are the ones no fix delivers.

## What clew promises

These are the invariants the pipeline and the gate are built to hold. A violation of one is a
bug worth reporting:

- **Declared and stated scope stays inside the repository.** `index_scope.roots`,
  `kconfig.root`, `preprocessor.config_header`, every supplementary-document glob and every
  file-documentation path resolve first and are then refused if they land outside the
  repository root. A committed symlink pointing out of the tree is refused, not followed.
- **The Doxyfile gains no command-valued or file-reading directive from repository or caller
  input.** Since 2.9.0 the target's own Doxyfile contributes only an ALLOWLIST of keys that
  shape parsing and scope (`clew/doxygen.py` `_DOXYFILE_ALLOWED`); every other key, every
  `@INCLUDE`, and every value containing `$(` is dropped and named in a warning. clew then
  appends a forced block that wins by being last, neutralising every input filter, every
  generator and tool that runs a program, every warning-log and output location, every path
  that would let `@verbinclude` and its fourteen siblings inline a file, and symlink traversal.
- **No subprocess inherits a git or Kconfig override.** A repository's own `.git/config`
  cannot name a command git will run, in the pipeline or in the gate (a diff-family command
  also carries `--no-ext-diff`: the empty `diff.external=` alone made git try to run `""`, so
  every diff failed and the gate's impact report was silently empty before 2.0.0). Since 2.9.0
  that includes the repository's own filter and diff DRIVERS (`filter.<name>.clean` / `smudge` /
  `process`, `diff.<name>.textconv` / `command`), which no fixed list can name: each call reads
  the repository's local and worktree config for them and blanks each one, and diff-family
  commands carry `--no-textconv`. A driver the operator configures globally (git-lfs) is left
  alone. A `Kconfig` is parsed in
  a minimal environment (kconfiglib's own view since 2.9; the process's is untouched) where
  `$(shell,…)` is refused and recorded rather than executed.
  ONE EXCEPTION (2.5, owner Q/A 2026-12-01): a shared host's `clew host add` / `clew host fetch`
  leave `core.sshCommand` and `credential.helper` to the operator's own config, so ssh and private
  https remotes authenticate (`gitenv.git_network_argv`). Every other key on the disarmed list
  (`gitenv.GIT_COMMAND_VALUED_KEYS`, plus the repository's own filter and diff drivers since 2.9)
  stays disarmed. EXACTLY THAT LIST, not every key git could ever run (2.9, #93 H9 a): a key such
  as `remote.<name>.uploadpack` or `core.gitProxy` is not on it, and is reachable only by someone
  who can already write the clone's config. Before each fetch, a clone whose own config (includes
  followed) sets a listed key is refused, and nothing is fetched for it.
- **A host token reaches only `dossier` and `search`, on its own repositories (2.5).** The
  daemon's gate allows one POSTed JSON-RPC message from an allow-list, so a method, resource or
  prompt added later is refused until it is listed. A target outside the grant is refused as
  unknown, naming only the granted repositories. Tokens are stored as SHA-256 in a 0600 file, and
  a widened file refuses every host token.
- **Every subprocess is bounded.** No call to git, cargo or doxygen can hang a build, a
  pre-commit run or a long-lived MCP server indefinitely.
- **Gate output and registry paths stay inside their roots.** The gate's full write path is
  validated before any directory is created; the registry refuses to delete outside its state
  root, resolving before it compares.

A test exists for each of these, and two of them — `tests/test_security_surface.py` and
`tests/test_packaging.py` — are structural: they assert the property over clew's own source
and packaging, so the next call site that breaks the rule is caught rather than the ones
already known.

## What clew does not promise

### 1. Indexing a repository runs that repository's code, by design

`cargo metadata` and `cargo doc` compile the target, which executes its `build.rs`, its
procedural macros and whatever its `.cargo/config.toml` directs. doxygen runs with the
target's own Doxyfile as base text. kconfiglib has a shell function. clew bounds these, scrubs
their environments and forces the settings that turn them into arbitrary-execution primitives
— but the tools themselves are the feature, and clew does not sandbox them.

**Treat `clew index <tree>` as equivalent in trust to `cargo build` on that tree.** There is
no sandbox and none is planned; a sandbox is the operator's to provide, with a container or a
restricted user.

Since 2.7, `clew wiki build` can also load a repository's own Sphinx extensions
(`wiki.sphinx.extensions`, from paths inside the repository). They are that repository's code,
running at build time, under the same trust.

### 2. The process environment is in scope

Subprocesses inherit the environment clew was started in. Run as the MCP plugin, that is the
editor's environment: `ANTHROPIC_API_KEY`, `GH_TOKEN`, `AWS_*`, `SSH_AUTH_SOCK` and whatever
else is exported there. clew scrubs the variables that change how git and kconfiglib behave,
because those are execution vectors. It does not and cannot scrub secrets in general — a
`build.rs` reads the environment it is given.

### 3. `clew.db` is as sensitive as the most sensitive file the build user can read

The database holds verbatim source bodies, comments, prose and configuration from everything
indexed. **Do not commit it and do not sync it.** A clew.db built over a tree containing
credentials contains those credentials.

### 4. clew is a prompt-injection carrier by construction

Its thesis is putting a third party's prose into a model's context with authority. A `@brief`,
a function body comment, a README chunk and a Kconfig `help` text are all attacker-controlled
on a hostile target, and they are served verbatim because serving them verbatim is the point.

The served `INSTRUCTIONS` frame repository text as data, and the prose corpora carry an
explicit provenance string. **Framing is not a filter.** It raises the cost of a naive
injection and does nothing against a determined one. A consumer that acts on indexed text
without review is trusting the indexed repository, and no amount of wording changes that.

### 5. `target` is not a security boundary

One server answers about every index on the machine. `target` selects which repository a query
reads; it is routing, not isolation, and any caller that can reach the server can name any
indexed repository. **A server's trust level is the union of every repository it has ever
indexed.** Separate trust domains need separate servers.

### 6. The gate is configured by the branch under test

`clew guard` reads `.clew.yaml` — including `guard:` — from the working tree, and runs inside
`git commit` as that user. Checking out an untrusted branch and committing is therefore an
execution event, with the same standing as running that branch's `Makefile`. The 1.1.0 audit
closed the specific path by which a branch's `.git/config` could make the gate run a command
of its choosing; the general position is unchanged.

### 7. No resource guarantees

Beyond doxygen's and cargo's timeouts and a cap on concurrent background builds, there is no
memory, disk or CPU bound. A repository can be large enough, or crafted enough, to exhaust any
of them. The timeouts are backstops against a hang, not a budget.

### 8. The supply chain, stated honestly

An adopter installing clew's pre-commit hook resolves clew's full dependency closure live from
PyPI. That closure includes `lang-parsing-substrate`, a single-maintainer 0.x wheel of roughly
38 MB of compiled Rust which parses every byte of every target repository in-process, with no
fallback parser and no verification by clew. clew pins its GitHub Actions and pre-commit hooks
by commit SHA and bounds its dependency versions, which narrows the window for a mutable-ref
substitution. It does not eliminate the position: a compromised release of a dependency is a
compromise of clew.

Two narrower positions, accepted rather than fixed (2.9, #93 S8; owner Q/A 2026-12-03):
- **This repository's `knots` complexity hook builds its crate dependencies unlocked.**
  pre-commit's rust language runs `cargo install --path .` without `--locked`, so the
  `Cargo.lock` knots commits is ignored. Its dependencies resolve to the newest compatible
  releases when the hook environment is first built on a machine or in CI; pre-commit then
  caches that build per rev. Running the binary from PATH at one `--locked` version was
  considered. It was declined for the per-machine install it needs.
- **Dependabot watches the GitHub Actions pins, not the pre-commit hook revs.** Those revs are
  pinned by commit and change only when updated by hand.

### 9. The wiki hub and issue fetching reach beyond the build

Two wiki features, both off by default, widen what a running clew touches:

- **The wiki hub** (`CLEW_WIKI=1`) listens inside the MCP server on 127.0.0.1, on a port the OS
  picks. One page lists every repository indexed on the machine and serves each one's wiki,
  including bundled function bodies. Every request needs the per-session token: the URL carries
  it once, which sets an HttpOnly, SameSite=Strict cookie scoped to the hub's random per-session
  path prefix (2.9), so no other server on 127.0.0.1 receives it. The token is also written to
  `wiki.json` under the state root, created with mode 0600. Anything that can read that file,
  or the URL, can read every indexed repository's wiki for the life of the session. Since 2.9.0
  one repository's pages cannot act with that reach: every hub response carries a
  Content-Security-Policy whose scripts are the hub's own origin plus clew's two inline flow
  players by hash; a `.js` file under `/r/` is served only when it is Sphinx's or clew's own;
  and a repository's raw HTML (MyST or rst raw blocks, inline tags, an .html doc) renders as
  text in its wiki. Building a
  wiki runs `clew wiki build` in a subprocess, which is a build of that repository in the sense
  of position 1.
- **Traced test runs** (`clew wiki trace-run`, or the hub with `CLEW_WIKI_RUN=1` as well) run
  one of the repository's tests under pytest in a subprocess, which executes that repository's
  code, again position 1. The interpreter is the repository's own `.venv` or `venv` when it has
  one, which is also code the repository supplies. The hub refuses the request (403) without the switch.
  Since 2.9.0 the hub takes the run only as a JSON POST behind the comment checks (session
  cookie, own origin, JSON); a GET is refused (405). The node id must name a file inside the
  repository and is passed after `--`, so it is never read as a pytest option. Span attributes
  carry argument and return values as their `repr`, up to 2,000 characters each, and the spans
  are written wherever `--out` names.
- **Issue fetching** (`wiki.issues.fetch: true`) makes the wiki build call GitHub's or Azure
  DevOps' REST API, with a token from the environment. It reads the repository's open issues,
  and only that tracker is contacted.

**The shared MCP daemon** (2.3, how the Claude Code plugin runs clew) is a listener as well.
`clew-mcp --daemon` serves MCP on 127.0.0.1, on a port the OS picks, to every session on the
machine; each session reaches it through `clew-proxy`, which starts it when none answers. Every
request needs a bearer token, written to `daemon/<version>/token` under the state root with mode
0600 at creation; a request without it gets 401 and never reaches MCP. The Host header must be
loopback (DNS rebinding) and a browser `Origin` is refused. Anything that can read the token file
can query and rebuild every index on the machine, through the same tools a session has. The
daemon exits after `CLEW_DAEMON_IDLE_SECONDS` (default 1800) with no request.

### 10. Nothing here is a vulnerability report

The ten positions above are the design. Reporting one back as a finding is useful only if it
comes with a case that the promise in the first section was broken.

## Reporting

Use GitHub's private vulnerability reporting on this repository. Include the position (A–D
above), the promise from the first section you believe is broken, and the smallest tree that
demonstrates it. A reproduction against a real `clew index` or `clew guard` run is worth more
than a reading of the source, because several of the plausible readings turn out to be closed
by a forced Doxyfile flag or a scrubbed environment that is not obvious locally.

## Security-relevant changes

### 1.1.0

The first security audit of the project. Positions A–D, 39 surviving findings, all fixed
before the tag. The ones an adopter should act on:

- **A repository's own `.git/config` could execute commands on every git call clew made**
  (critical). `core.fsmonitor` and its siblings are run as commands by git itself, so
  `git -C <root> ls-files` against a hostile tree executed attacker-chosen code. It needed no
  doxygen, no cargo and no Kconfig, it fired on the first git call of a build, and the same
  defect was present in the pre-commit gate — where it runs as the committing developer.
  **Anyone who indexed an untrusted repository with clew 1.0.39 or earlier should assume
  command execution was possible.**
- **A repository's Doxyfile plus `@verbinclude` could inline any readable file** into served
  documentation, labelled as that repository's own text. Closed by redefining the fourteen
  file-reading doxygen commands in the forced block; the cost is that an in-repo `@include` or
  `@snippet` is refused too, because doxygen resolves those itself and containment is not
  expressible through its configuration.
- **A `Kconfig` file ran commands.** `$(shell,…)` executes through kconfiglib; the parse also
  expanded the editor's environment into served `prompt` and `default` strings, and would
  import a repository-supplied `kconfigfunctions.py`. Now parsed in a minimal environment with
  a refusing `shell` installed through kconfiglib's own documented extension point, with
  refusals counted into `build_meta`.
- **Several committed-symlink and stated-path reads escaped the repository** — supplementary
  documents, file documentation, `kconfig.root`, `preprocessor.config_header`,
  `index_scope.roots`, doxygen's own traversal, and the gate's impact-report write path.
- **`index(action='cull', max_age_days=0)` destroyed every index on the machine.**
- **Every GitHub Action and pre-commit hook is now pinned by commit SHA**, including the only
  job that holds the publishing credential, which was pinned to a mutable branch ref.

The release also added this document, a root `SECURITY.md`, structural tests over clew's own
subprocess use and packaging, and private vulnerability reporting on the repository.

### 2.9.0

The pre-3.0.0 security pass (#93): four independent read-only reviews of every surface added
since 1.1.0, each SECURITY.md promise re-tested, every finding verified against the code before
it was fixed. Fixes land RED-first, one class per commit.

- **A repository's Doxyfile could run a program and overwrite files under doxygen 1.18** (high).
  The forced block was a denylist written against doxygen 1.9.8. `USE_HTAGS` with
  `EXTERNAL_TOOL_PATH` ran a repository-shipped `htags`; `WARN_LOGFILE` with `WARN_FORMAT` wrote
  chosen text over any file the user can write; `SQLITE3_OUTPUT` placed doxygen's database in
  any existing directory; a `$(VAR)` value expanded the caller's environment into served
  documentation. The Doxyfile is now read through an allowlist, and the forced block restates
  each of those keys. Measured on the four acceptance repositories: 0 call edges lost or gained.
  **Anyone who indexed an untrusted repository's Doxyfile with clew 2.8.x or earlier on doxygen
  newer than 1.9.8 should assume command execution was possible.**
- **A repository's own git filter and textconv drivers still ran commands** (high). The 1.1.0
  fix disarmed a fixed list of keys; a filter or diff driver is keyed by a name the repository's
  `.gitattributes` chooses, so `git status` (every build) and the gate's `git diff` / `git add`
  ran a repository-defined clean filter or textconv. Each git call now reads the repository's
  local config for those keys and blanks them (measured: 3.0 ms added per git call), and
  diff-family commands carry `--no-textconv`. **Anyone who indexed, or ran the gate in, an
  untrusted repository whose `.git` directory came with it (a tarball, a copied checkout)
  should assume command execution was possible.**
- **The hub's trace endpoint passed its test name to pytest as an argument** (high, with
  `CLEW_WIKI_RUN=1`). `test=--basetemp=<dir>` made pytest delete that directory, and any pytest
  option could be injected, through a GET that a page on any local port could fire. The node id
  is now validated (a file inside the repository, no leading `-`) and passed after `--`, and the
  run is a JSON POST behind the comment checks; a GET is refused.
- **A repository's own HTML and scripts ran on the wiki hub's origin** (high). Raw HTML in a
  README or doc, an .html doc embedded verbatim, or a .js file its docs linked reached the
  browser as markup and script on the hub's origin, where it could read every indexed
  repository through `/api/` and post comments framed as the person's own. Now (owner Q/A
  2026-12-02) the hub sends a Content-Security-Policy that allows only its own scripts and
  clew's two inline players by hash, refuses any other `.js` under `/r/`, and the build renders
  a repository's raw HTML as text. The cost: a repository whose docs rely on raw HTML (badges,
  layout) sees it as text in its clew wiki.
- **A host token holder could make the host check out and build without bound** (high). An
  invented `sub_index` got its own revisions directory with its own keep-5 budget, and without
  `@rev` it registered a new target and directory before being refused. Under a grant, a
  `sub_index` must now be one the repository's own declaration names; anything else is refused,
  with the grant's single refusal message, before anything is registered, cloned or built.
- **A Doxyfile's INPUT could name files outside the repository** (medium; only under
  `scope='doxyfile'`, which a caller or a prompt in the repository can ask for). They were
  indexed and served. An INPUT entry now must resolve, from the Doxyfile's directory, inside the
  repository (a `docs/Doxyfile` naming `../src` still works); anything else is dropped and
  named, in doxygen's run and in the tree scan that mirrors it.
- **One request for a new revision froze every session on a shared daemon** (medium). Resolving
  `repo@rev` clones and checks out, and it ran on the server's event loop. It now runs in a
  worker thread, with the request's grant carried into it.
- **The proxy trusted any listener on the daemon's old port** (medium on a multi-user machine).
  After an unclean daemon exit, another local user could bind the freed port, receive every
  request (bearer token and project path included) and answer as clew. The proxy now accepts a
  port only when its listener answers a fresh nonce with HMAC-SHA256 under the daemon's token.
- **The state root was readable by other local users** (low; low-medium on a shared host, where
  it bypassed the per-repository grants). It is now created 0700; an existing wider default
  root is narrowed, and an explicitly chosen `CLEW_STATE_HOME` is warned about and left as
  chosen. CORRECTED in 2.9.1: in 2.9.0 a `CLEW_STATE_HOME` that did not exist yet was created
  by the proxy with the default mode and then treated as chosen; every place that first
  creates the root now makes it 0700 (found by the 2.9.0 release smoke test).
- **A committed file symlink out of the tree was followed by the JS/TS and shell harvesters**
  (medium). Doxygen already refused it, but the tree walk took file symlinks in, so those layers
  indexed outside files' names and comments under in-repository paths. The walk now drops a
  symlink that resolves outside the repository, named in a warning; every harvester inherits it.
- **The release build ran unpinned tooling while holding the PyPI publishing identity** (medium).
  `build`, `twine` and the `hatchling` backend were installed at whatever version was newest,
  in the job with `id-token: write`. The build now runs in its own job with exact pins and no
  identity; the publishing job only downloads the built files and runs the pinned publish
  action. The release gate also counted a fork pull request's CI run from a branch named
  `main`; it now counts only push runs of this repository (low).
- **The Azure wiki template pushed with the job token after running the repository's code**
  (medium for pipelines that build pull requests). The publish step is now skipped for
  pull-request builds. Git ignores global and system config and hooks a build step may have
  planted, and receives the token through its environment rather than its arguments.
  Parameters reach the scripts as environment variables, and `wikiPath` refuses `..`.
- **Paths a repository declared in `.clew.yaml` could name files outside it** (low for the
  index, medium where the wiki shows a catalog's rows). `requirements.file`, the declared
  manifests and `enrich` are now contained to the repository, as `doxyfile:` always was. A path a
  caller passes as an option is the operator's own and is unchanged; pinned external catalogs
  in sibling checkouts are a designed feature and are unchanged.
- **Three lower findings in the export, the hook and the wiki action** (low).
  - The Azure CLI reads a file for any argument starting with `@`, and catalog text reached
    those arguments; such a value is now refused before `az` runs.
  - The hook's tally files in the shared temporary directory followed a planted symlink and
    truncated its target; they are now opened without following links, at 0600.
  - The wiki GitHub Action pasted its `version` input into script text; it now arrives through
    the environment like every other input.
- **A commit force-pushed away upstream could still be served to a token holder** (low to
  medium). It survives in a host clone until gc, and a short-sha probe found it. Under a grant, a
  revision must now be reachable from one of the clone's refs.
- **One deeply nested source file ended the whole build** (low). The syntax-tree walkers
  recurse, and a file nested tens of thousands deep raised RecursionError. That file is now
  skipped and named in a warning; the build completes.
- **Three info-level hardenings.**
  - `protocol.ext.allow` is now disarmed as `never`; the empty value it had is invalid, so git
    refused `ext::` only by failing.
  - Removing a registry record that names the state root itself no longer deletes the root.
  - The hub compares its token as bytes, so a non-ASCII token is refused rather than crashing the
    request.
- **Host-daemon hardenings** (info). A host token's `limit`, `max_body_lines` and
  `max_neighbors` are clamped (100, 480, 100); the token file is parsed once per change rather
  than per request; the unix socket is created 0660 rather than chmod-ed after bind. The git-keys
  promise above now says exactly which keys it covers.
- **Another repository could be listed as a sub-index of this one** (low). A second repository
  registered from a directory named `<this slug>.<x>` matched this one's sub-index prefix, and
  `sub_index=` answered from its database. A directory that is another repository's registered
  target is now never a sub-index; an unrecorded database built for this repository still is.
- **Replies to a host token named the host's paths** (low). A clone's path, a revision tree and
  the state root (the operator's username and layout) appeared in `target` and in refusals.
  Under a grant they now read as the repository's name, `name@sha`, and `<host>`.
- **The wiki hub's cookie reached every server on 127.0.0.1** (low to medium). Cookies do not
  isolate by port, so a `Path=/` cookie went to any local dev server, and two hubs overwrote each
  other's. Every hub URL is now under a random per-session prefix, and the cookie is scoped to it.
- **A host daemon accepted its unrestricted local token on the forwarded port** (low). A leaked
  local token file was then a network credential with every tool. A host daemon now has a second
  loopback listener for the machine's own sessions, the only one that takes the local token; the
  forwarded port and the unix socket take host tokens alone.
- **The last info-level items.**
  - A Kconfig parse no longer swaps the whole process's environment, so no other thread of the
    shared daemon can start a subprocess with the parse's minimal one.
  - Every git call built through `git_argv` also passes `git_env` (five did not), pinned by a test.
  - Read-only database URIs quote their path.
  - The SBOM script's subprocesses are bounded.
