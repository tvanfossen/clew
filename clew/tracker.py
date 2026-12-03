# SPDX-License-Identifier: MIT
"""Export the requirements catalog to an issue tracker, as a sync target (clew#68 item 4, 2.7).

docs/proposals/68-tracker-export.md (owner Q/A 2026-12-01, approved as drafted). ONE DIRECTION: the
catalog is the source of truth and the tracker mirrors it, one work item per requirement.

- Each item carries a hidden marker, `<!-- clew:req=<id> -->`, which finds it again on the next run.
- An item edited in the tracker is OVERWRITTEN on the next export, and its body says so at the top.
- An item whose requirement left the catalog is CLOSED with a note, never deleted.
- A dry run is the default: the plan is printed (create N, update M, close K, each with what
  changes), and `--apply` writes.
- Credentials come only from the tracker's own CLI environment (`gh auth`, ADO's PAT variable);
  clew stores none.

THE BASE OWNS THE SYNC: reading the catalog, the bodies, the plan and its application. A tracker
subclass names only how to list, create, update and close an item.

@brief Plan and apply a catalog-to-tracker export.
@version 1
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

MARKER = "<!-- clew:req={id} -->"
_MARKER = re.compile(r"<!-- clew:req=(?P<id>[^ ]+) -->")
NOTICE = "_Synced from the requirements catalog by `clew requirements export`; edits made here are overwritten on the next export._"


## @brief One requirement as the tracker shows it.
## @version 1
@dataclass(frozen=True)
class Item:
    """@brief Requirement id, title and body."""

    req_id: str
    title: str
    body: str


## @brief An item already in the tracker.
## @version 1
@dataclass(frozen=True)
class Existing:
    """@brief The tracker's number for it, its title, body and state, and the requirement it names."""

    number: str
    req_id: str
    title: str
    body: str
    open: bool = True


## @brief What one export would do.
## @version 1
@dataclass
class Plan:
    """@brief Items to create, to update (with the existing one), and to close."""

    create: list[Item] = field(default_factory=list)
    update: list[tuple[Existing, Item]] = field(default_factory=list)
    close: list[Existing] = field(default_factory=list)

    ## @brief The plan in words, one line per action.
    ## @return Lines.
    ## @version 1
    ## @utility
    def lines(self) -> list[str]:
        """@brief Describe. @return Lines."""
        out = [f"create {len(self.create)}, update {len(self.update)}, close {len(self.close)}"]
        out += [f"  create  {i.title}" for i in self.create]
        out += [f"  update  #{e.number} {i.title}: {_what_changed(e, i)}" for e, i in self.update]
        out += [f"  close   #{e.number} {e.req_id}: no longer in the catalog" for e in self.close]
        return out


## @brief Which of title, body and state an update changes.
## @param existing The tracker's item.
## @param item The catalog's.
## @return Words.
## @version 1
## @utility
def _what_changed(existing: Existing, item: Item) -> str:
    """@brief Changes. @return Words."""
    parts = [
        name
        for name, a, b in (
            ("title", existing.title, item.title),
            ("body", existing.body, item.body),
        )
        if a != b
    ]
    if not existing.open:
        parts.append("reopened")
    return ", ".join(parts)


## @brief The catalog's items, from the index.
## @param db The index.
## @return Items, by id.
## @version 1
## @req REQ-DDB-WIKI-022
def catalog_items(db: Path) -> list[Item]:
    """FROM THE INDEX, so implementers and tests are the ones every other surface reports.

    @brief Build items.
    @return Items.
    """
    conn = sqlite3.connect(str(db))
    try:
        reqs = conn.execute(
            "SELECT id, COALESCE(title, ''), COALESCE(acceptance, ''), COALESCE(status, '') FROM requirements ORDER BY id"
        ).fetchall()
        impls = _grouped(
            conn,
            "SELECT r.req_id, m.name FROM req_edges r JOIN memberdef m ON m.rowid = r.memberdef_rowid",
        )
        tests = _grouped(
            conn,
            "SELECT t.req_id, m.name FROM req_test_edges t JOIN memberdef m ON m.rowid = t.test_memberdef_rowid",
        )
    finally:
        conn.close()
    return [
        Item(
            rid,
            f"{rid} {title}".strip(),
            _body(rid, acceptance, status, impls.get(rid, []), tests.get(rid, [])),
        )
        for rid, title, acceptance, status in reqs
    ]


