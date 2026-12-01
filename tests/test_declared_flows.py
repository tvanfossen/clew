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


# ─── D2: pages ──────────────────────────────────────────────────────────────────────────────────


def test_the_adapter_draws_lanes_steps_frames_and_bands(tmp_path: Path) -> None:
    """@brief as_flow: one lane per participant, one diagram step per declared step, the alt and its
    else as labelled frames, the separator as a band starting at its next step.
    """
    from clew.wiki.declared_page import as_flow

    flow, segments = as_flow(_load(tmp_path, FLOW))
    assert [ln.label for ln in flow.lanes] == ["Mobile app", "Cloud", "lib", "MCU"]
    assert [(s.from_lane, s.to_lane, s.callee) for s in flow.steps][:2] == [
        ("app", "cloud", "POST /provision"),
        ("cloud", "lib", "claim"),
    ]
    assert [f.kind for f in flow.steps[2].frames] == ["alt accepted"]
    assert [f.kind for f in flow.steps[3].frames] == ["else refused"]
    assert segments == {1: "Claim"}


def test_flows_declared_is_a_list_of_globs(tmp_path: Path) -> None:
    """@brief `wiki.flows_declared` reads as globs; a mapping is a problem, not ignored."""
    from clew.wiki.config import load_wiki_config

    (tmp_path / ".clew.yaml").write_text("wiki:\n  flows_declared: [docs/flows/*.flow.yaml]\n")
    config, problems = load_wiki_config(tmp_path)
    assert config.flows_declared == ("docs/flows/*.flow.yaml",) and not problems
    (tmp_path / ".clew.yaml").write_text("wiki:\n  flows_declared: {a: b}\n")
    assert load_wiki_config(tmp_path)[1]


@pytest.fixture(scope="module")
def declared_site(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """@brief A small repository with one declared flow, indexed and built. @return Pages."""
    from clew.cli import _build_argparser, _run_pipeline
    from clew.wiki.build import build_wiki

    root = tmp_path_factory.mktemp("declared")
    repo = root / "repo"
    (repo / "docs" / "flows").mkdir(parents=True)
    (repo / "lib.c").write_text("/** @brief Claim. */\nint claim(void) { return 0; }\n")
    (repo / "docs" / "flows" / "provision.flow.yaml").write_text(FLOW)
    (repo / ".clew.yaml").write_text(
        "wiki:\n  title: Declared\n  flows_declared: [docs/flows/*.flow.yaml]\n"
    )
    db = root / "clew.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    html = build_wiki(repo, db, root / "out")
    pages = {p.relative_to(html).as_posix(): p.read_text() for p in html.rglob("*.html")}
    pages.update({p.relative_to(html).as_posix(): p.read_text() for p in html.rglob("*.mmd")})
    return pages


def test_a_declared_flow_gets_a_page_with_the_shared_player(declared_site: dict[str, str]) -> None:
    """@brief The page: title, intent, the diagram block with its player data, every lane's label,
    the notes listed, and the step table naming the bus and context.
    """
    page = declared_site["flow-declared-provision.html"]
    assert "Device provisioning" in page and "how a new device is claimed" in page
    assert 'class="flow-block"' in page and 'class="flow-data"' in page
    for label in ("Mobile app", "Cloud", "MCU"):
        assert label in page, label
    assert "keys never leave the device" in page
    assert "MQTT:dev/+/claim" in page and "op:claim" in page


def test_the_flows_index_lists_it_across_systems_with_its_exports(
    declared_site: dict[str, str],
) -> None:
    """@brief The flows index has an "Across systems" section linking the page; the Mermaid export
    is the declared one.
    """
    index = declared_site["flows.html"]
    assert "Across systems" in index and "flow-declared-provision.html" in index
    exports = [
        t for n, t in declared_site.items() if n.endswith("flows/flow-declared-provision.mmd")
    ]
    assert len(exports) == 1 and "else refused" in exports[0]


def test_a_broken_declared_flow_fails_the_build_naming_its_line(tmp_path: Path) -> None:
    """@brief A declared file is the repository's own statement: a schema error fails the build."""
    from clew.cli import _build_argparser, _run_pipeline
    from clew.wiki.build import build_wiki
    from clew.wiki.declared import DeclaredFlowError

    repo = tmp_path / "repo"
    (repo / "docs" / "flows").mkdir(parents=True)
    (repo / "lib.c").write_text("/** @brief A. */\nint a(void) { return 0; }\n")
    (repo / "docs" / "flows" / "x.flow.yaml").write_text(
        FLOW.replace("label: claim,", "lable: claim,")
    )
    (repo / ".clew.yaml").write_text("wiki:\n  flows_declared: [docs/flows/*.flow.yaml]\n")
    db = tmp_path / "clew.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    with pytest.raises(DeclaredFlowError, match=r"docs/flows/x.flow.yaml:11"):
        build_wiki(repo, db, tmp_path / "out")


def test_the_diagram_heads_are_labels_returns_are_never_implied_and_a_reply_is_dashed(
    tmp_path: Path,
) -> None:
    """@brief Found in the browser (D2): lane heads read the participants' LABELS; a declared flow
    draws no return arrow it did not declare (a derived call implies one, a message does not);
    a `reply: true` step is drawn dashed.
    """
    import re

    from clew.wiki.declared_page import as_flow, reply_marks
    from clew.wiki.svg import flow_svg

    declared = _load(tmp_path, FLOW)
    flow, segments = as_flow(declared)
    svg = flow_svg(flow, segments=segments, marks=reply_marks(declared))
    assert "Mobile app" in svg and ">app<" not in svg
    assert 'class="ret"' not in svg
    groups = re.findall(r'<g class="([^"]*)"[^>]*data-step="(\d+)"', svg)
    assert any("reply" in cls for cls, step in groups if step == "3"), groups
