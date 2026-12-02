# SPDX-License-Identifier: MIT
"""`clew requirements export` — the catalog to an issue tracker, as a sync target (clew#68 item 4).

    clew requirements export --to github --repo OWNER/NAME [--label requirement] [--apply] [--index DB]
    clew requirements export --to ado --org URL --project P [--ado-type T --ado-open S --ado-closed S] [--apply]

docs/proposals/68-tracker-export.md (owner Q/A 2026-12-01). A DRY RUN BY DEFAULT: the plan is
printed (create, update, close, each with what changes) and nothing is written until `--apply`.
GitHub through the operator's own `gh auth`; clew stores no credential.

@brief The `clew requirements` subcommand.
@version 1
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REQUIREMENTS_COMMAND = "requirements"


## @brief The tracker a command names.
## @param args Parsed arguments.
## @return A Tracker.
## v2: ADO
## @version 2
## @utility
def tracker_for(args: argparse.Namespace) -> object:
    """@brief Build the tracker. @return Tracker."""
    from .tracker import AdoTracker, GitHubTracker

    if args.to == "ado":
        if not (args.org and args.project):
            raise ValueError("--to ado needs --org and --project")
        return AdoTracker(
            args.org, args.project, args.label, args.ado_type, args.ado_open, args.ado_closed
        )
    if not args.repo:
        raise ValueError("--to github needs --repo OWNER/NAME")
    return GitHubTracker(args.repo, args.label)


## @brief Parse arguments, plan the export, and apply it when asked.
## @param argv Arguments after `clew requirements`.
## @return Exit status: 0 planned or applied, 2 refused.
## v2: --to ado and its flags
## @version 2
## @req REQ-DDB-WIKI-022
def requirements_main(argv: list[str]) -> int:
    """THE PLAN IS PRINTED EVERY TIME, applied or not, so what a run did is in its output.

    @brief Entry point for `clew requirements`.
    @return Exit status.
    """
    from .query_command import _locate
    from .tracker import catalog_items

    parser = argparse.ArgumentParser(prog=f"clew {REQUIREMENTS_COMMAND}")
    verbs = parser.add_subparsers(dest="verb", required=True)
    export = verbs.add_parser(
        "export", help="sync the catalog to an issue tracker (dry run unless --apply)"
    )
    export.add_argument("--to", required=True, choices=["github", "ado"], help="the tracker")
    export.add_argument("--repo", help="OWNER/NAME on GitHub")
    ## ADO (2.7): the process template's names are arguments (Agile defaults).
    export.add_argument("--org", help="ADO organisation URL")
    export.add_argument("--project", help="ADO project")
    export.add_argument("--ado-type", default="User Story", help="ADO work-item type")
    export.add_argument("--ado-open", default="Active", help="ADO state an updated item is set to")
    export.add_argument(
        "--ado-closed", default="Closed", help="ADO state a removed requirement's item is set to"
    )
    export.add_argument("--label", default="requirement", help="the label the items carry")
    export.add_argument("--apply", action="store_true", help="write the plan to the tracker")
    export.add_argument("--index")
    export.add_argument("--repo-root")
    args = parser.parse_args(argv)
    db, _repo = _locate(args)
    if not Path(db).is_file():
        sys.stderr.write(
            f"clew requirements: no index at {db} — build one with `clew --repo-root`\n"
        )
        return 2
    try:
        tracker = tracker_for(args)
        plan = tracker.plan(catalog_items(Path(db)))
    except (RuntimeError, ValueError) as exc:
        sys.stderr.write(f"clew requirements: refused — {exc}\n")
        return 2
    sys.stdout.write("\n".join(plan.lines()) + "\n")
    if not args.apply:
        sys.stdout.write("dry run: nothing written; pass --apply to write this plan\n")
        return 0
    tracker.apply(plan)
    sys.stdout.write("applied\n")
    return 0