## @brief Rows of (requirement, name) grouped by requirement; empty when the table is absent.
## @param conn The index.
## @param sql The query.
## @return {requirement: sorted names}.
## @version 1
## @utility
def _grouped(conn: sqlite3.Connection, sql: str) -> dict[str, list[str]]:
    """@brief Group rows. @return Mapping."""
    out: dict[str, set[str]] = {}
    try:
        for rid, name in conn.execute(sql):
            out.setdefault(str(rid), set()).add(str(name))
    except sqlite3.OperationalError:
        return {}
    return {k: sorted(v) for k, v in out.items()}


## @brief A requirement's item body.
## @param rid The id.
## @param acceptance Its acceptance criteria.
## @param status Its status.
## @param impls Its implementers.
## @param tests Its tests.
## @return Markdown.
## @version 1
## @utility
def _body(rid: str, acceptance: str, status: str, impls: list[str], tests: list[str]) -> str:
    """@brief Item body. @return Markdown."""
    lines = [MARKER.format(id=rid), NOTICE, ""]
    if status:
        lines.append(f"**Status:** {status}")
    if acceptance:
        lines += ["", "**Acceptance**", "", acceptance]
    lines += [
        "",
        f"**Implemented by** ({len(impls)}): " + (", ".join(f"`{n}`" for n in impls) or "none"),
    ]
    lines += [f"**Tested by** ({len(tests)}): " + (", ".join(f"`{n}`" for n in tests) or "none")]
    return "\n".join(lines) + "\n"


## @brief The tracker interface the export syncs through.
## @version 1
class Tracker(ABC):
    """THE BASE OWNS THE SYNC (`plan`, `apply`); a subclass only lists, creates, updates, closes.

    @brief A sync target.
    """

    ## @brief The plan to make the tracker match the catalog.
    ## @param items The catalog's items.
    ## @return The plan.
    ## @version 1
    ## @req REQ-DDB-WIKI-022
    def plan(self, items: list[Item]) -> Plan:
        """AN ITEM WITHOUT THE MARKER IS NOT CLEW'S and is never touched; two items carrying one id
        keep the lowest-numbered and leave the other alone.

        @brief Plan.
        @return Plan.
        """
        existing: dict[str, Existing] = {}
        for e in sorted(
            self.list_items(), key=lambda e: int(e.number) if e.number.isdigit() else 0
        ):
            existing.setdefault(e.req_id, e)
        out = Plan()
        wanted = {i.req_id for i in items}
        for item in items:
            have = existing.get(item.req_id)
            if have is None:
                out.create.append(item)
            elif (have.title, have.body, have.open) != (item.title, item.body, True):
                out.update.append((have, item))
        out.close = [e for rid, e in sorted(existing.items()) if rid not in wanted and e.open]
        return out

    ## @brief Make the tracker match: create, update (reopening), close with a note.
    ## @param plan The plan.
    ## @return None.
    ## @version 1
    ## @req REQ-DDB-WIKI-022
    def apply(self, plan: Plan) -> None:
        """@brief Apply. @return None."""
        for item in plan.create:
            self.create(item)
        for existing, item in plan.update:
            self.update(existing, item)
        for existing in plan.close:
            self.close(
                existing,
                f"{existing.req_id} is no longer in the requirements catalog; closed by `clew requirements export`.",
            )

    ## @brief Every item carrying the marker.
    ## @return Items.
    ## @version 1
    ## @utility
    @abstractmethod
    def list_items(self) -> list[Existing]:
        """@brief List. @return Items."""

    ## @brief Create an item.
    ## @param item The item.
    ## @return None.
    ## @version 1
    ## @utility
    @abstractmethod
    def create(self, item: Item) -> None:
        """@brief Create. @return None."""

    ## @brief Update an item (and reopen it).
    ## @param existing The tracker's item.
    ## @param item The catalog's.
    ## @return None.
    ## @version 1
    ## @utility
    @abstractmethod
    def update(self, existing: Existing, item: Item) -> None:
        """@brief Update. @return None."""

    ## @brief Close an item with a note.
    ## @param existing The item.
    ## @param note Why.
    ## @return None.
    ## @version 1
    ## @utility
    @abstractmethod
    def close(self, existing: Existing, note: str) -> None:
        """@brief Close. @return None."""


## @brief The requirement id a body's marker names.
## @param body An item body.
## @return The id, or "" when it carries no marker.
## @version 1
## @utility
def marker_of(body: str) -> str:
    """@brief Read the marker. @return Id."""
    m = _MARKER.search(body or "")
    return m["id"] if m else ""


