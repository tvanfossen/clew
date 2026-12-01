# SPDX-License-Identifier: MIT
"""Declared cross-system flows, part D1: the file, its schema and its exports (clew#72, 2.6).

docs/proposals/72-declared-flows.md (owner-approved 2026-12-01): `*.flow.yaml` with participants
(actor / system / library) and a sequence of step / frame / note / separator / activate items,
validated whole with `file:line` refusals, exported as Mermaid, PlantUML and DOT.

@brief Tests for declared flow files and their exports.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import pytest

FLOW = """title: Device provisioning
intent: how a new device is claimed
participants:
  - {id: app, kind: actor, label: Mobile app}
  - {id: cloud, kind: system, label: Cloud}
  - {id: lib, kind: library}
  - {id: mcu, kind: system, label: MCU, box: Device}
sequence:
  - step: {from: app, to: cloud, label: POST /provision}
  - separator: Claim
  - step: {from: cloud, to: lib, label: claim, bus: "MQTT:dev/+/claim", context: "op:claim"}
  - activate: lib
  - frame:
      kind: alt
      label: accepted
      sequence:
        - step: {from: lib, to: mcu, label: write keys}
      else:
        - label: refused
          sequence:
            - step: {from: lib, to: cloud, label: nack, reply: true}
  - deactivate: lib
  - note: {over: [lib, mcu], text: keys never leave the device}
"""


def _load(tmp_path: Path, text: str):  # noqa: ANN202
    """@brief Write and load one flow file. @return The DeclaredFlow."""
    from clew.wiki.declared import load_declared_flow

    path = tmp_path / "p.flow.yaml"
    path.write_text(text)
    return load_declared_flow(path, "docs/flows/p.flow.yaml")


def test_a_valid_file_reads_whole(tmp_path: Path) -> None:
    """@brief Participants, every item kind, the alt's else branch, steps flattened in order."""
    flow = _load(tmp_path, FLOW)
    assert flow.title == "Device provisioning" and flow.intent.startswith("how")
    assert [(p.id, p.kind, p.label) for p in flow.participants][2] == ("lib", "library", "lib")
    assert [s.label for s in flow.steps()] == ["POST /provision", "claim", "write keys", "nack"]
    claim = flow.steps()[1]
    assert (claim.bus, claim.context, claim.line) == ("MQTT:dev/+/claim", "op:claim", 11)
    assert flow.steps()[3].reply is True


@pytest.mark.parametrize(
    "broken,where",
    [
        (FLOW.replace("label: claim,", "lable: claim,"), ":11: unknown key 'lable' in a step"),
        (
            FLOW.replace("to: mcu, label: write keys", "to: dsp, label: write keys"),
            ":17: participant 'dsp' is not declared",
        ),
        (FLOW.replace("kind: alt", "kind: maybe"), ":14: frame kind 'maybe'"),
        (
            FLOW.replace("kind: system, label: Cloud", "kind: cloud, label: Cloud"),
            ":5: participant kind 'cloud'",
        ),
        (
            FLOW.replace(
                "  - separator: Claim\n", "  - separator: Claim\n    note: {over: lib, text: x}\n"
            ),
            ":10: a sequence item names exactly one",
        ),
        (FLOW.replace("title: Device provisioning\n", ""), "'title' is required"),
    ],
)
def test_every_schema_violation_is_refused_with_its_line(
    tmp_path: Path, broken: str, where: str
) -> None:
    """@brief An unknown key, an undeclared lane, an unknown frame or participant kind, a two-kind
    item, a missing title: each refused naming the file and line.
    """
    from clew.wiki.declared import DeclaredFlowError

    with pytest.raises(
        DeclaredFlowError,
        match=f"docs/flows/p.flow.yaml{where if where.startswith(':') else '.*' + where}",
    ):
        _load(tmp_path, broken)


def test_mermaid_and_plantuml_carry_every_item(tmp_path: Path) -> None:
    """@brief Both exports: participants with labels and boxes, messages (a reply dashed), the
    separator, activation, the alt with its else, and the note.
    """
    from clew.wiki.exports import flow_mermaid, flow_plantuml

    flow = _load(tmp_path, FLOW)
    mmd = flow_mermaid(flow)
    ## Mermaid has no separator: a note across every lane draws one (a %% comment would not render).
    for line in (
        'participant P1 as "Cloud"',
        "P0->>P1: POST /provision",
        "Note over P0,P3: Claim",
        "activate P2",
        "alt accepted",
        "else refused",
        "P2-->>P1: nack",
        "deactivate P2",
        "Note over P2,P3: keys never leave the device",
        'box "Device"',
    ):
        assert line in mmd, line
    puml = flow_plantuml(flow)
    for line in (
        'actor "Mobile app" as P0',
        "== Claim ==",
        "alt accepted",
        "else refused",
        "P2 --> P1: nack",
        "note over P2, P3: keys never leave the device",
        'box "Device"',
    ):
        assert line in puml, line


def test_dot_numbers_the_steps(tmp_path: Path) -> None:
    """@brief DOT: one node per participant, each step an edge numbered in document order."""
    from clew.wiki.exports import flow_dot

    dot = flow_dot(_load(tmp_path, FLOW))
    assert dot.count("->") == 4 and 'label="4"' in dot and "Mobile app" in dot
