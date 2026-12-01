# SPDX-License-Identifier: MIT
"""The site's exports: the same trace in other tools' formats (round 3, P3b).

Owner 2026-11-15 (interop: ReqIF, Sphinx-needs, Structurizr DSL) and the plan's diagram and
agent formats. Everything is written into the built site (`exports/`, and `llms*.txt` at its
root, where that convention looks) and obeys the build's audience — no requirement title or
criteria under `exclude_requirement_text`:

  * a flow as a MERMAID or PLANTUML sequence diagram, frames as loop / alt / opt blocks — for
    wikis that render them (Azure DevOps, GitHub);
  * LLMS.TXT, the site's index for agents (an H1, a one-line summary, linked sections), and
    LLMS-FULL.TXT, the same content as dense text;
  * REQIF 1.2 — one SPEC-OBJECT per requirement (id, title, text, tier), grouped in one
    SPECIFICATION;
  * SPHINX-NEEDS `needs.json` — one need per requirement, typed `req`;
  * STRUCTURIZR DSL — the system, a container per component, a relation per link.

@brief Write the site's exports.
@version 1
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr

from .config import Audience

## Frame kinds as sequence-diagram blocks.
_BLOCK = {"loop": "loop", "if": "alt", "else": "alt", "case": "alt", "try": "opt", "catch": "opt"}


## @brief A sequence-diagram writer: participants, messages in order, frames as nested blocks.
## @version 1
class _SequenceWriter(ABC):
    """THE BASE OWNS THE ORDER AND THE FRAMES: a frame is identified by the function it is in, its
    kind and its line, so a frame closes when the next step is no longer inside it; a subclass
    only names its syntax.

    @brief Sequence writer.
    @version 1
    """

    ## @brief Render a flow.
    ## @param flow The flow.
    ## @return The diagram text.
    ## @version 1
    ## @utility
    def render(self, flow: Any) -> str:
        """@brief Render. @return Text."""
        ids = {lane.id: f"P{i}" for i, lane in enumerate(flow.lanes)}
        out = [*self.head(), *(self.participant(ids[ln.id], ln.label) for ln in flow.lanes)]
        stack: list[tuple[str, str, int]] = []
        for step in flow.steps:
            frames = [(step.caller_qualified, f.kind, f.line) for f in step.frames]
            while stack and stack != frames[: len(stack)]:
                stack.pop()
                out.append(self.indent(len(stack)) + "end")
            for frame in frames[len(stack) :]:
                out.append(self.indent(len(stack)) + self.block(frame[1], frame[2]))
                stack.append(frame)
            out.append(
                self.indent(len(stack))
                + self.message(ids[step.from_lane], ids[step.to_lane], step.callee)
            )
        while stack:
            stack.pop()
            out.append(self.indent(len(stack)) + "end")
        return "\n".join([*out, *self.tail()]) + "\n"

    ## @brief Render a DECLARED flow (clew#72): participants with kinds and boxes, then every item.
    ## @param flow The DeclaredFlow.
    ## @return The diagram text.
    ## @version 1
    ## @req REQ-DDB-WIKI-029
    def render_declared(self, flow: Any) -> str:
        """THE SAME WRITER, A SECOND WALK: a declared flow's items are its own (notes, separators,
        activation, labelled frames with else branches), so they are walked from the file's tree, not
        from call frames.

        @brief Render declared.
        @return Text.
        """
        ids = {lane.id: f"P{i}" for i, lane in enumerate(flow.participants)}
        out = [*self.head(), *self.participants(flow.participants, ids)]
        self._declared_items(flow.sequence, ids, 0, out)
        return "\n".join([*out, *self.tail()]) + "\n"

    ## @brief Participant declarations, consecutive participants sharing a box grouped in it.
    ## @param participants The flow's participants.
    ## @param ids Participant id -> diagram id.
    ## @return Lines.
    ## @version 1
    ## @utility
    def participants(self, participants: Any, ids: dict[str, str]) -> list[str]:
        """@brief Participants. @return Lines."""
        out: list[str] = []
        box = ""
        for lane in participants:
            if lane.box != box:
                if box:
                    out.append(self.box_end())
                if lane.box:
                    out.append(self.box_start(lane.box))
                box = lane.box
            out.append(self.declared_participant(ids[lane.id], lane.label, lane.kind))
        if box:
            out.append(self.box_end())
        return out

    ## @brief Write a sequence of declared items.
    ## @param sequence Items.
    ## @param ids Participant ids.
    ## @param depth Open frames.
    ## @param out Lines, appended to.
    ## @return None.
    ## @version 1
    ## @utility
    def _declared_items(
        self, sequence: Any, ids: dict[str, str], depth: int, out: list[str]
    ) -> None:
        """@brief Walk items. @return None."""
        from .declared import Activation, DeclaredStep, Frame, Note, Separator

        pad = self.indent(depth)
        for item in sequence:
            if isinstance(item, Frame):
                out.append(pad + f"{item.kind} {item.label}".rstrip())
                self._declared_items(item.sequence, ids, depth + 1, out)
                for label, branch in item.branches:
                    out.append(pad + f"else {label}".rstrip())
                    self._declared_items(branch, ids, depth + 1, out)
                out.append(pad + "end")
            elif isinstance(item, DeclaredStep):
                out.append(
                    pad + self.message(ids[item.frm], ids[item.to], item.label, reply=item.reply)
                )
            elif isinstance(item, Note):
                out.append(pad + self.note([ids[n] for n in item.over], item.text))
            elif isinstance(item, Separator):
                out.append(pad + self.separator(item.text, list(ids.values())))
            elif isinstance(item, Activation):
                out.append(pad + ("activate " if item.on else "deactivate ") + ids[item.lane])

    ## @brief A participant of a declared flow: an actor is drawn as one.
    ## @param pid Its id.
    ## @param label Its label.
    ## @param kind actor | system | library.
    ## @return Text.
    ## @version 1
    ## @utility
    def declared_participant(self, pid: str, label: str, kind: str) -> str:
        """@brief Declared participant. @return Text."""
        return self.participant(pid, label)

    ## @brief Open a box.
    ## @param label The box.
    ## @return Text.
    ## @version 1
    ## @utility
    def box_start(self, label: str) -> str:
        """@brief Box start. @return Text."""
        return f'    box "{label}"'

    ## @brief Close a box.
    ## @return Text.
    ## @version 1
    ## @utility
    @abstractmethod
    def box_end(self) -> str:
        """@brief Box end. @return Text."""

    ## @brief A note over participants.
    ## @param over Their ids.
    ## @param text The note.
    ## @return Text.
    ## @version 1
    ## @utility
    @abstractmethod
    def note(self, over: list[str], text: str) -> str:
        """@brief Note. @return Text."""

    ## @brief A separator between phases.
    ## @param text The phase.
    ## @param every Every participant id, for a format without separators.
    ## @return Text.
    ## @version 1
    ## @utility
    @abstractmethod
    def separator(self, text: str, every: list[str]) -> str:
        """@brief Separator. @return Text."""

    ## @brief Indentation inside `depth` open blocks.
    ## @param depth Open blocks.
    ## @return Spaces.
    ## @version 1
    ## @utility
    def indent(self, depth: int) -> str:
        """@brief Indent. @return Spaces."""
        return "    " * (depth + 1)

    ## @brief One frame as a block opener.
    ## @param kind The frame kind.
    ## @param line Its line.
    ## @return Text.
    ## @version 1
    ## @utility
    def block(self, kind: str, line: int) -> str:
        """@brief Block. @return Text."""
        return f"{_BLOCK.get(kind, 'opt')} {kind} (line {line})"

    ## @brief The diagram's opening lines.
    ## @return Lines.
    ## @version 1
    ## @utility
    @abstractmethod
    def head(self) -> list[str]:
        """@brief Head. @return Lines."""

    ## @brief The diagram's closing lines.
    ## @return Lines.
    ## @version 1
    ## @utility
    @abstractmethod
    def tail(self) -> list[str]:
        """@brief Tail. @return Lines."""

    ## @brief A participant declaration.
    ## @param pid Its id.
    ## @param label Its label.
    ## @return Text.
    ## @version 1
    ## @utility
    @abstractmethod
    def participant(self, pid: str, label: str) -> str:
        """@brief Participant. @return Text."""

    ## @brief One message.
    ## @param a From participant.
    ## @param b To participant.
    ## @param text The callee.
    ## @param reply A reply (drawn dashed): declared flows only.
    ## @return Text.
    ## @version 2
    ## @utility
    @abstractmethod
    def message(self, a: str, b: str, text: str, reply: bool = False) -> str:
        """@brief Message. @return Text."""


## @brief Mermaid `sequenceDiagram`.
## @version 1
class _Mermaid(_SequenceWriter):
    """@brief Mermaid. @version 1"""

    ## @brief Head.
    ## @return Lines.
    ## @version 1
    ## @utility
    def head(self) -> list[str]:
        """@brief Head. @return Lines."""
        return ["sequenceDiagram", "    autonumber"]

    ## @brief Tail.
    ## @return Lines.
    ## @version 1
    ## @utility
    def tail(self) -> list[str]:
        """@brief Tail. @return Lines."""
        return []

    ## @brief Participant.
    ## @param pid Id.
    ## @param label Label.
    ## @return Text.
    ## @version 1
    ## @utility
    def participant(self, pid: str, label: str) -> str:
        """@brief Participant. @return Text."""
        return f'    participant {pid} as "{label}"'

    ## @brief Message.
    ## @param a From.
    ## @param b To.
    ## @param text Callee.
    ## @return Text.
    ## v2: clew#72: a declared flow's reply is drawn dashed
    ## @version 2
    ## @utility
    def message(self, a: str, b: str, text: str, reply: bool = False) -> str:
        """@brief Message. @return Text."""
        return f"{a}{'-->>' if reply else '->>'}{b}: {text}"

    ## @brief Mermaid draws an actor as a figure.
    ## @param pid Id.
    ## @param label Label.
    ## @param kind Kind.
    ## @return Text.
    ## @version 1
    ## @utility
    def declared_participant(self, pid: str, label: str, kind: str) -> str:
        """@brief Declared participant. @return Text."""
        return f'    actor {pid} as "{label}"' if kind == "actor" else self.participant(pid, label)

    ## @brief Box end.
    ## @return Text.
    ## @version 1
    ## @utility
    def box_end(self) -> str:
        """@brief Box end. @return Text."""
        return "    end"

    ## @brief Note.
    ## @param over Ids.
    ## @param text Text.
    ## @return Text.
    ## @version 1
    ## @utility
    def note(self, over: list[str], text: str) -> str:
        """@brief Note. @return Text."""
        return f"Note over {','.join(over)}: {text}"

    ## @brief Mermaid has no separator: a note across every lane.
    ## @param text Phase.
    ## @param every Every id.
    ## @return Text.
    ## @version 1
    ## @utility
    def separator(self, text: str, every: list[str]) -> str:
        """@brief Separator. @return Text."""
        return f"Note over {every[0]},{every[-1]}: {text}"


## @brief PlantUML sequence diagram.
## @version 1
class _PlantUml(_SequenceWriter):
    """@brief PlantUML. @version 1"""

    ## @brief Head.
    ## @return Lines.
    ## @version 1
    ## @utility
    def head(self) -> list[str]:
        """@brief Head. @return Lines."""
        return ["@startuml", "autonumber"]

    ## @brief Tail.
    ## @return Lines.
    ## @version 1
    ## @utility
    def tail(self) -> list[str]:
        """@brief Tail. @return Lines."""
        return ["@enduml"]

    ## @brief Participant.
    ## @param pid Id.
    ## @param label Label.
    ## @return Text.
    ## @version 1
    ## @utility
    def participant(self, pid: str, label: str) -> str:
        """@brief Participant. @return Text."""
        return f'participant "{label}" as {pid}'

    ## @brief Message.
    ## @param a From.
    ## @param b To.
    ## @param text Callee.
    ## @return Text.
    ## v2: clew#72: a declared flow's reply is drawn dashed
    ## @version 2
    ## @utility
    def message(self, a: str, b: str, text: str, reply: bool = False) -> str:
        """@brief Message. @return Text."""
        return f"{a} {'-->' if reply else '->'} {b}: {text}"

    ## @brief PlantUML declares an actor as one.
    ## @param pid Id.
    ## @param label Label.
    ## @param kind Kind.
    ## @return Text.
    ## @version 1
    ## @utility
    def declared_participant(self, pid: str, label: str, kind: str) -> str:
        """@brief Declared participant. @return Text."""
        return f'actor "{label}" as {pid}' if kind == "actor" else self.participant(pid, label)

    ## @brief Box start.
    ## @param label Box.
    ## @return Text.
    ## @version 1
    ## @utility
    def box_start(self, label: str) -> str:
        """@brief Box start. @return Text."""
        return f'box "{label}"'

    ## @brief Box end.
    ## @return Text.
    ## @version 1
    ## @utility
    def box_end(self) -> str:
        """@brief Box end. @return Text."""
        return "end box"

    ## @brief Note.
    ## @param over Ids.
    ## @param text Text.
    ## @return Text.
    ## @version 1
    ## @utility
    def note(self, over: list[str], text: str) -> str:
        """@brief Note. @return Text."""
        return f"note over {', '.join(over)}: {text}"

    ## @brief Separator.
    ## @param text Phase.
    ## @param every Every id (unused: PlantUML has separators).
    ## @return Text.
    ## @version 1
    ## @utility
    def separator(self, text: str, every: list[str]) -> str:
        """@brief Separator. @return Text."""
        return f"== {text} =="

    ## @brief PlantUML names an if/try block `alt` / `group`.
    ## @param kind The frame kind.
    ## @param line Its line.
    ## @return Text.
    ## @version 1
    ## @utility
    def block(self, kind: str, line: int) -> str:
        """@brief Block. @return Text."""
        word = {"loop": "loop", "if": "alt", "else": "alt", "case": "alt"}.get(kind, "group")
        return f"{word} {kind} (line {line})"


## @brief Whether a flow is a declared one (clew#72).
## @param flow A Flow or DeclaredFlow.
## @return True for a DeclaredFlow.
## @version 1
## @utility
def _declared(flow: Any) -> bool:
    """@brief Declared? @return Bool."""
    from .declared import DeclaredFlow

    return isinstance(flow, DeclaredFlow)


## @brief A declared flow as DOT: one node per participant, each step a numbered edge.
## @param flow The DeclaredFlow.
## @return DOT text.
## @version 1
## @req REQ-DDB-WIKI-029
def _declared_dot(flow: Any) -> str:
    """@brief Declared DOT. @return Text."""
    nodes = [f'  {_dot_id(p.id)} [label="{p.label}"];' for p in flow.participants]
    edges = [
        f'  {_dot_id(s.frm)} -> {_dot_id(s.to)} [label="{i}"];'
        for i, s in enumerate(flow.steps(), start=1)
    ]
    return "digraph flow {\n" + "\n".join([*nodes, *edges]) + "\n}\n"


## @brief A flow as a Mermaid sequence diagram.
## @param flow The flow.
## @return Mermaid text.
## v2: clew#72: a declared flow renders through the same writer
## @version 2
## @req REQ-DDB-WIKI-029
def flow_mermaid(flow: Any) -> str:
    """@brief Mermaid. @return Text."""
    return _Mermaid().render_declared(flow) if _declared(flow) else _Mermaid().render(flow)


## @brief A flow as a PlantUML sequence diagram.
## @param flow The flow.
## @return PlantUML text.
## v2: clew#72: a declared flow renders through the same writer
## @version 2
## @req REQ-DDB-WIKI-029
def flow_plantuml(flow: Any) -> str:
    """@brief PlantUML. @return Text."""
    return _PlantUml().render_declared(flow) if _declared(flow) else _PlantUml().render(flow)


## @brief A flow as a Graphviz DOT graph: lanes as clusters, steps as numbered edges (S7).
## @param flow The flow.
## @return DOT text.
## v2: clew#72: a declared flow renders through the same writer
## @version 2
## @req REQ-DDB-WIKI-029
def flow_dot(flow: Any) -> str:
    """DOT IS A GRAPH FORMAT, so a flow is drawn as one: each lane a `cluster_` subgraph, each
    function a node in its lane (named `name@file`, so two same-named functions stay two), each step
    an edge labelled with its number in call order — the sequence survives as the numbers.

    @brief DOT.
    @return Text.
    """
    if _declared(flow):
        return _declared_dot(flow)
    nodes: dict[str, tuple[str, str]] = {}
    edges = []
    for i, step in enumerate(flow.steps, start=1):
        if not step.callee:
            continue
        caller = f"{step.caller}@{step.site_file or step.file}"
        callee = f"{step.callee}@{step.file}"
        nodes.setdefault(caller, (step.caller, step.from_lane))
        nodes.setdefault(callee, (step.callee, step.to_lane))
        edges.append(f'  {_dot_id(caller)} -> {_dot_id(callee)} [label="{i}"];')
    lanes: dict[str, list[str]] = {}
    for node, (_name, lane) in nodes.items():
        lanes.setdefault(lane, []).append(node)
    clusters = []
    for n, (lane, members) in enumerate(lanes.items()):
        body = "".join(f"    {_dot_id(m)} [label={_dot_id(nodes[m][0])}];\n" for m in members)
        clusters.append(f"  subgraph cluster_{n} {{\n    label={_dot_id(lane)};\n{body}  }}")
    return (
        f"digraph {_dot_id(flow.entry)} {{\n  rankdir=LR;\n  node [shape=box];\n"
        + "\n".join(clusters)
        + "\n"
        + "\n".join(edges)
        + "\n}\n"
    )


## @brief A DOT identifier: double-quoted, with quotes and backslashes escaped.
## @param text The name.
## @return The quoted identifier.
## @version 1
## @utility
def _dot_id(text: str) -> str:
    """@brief Quote. @return Identifier."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


