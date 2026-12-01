# SPDX-License-Identifier: MIT
"""`clew wiki migrate-puml`: a PlantUML sequence diagram to a declared flow file (clew#72 D3, 2.6).

docs/proposals/72-declared-flows.md (owner-approved 2026-12-01). A one-shot migration. Every line is
either mapped or REFUSED: ANY LINE IT CANNOT MAP FAILS THE FILE, with the line number, and nothing is
written for it. A migration that quietly dropped a line would publish a diagram that no longer says
what its source said.

Mapped:
- `@startuml` / `@enduml`, blank lines, `'` comments, `autonumber`, `hide footbox`, `skinparam`
  (ignored, stated in the module so the list is reviewable);
- `title X` (the flow's title);
- `participant|actor|boundary|control|entity|database|collections|queue "Label" as id`, and the
  bare `participant id`; `actor` is kind actor, the rest kind system. `--library ID` names this
  repository's participant (kind library);
- `box "Label"` ... `end box` around participants;
- messages `A -> B : text`, `A ->> B`, and `A --> B` / `A -->> B` as replies;
- `loop|alt|opt|par|group|critical|break label`, `else label`, `end`;
- `note over|left of|right of A[, B] : text` and the block form ending `end note`;
- `== text ==` separators; `activate X` / `deactivate X`.

@brief Migrate PlantUML sequence diagrams to `*.flow.yaml`.
@version 1
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml

_IGNORED = re.compile(r"^(@startuml|@enduml|autonumber\b.*|hide footbox|skinparam\b.*|'.*)$")
_TITLE = re.compile(r"^title\s+(?P<t>.+)$")
_KINDS = (
    "participant",
    "actor",
    "boundary",
    "control",
    "entity",
    "database",
    "collections",
    "queue",
)
_DECL = re.compile(
    rf'^(?P<kind>{"|".join(_KINDS)})\s+(?:"(?P<label>[^"]+)"\s+as\s+(?P<id>\w+)|(?P<bare>\w+)(?:\s+as\s+"?(?P<alias>[^"]+)"?)?)\s*$'
)
_BOX = re.compile(r'^box\s+"?(?P<label>[^"]*)"?.*$')
_MSG = re.compile(r"^(?P<a>\w+)\s*(?P<arrow>-->>|-->|->>|->)\s*(?P<b>\w+)\s*(?::\s*(?P<text>.*))?$")
_FRAME = re.compile(r"^(?P<kind>loop|alt|opt|par|group|critical|break)\b\s*(?P<label>.*)$")
_ELSE = re.compile(r"^else\b\s*(?P<label>.*)$")
_NOTE = re.compile(
    r"^note\s+(?:over|left of|right of)\s+(?P<over>[\w\s,]+?)\s*(?::\s*(?P<text>.*))?$"
)
_SEP = re.compile(r"^==\s*(?P<t>.*?)\s*==$")
_ACT = re.compile(r"^(?P<verb>activate|deactivate)\s+(?P<id>\w+)\s*$")


## @brief A line the migration cannot map.
## @version 1
class MigrationError(ValueError):
    """@brief Raised with `file:line: the line`."""


## @brief The migration's state: participants and the open frames.
## @version 1
@dataclass
class _State:
    """@brief Parse state."""

    rel: str
    library: str
    title: str = ""
    participants: list[dict[str, str]] = field(default_factory=list)
    box: str = ""
    root: list[Any] = field(default_factory=list)
    stack: list[tuple[dict, list]] = field(default_factory=list)
    note: dict | None = None

    ## @brief The list new items go into.
    ## @return It.
    ## @version 1
    ## @utility
    def current(self) -> list[Any]:
        """@brief Open list. @return List."""
        return self.stack[-1][1] if self.stack else self.root


## @brief Migrate one PlantUML text.
## @param text The `.puml` source.
## @param rel Its path, for refusals.
## @param library The participant id that is this repository (kind library), or "".
## @return The `*.flow.yaml` text.
## @version 1
## @req REQ-DDB-WIKI-001
def migrate_puml(text: str, rel: str, library: str = "") -> str:
    """@brief Migrate. @return YAML."""
    state = _State(rel, library)
    for number, raw in enumerate(text.splitlines(), start=1):
        _line(state, raw.strip(), number)
    if state.stack or state.note is not None:
        raise MigrationError(f"{rel}: a frame or note block is not closed")
    if not state.participants:
        raise MigrationError(f"{rel}: no participants")
    document = {
        "title": state.title or rel,
        "participants": state.participants,
        "sequence": state.root,
    }
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)


## @brief Map one line, or refuse it.
## @param state The state.
## @param line The stripped line.
## @param number Its number.
## @return None.
## @version 1
## @utility
def _line(state: _State, line: str, number: int) -> None:
    """THE NOTE BLOCK FIRST: inside one, every line is text until `end note`.

    @brief Map a line.
    @return None.
    """
    if state.note is not None:
        if line == "end note":
            state.current().append({"note": state.note})
            state.note = None
        else:
            state.note["text"] = (state.note["text"] + " " + line).strip()
        return
    if not line or _IGNORED.match(line):
        return
    for handler in _HANDLERS:
        if handler(state, line):
            return
    raise MigrationError(f"{state.rel}:{number}: cannot map {line!r}")


## @brief `title`.
## @param state The state.
## @param line The line.
## @return True when it matched.
## @version 1
## @utility
def _title(state: _State, line: str) -> bool:
    """@brief Title. @return Bool."""
    m = _TITLE.match(line)
    if m:
        state.title = m["t"].strip()
    return bool(m)


## @brief A participant declaration.
## @param state The state.
## @param line The line.
## @return True when it matched.
## @version 1
## @utility
def _participant(state: _State, line: str) -> bool:
    """@brief Participant. @return Bool."""
    m = _DECL.match(line)
    if not m:
        return False
    pid = m["id"] or m["bare"]
    label = m["label"] or m["alias"] or pid
    kind = "library" if pid == state.library else "actor" if m["kind"] == "actor" else "system"
    entry = {"id": pid, "kind": kind, "label": label}
    if state.box:
        entry["box"] = state.box
    state.participants.append(entry)
    return True


## @brief `box` and `end box`.
## @param state The state.
## @param line The line.
## @return True when it matched.
## @version 1
## @utility
def _box(state: _State, line: str) -> bool:
    """@brief Box. @return Bool."""
    if line == "end box":
        state.box = ""
        return True
    m = _BOX.match(line)
    if m:
        state.box = m["label"]
    return bool(m)


## @brief A message.
## @param state The state.
## @param line The line.
## @return True when it matched.
## @version 1
## @utility
def _message(state: _State, line: str) -> bool:
    """A NAME NOT DECLARED IS DECLARED HERE, as PlantUML itself does: a participant used before (or
    without) its declaration is a system lane named after itself.

    @brief Message.
    @return Bool.
    """
    m = _MSG.match(line)
    if not m:
        return False
    for pid in (m["a"], m["b"]):
        if pid not in {p["id"] for p in state.participants}:
            state.participants.append(
                {"id": pid, "kind": "library" if pid == state.library else "system", "label": pid}
            )
    step = {"from": m["a"], "to": m["b"], "label": (m["text"] or "").strip()}
    if m["arrow"].startswith("--"):
        step["reply"] = True
    state.current().append({"step": step})
    return True


## @brief A frame's opening, `else`, or `end`.
## @param state The state.
## @param line The line.
## @return True when it matched.
## @version 1
## @utility
def _frame(state: _State, line: str) -> bool:
    """@brief Frame. @return Bool."""
    if line == "end":
        if not state.stack:
            return False
        frame, _ = state.stack.pop()
        state.current().append({"frame": frame})
        return True
    m = _ELSE.match(line)
    if m and state.stack and state.stack[-1][0]["kind"] == "alt":
        branch = {"label": m["label"].strip(), "sequence": []}
        state.stack[-1][0].setdefault("else", []).append(branch)
        state.stack[-1] = (state.stack[-1][0], branch["sequence"])
        return True
    m = _FRAME.match(line)
    if not m:
        return False
    frame = {"kind": m["kind"], "label": m["label"].strip(), "sequence": []}
    state.stack.append((frame, frame["sequence"]))
    return True


## @brief A note: one line, or the start of a block.
## @param state The state.
## @param line The line.
## @return True when it matched.
## @version 1
## @utility
def _note(state: _State, line: str) -> bool:
    """@brief Note. @return Bool."""
    m = _NOTE.match(line)
    if not m:
        return False
    over = [p.strip() for p in m["over"].split(",") if p.strip()]
    note = {"over": over, "text": (m["text"] or "").strip()}
    if m["text"] is None:
        state.note = note
    else:
        state.current().append({"note": note})
    return True


## @brief A separator or an activation.
## @param state The state.
## @param line The line.
## @return True when it matched.
## @version 1
## @utility
def _marker(state: _State, line: str) -> bool:
    """@brief Separator or activation. @return Bool."""
    m = _SEP.match(line)
    if m:
        state.current().append({"separator": m["t"]})
        return True
    m = _ACT.match(line)
    if m:
        state.current().append({m["verb"]: m["id"]})
    return bool(m)


## Order matters only where shapes overlap: `end box` before `end`, a note before a message.
_HANDLERS = (_title, _box, _participant, _note, _marker, _frame, _message)
