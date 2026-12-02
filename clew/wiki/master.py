# SPDX-License-Identifier: MIT
"""The in-repository product table: `requirements.master` (clew#85 item 3, 2.7).

docs/proposals/85-variants-audiences.md (owner Q/A 2026-12-01). A project-level table, CSV or YAML,
kept in the same repository and shown on its own page with its OWN columns. Each library
requirement maps to a row in one of two ways:
- by `satisfies` naming the row's id (requirement_links, 2.1);
- by a catalog field `master: <id>` (kept in `requirements.extra`).
A dispositions file adds a status and note per row.

Gaps are shown, never hidden. A row no requirement maps to is flagged `unmapped`; a requirement
naming a row the table does not have is a `clew wiki check` problem.

@brief Read, map and render the master table.
@version 1
"""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any

import yaml

from .._common import within_repo


## @brief One row of the master table.
## @version 1
@dataclass(frozen=True)
class MasterRow:
    """@brief A row's id, its declared columns, the requirements mapped to it, its disposition."""

    id: str
    columns: dict[str, str] = field(default_factory=dict)
    requirements: tuple[str, ...] = ()
    disposition: tuple[str, str] | None = None


## @brief Read a repository file, refusing one outside the repository.
## @param repo_root The repository.
## @param rel Its repo-relative path.
## @param what What it is, for the refusal.
## @return Its text.
## @version 1
## @utility
def _read(repo_root: Path, rel: str, what: str) -> str:
    """@brief Read in-tree. @return Text."""
    path = within_repo(Path(repo_root) / rel, Path(repo_root), setting=what)
    if path is None or not Path(path).is_file():
        raise ValueError(f"{what}: {rel} is not a file in the repository")
    return Path(path).read_text(encoding="utf-8")


## @brief The table's rows, with only the declared columns.
## @param repo_root The repository.
## @param spec The MasterSpec.
## @return Rows in file order.
## @version 1
## @req REQ-DDB-WIKI-022
def master_rows(repo_root: Path, spec: Any) -> list[MasterRow]:
    """AN ID COLUMN THE TABLE LACKS IS REFUSED BY NAME, with the columns it has.

    @brief Read the table.
    @return Rows.
    """
    text = _read(repo_root, spec.file, "requirements.master.file")
    if spec.file.lower().endswith(".csv"):
        records = list(csv.DictReader(text.splitlines()))
    else:
        loaded = yaml.safe_load(text) or []
        records = [r for r in loaded if isinstance(r, dict)] if isinstance(loaded, list) else []
    have = sorted({k for r in records for k in r})
    if records and spec.id not in have:
        raise ValueError(
            f"requirements.master.id {spec.id!r} is not a column of {spec.file}; it has: {', '.join(have)}"
        )
    return [
        MasterRow(id=str(r[spec.id]), columns={c: str(r.get(c, "") or "") for c in spec.columns})
        for r in records
        if r.get(spec.id) not in (None, "")
    ]


## @brief Each requirement's mapped master ids.
## @param db The index.
## @return {requirement id: {master ids}}.
## @version 1
## @utility
def _mappings(db: Path) -> dict[str, set[str]]:
    """@brief Requirement -> master ids. @return Mapping."""
    out: dict[str, set[str]] = {}
    conn = sqlite3.connect(str(db))
    try:
        for rid, extra in conn.execute("SELECT id, extra FROM requirements"):
            value = (json.loads(extra) if extra else {}).get("master")
            for ident in [value] if isinstance(value, str) else value or []:
                out.setdefault(str(rid), set()).add(str(ident))
        try:
            for rid, target in conn.execute("SELECT req_id, satisfies FROM requirement_links"):
                out.setdefault(str(rid), set()).add(str(target))
        except sqlite3.OperationalError:
            pass
    finally:
        conn.close()
    return out


