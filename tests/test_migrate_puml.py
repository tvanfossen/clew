# SPDX-License-Identifier: MIT
"""`clew wiki migrate-puml` (clew#72 D3, 2.6).

docs/proposals/72-declared-flows.md (owner-approved 2026-12-01): PlantUML sequence diagrams become
`*.flow.yaml`, and ANY line that cannot be mapped fails the file, naming its line, writing nothing.

@brief Tests for the PlantUML migration.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import pytest

PUML = """@startuml
title Device provisioning
autonumber
actor "Mobile app" as app
participant "Cloud" as cloud
participant lib
box "Device"
participant "MCU" as mcu
end box
app -> cloud : POST /provision
== Claim ==
cloud ->> lib : claim
activate lib
alt accepted
  lib -> mcu : write keys
else refused
  lib --> cloud : nack
end
deactivate lib
note over lib, mcu : keys never leave the device
note right of cloud
  retries
  three times
end note
@enduml
"""


def _flow(tmp_path: Path, text: str, library: str = "lib"):  # noqa: ANN202
    """@brief Migrate, write and load through the D1 schema. @return DeclaredFlow."""
    from clew.wiki.declared import load_declared_flow
    from clew.wiki.migrate_puml import migrate_puml

    out = tmp_path / "x.flow.yaml"
    out.write_text(migrate_puml(text, "docs/x.puml", library))
    return load_declared_flow(out, "x.flow.yaml")


def test_every_construct_maps_and_the_result_passes_the_schema(tmp_path: Path) -> None:
    """@brief Title, participants (kinds, aliases, the box, the library), messages and the reply,
    separator, activation, alt/else, both note forms: the result loads through the D1 schema.
    """
    flow = _flow(tmp_path, PUML)
    assert flow.title == "Device provisioning"
    assert [(p.id, p.kind, p.label, p.box) for p in flow.participants] == [
        ("app", "actor", "Mobile app", ""),
        ("cloud", "system", "Cloud", ""),
        ("lib", "library", "lib", ""),
        ("mcu", "system", "MCU", "Device"),
    ]
    assert [(s.frm, s.to, s.label, s.reply) for s in flow.steps()] == [
        ("app", "cloud", "POST /provision", False),
        ("cloud", "lib", "claim", False),
        ("lib", "mcu", "write keys", False),
        ("lib", "cloud", "nack", True),
    ]
    from clew.wiki.declared import Note

    notes = [i for i in flow.sequence if isinstance(i, Note)]
    assert [n.text for n in notes] == ["keys never leave the device", "retries three times"]


@pytest.mark.parametrize(
    "line,number",
    [
        ("app -> cloud : ok\nfoo bar baz", 2),
        ("participant a\nref over a : elsewhere", 2),
        ("group g\n", 0),
    ],
)
def test_an_unmappable_line_fails_the_file_naming_it(line: str, number: int) -> None:
    """@brief An unknown construct (`foo bar baz`, PlantUML's `ref over`) fails at its line; an
    unclosed frame fails the file.
    """
    from clew.wiki.migrate_puml import MigrationError, migrate_puml

    match = f"docs/x.puml:{number}:" if number else "not closed"
    with pytest.raises(MigrationError, match=match):
        migrate_puml(line, "docs/x.puml")


def test_the_d1_export_migrates_back_to_the_same_steps(tmp_path: Path) -> None:
    """@brief Round trip: D1's PlantUML export of a declared flow migrates back to the same lanes and
    steps (labels, replies) — the two halves agree on one vocabulary.
    """
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from test_declared_flows import FLOW

    from clew.wiki.declared import load_declared_flow
    from clew.wiki.exports import flow_plantuml

    src = tmp_path / "p.flow.yaml"
    src.write_text(FLOW)
    original = load_declared_flow(src, "p.flow.yaml")
    again = _flow(tmp_path, flow_plantuml(original), library="P2")
    assert [p.label for p in again.participants] == [p.label for p in original.participants]
    assert [(s.label, s.reply) for s in again.steps()] == [
        (s.label, s.reply) for s in original.steps()
    ]


def test_the_cli_writes_one_flow_per_file_and_writes_nothing_on_a_refusal(tmp_path: Path) -> None:
    """@brief `clew wiki migrate-puml a.puml bad.puml --out DIR`: a.flow.yaml is written, bad's
    refusal is printed with its line, and no bad.flow.yaml exists; the exit status is 1.
    """
    from clew.wiki.command import wiki_main

    (tmp_path / "a.puml").write_text(PUML)
    (tmp_path / "bad.puml").write_text("@startuml\nfoo bar\n@enduml\n")
    out = tmp_path / "flows"
    status = wiki_main(
        [
            "migrate-puml",
            str(tmp_path / "a.puml"),
            str(tmp_path / "bad.puml"),
            "--out",
            str(out),
            "--library",
            "lib",
        ]
    )
    assert status == 1
    assert (out / "a.flow.yaml").is_file() and not (out / "bad.flow.yaml").exists()
