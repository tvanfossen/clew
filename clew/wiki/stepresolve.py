# SPDX-License-Identifier: MIT
"""A declared step resolved to the code that implements it (clew#72 D4, 2.6).

docs/proposals/72-declared-flows.md (owner-approved 2026-12-01). A step that names a `bus` topic and
touches a `library` lane resolves through the author's own declarations, never by name:

- arriving at the library (`to` is library): the functions that `@handles` the topic;
- leaving it (`from` is library): the functions that `@emits` it;
- `context: "key:value"` keeps only those whose doc carries `@context <REQ> key:value`.

Read from `event_roles` and `event_contexts` (written by `event_edges.import_event_edges`). The
pairs in `shared_key_edges` cannot be used: a cross-system step is ONE-SIDED inside the repository
(the library handles what the cloud emits), so no pair exists for it.

Every step gets a status, and none is hidden:
- `resolved`: one function, or several under one context;
- `ambiguous`: several, with no context to choose between them (the candidates are listed);
- `unresolved`: a library step with a topic, and nothing in the repository declares it;
- `outside`: neither lane is this repository;
- `untagged`: a library step that names no bus, so there is nothing to resolve by.

Topics match exactly, except MQTT wildcards AS WRITTEN on either side: `+` is one level, `#` the
rest.

@brief Resolve declared steps through the repository's event declarations.
@version 1
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

RESOLVED, AMBIGUOUS, UNRESOLVED, OUTSIDE, UNTAGGED = (
    "resolved",
    "ambiguous",
    "unresolved",
    "outside",
    "untagged",
)


## @brief One step's resolution.
## @version 1
@dataclass(frozen=True)
class StepResolution:
    """@brief A status and the functions it names, as (name, file)."""

    status: str
    functions: tuple[tuple[str, str], ...] = ()


## @brief A topic's bus and its path: the text before the first `:` or run of whitespace.
## @param topic A topic as a tag or a step writes it.
## @return (bus, upper-cased; path).
## @version 1
## @utility
def bus_topic(topic: str) -> tuple[str, str]:
    """BOTH SPELLINGS ARE ONE TOPIC. `guard.validate.bus` takes the bus as the tag's FIRST WORD
    (`@handles MQTT dev/+/claim`), which the importer stores as "MQTT dev/+/claim"; a declared step
    reads naturally as `bus: "MQTT:dev/+/claim"`. Found reading the existing rule (D5).

    @brief Split a topic.
    @return Pair.
    """
    m = re.match(r"\s*([^\s:]+)(?::\s*|\s+)(.*)$", topic)
    return (m.group(1).upper(), m.group(2).strip()) if m else ("", topic.strip())


## @brief Whether two topics match, MQTT wildcards honoured on either side as written.
## @param a A topic.
## @param b Another.
## @return True when they match.
## v2: the bus is the first word or the text before `:`, case-insensitive (D5)
## @version 2
## @utility
def topics_match(a: str, b: str) -> bool:
    """A BUS MUST AGREE: a wildcard never crosses buses.

    @brief Match topics.
    @return Bool.
    """
    pa, ra = bus_topic(a)
    pb, rb = bus_topic(b)
    if pa != pb:
        return False
    if ra == rb:
        return True
    if pa != "MQTT":
        return False
    sa, sb = ra.split("/"), rb.split("/")
    for x, y in zip(sa, sb):
        if "#" in (x, y):
            return True
        if x != y and "+" not in (x, y):
            return False
    return len(sa) == len(sb)


## @brief Resolve every step of a declared flow.
## @param db The index.
## @param flow The DeclaredFlow.
## @return One resolution per step, in `flow.steps()` order.
## @version 1
## @req REQ-DDB-WIKI-001
def resolve_steps(db: Path, flow: object) -> list[StepResolution]:
    """AN INDEX WITHOUT THE TABLES (built before 2.6) resolves nothing and says so: every library
    step reads `unresolved` rather than a guess.

    @brief Resolve steps.
    @return Resolutions.
    """
    roles, contexts = _declarations(db)
    out = []
    for step in flow.steps():
        lanes = flow.lanes_by_id
        incoming, outgoing = lanes[step.to].kind == "library", lanes[step.frm].kind == "library"
        if not (incoming or outgoing):
            out.append(StepResolution(OUTSIDE))
        elif not step.bus:
            out.append(StepResolution(UNTAGGED))
        else:
            role = "consumer" if incoming else "producer"
            out.append(_resolve(step, role, roles, contexts))
    return out


## @brief One step against the declarations.
## @param step The DeclaredStep.
## @param role `consumer` (arriving) or `producer` (leaving).
## @param roles (topic, role, name, file) rows.
## @param contexts (name, file) -> {(key, value)}.
## @return Its resolution.
## @version 1
## @utility
def _resolve(step: object, role: str, roles: list, contexts: dict) -> StepResolution:
    """@brief Resolve one. @return Resolution."""
    found = sorted({(n, f) for t, r, n, f in roles if r == role and topics_match(t, step.bus)})
    if step.context and found:
        key, _, value = step.context.partition(":")
        found = [fn for fn in found if (key.strip(), value.strip()) in contexts.get(fn, set())]
    status = (
        UNRESOLVED if not found else RESOLVED if (len(found) == 1 or step.context) else AMBIGUOUS
    )
    return StepResolution(status, tuple(found))


## @brief The index's event roles and contexts.
## @param db The index.
## @return (role rows, contexts by function).
## @version 1
## @utility
def _declarations(db: Path) -> tuple[list, dict]:
    """@brief Read declarations. @return Pair."""
    conn = sqlite3.connect(str(db))
    try:
        roles = conn.execute(
            "SELECT r.topic, r.role, m.name, p.name FROM event_roles r "
            "JOIN memberdef m ON m.rowid = r.memberdef_rowid "
            "JOIN path p ON p.rowid = COALESCE(NULLIF(m.bodyfile_id, 0), m.file_id)"
        ).fetchall()
        rows = conn.execute(
            "SELECT m.name, p.name, c.key, c.value FROM event_contexts c "
            "JOIN memberdef m ON m.rowid = c.memberdef_rowid "
            "JOIN path p ON p.rowid = COALESCE(NULLIF(m.bodyfile_id, 0), m.file_id)"
        ).fetchall()
    except sqlite3.OperationalError:
        return [], {}
    finally:
        conn.close()
    contexts: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for name, file, key, value in rows:
        contexts.setdefault((str(name), str(file)), set()).add((str(key), str(value)))
    return [tuple(map(str, r)) for r in roles], contexts
