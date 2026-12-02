# SPDX-License-Identifier: MIT
"""Declared cross-system flows: `*.flow.yaml` (clew#72 items 1-3, 2.6).

docs/proposals/72-declared-flows.md (owner-approved 2026-12-01). A derived flow is drawn from the
index and every step is an index edge. A DECLARED flow is written by the repository, because its
lanes are systems and actors (app, cloud, this library, a device) that no call graph contains:

    title: Device provisioning
    intent: how a new device is claimed
    participants:
      - {id: app, kind: actor, label: Mobile app}
      - {id: lib, kind: library}
    sequence:
      - step: {from: app, to: lib, label: claim, bus: "MQTT:dev/+/claim", context: "op:claim"}
      - frame: {kind: alt, label: accepted, sequence: [...], else: [{label: refused, sequence: [...]}]}
      - note: {over: [lib], text: keys never leave the device}
      - separator: Phase 2
      - activate: lib
      - deactivate: lib

ONE SCHEMA, CHECKED WHOLE, and refused at the first offending key with `file:line`, so a typo is
never a silently dropped step. A declared flow never borrows index edges: what it shows is what
its file says, and step resolution (later in this module's users) is reported beside it, never
merged into it.

@brief Load and validate declared flow files.
@version 1
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

## Participant kinds; `library` is THIS repository, the only lane whose steps can resolve to code.
PARTICIPANT_KINDS = ("actor", "system", "library")
## Frame kinds, the set Mermaid and PlantUML share.
FRAME_KINDS = ("loop", "alt", "opt", "par", "group", "critical", "break")
_TOP_KEYS = frozenset({"title", "intent", "participants", "sequence", "internal"})
_PARTICIPANT_KEYS = frozenset({"id", "kind", "label", "box"})
_STEP_KEYS = frozenset({"from", "to", "label", "bus", "context", "reply"})
_FRAME_KEYS = frozenset({"kind", "label", "sequence", "else"})
_BRANCH_KEYS = frozenset({"label", "sequence"})
_NOTE_KEYS = frozenset({"over", "text"})
_ITEM_KINDS = ("step", "frame", "note", "separator", "activate", "deactivate")


## @brief A declared flow file that does not match the schema.
## @version 1
class DeclaredFlowError(ValueError):
    """@brief Raised with `file:line: what`."""


## @brief One participant (lane).
## @version 1
@dataclass(frozen=True)
class Participant:
    """@brief A lane of a declared flow."""

    id: str
    kind: str
    label: str
    box: str = ""


## @brief One message between participants.
## @version 1
@dataclass(frozen=True)
class DeclaredStep:
    """@brief A step: from, to, label, and the bus topic and context that may resolve it."""

    frm: str
    to: str
    label: str
    line: int
    bus: str = ""
    context: str = ""
    reply: bool = False


## @brief A note over one or more participants.
## @version 1
@dataclass(frozen=True)
class Note:
    """@brief A note."""

    over: tuple[str, ...]
    text: str


## @brief A separator line between phases.
## @version 1
@dataclass(frozen=True)
class Separator:
    """@brief A separator."""

    text: str


## @brief A participant's activation turned on or off.
## @version 1
@dataclass(frozen=True)
class Activation:
    """@brief An activation."""

    lane: str
    on: bool


## @brief A frame: a labelled block of items, with `else` branches for `alt`.
## @version 1
@dataclass(frozen=True)
class Frame:
    """@brief A frame."""

    kind: str
    label: str
    sequence: tuple[Any, ...]
    branches: tuple[tuple[str, tuple[Any, ...]], ...] = ()
    ## D2: the frame's line in its file, which the diagram's frame identity needs.
    line: int = 0


## @brief A declared flow.
## @version 1
@dataclass(frozen=True)
class DeclaredFlow:
    """@brief Title, participants and the item sequence of one `*.flow.yaml`."""

    source: str
    title: str
    participants: tuple[Participant, ...]
    sequence: tuple[Any, ...]
    intent: str = ""
    lanes_by_id: dict[str, Participant] = field(default_factory=dict, compare=False)
    ## clew#85 item 2 (2.7): shown only to an internal audience.
    internal: bool = False

    ## @brief Every step, in document order, frames flattened.
    ## @return Steps.
    ## @version 1
    ## @utility
    def steps(self) -> list[DeclaredStep]:
        """@brief Flatten steps. @return List."""
        return list(_steps_of(self.sequence))


## @brief Steps of a sequence, recursing into frames and branches.
## @param sequence Items.
## @return Steps in order.
## @version 1
## @utility
def _steps_of(sequence: tuple[Any, ...]) -> Any:
    """@brief Walk steps. @return Iterator."""
    for item in sequence:
        if isinstance(item, DeclaredStep):
            yield item
        elif isinstance(item, Frame):
            yield from _steps_of(item.sequence)
            for _label, branch in item.branches:
                yield from _steps_of(branch)


## @brief Load and validate one declared flow file.
## @param path The file.
## @param rel Its repo-relative path, for messages.
## @return The flow.
## @version 1
## @req REQ-DDB-WIKI-001
def load_declared_flow(path: Path, rel: str) -> DeclaredFlow:
    """@brief Load a declared flow. @return DeclaredFlow."""
    try:
        node = yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        raise DeclaredFlowError(f"{rel}: not YAML: {exc}") from exc
    return _Reader(rel).flow(node)


## @brief Validates composed YAML nodes into a DeclaredFlow, naming `file:line` on every refusal.
## @version 1
class _Reader:
    """THE NODES, NOT THE PARSED DICT: only a composed node still knows its line.

    @brief Node reader.
    """

    ## @brief Read one file.
    ## @param rel The file, for messages.
    ## @version 1
    ## @utility
    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.lanes: dict[str, Participant] = {}

    ## @brief Refuse at a node.
    ## @param node The node.
    ## @param what Why.
    ## @return Never returns.
    ## @version 1
    ## @utility
    def refuse(self, node: Any, what: str) -> DeclaredFlowError:
        """@brief Build the refusal. @return Error."""
        line = node.start_mark.line + 1 if node is not None else 0
        return DeclaredFlowError(f"{self.rel}:{line}: {what}")

    ## @brief A mapping node's keys, refusing unknown ones.
    ## @param node The node.
    ## @param allowed The keys it may carry.
    ## @param what What it is, for messages.
    ## @return {key: value node}.
    ## @version 1
    ## @utility
    def mapping(self, node: Any, allowed: frozenset[str], what: str) -> dict[str, Any]:
        """@brief Read a mapping. @return Mapping."""
        if not isinstance(node, yaml.MappingNode):
            raise self.refuse(node, f"{what} must be a mapping")
        out: dict[str, Any] = {}
        for key, value in node.value:
            name = str(key.value)
            if name not in allowed:
                raise self.refuse(
                    key, f"unknown key {name!r} in {what}; known: {', '.join(sorted(allowed))}"
                )
            out[name] = value
        return out

    ## @brief A scalar's text.
    ## @param node The node, or None.
    ## @param what What it is.
    ## @param required Whether it must be present.
    ## @return Text ("" when absent and optional).
    ## @version 1
    ## @utility
    def text(self, node: Any, what: str, required: bool = False) -> str:
        """@brief Read a scalar. @return Text."""
        if node is None:
            if required:
                raise self.refuse(None, f"{what} is required")
            return ""
        if not isinstance(node, yaml.ScalarNode):
            raise self.refuse(node, f"{what} must be text")
        return str(node.value)

    ## @brief A sequence node's items.
    ## @param node The node.
    ## @param what What it is.
    ## @return Item nodes.
    ## @version 1
    ## @utility
    def items(self, node: Any, what: str) -> list[Any]:
        """@brief Read a list. @return Nodes."""
        if not isinstance(node, yaml.SequenceNode):
            raise self.refuse(node, f"{what} must be a list")
        return list(node.value)

    ## @brief The whole flow.
    ## @param node The document node.
    ## @return The flow.
    ## v2: clew#85 item 2: internal flows and dropped sections
    ## @version 2
    ## @utility
    def flow(self, node: Any) -> DeclaredFlow:
        """@brief Read the document. @return Flow."""
        top = self.mapping(node, _TOP_KEYS, "a flow file")
        for key in ("title", "participants", "sequence"):
            if key not in top:
                raise self.refuse(node, f"{key!r} is required")
        participants = tuple(
            self.participant(p) for p in self.items(top["participants"], "participants")
        )
        sequence = self.sequence(top["sequence"])
        return DeclaredFlow(
            source=self.rel,
            title=self.text(top["title"], "title", required=True),
            intent=self.text(top.get("intent"), "intent"),
            internal=self.text(top.get("internal"), "internal").lower() == "true",
            participants=participants,
            sequence=sequence,
            lanes_by_id=dict(self.lanes),
        )

    ## @brief One participant.
    ## @param node Its node.
    ## @return The participant.
    ## @version 1
    ## @utility
    def participant(self, node: Any) -> Participant:
        """@brief Read a participant. @return Participant."""
        fields = self.mapping(node, _PARTICIPANT_KEYS, "a participant")
        pid = self.text(fields.get("id"), "participant id")
        kind = self.text(fields.get("kind"), "participant kind")
        if not pid:
            raise self.refuse(node, "a participant needs an id")
        if kind not in PARTICIPANT_KINDS:
            raise self.refuse(
                fields.get("kind", node),
                f"participant kind {kind!r}; known: {', '.join(PARTICIPANT_KINDS)}",
            )
        if pid in self.lanes:
            raise self.refuse(node, f"participant {pid!r} is declared twice")
        lane = Participant(
            pid,
            kind,
            self.text(fields.get("label"), "label") or pid,
            self.text(fields.get("box"), "box"),
        )
        self.lanes[pid] = lane
        return lane

    ## @brief A sequence of items.
    ## @param node The list node.
    ## @return Items.
    ## @version 1
    ## @utility
    def sequence(self, node: Any) -> tuple[Any, ...]:
        """@brief Read items. @return Tuple."""
        return tuple(self.item(each) for each in self.items(node, "sequence"))

    ## @brief One item: a one-key mapping naming its kind.
    ## @param node The item node.
    ## @return The item.
    ## @version 1
    ## @utility
    def item(self, node: Any) -> Any:
        """@brief Read an item. @return Item."""
        fields = self.mapping(node, frozenset(_ITEM_KINDS), "a sequence item")
        if len(fields) != 1:
            raise self.refuse(
                node, f"a sequence item names exactly one of {', '.join(_ITEM_KINDS)}"
            )
        ((kind, value),) = fields.items()
        if kind in ("separator", "activate", "deactivate"):
            text = self.text(value, kind, required=True)
            if kind == "separator":
                return Separator(text)
            return Activation(self.lane(value, text), kind == "activate")
        return {"step": self.step, "frame": self.frame, "note": self.note}[kind](value)

    ## @brief A participant id that must be declared.
    ## @param node Where it was named.
    ## @param pid The id.
    ## @return The id.
    ## @version 1
    ## @utility
    def lane(self, node: Any, pid: str) -> str:
        """@brief Check a lane id. @return Id."""
        if pid not in self.lanes:
            raise self.refuse(node, f"participant {pid!r} is not declared")
        return pid

    ## @brief One step.
    ## @param node Its node.
    ## @return The step.
    ## @version 1
    ## @utility
    def step(self, node: Any) -> DeclaredStep:
        """@brief Read a step. @return Step."""
        fields = self.mapping(node, _STEP_KEYS, "a step")
        frm = self.lane(
            fields.get("from", node), self.text(fields.get("from"), "from", required=True)
        )
        to = self.lane(fields.get("to", node), self.text(fields.get("to"), "to", required=True))
        reply = self.text(fields.get("reply"), "reply").lower() in ("true", "yes", "1")
        return DeclaredStep(
            frm=frm,
            to=to,
            label=self.text(fields.get("label"), "label"),
            line=node.start_mark.line + 1,
            bus=self.text(fields.get("bus"), "bus"),
            context=self.text(fields.get("context"), "context"),
            reply=reply,
        )

    ## @brief One frame, with its `else` branches.
    ## @param node Its node.
    ## @return The frame.
    ## v2: clew#72 D2: a frame keeps its line
    ## @version 2
    ## @utility
    def frame(self, node: Any) -> Frame:
        """@brief Read a frame. @return Frame."""
        fields = self.mapping(node, _FRAME_KEYS, "a frame")
        kind = self.text(fields.get("kind"), "frame kind", required=True)
        if kind not in FRAME_KINDS:
            raise self.refuse(
                fields["kind"], f"frame kind {kind!r}; known: {', '.join(FRAME_KINDS)}"
            )
        if "sequence" not in fields:
            raise self.refuse(node, "a frame needs a sequence")
        branches = (
            tuple(self.branch(b) for b in self.items(fields["else"], "else"))
            if "else" in fields
            else ()
        )
        if branches and kind != "alt":
            raise self.refuse(fields["else"], f"only an alt frame has else branches, not {kind!r}")
        return Frame(
            kind,
            self.text(fields.get("label"), "label"),
            self.sequence(fields["sequence"]),
            branches,
            line=node.start_mark.line + 1,
        )

    ## @brief One `else` branch.
    ## @param node Its node.
    ## @return (label, items).
    ## @version 1
    ## @utility
    def branch(self, node: Any) -> tuple[str, tuple[Any, ...]]:
        """@brief Read a branch. @return Pair."""
        fields = self.mapping(node, _BRANCH_KEYS, "an else branch")
        if "sequence" not in fields:
            raise self.refuse(node, "an else branch needs a sequence")
        return self.text(fields.get("label"), "label"), self.sequence(fields["sequence"])

    ## @brief One note.
    ## @param node Its node.
    ## @return The note.
    ## @version 1
    ## @utility
    def note(self, node: Any) -> Note:
        """@brief Read a note. @return Note."""
        fields = self.mapping(node, _NOTE_KEYS, "a note")
        over_node = fields.get("over")
        if over_node is None:
            raise self.refuse(node, "a note needs `over`")
        names = (
            [self.text(n, "over") for n in self.items(over_node, "over")]
            if isinstance(over_node, yaml.SequenceNode)
            else [self.text(over_node, "over")]
        )
        return Note(
            tuple(self.lane(over_node, n) for n in names),
            self.text(fields.get("text"), "text", required=True),
        )
