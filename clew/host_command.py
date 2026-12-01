# SPDX-License-Identifier: MIT
"""`clew host` — the shared host's operator commands (2.5, clew#71 / clew#89).

    clew host metrics [--since HOURS]
    clew host add <remote> [--name NAME]
    clew host fetch [NAME]

`metrics` prints the shared daemon's own use as JSON (docs/proposals/89-daemon-metrics.md): per
project and tool, requests, latency, reply bytes and errors; per target, refreshes and their
CPU-seconds; and the per-minute series. It reads the daemon's `metrics.sqlite` for this clew
version and never creates it: no daemon has run means no figures, said in a note.

@brief The `clew host` subcommand.
@version 1
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HOST_COMMAND = "host"


## @brief Parse arguments and run one `clew host` verb.
## @param argv Arguments after `clew host`.
## @return Exit status: 0 done, 1 a fetch row failed, 2 a refused argument.
## v2: clew#71 part D adds `add` and `fetch`
## @version 2
## @req REQ-DDB-MCP-001
def host_main(argv: list[str]) -> int:
    """EVERY VERB PRINTS ONE JSON DOCUMENT, so CI and a cron read results, not log lines.

    @brief Entry point for `clew host`.
    @return Exit status.
    """
    parser = argparse.ArgumentParser(
        prog=f"clew {HOST_COMMAND}", description="Shared-host commands."
    )
    verbs = parser.add_subparsers(dest="verb", required=True)
    metrics = verbs.add_parser("metrics", help="print the shared daemon's own use as JSON")
    metrics.add_argument("--since", type=float, default=24.0, help="hours back (> 0; default 24)")
    add = verbs.add_parser("add", help="clone a remote onto this host and register it")
    add.add_argument("remote", help="the repository to clone")
    add.add_argument("--name", help="the name to keep it under (default: from the remote)")
    fetch = verbs.add_parser("fetch", help="bring host repositories current and build them")
    fetch.add_argument("name", nargs="?", help="one repository (default: every one)")
    args = parser.parse_args(argv)
    handler = {"metrics": _metrics, "add": _add, "fetch": _fetch}[args.verb]
    try:
        status, out = handler(args)
    except (ValueError, RuntimeError) as exc:
        sys.stderr.write(f"clew host {args.verb}: {exc}\n")
        return 2
    sys.stdout.write(json.dumps(out, default=str) + "\n")
    return status


## @brief `clew host metrics`.
## @param args Parsed arguments.
## @return (status, reply).
## @version 1
## @utility
def _metrics(args: argparse.Namespace) -> tuple[int, dict]:
    """A NON-POSITIVE WINDOW IS REFUSED: "the last 0 hours" holds nothing and would read as an idle
    daemon. With no store, no daemon kept metrics, said in a note.

    @brief Report the daemon's metrics.
    @return Pair.
    """
    from .mcp_server.daemon import daemon_dir
    from .mcp_server.metrics import FILE_NAME, Metrics

    if args.since <= 0:
        raise ValueError("--since must be > 0 hours")
    directory = daemon_dir()
    if not (directory / FILE_NAME).exists():
        note = f"No shared daemon has kept metrics in {directory}."
        return 0, {"window_hours": args.since, "note": note}
    return 0, Metrics(directory).report(args.since)


## @brief `clew host add`.
## @param args Parsed arguments.
## @return (status, reply).
## @version 1
## @utility
def _add(args: argparse.Namespace) -> tuple[int, dict]:
    """@brief Add a host repository. @return Pair."""
    from .hostrepos import add_repo

    target = add_repo(args.remote, name=args.name)
    return 0, {"added": target.repo_path, "slug": target.slug}


## @brief `clew host fetch`.
## @param args Parsed arguments.
## @return (status, reply): 1 when any repository's row is an error.
## @version 1
## @utility
def _fetch(args: argparse.Namespace) -> tuple[int, dict]:
    """@brief Fetch host repositories. @return Pair."""
    from .hostrepos import fetch_repos

    rows = fetch_repos(args.name, None, build_index)
    return (1 if any("error" in r for r in rows) else 0), {"fetched": rows}


## @brief Build one repository's index in this process, the way `clew` builds it.
## @param repo The repository root.
## @param db The index database to write.
## @return None.
## @version 1
## @utility
def build_index(repo: Path, db: Path) -> None:
    """THE BUILD'S PROGRESS GOES TO STDERR. Its progress display writes to stdout, and `fetch`'s
    stdout is one JSON document a cron or CI parses; a test caught the two interleaved.

    @brief Full build.
    @return None.
    """
    import contextlib

    from .cli import _build_argparser, _run_pipeline

    argv = ["--output", str(db), "--repo-root", str(repo)]
    with contextlib.redirect_stdout(sys.stderr):
        _run_pipeline(_build_argparser().parse_args(argv))
