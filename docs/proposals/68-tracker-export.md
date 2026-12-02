# #68 item 4: export requirements to an issue tracker, as a sync target

status: landed (2.7)
milestone: v2.7.0

## Problem
#68 items 1–3 landed in 2.x:
- `satisfies` / `satisfied_by`;
- `requirements.external` with `<catalog>:<id>`;
- the trace report and the wiki's product trace.

Item 4 asks for export or import to an issue tracker (GitHub issues, Azure DevOps work items) "as a
sync target, not a source of truth". Today the wiki only LINKS to issues (`wiki.issues`) and reads
them back for display.

## Change
- `clew requirements export --to github|ado [--dry-run]` writes one work item per catalog
  requirement:
  - title `<id> <name>`, with a body made from the catalog fields (description, acceptance
    criteria, status);
  - its implementers, tests and latest results, from the index and the wiki's evidence;
  - a hidden marker `<!-- clew:req=<id> -->` that identifies the item on the next run.
- **One direction only, catalog to tracker.** The catalog stays the source of truth:
  - an item's later edits in the tracker are overwritten on the next export, and the item says so
    at its top;
  - an item whose requirement left the catalog is closed with a note, never deleted.
- `--dry-run` (the default) prints the plan: create N, update M, close K, with each item's diff. A
  real run needs `--apply`.
- Credentials come only from the environment the tracker's own CLI uses (`gh` auth, ADO's
  `AZURE_DEVOPS_EXT_PAT`). clew stores none.

## Not changed
- No import: a tracker edit never changes the catalog.
- The wiki's issue links are unchanged.

## Tests
- The plan for a catalog of three requirements against a fake tracker: create, update and close,
  each correct.
- The marker round-trips.
- An item edited in the tracker is restored on the next run.
- A removed requirement's item is closed, not deleted.
- With no `--apply`, nothing is written.

## Measurement
A dry run against this repository's own catalog (counts by action); one `--apply` to a scratch
GitHub repository, only on the owner's go.

## Decisions for the owner
1. Trackers: GitHub first and ADO second, in one commit each (recommended), or GitHub only.
2. Edits in the tracker: overwritten and stated on the item (recommended, "sync target"), or kept
   and reported as drift.
3. Removed requirements: close with a note (recommended), or leave them open with a label.
4. Defaults: `--dry-run` unless `--apply` (recommended).

Owner Q/A 2026-12-01: approved as drafted. GitHub then ADO, one commit each; edits in the tracker are overwritten and say so; a removed requirement's item is closed with a note; dry run unless `--apply`.

## As built
- GitHub (0bde2f7a):
  - `clew requirements export --to github --repo OWNER/NAME [--label] [--apply]`;
  - items carry the `<!-- clew:req=ID -->` marker and are scoped by a label;
  - authentication is `gh auth`;
  - measured read-only against this repository: create 152, update 0, close 0, nothing written.
- ADO (this commit):
  - `--to ado --org URL --project P`, through `az boards` (`az login` / `AZURE_DEVOPS_EXT_PAT`);
  - a `clew:<id>` TAG identifies the item instead of the comment marker, since ADO may sanitise
    the HTML description;
  - the work-item type and the open and closed states are arguments, because they belong to the
    process template;
  - a label that would break the WIQL query is refused.
  - NOT VERIFIED AGAINST A LIVE ADO ORGANISATION: none is available here. The tests check the
    exact `az` argvs and the parsing of its JSON through a fake runner.
- One sync for both: the base `Tracker` plans and applies, and the adapters only list, create,
  update and close.