## @brief A requirement's title and text, or empty under `exclude_requirement_text`.
## @param row The evidence row.
## @param entry Its catalog entry.
## @param rules The audience rules.
## @return (title, text).
## @version 1
## @utility
def _words(row: Any, entry: dict, rules: Audience) -> tuple[str, str]:
    """@brief Title and text. @return Pair."""
    from .reqmodal import first

    if rules.exclude_requirement_text:
        return "", ""
    title = row.title or str(first(entry, "name", "title"))
    return title, str(first(entry, "acceptance_criteria", "acceptance", "description"))


## @brief Write every export into the site's extra directory.
## @param extra The directory copied to the site root.
## @param trace The gathered trace.
## @param pages The flow pages.
## @param graph The system graph.
## @param ctx title, rules (Audience), summary.
## @return None.
## @version 1
## @req REQ-DDB-WIKI-029
def write_exports(extra: Path, trace: Any, pages: list, graph: dict, ctx: dict[str, Any]) -> None:
    """@brief Write exports. @return None."""
    out = Path(extra) / "exports"
    out.mkdir(parents=True, exist_ok=True)
    rules: Audience = ctx["rules"]
    (out / "requirements.reqif").write_text(reqif(trace, rules, ctx["title"]), encoding="utf-8")
    (out / "needs.json").write_text(needs_json(trace, rules, ctx["title"]), encoding="utf-8")
    (out / "system.dsl").write_text(structurizr(graph, ctx["title"]), encoding="utf-8")
    (Path(extra) / "llms.txt").write_text(llms_txt(trace, pages, ctx), encoding="utf-8")
    (Path(extra) / "llms-full.txt").write_text(
        llms_full(trace, pages, rules, ctx), encoding="utf-8"
    )


