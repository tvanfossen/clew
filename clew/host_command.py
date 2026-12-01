# SPDX-License-Identifier: MIT
"""`clew host` — the shared host's operator commands (2.5, clew#71 / clew#89).

    clew host metrics [--since HOURS]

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

HOST_COMMAND = "host"


## @brief Parse arguments and run one `clew host` verb.
## @param argv Arguments after `clew host`.
## @return Exit status: 0 printed, 2 a refused argument.
## @version 1
## @req REQ-DDB-MCP-001
def host_main(argv: list[str]) -> int:
    """A NON-POSITIVE WINDOW IS REFUSED: "the last 0 hours" holds nothing and would read as an idle
    daemon.

    @brief Entry point for `clew host`.
    @return Exit status.
    """
    from .mcp_server.daemon import daemon_dir
    from .mcp_server.metrics import FILE_NAME, Metrics

    parser = argparse.ArgumentParser(
        prog=f"clew {HOST_COMMAND}", description="Shared-host commands."
    )
    verbs = parser.add_subparsers(dest="verb", required=True)
    metrics = verbs.add_parser("metrics", help="print the shared daemon's own use as JSON")
    metrics.add_argument("--since", type=float, default=24.0, help="hours back (> 0; default 24)")
    args = parser.parse_args(argv)
    if args.since <= 0:
        sys.stderr.write("clew host metrics: --since must be > 0 hours\n")
        return 2
    directory = daemon_dir()
    if not (directory / FILE_NAME).exists():
        out = {
            "window_hours": args.since,
            "note": f"No shared daemon has kept metrics in {directory}.",
        }
    else:
        out = Metrics(directory).report(args.since)
    sys.stdout.write(json.dumps(out, default=str) + "\n")
    return 0