## @brief The table with each row's requirements and disposition.
## @param repo_root The repository.
## @param db The index.
## @param spec The MasterSpec.
## @return Rows.
## @version 1
## @req REQ-DDB-WIKI-022
def master_table(repo_root: Path, db: Path, spec: Any) -> list[MasterRow]:
    """@brief Map the table. @return Rows."""
    rows = master_rows(repo_root, spec)
    by_row: dict[str, list[str]] = {}
    for rid, targets in _mappings(db).items():
        for target in targets:
            by_row.setdefault(target, []).append(rid)
    dispositions = _dispositions(repo_root, spec)
    return [
        MasterRow(r.id, r.columns, tuple(sorted(by_row.get(r.id, ()))), dispositions.get(r.id))
        for r in rows
    ]


## @brief The dispositions file, by row id.
## @param repo_root The repository.
## @param spec The MasterSpec.
## @return {row id: (status, note)}.
## @version 1
## @utility
def _dispositions(repo_root: Path, spec: Any) -> dict[str, tuple[str, str]]:
    """@brief Read dispositions. @return Mapping."""
    if not spec.dispositions:
        return {}
    loaded = (
        yaml.safe_load(_read(repo_root, spec.dispositions, "requirements.master.dispositions"))
        or {}
    )
    return {
        str(k): (str(v.get("status", "")), str(v.get("note", "")))
        for k, v in (loaded.items() if isinstance(loaded, dict) else [])
        if isinstance(v, dict)
    }


## @brief Problems for `clew wiki check`: requirements naming rows the table lacks.
## @param repo_root The repository.
## @param db The index.
## @param config The wiki config.
## @return Problems.
## @version 1
## @req REQ-DDB-WIKI-022
def master_problems(repo_root: Path, db: Path, config: Any) -> list[str]:
    """A `satisfies` LINK MAY NAME ANOTHER CATALOG'S REQUIREMENT, so only a `master:` field (which
    can only mean a row) is checked against the table.

    @brief Check the mappings.
    @return Problems.
    """
    if config.master is None:
        return []
    try:
        ids = {r.id for r in master_rows(repo_root, config.master)}
    except ValueError as exc:
        return [str(exc)]
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute("SELECT id, extra FROM requirements").fetchall()
    finally:
        conn.close()
    problems = []
    for rid, extra in rows:
        value = (json.loads(extra) if extra else {}).get("master")
        for ident in [value] if isinstance(value, str) else value or []:
            if str(ident) not in ids:
                problems.append(
                    f"{rid} names master row {ident!r}, which {config.master.file} does not have"
                )
    return problems


## @brief Write the master table's page.
## @param repo_root The repository.
## @param db The index.
## @param config The wiki config.
## @param source The Sphinx source directory.
## @return "master", or "" when no table is declared.
## @version 1
## @req REQ-DDB-WIKI-022
def master_page(repo_root: Path, db: Path, config: Any, source: Path) -> str:
    """@brief Write the page. @return Section name."""
    if config.master is None:
        return ""
    from .htmltable import table

    rows = master_table(repo_root, db, config.master)
    head = [config.master.id, *config.master.columns, "requirements", "disposition"]
    cells = []
    for row in rows:
        reqs = ", ".join(
            f'<a href="req-{escape(r)}.html">{escape(r)}</a>' for r in row.requirements
        )
        status = " — ".join(escape(x) for x in row.disposition if x) if row.disposition else ""
        cells.append(
            [
                escape(row.id),
                *(escape(row.columns.get(c, "")) for c in config.master.columns),
                reqs or '<span class="unmapped">unmapped</span>',
                status,
            ]
        )
    mapped = sum(bool(r.requirements) for r in rows)
    lines = [
        "# Product table",
        "",
        "```{raw} html",
        f"<p>From <code>{escape(config.master.file)}</code>: {mapped} of {len(rows)} rows mapped to requirements.</p>",
        table(head, cells),
        "```",
        "",
    ]
    (Path(source) / "master.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "master"