## @brief GitHub issues, through the `gh` CLI and its own authentication.
## @version 1
class GitHubTracker(Tracker):
    """THE `gh` CLI, NOT A TOKEN: authentication is the operator's `gh auth`, and clew stores none.
    Items are scoped by a label, so listing never reads the whole issue history.

    @brief GitHub issues.
    """

    ## @brief A repository and a label.
    ## @param repo `owner/name`.
    ## @param label The label the items carry.
    ## @version 1
    ## @utility
    def __init__(self, repo: str, label: str = "requirement") -> None:
        self.repo, self.label = repo, label

    ## @brief Run one `gh api` call.
    ## @param args Its arguments.
    ## @return Parsed JSON, or None.
    ## @version 1
    ## @utility
    def _gh(self, *args: str) -> object:
        """@brief gh api. @return JSON."""
        done = subprocess.run(
            ["gh", "api", *args], capture_output=True, text=True, check=False, timeout=120
        )
        if done.returncode != 0:
            raise RuntimeError(f"gh api {args[0]} failed: {done.stderr.strip()}")
        return json.loads(done.stdout) if done.stdout.strip() else None

    ## @brief Every labelled issue with the marker, open or closed.
    ## @return Items.
    ## @version 1
    ## @utility
    def list_items(self) -> list[Existing]:
        """@brief List issues. @return Items."""
        rows = (
            self._gh(
                "--paginate", f"repos/{self.repo}/issues?state=all&labels={self.label}&per_page=100"
            )
            or []
        )
        return [
            Existing(
                str(r["number"]),
                marker_of(r.get("body") or ""),
                r.get("title") or "",
                r.get("body") or "",
                r.get("state") == "open",
            )
            for r in rows
            if "pull_request" not in r and marker_of(r.get("body") or "")
        ]

    ## @brief Create an issue.
    ## @param item The item.
    ## @return None.
    ## @version 1
    ## @utility
    def create(self, item: Item) -> None:
        """@brief Create an issue. @return None."""
        self._gh(
            "-X",
            "POST",
            f"repos/{self.repo}/issues",
            "-f",
            f"title={item.title}",
            "-f",
            f"body={item.body}",
            "-f",
            f"labels[]={self.label}",
        )

    ## @brief Update (and reopen) an issue.
    ## @param existing The issue.
    ## @param item The catalog's item.
    ## @return None.
    ## @version 1
    ## @utility
    def update(self, existing: Existing, item: Item) -> None:
        """@brief Update an issue. @return None."""
        self._gh(
            "-X",
            "PATCH",
            f"repos/{self.repo}/issues/{existing.number}",
            "-f",
            f"title={item.title}",
            "-f",
            f"body={item.body}",
            "-f",
            "state=open",
        )

    ## @brief Close an issue with a comment.
    ## @param existing The issue.
    ## @param note Why.
    ## @return None.
    ## @version 1
    ## @utility
    def close(self, existing: Existing, note: str) -> None:
        """@brief Close an issue. @return None."""
        self._gh(
            "-X",
            "POST",
            f"repos/{self.repo}/issues/{existing.number}/comments",
            "-f",
            f"body={note}",
        )
        self._gh("-X", "PATCH", f"repos/{self.repo}/issues/{existing.number}", "-f", "state=closed")