## @brief llms.txt: the site's index for agents.
## @param trace The gathered trace.
## @param pages The flow pages.
## @param ctx title, summary.
## @return Markdown.
## @version 1
## @req REQ-DDB-WIKI-029
def llms_txt(trace: Any, pages: list, ctx: dict[str, Any]) -> str:
    """THE LLMSTXT.ORG SHAPE: an H1, a one-line summary as a quote, then H2 sections of links.

    @brief llms.txt.
    @return Text.
    """
    ev = trace.evidence
    lines = [
        f"# {ctx['title']}",
        "",
        f"> {ctx.get('summary') or 'Generated by clew wiki from the repository index.'}",
        "",
        "## Requirements",
        "",
        f"- [Requirements](requirements.html): {len(ev)} requirements, "
        f"{sum(1 for r in ev if r.tier == 'PASS')} passing",
        "",
        "## Flows",
        "",
        *(f"- [{p.title.replace('`', '')}]({p.name}.html): {p.steps} steps" for p in pages),
        "",
        "## Optional",
        "",
        "- [Full text](llms-full.txt): every requirement and flow as text",
        "- [Map](map.html): the system's components",
        "",
    ]
    return "\n".join(lines)


## @brief llms-full.txt: every requirement and flow as dense text.
## @param trace The gathered trace.
## @param pages The flow pages.
## @param rules The audience rules.
## @param ctx title.
## @return Text.
## @version 1
## @req REQ-DDB-WIKI-029
def llms_full(trace: Any, pages: list, rules: Audience, ctx: dict[str, Any]) -> str:
    """@brief llms-full.txt. @return Text."""
    out = [f"# {ctx['title']}", "", "## Requirements", ""]
    for row in trace.evidence:
        title, text = _words(row, trace.declared.get(row.req_id, {}), rules)
        impl = ", ".join(f"{n} ({f})" for n, f, _l in row.implementer_sites)
        out.append(f"{row.req_id} [{row.tier}]{' ' + title if title else ''}")
        if text:
            out.append(f"  criteria: {text}")
        out.append(f"  implemented by: {impl or 'none'}; tests: {len(row.tests)}")
    out += ["", "## Flows", ""]
    for p in pages:
        out.append(f"{p.title.replace('`', '')} — {p.name}.html")
        out += [f"  {a} -> {b}" for a, b in p.calls]
    return "\n".join(out) + "\n"


