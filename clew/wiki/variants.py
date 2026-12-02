# SPDX-License-Identifier: MIT
"""Build variants: a copy of the index holding one variant's requirements (clew#85 item 1, 2.7).

docs/proposals/85-variants-audiences.md (owner Q/A 2026-12-01: a site per variant). A catalog entry
may carry `variant: pro` or `variant: [pro, lite]`; absent, it belongs to every variant. A variant's
site is built from a COPY of the index with the other variants' requirements removed, together with
every row that names them. Every page then agrees by construction: no page reads a requirement the
variant does not have, whichever module renders it.

@brief Derive a variant's index.
@version 1
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

## Every table that names a requirement, and the column it names it in. A row naming a removed
## requirement goes with it.
REQUIREMENT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("requirement_links", "req_id"),
    ("failure_modes", "req_id"),
    ("req_edges", "req_id"),
    ("req_test_edges", "req_id"),
    ("req_mentions", "req_id"),
    ("event_contexts", "req_id"),
)


## @brief The variants a catalog names.
## @param conn An index.
## @return Sorted variant names.
## @version 1
## @utility
def known_variants(conn: sqlite3.Connection) -> list[str]:
    """@brief Known variants. @return Names."""
    names: set[str] = set()
    for (raw,) in conn.execute("SELECT variants FROM requirements WHERE variants IS NOT NULL"):
        names.update(json.loads(raw))
    return sorted(names)


## @brief Write a copy of the index holding only one variant's requirements.
## @param db The full index.
## @param variant The variant.
## @param out Where to write the copy.
## @return `out`.
## @version 1
## @req REQ-DDB-WIKI-001
def variant_index(db: Path, variant: str, out: Path) -> Path:
    """A VARIANT THE CATALOG NEVER NAMES IS REFUSED, listing the ones it does: a typo would otherwise
    build a site with only the every-variant requirements and look complete.

    @brief Derive a variant index.
    @return Path.
    """
    source = sqlite3.connect(str(db))
    try:
        known = known_variants(source)
        if variant not in known:
            raise ValueError(
                f"Unknown variant {variant!r}; the catalog names: {', '.join(known) or 'none'}."
            )
        Path(out).unlink(missing_ok=True)
        target = sqlite3.connect(str(out))
        source.backup(target)
    finally:
        source.close()
    try:
        dropped = [
            rid
            for rid, raw in target.execute("SELECT id, variants FROM requirements")
            if raw is not None and variant not in json.loads(raw)
        ]
        tables = {
            r[0] for r in target.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        for table, column in (("requirements", "id"), *REQUIREMENT_COLUMNS):
            if table in tables:
                target.executemany(
                    f"DELETE FROM {table} WHERE {column} = ?", [(r,) for r in dropped]
                )  # noqa: S608
        target.commit()
    finally:
        target.close()
    return Path(out)