## @brief Azure DevOps work items, through the `az boards` CLI and its own authentication.
## @version 1
class AdoTracker(Tracker):
    """THE `az` CLI, NOT A TOKEN IN CLEW: authentication is the operator's `az login` or
    `AZURE_DEVOPS_EXT_PAT`, the variable `az devops` itself reads. TAGS, NOT A COMMENT, carry the
    requirement: a work item's description is HTML that ADO may sanitise, so the marker that works
    on GitHub is not relied on here. Each item carries the label tag and `clew:<id>`.

    The work-item type and the open and closed state names are the process template's (Agile:
    `User Story`, `Active`, `Closed`), so they are arguments.

    @brief Azure DevOps work items.
    """

    ## @brief An organisation, a project, and the process's names.
    ## @param org The organisation URL.
    ## @param project The project.
    ## @param label The tag every item carries.
    ## @param item_type The work-item type.
    ## @param open_state The state an updated item is set to.
    ## @param closed_state The state a removed requirement's item is set to.
    ## @param runner Runs one `az` argv and returns its stdout (injected for tests).
    ## @version 1
    ## @utility
    def __init__(
        self,
        org: str,
        project: str,
        label: str = "requirement",
        item_type: str = "User Story",
        open_state: str = "Active",
        closed_state: str = "Closed",
        runner: object = None,
    ) -> None:
        ## THE LABEL IS QUOTED INTO WIQL, so it is plain words only: a quote would end the string.
        if not re.fullmatch(r"[A-Za-z0-9 ._-]+", label):
            raise ValueError(f"ADO label {label!r}: letters, digits, space, '.', '_', '-' only")
        self.org, self.project, self.label = org, project, label
        self.item_type, self.open_state, self.closed_state = item_type, open_state, closed_state
        self._run = runner or _az

    ## @brief One `az boards` call with the organisation and project.
    ## @param args Its arguments.
    ## @return Parsed JSON, or None.
    ## v2: an @-prefixed value is refused (2.9, #93 S5)
    ## @version 2
    ## @utility
    def _az(self, *args: str, project: bool = True) -> object:
        """@brief az boards. @return JSON."""
        ## 2.9 (#93 S5): the Azure CLI reads a FILE for any argument value starting with `@`, and
        ## catalog text (an id, a title) reaches these values. No legitimate value starts with
        ## one: a title starts with its requirement id, a body with clew's own markdown.
        at = next((a for a in args if a.startswith("@")), None)
        if at is not None:
            raise ValueError(
                f"ADO value {at!r} starts with '@', which az would read as a file; refused"
            )
        scope = ["--org", self.org] + (["--project", self.project] if project else [])
        out = self._run(["az", "boards", *args, *scope, "--output", "json"])
        return json.loads(out) if out and out.strip() else None

    ## @brief Every tagged work item, with the requirement its `clew:` tag names.
    ## @return Items.
    ## @version 1
    ## @utility
    def list_items(self) -> list[Existing]:
        """@brief List work items. @return Items."""
        wiql = (
            "SELECT [System.Id], [System.Title], [System.Tags], [System.State], [System.Description] "
            "FROM workitems WHERE [System.TeamProject] = @project "
            f"AND [System.Tags] CONTAINS '{self.label}'"
        )
        rows = self._az("query", "--wiql", wiql) or []
        out = []
        for row in rows:
            fields = (row or {}).get("fields") or {}
            tags = [t.strip() for t in str(fields.get("System.Tags", "")).split(";")]
            req = next((t[len("clew:") :] for t in tags if t.startswith("clew:")), "")
            if req:
                state = str(fields.get("System.State", ""))
                out.append(
                    Existing(
                        str(row.get("id")),
                        req,
                        str(fields.get("System.Title", "")),
                        str(fields.get("System.Description", "")),
                        state != self.closed_state,
                    )
                )
        return out

    ## @brief Create a work item.
    ## @param item The item.
    ## @return None.
    ## @version 1
    ## @utility
    def create(self, item: Item) -> None:
        """@brief Create a work item. @return None."""
        self._az(
            "work-item",
            "create",
            "--type",
            self.item_type,
            "--title",
            item.title,
            "--description",
            item.body,
            "--fields",
            f"System.Tags={self.label}; clew:{item.req_id}",
        )

    ## @brief Update (and reopen) a work item.
    ## @param existing The work item.
    ## @param item The catalog's item.
    ## @return None.
    ## @version 1
    ## @utility
    def update(self, existing: Existing, item: Item) -> None:
        """@brief Update a work item. @return None."""
        self._az(
            "work-item",
            "update",
            "--id",
            existing.number,
            "--title",
            item.title,
            "--description",
            item.body,
            "--state",
            self.open_state,
            project=False,
        )

    ## @brief Close a work item with a discussion note.
    ## @param existing The work item.
    ## @param note Why.
    ## @return None.
    ## @version 1
    ## @utility
    def close(self, existing: Existing, note: str) -> None:
        """@brief Close a work item. @return None."""
        self._az(
            "work-item",
            "update",
            "--id",
            existing.number,
            "--state",
            self.closed_state,
            "--discussion",
            note,
            project=False,
        )


## @brief Run one `az` argv, bounded.
## @param argv The command.
## @return stdout.
## @version 1
## @utility
def _az(argv: list[str]) -> str:
    """@brief Run az. @return stdout."""
    done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[:4])} failed: {done.stderr.strip()}")
    return done.stdout