## @brief ReqIF 1.2.
## @param trace The gathered trace.
## @param rules The audience rules.
## @param title The site title.
## @return XML.
## @version 1
## @req REQ-DDB-WIKI-029
def reqif(trace: Any, rules: Audience, title: str) -> str:
    """ONE STRING DATATYPE, ONE SPEC-OBJECT-TYPE with four attributes (ID, Title, Text, Tier), one
    SPEC-OBJECT per requirement and one SPECIFICATION listing them — the shape every ReqIF tool
    imports.

    @brief ReqIF.
    @return XML.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    attrs = ("ID", "Title", "Text", "Tier")
    defs = "".join(
        f'<ATTRIBUTE-DEFINITION-STRING IDENTIFIER="ad-{a}" LONG-NAME="{a}" LAST-CHANGE="{now}">'
        "<TYPE><DATATYPE-DEFINITION-STRING-REF>dt-string</DATATYPE-DEFINITION-STRING-REF></TYPE>"
        "</ATTRIBUTE-DEFINITION-STRING>"
        for a in attrs
    )
    objects, refs = [], []
    for i, row in enumerate(trace.evidence):
        words = _words(row, trace.declared.get(row.req_id, {}), rules)
        values = dict(zip(attrs, (row.req_id, *words, row.tier), strict=True))
        vals = "".join(
            f"<ATTRIBUTE-VALUE-STRING THE-VALUE={quoteattr(v)}><DEFINITION>"
            f"<ATTRIBUTE-DEFINITION-STRING-REF>ad-{a}</ATTRIBUTE-DEFINITION-STRING-REF>"
            "</DEFINITION></ATTRIBUTE-VALUE-STRING>"
            for a, v in values.items()
            if v
        )
        objects.append(
            f'<SPEC-OBJECT IDENTIFIER="so-{i}" LAST-CHANGE="{now}"><TYPE><SPEC-OBJECT-TYPE-REF>'
            f"sot-req</SPEC-OBJECT-TYPE-REF></TYPE><VALUES>{vals}</VALUES></SPEC-OBJECT>"
        )
        refs.append(
            f'<SPEC-HIERARCHY IDENTIFIER="sh-{i}" LAST-CHANGE="{now}"><OBJECT>'
            f"<SPEC-OBJECT-REF>so-{i}</SPEC-OBJECT-REF></OBJECT></SPEC-HIERARCHY>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<REQ-IF xmlns="http://www.omg.org/spec/ReqIF/20110401/reqif.xsd">'
        f'<THE-HEADER><REQ-IF-HEADER IDENTIFIER="clew-wiki"><CREATION-TIME>{now}</CREATION-TIME>'
        "<REQ-IF-TOOL-ID>clew wiki</REQ-IF-TOOL-ID><REQ-IF-VERSION>1.2</REQ-IF-VERSION>"
        f"<SOURCE-TOOL-ID>clew</SOURCE-TOOL-ID><TITLE>{xml_escape(title)}</TITLE>"
        "</REQ-IF-HEADER></THE-HEADER><CORE-CONTENT><REQ-IF-CONTENT><DATATYPES>"
        f'<DATATYPE-DEFINITION-STRING IDENTIFIER="dt-string" MAX-LENGTH="100000" LAST-CHANGE="{now}"/>'
        f'</DATATYPES><SPEC-TYPES><SPEC-OBJECT-TYPE IDENTIFIER="sot-req" LONG-NAME="Requirement" '
        f'LAST-CHANGE="{now}"><SPEC-ATTRIBUTES>{defs}</SPEC-ATTRIBUTES></SPEC-OBJECT-TYPE>'
        f'<SPECIFICATION-TYPE IDENTIFIER="st-spec" LAST-CHANGE="{now}"/></SPEC-TYPES>'
        f"<SPEC-OBJECTS>{''.join(objects)}</SPEC-OBJECTS><SPECIFICATIONS>"
        f'<SPECIFICATION IDENTIFIER="spec-1" LONG-NAME={quoteattr(title)} LAST-CHANGE="{now}">'
        "<TYPE><SPECIFICATION-TYPE-REF>st-spec</SPECIFICATION-TYPE-REF></TYPE>"
        f"<CHILDREN>{''.join(refs)}</CHILDREN></SPECIFICATION></SPECIFICATIONS>"
        "</REQ-IF-CONTENT></CORE-CONTENT></REQ-IF>\n"
    )


## @brief Sphinx-needs `needs.json`.
## @param trace The gathered trace.
## @param rules The audience rules.
## @param title The site title.
## @return JSON.
## @version 1
## @req REQ-DDB-WIKI-029
def needs_json(trace: Any, rules: Audience, title: str) -> str:
    """THE NEEDS-JSON SHAPE (`needs_builder`): a project, a current version, and per version the
    needs keyed by id with their amount.

    @brief needs.json.
    @return JSON.
    """
    needs = {}
    for row in trace.evidence:
        name, text = _words(row, trace.declared.get(row.req_id, {}), rules)
        needs[row.req_id] = {
            "id": row.req_id,
            "type": "req",
            "title": name,
            "content": text,
            "status": row.tier,
            "tags": [],
            "links": [],
            "sections": [],
        }
    payload = {
        "created": datetime.now(timezone.utc).isoformat(),
        "project": title,
        "current_version": "current",
        "versions": {"current": {"needs": needs, "needs_amount": len(needs)}},
    }
    return json.dumps(payload, indent=2)


## @brief Structurizr DSL: the system, a container per component, a relation per link.
## @param graph The system graph.
## @param title The site title.
## @return DSL.
## @version 1
## @req REQ-DDB-WIKI-029
def structurizr(graph: dict, title: str) -> str:
    """@brief Structurizr. @return DSL."""
    ids = {c["id"]: f"c{i}" for i, c in enumerate(graph["components"])}
    lines = [
        "workspace {",
        "    model {",
        f"        system = softwareSystem {json.dumps(title)} {{",
    ]
    lines += [
        f"            {ids[c['id']]} = container {json.dumps(c['id'])} "
        f'"{c["functions"]} functions, {c["files"]} files"'
        for c in graph["components"]
    ]
    lines.append("        }")
    lines += [
        f'        {ids[link["from"]]} -> {ids[link["to"]]} "{link["calls"]} calls"'
        for link in graph["links"]
        if link["from"] in ids and link["to"] in ids
    ]
    lines += [
        "    }",
        "    views {",
        "        container system {",
        "            include *",
        "            autolayout tb",
        "        }",
        "    }",
        "}",
        "",
    ]
    return "\n".join(lines)
