# SPDX-License-Identifier: MIT
"""Declared steps resolved to code (clew#72 D4, 2.6).

docs/proposals/72-declared-flows.md (owner-approved 2026-12-01): a library step resolves through
`@handles` / `@emits`, narrowed by `@context <REQ> key:value`. Unresolved, ambiguous, outside and
untagged steps are shown, never hidden, and `wiki.check.unresolved_steps: N` is a ratchet.

The pairs in `shared_key_edges` cannot resolve a cross-system step: inside the repository it is
ONE-SIDED (the library handles what the cloud emits), so the importer now also stores each
function's own topic and role (`event_roles`), and its contexts (`event_contexts`).

@brief Tests for step resolution and the unresolved-steps ratchet.
@version 1
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_event_edges import _EMITS, _HANDLES, _XREFITEM_ALIASES, _make_db  # noqa: E402


def _db(tmp_path: Path, rows: list) -> Path:
    """@brief A minimal index: event-tagged functions in lib.c, imported. @return The db."""
    from clew.event_edges import import_event_edges

    db = tmp_path / "evt.db"
    _make_db(db, rows)
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE path (rowid INTEGER PRIMARY KEY, name TEXT); INSERT INTO path VALUES (1, 'lib.c'), (2, 'lib.h');"
    )
    conn.commit()
    conn.close()
    doxyfile = tmp_path / "Doxyfile"
    doxyfile.write_text(_XREFITEM_ALIASES, encoding="utf-8")
    import_event_edges(db, doxyfile)
    return db


CLAIM = "MQTT:dev/+/claim"


def test_a_one_sided_handler_is_stored_with_its_role_and_context(tmp_path: Path) -> None:
    """@brief A topic only handled here (the cloud emits it) has no pair, and is still stored:
    `event_roles` keeps the handler's topic and role; `event_contexts` keeps its `@context`.
    """
    db = _db(
        tmp_path,
        [(1, "on_claim", 1, _HANDLES.format(topic=CLAIM) + "<para>@context REQ-1 op:claim</para>")],
    )
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT memberdef_rowid, topic, role FROM event_roles").fetchall() == [
        (1, CLAIM, "consumer")
    ]
    assert conn.execute(
        "SELECT memberdef_rowid, req_id, key, value FROM event_contexts"
    ).fetchall() == [(1, "REQ-1", "op", "claim")]
    assert conn.execute("SELECT COUNT(*) FROM shared_key_edges").fetchone() == (0,)


def test_the_tables_exist_at_zero_rows_without_an_event_alias(tmp_path: Path) -> None:
    """@brief Absence is not emptiness: no declared alias still creates both tables, empty."""
    from clew.event_edges import import_event_edges

    db = tmp_path / "evt.db"
    _make_db(db, [(1, "f", 1, "")])
    plain = tmp_path / "Doxyfile"
    plain.write_text('ALIASES = "note=@xrefitem notes \\"Note\\" \\"Notes\\""\n', encoding="utf-8")
    import_event_edges(db, plain)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM event_roles").fetchone() == (0,)
    assert conn.execute("SELECT COUNT(*) FROM event_contexts").fetchone() == (0,)


@pytest.mark.parametrize(
    "a,b,match",
    [
        (CLAIM, "MQTT:dev/42/claim", True),
        ("MQTT:dev/#", "MQTT:dev/42/claim", True),
        (CLAIM, "MQTT:dev/42/nack", False),
        (CLAIM, "EVENT:dev/+/claim", False),
        ("EVENT:FOO", "EVENT:FOO", True),
        ("EVENT:F+", "EVENT:FO", False),
    ],
)
def test_topics_match_exactly_or_by_mqtt_wildcards_as_written(a: str, b: str, match: bool) -> None:
    """@brief `+` one level, `#` the rest, MQTT only, never across bus prefixes."""
    from clew.wiki.stepresolve import topics_match

    assert topics_match(a, b) is match and topics_match(b, a) is match


def _flow(tmp_path: Path, text: str):  # noqa: ANN202
    """@brief Load a declared flow. @return It."""
    from clew.wiki.declared import load_declared_flow

    path = tmp_path / "p.flow.yaml"
    path.write_text(text)
    return load_declared_flow(path, "p.flow.yaml")


STEPS = """title: t
participants:
  - {id: app, kind: actor}
  - {id: cloud, kind: system}
  - {id: lib, kind: library}
  - {id: mcu, kind: system}
sequence:
  - step: {from: app, to: cloud, label: outside}
  - step: {from: cloud, to: lib, label: claim, bus: "MQTT:dev/+/claim", context: "op:claim"}
  - step: {from: cloud, to: lib, label: any claim, bus: "MQTT:dev/+/claim"}
  - step: {from: cloud, to: lib, label: reset, bus: "MQTT:dev/+/reset"}
  - step: {from: lib, to: mcu, label: untagged}
  - step: {from: lib, to: cloud, label: ack, bus: "MQTT:dev/+/ack"}
