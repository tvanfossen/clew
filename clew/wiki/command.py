# SPDX-License-Identifier: MIT
"""`clew wiki` — the documentation subcommand.

    clew wiki flow ENTRY [--qualified Q] [--depth N] [--lanes files|packages|threads]
                         [--stop-at NAME ...] [--index DB | --repo-root DIR]

    clew wiki trace [--junit X.xml ...] [--coverage cov.xml] [--target-only GLOB ...]
    clew wiki trace ... [--mutations M.yaml]
    clew wiki check [--config FILE]      # validate the `wiki:` section; no Sphinx import
    clew wiki build --out DIR [--audience NAME] [--version KEY] [--config FILE]
    clew wiki diff --out DIR FROM TO     # compare two version-keyed builds

`--config FILE` reads that file's `wiki:` section instead of `<repo>/.clew.yaml`, so a repository
can be documented without writing into it. `--version KEY` writes `<out>/<KEY>/` and lists it in
`<out>/index.html`; `diff` prints the changes between two keys as JSON and writes
`<out>/diff-FROM-TO.html`.

`flow` prints the derived sequence flow (clew.wiki.flow) as JSON on stdout, stamped with
`flow_version`; `trace` prints every requirement's evidence tier (clew.wiki.evidence), stamped
`trace_version`. Exit codes follow `clew query`: 0 printed, 1 no index (stdout empty), 2 refused
(unknown entry or lane strategy; the reason on stderr).

@brief The `clew wiki` subcommand.
@version 4
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

## The command word `cli.main()` dispatches on.
WIKI_COMMAND = "wiki"


## @brief The argument parser for `clew wiki`.
## @return The parser.
## v2: the `trace` verb.
## v3: `check` and `build`.
## v4: `diff`, `--version`, `--config`, `--mutations`, `flow --svg --animate`.
## v5: `trace --config` (W15/W16 imports).
## v6: `check --refresh` / `build --refresh` (the pre-commit hook has no index yet).
## v7: `trace-run` (round 3, P4b).
## v8: `build --format markdown --flavor` (round 3, P5b).
## v9: `check --before-tests` (round 3, P6c).
## v10: help text names the top-level tests: section (2.0.0)
## v11: #73 small items (2.1): --wiki-config
## v12: #72 items 8 and 12 (2.1): --summary
## v13: propose-modes (2.2, flowchart F4)
## v14: migrate-puml (2.6, clew#72 D3)
## v15: clew#85 item 1: build variants: --variant
## @version 15
## @utility
def _parser() -> argparse.ArgumentParser:
    """@brief Build the parser. @return Parser."""
    from .flow import LANES

    parser = argparse.ArgumentParser(prog=f"clew {WIKI_COMMAND}")
    sub = parser.add_subparsers(dest="verb", required=True)
    flow = sub.add_parser("flow", help="a sequence flow derived from the index, as JSON")
    flow.add_argument("entry")
    flow.add_argument("--qualified")
    flow.add_argument("--depth", type=int, default=3)
    flow.add_argument("--lanes", default="files", help=", ".join(LANES))
    flow.add_argument("--stop-at", nargs="*", default=[])
    flow.add_argument("--index")
    flow.add_argument("--repo-root")
    flow.add_argument("--indent", type=int, default=None)
    flow.add_argument("--svg", action="store_true", help="print the SVG diagram, not JSON")
    flow.add_argument("--animate", action="store_true", help="with --svg: play the steps in order")
    trace = sub.add_parser("trace", help="requirement evidence from JUnit and Cobertura, as JSON")
    trace.add_argument("--junit", nargs="*", default=[], help="JUnit XML report(s)")
    trace.add_argument("--coverage", help="a Cobertura XML report")
    trace.add_argument(
        "--target-only", nargs="*", default=[], help="test-name globs needing hardware"
    )
    trace.add_argument("--mutations", help="a mutation record: [{mechanism, test, killed}]")
    trace.add_argument("--config", help="a file whose tests: imports (W15/W16) apply")
    trace.add_argument("--index")
    trace.add_argument("--repo-root")
    trace.add_argument("--indent", type=int, default=None)
    check = sub.add_parser("check", help="validate the wiki: section against the index (no Sphinx)")
    check.add_argument("--index")
    check.add_argument("--repo-root")
    check.add_argument("--config", help="a file whose wiki: section applies")
    check.add_argument("--wiki-config", help="a wiki: section layered over the repository's own")
    check.add_argument("--refresh", action="store_true", help="bring the index current first")
    check.add_argument(
        "--before-tests",
        action="store_true",
        help="the test reports are written later (a pre-commit hook): do not require them yet",
    )
    build = sub.add_parser("build", help="render the site (needs clew-trace[wiki])")
    build.add_argument("--out", required=True, help="output directory; the site is <out>/html")
    build.add_argument(
        "--format", default="html", choices=("html", "markdown"), help="markdown: wiki pages"
    )
    build.add_argument("--flavor", default="github", help="markdown for: github, ado")
    build.add_argument("--audience", help="an audience from wiki.audiences")
    build.add_argument(
        "--variant", help="one build variant: its requirements, under <out>/<variant>/"
    )
    build.add_argument("--version", help="a version key: the site goes to <out>/<key>/")
    build.add_argument("--config", help="a file whose wiki: section applies")
    build.add_argument("--wiki-config", help="a wiki: section layered over the repository's own")
    build.add_argument(
        "--summary", help="write the CI evidence summary here (default for HTML: <out>/summary.md)"
    )
    build.add_argument("--refresh", action="store_true", help="bring the index current first")
    build.add_argument("--index")
    build.add_argument("--repo-root")
    run = sub.add_parser(
        "trace-run", help="run one test traced; spans as OTLP JSON (runs its code)"
    )
    run.add_argument("--test", required=True, help="pytest node id, e.g. tests/test_m.py::test_x")
    run.add_argument("--out", required=True, help="where the spans go (OTLP JSON)")
    run.add_argument("--index")
    run.add_argument("--repo-root")
    run.add_argument("--indent", type=int, default=None)
    ## 2.2 (flowchart F4): a reviewed draft of per-assertion failure-mode markers.
    modes = sub.add_parser(
        "propose-modes",
        help="draft which assertion fails into which declared mode, as YAML; --apply a reviewed one",
    )
    modes.add_argument("--files", nargs="*", default=None, help="limit to these test files")
    modes.add_argument("--apply", help="write the `accepted` entries of this reviewed draft")
    modes.add_argument("--index")
    modes.add_argument("--repo-root")
    ## 2.6 (clew#72 D3): PlantUML sequence diagrams to declared flow files, refusing what it cannot map.
    migrate = sub.add_parser(
        "migrate-puml",
        help="convert PlantUML sequence diagrams to *.flow.yaml (fails on any unmapped line)",
    )
    migrate.add_argument("files", nargs="+", help="the .puml files")
    migrate.add_argument("--out", required=True, help="the directory to write *.flow.yaml into")
    migrate.add_argument("--library", default="", help="the participant id that is this repository")
    diff = sub.add_parser("diff", help="compare two version-keyed builds")
    diff.add_argument("--out", required=True, help="the versioned output root")
    diff.add_argument("old")
    diff.add_argument("new")
    diff.add_argument("--indent", type=int, default=None)
    return parser


## @brief Entry point for `clew wiki`.
## @param argv Arguments after `clew wiki`.
## @return Exit status.
## v2: dispatches `trace` too.
## v3: and `check` / `build`.
## v4: and `diff`, which needs no index.
## v5: `trace` gets the repository (for `--config` imports).
## v6: `--refresh` refreshes the index before `check` / `build`.
## v7: `trace-run`, which needs no index (it overlays the expected flow when one exists).
## v8: `open` (round 3, P5a), dispatched before the parser: it owns its own arguments.
## v9: #73 small items (2.1): --wiki-config
## v10: propose-modes (2.2, flowchart F4)
## v11: migrate-puml, which needs no index (2.6, clew#72 D3)
## @version 11
## @req REQ-DDB-WIKI-001
def wiki_main(argv: list[str]) -> int:
    """@brief Dispatch a wiki verb. @return Exit status."""
    from ..query_command import _locate

    if argv[:1] == ["open"]:
        from .open_command import open_main

        return open_main(argv[1:])
    args = _parser().parse_args(argv)
    if args.verb == "diff":
        return _diff(args)
    if args.verb == "trace-run":
        return _trace_run(args)
    if args.verb == "migrate-puml":
        return _migrate_puml(args)
    db, repo = _locate(args)
    if getattr(args, "refresh", False):
        from ..refresh_command import refresh_main

        refresh_main(["--repo-root", str(repo or Path.cwd()), "--output", str(db)])
    if not db.is_file():
        sys.stderr.write(f"clew wiki: no index at {db} — build one with `clew --repo-root`\n")
        return 1
    if args.verb == "propose-modes":
        return _propose_modes(args, db, repo or Path.cwd())
    if args.verb in ("check", "build"):
        from .config import wiki_overlay

        ## #73 item 5 (2.1): an organisation's wiki settings over the repository's own.
        with wiki_overlay(Path(args.wiki_config) if args.wiki_config else None):
            return _site(args, db, repo or Path.cwd())
    try:
        text = _flow(args, db, repo) if args.verb == "flow" else _json(_trace(args, db, repo), args)
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"clew wiki: refused — {exc}\n")
        return 2
    sys.stdout.write(text + "\n")
    return 0


## @brief Convert PlantUML files to declared flow files (clew#72 D3).
## @param args Parsed arguments.
## @return Exit status: 0 every file written, 1 when any file was refused (the others are written).
## @version 1
## @req REQ-DDB-WIKI-001
def _migrate_puml(args: argparse.Namespace) -> int:
    """A REFUSED FILE WRITES NOTHING, and its refusal names its line. The other files are still
    written, so a large migration reports every problem in one run rather than the first.

    @brief migrate-puml verb.
    @return Exit status.
    """
    from .migrate_puml import MigrationError, migrate_puml

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    refused = 0
    for name in args.files:
        source = Path(name)
        try:
            text = migrate_puml(source.read_text(encoding="utf-8"), name, args.library)
        except (MigrationError, OSError) as exc:
            sys.stderr.write(f"clew wiki migrate-puml: refused — {exc}\n")
            refused += 1
            continue
        target = out / (source.stem + ".flow.yaml")
        target.write_text(text, encoding="utf-8")
        sys.stdout.write(f"{name} -> {target}\n")
    return 1 if refused else 0


## @brief Print a failure-mode draft, or apply a reviewed one.
## @param args Parsed arguments.
## @param db The index.
## @param repo The repository.
## @return Exit status: 0 printed or applied, 2 when any accepted entry was refused.
## @version 1
## @req REQ-DDB-WIKI-043
def _propose_modes(args: argparse.Namespace, db: Path, repo: Path) -> int:
    """A REFUSED ENTRY IS NAMED AND THE RUN FAILS (2), so a review applied to a file that moved
    on is never reported as done; the entries that did apply stay applied.

    @brief propose-modes verb.
    @return Exit status.
    """
    import yaml

    from .proposemodes import apply, proposals

    if not args.apply:
        draft = proposals(db, repo, args.files)
        sys.stdout.write(yaml.safe_dump(draft, sort_keys=False, allow_unicode=True))
        return 0
    entries = yaml.safe_load(Path(args.apply).read_text(encoding="utf-8")) or []
    written, refused = apply(repo, entries)
    for line in refused:
        sys.stderr.write(f"clew wiki: propose-modes refused — {line}\n")
    sys.stdout.write(f"{written} marker(s) written\n")
    return 2 if refused else 0


## @brief Write the wiki as Markdown pages for a GitHub or Azure DevOps wiki.
## @param args Parsed arguments.
## @param db The index.
## @param repo The repository.
## @param config A config file, or None.
## @return Exit status: 0 written, 2 refused.
## v2: #72 items 8 and 12 (2.1): --summary
## v3: clew#85 item 1: build variants: --variant
## @version 3
## @req REQ-DDB-WIKI-038
def _markdown(args: argparse.Namespace, db: Path, repo: Path, config: Path | None) -> int:
    """@brief Markdown build. @return Exit status."""
    from .markdown import build_markdown

    try:
        target = Path(args.out)
        ## clew#85 item 1: a variant's Markdown, like its HTML, from the variant's own index.
        if args.variant:
            from .variants import variant_index

            target = target / args.variant
            target.mkdir(parents=True, exist_ok=True)
            db = variant_index(db, args.variant, target / ".variant-index.db")
        out = build_markdown(
            repo,
            db,
            target,
            args.flavor,
            audience=args.audience,
            config_path=config,
            summary=Path(args.summary) if args.summary else None,
        )
    except ValueError as exc:
        sys.stderr.write(f"clew wiki: refused — {exc}\n")
        return 2
    sys.stdout.write(f"{out}\n")
    return 0


## @brief Run one test traced, write its spans, print the run and its overlay.
## @param args Parsed arguments.
## @return Exit status: 0 ran (whatever the test's outcome), 2 the run could not happen.
## v2: creates the --out directory (2.1, found wiring CI)
## @version 2
## @req REQ-DDB-WIKI-035
def _trace_run(args: argparse.Namespace) -> int:
    """THE OVERLAY NEEDS AN INDEX, the run does not: without one the spans and checkpoints are
    still written and printed, and `overlay` is absent — never an empty comparison.

    @brief Trace-run verb.
    @return Exit status.
    """
    from ..query_command import _locate
    from .tracerun import overlay, trace_test

    repo = Path(args.repo_root or Path.cwd()).resolve()
    try:
        run = trace_test(repo, args.test)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"clew wiki: trace-run refused — {exc}\n")
        return 2
    ## 2.1 (found wiring this into CI): a fresh checkout has no `build/traces/`.
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(run["otlp"], indent=args.indent), encoding="utf-8")
    report = {k: run[k] for k in ("passed", "checkpoints", "failure", "dropped")}
    db, _repo = _locate(args)
    if db.is_file():
        report["overlay"] = overlay(expected_steps(db, repo, args.test), run["otlp"])
    sys.stdout.write(json.dumps(report, indent=args.indent) + "\n")
    return 0


## @brief The index's expected flow for a test, as (caller, callee) pairs.
## @param db The index.
## @param repo The repository.
## @param nodeid The test's node id.
## @return Pairs in flow order ([] when the index has no such test function).
## @version 1
## @req REQ-DDB-WIKI-035
def expected_steps(db: Path, repo: Path, nodeid: str) -> list[tuple[str, str]]:
    """@brief Expected steps. @return Pairs."""
    from .flow import derive_flow

    file, _, name = nodeid.partition("::")
    name = name.split("::")[-1].split("[")[0]
    try:
        flow = derive_flow(db, repo, name, file=file, depth=2)
    except ValueError:
        return []
    return [(s.caller, s.callee) for s in flow.steps]


## @brief A payload as JSON text.
## @param payload Plain data.
## @param args Parsed arguments (for `--indent`).
## @return JSON text.
## @version 1
## @utility
def _json(payload: dict[str, Any], args: argparse.Namespace) -> str:
    """@brief Serialise. @return Text."""
    return json.dumps(payload, indent=args.indent)


## @brief The `flow` verb's output: JSON, or the SVG diagram with `--svg`.
## @param args Parsed arguments.
## @param db The index.
## @param repo The working tree, or None.
## @return The text to print.
## v2: `--svg` / `--animate` (W12).
## @version 2
## @utility
def _flow(args: argparse.Namespace, db: Path, repo: Path | None) -> str:
    """@brief Derive and render the flow. @return Text."""
    flow = _flow_object(args, db, repo)
    if args.svg:
        from .svg import flow_svg

        return flow_svg(flow, animate=args.animate)
    return _json(dataclasses.asdict(flow), args)


## @brief Derive the flow the arguments name.
## @param args Parsed arguments.
## @param db The index.
## @param repo The working tree, or None.
## @return The Flow.
## @version 1
## @utility
def _flow_object(args: argparse.Namespace, db: Path, repo: Path | None) -> Any:
    """@brief Derive the flow. @return Flow."""
    from .flow import derive_flow

    return derive_flow(
        db,
        repo or db.parent,
        args.entry,
        qualified=args.qualified,
        depth=args.depth,
        lanes=args.lanes,
        stop_at=tuple(args.stop_at),
    )


## @brief The `trace` verb's payload.
## @param args Parsed arguments.
## @param db The index.
## @param repo The repository (the imports' paths are relative to it).
## @return Evidence rows as plain data, stamped `trace_version`.
## v2: `--mutations` (rows gain `mutations`, additive: trace_version stays 1).
## v3: `--config` applies the section's W15/W16 imports (rows gain `layers`, additive).
## @version 3
## @utility
def _trace(args: argparse.Namespace, db: Path, repo: Path | None) -> dict[str, Any]:
    """THE IMPORTS COME FROM A `wiki:` SECTION, never from a flag per format, so the trace a CLI
    prints and the one a site shows read the same declaration.

    @brief Grade the requirements.
    @return Plain data.
    """
    from .config import EvidenceInputs, load_wiki_config
    from .evidence import requirement_evidence

    root = repo or Path.cwd()
    inputs = EvidenceInputs()
    if args.config:
        config, problems = load_wiki_config(root, Path(args.config))
        if problems:
            raise ValueError("wiki configuration problems: " + "; ".join(problems))
        inputs = config.inputs
    rows = requirement_evidence(
        db,
        junit=[Path(p) for p in args.junit],
        coverage=Path(args.coverage) if args.coverage else None,
        target_only=tuple(args.target_only),
        mutations=Path(args.mutations) if args.mutations else None,
        inputs=inputs,
        repo_root=root,
    )
    return {"trace_version": 1, "requirements": [dataclasses.asdict(r) for r in rows]}


## @brief The EARS notes for `check`, when the repository turned EARS on.
## @param repo The repository.
## @param db The index.
## @param config_path An out-of-tree config, or None.
## @return Notes.
## @version 1
## @req REQ-DDB-WIKI-042
def _ears_notes(repo: Path, db: Path, config_path: Path | None) -> list[str]:
    """@brief Read `wiki.check.ears`, then the index. @return Notes."""
    from .config import load_wiki_config
    from .ears import ears_notes

    config, _problems = load_wiki_config(repo, config_path)
    return ears_notes(db, config.ears)


## @brief The `check` and `build` verbs.
## @param args Parsed arguments.
## @param db The index.
## @param repo The repository.
## @return Exit status: 0 clean / built, 1 problems found, 2 refused.
## v2: `--config` and `--version`.
## v3: `--format markdown` writes wiki pages instead.
## v4: `check --before-tests`.
## v5 (2.0.0, S9): `check` prints EARS notes on stderr when `wiki.check.ears` is on.
## v6: #72 items 8 and 12 (2.1): --summary
## v7: clew#85 item 1: build variants: --variant
## @version 7
## @utility
def _site(args: argparse.Namespace, db: Path, repo: Path) -> int:
    """`check` PRINTS EVERY PROBLEM, one per line on stdout, and exits 1 when there is any — the
    shape a pre-commit hook wants. `build` prints the site's path.

    @brief Check or build the site.
    @return Exit status.
    @version 3
    """
    config = Path(args.config) if args.config else None
    if args.verb == "check":
        from .check import check_wiki

        problems = check_wiki(repo, db, config, before_tests=args.before_tests)
        for problem in problems:
            sys.stdout.write(f"{problem}\n")
        ## S9: NOTES ON STDERR, AND THE EXIT CODE IS THE PROBLEMS' ALONE (never a gate).
        for note in _ears_notes(repo, db, config):
            sys.stderr.write(f"{note}\n")
        return 1 if problems else 0
    from .build import build_wiki

    if getattr(args, "format", "html") == "markdown":
        return _markdown(args, db, repo, config)
    try:
        site = build_wiki(
            repo,
            db,
            Path(args.out),
            audience=args.audience,
            version=args.version,
            config_path=config,
            summary=Path(args.summary) if args.summary else None,
            variant=args.variant,
        )
    except ValueError as exc:
        sys.stderr.write(f"clew wiki: refused — {exc}\n")
        return 2
    sys.stdout.write(f"{site}\n")
    return 0


## @brief The `diff` verb: compare two version-keyed builds.
## @param args Parsed arguments.
## @return Exit status: 0 printed, 2 refused (a key never recorded).
## @version 1
## @utility
def _diff(args: argparse.Namespace) -> int:
    """@brief Diff two versions. @return Exit status."""
    from .versions import diff_versions

    try:
        diff = diff_versions(Path(args.out), args.old, args.new)
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"clew wiki: refused — {exc}\n")
        return 2
    sys.stdout.write(json.dumps(diff, indent=args.indent) + "\n")
    return 0