"""


def test_each_step_gets_a_status_and_none_is_hidden(tmp_path: Path) -> None:
    """@brief Two same-topic handlers: the context narrows to one (resolved); without it the step
    is ambiguous with both listed; an undeclared topic is unresolved; non-library lanes are outside;
    a library step with no bus is untagged; an outgoing step resolves to its emitter.
    """
    from clew.wiki.stepresolve import resolve_steps

    db = _db(
        tmp_path,
        [
            (
                1,
                "on_claim",
                1,
                _HANDLES.format(topic=CLAIM) + "<para>@context REQ-1 op:claim</para>",
            ),
            (
                2,
                "on_claim_audit",
                1,
                _HANDLES.format(topic=CLAIM) + "<para>@context REQ-2 op:audit</para>",
            ),
            (3, "send_ack", 1, _EMITS.format(topic="MQTT:dev/+/ack")),
        ],
    )
    got = [
        (r.status, [n for n, _f in r.functions]) for r in resolve_steps(db, _flow(tmp_path, STEPS))
    ]
    assert got == [
        ("outside", []),
        ("resolved", ["on_claim"]),
        ("ambiguous", ["on_claim", "on_claim_audit"]),
        ("unresolved", []),
        ("untagged", []),
        ("resolved", ["send_ack"]),
    ]


def test_an_index_from_before_the_layer_resolves_nothing_and_says_so(tmp_path: Path) -> None:
    """@brief No event_roles table: every library step with a bus is unresolved, none guessed."""
    from clew.wiki.stepresolve import resolve_steps

    db = tmp_path / "old.db"
    sqlite3.connect(db).close()
    statuses = [r.status for r in resolve_steps(db, _flow(tmp_path, STEPS))]
    assert statuses == [
        "outside",
        "unresolved",
        "unresolved",
        "unresolved",
        "untagged",
        "unresolved",
    ]


def test_the_ratchet_fails_check_above_its_number_and_reports_without_one(tmp_path: Path) -> None:
    """@brief `wiki.check.unresolved_steps: N`: N unresolved passes, N+1 fails naming the steps;
    absent, the count is reported and never fails; a non-integer is a problem.
    """
    from clew.wiki.check import declared_step_problems
    from clew.wiki.config import load_wiki_config

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "p.flow.yaml").write_text(STEPS)
    db = tmp_path / "old.db"
    sqlite3.connect(db).close()

    def problems(check: str) -> list[str]:
        (tmp_path / ".clew.yaml").write_text(
            f"wiki:\n  flows_declared: [docs/*.flow.yaml]\n{check}"
        )
        config, parse = load_wiki_config(tmp_path)
        return parse + declared_step_problems(tmp_path, db, config)

    assert problems("  check: {unresolved_steps: 4}\n") == []
    failing = problems("  check: {unresolved_steps: 3}\n")
    assert len(failing) == 1 and "4 unresolved" in failing[0] and "p.flow.yaml:10" in failing[0]
    assert problems("") == []
    assert problems("  check: {unresolved_steps: lots}\n")


def test_context_is_a_known_tag_to_the_gate() -> None:
    """@brief The gate's closed tag schema accepts `@context` (2.0.0 refuses unknown tags)."""
    from clew.guard.checks import _KNOWN_TAGS

    assert "context" in _KNOWN_TAGS


def test_the_page_shows_each_steps_status_and_its_functions(tmp_path: Path) -> None:
    """@brief The declared page's step table names each step's status and links its functions, and
    says how many library steps resolved.
    """
    from clew.wiki.config import WikiConfig
    from clew.wiki.declared_page import declared_flow_page

    db = _db(
        tmp_path,
        [
            (
                1,
                "on_claim",
                1,
                _HANDLES.format(topic=CLAIM) + "<para>@context REQ-1 op:claim</para>",
            ),
            (
                2,
                "on_claim_audit",
                1,
                _HANDLES.format(topic=CLAIM) + "<para>@context REQ-2 op:audit</para>",
            ),
            (3, "send_ack", 1, _EMITS.format(topic="MQTT:dev/+/ack")),
        ],
    )
    source = tmp_path / "src"
    source.mkdir()
    page = declared_flow_page(_flow(tmp_path, STEPS), source, WikiConfig(), "", db)
    text = (source / f"{page.name}.md").read_text()
    for word in ("resolved", "ambiguous", "unresolved", "outside", "untagged"):
        assert word in text, word
    assert "on_claim" in text and "2 of 5 library steps resolved" in text


@pytest.mark.parametrize(
    "a,b,match",
    [
        ("MQTT dev/+/claim", "MQTT:dev/+/claim", True),
        ("EVENT FOO", "EVENT:FOO", True),
        ("mqtt:dev/1/claim", "MQTT dev/+/claim", True),
        ("MQTT dev/a", "HTTP:dev/a", False),
    ],
)
def test_a_tag_written_the_guards_way_matches_a_step_written_with_a_colon(
    a: str, b: str, match: bool
) -> None:
    """@brief Found reading the existing bus rule (D5): `guard.validate.bus` takes the bus as the tag's
    FIRST WORD (`@handles MQTT dev/+/claim`), which the importer stores as "MQTT dev/+/claim". The
    prefix is the first word or the text before `:`, compared case-insensitively.
    """
    from clew.wiki.stepresolve import topics_match

    assert topics_match(a, b) is match and topics_match(b, a) is match


def test_a_handler_tagged_the_guards_way_resolves_the_step(tmp_path: Path) -> None:
    """@brief End to end: `@handles MQTT dev/+/claim` resolves `bus: "MQTT:dev/+/claim"`."""
    from clew.wiki.stepresolve import resolve_steps

    db = _db(tmp_path, [(1, "on_claim", 1, _HANDLES.format(topic="MQTT dev/+/claim"))])
    flow = _flow(tmp_path, STEPS)
    assert resolve_steps(db, flow)[2].status == "resolved"
