"""The C functions a patch adds, removes and modifies, from the patch alone (clew#69 item 4, 2.8).

docs/proposals/69-guard-profiles.md (owner Q/A 2026-12-02: reported in impact.json, not gated). In a
kernel carry repository the patch series is the unit of work, and the tree it applies to is often
not checked out. Each hunk holds both sides of the change, so each side is rebuilt and parsed with
the gate's own C parser:

- the OLD side is the context and `-` lines, and the NEW side is the context and `+` lines;
- a function defined on the new side whose definition line is a `+` line, with no definition of
  that name on the old side, is ADDED;
- one defined on the old side on a `-` line, with none on the new side, is REMOVED;
- one defined on both sides with a changed line inside it is MODIFIED.

A hunk that shows only part of a function shows what it shows: the report claims nothing about
code the patch does not carry.

@brief Read a unified diff's function-level changes.
@version 1
"""

from __future__ import annotations

import re
from typing import Any

_FILE = re.compile(r"^diff --git a/(?P<old>\S+) b/(?P<new>\S+)")
_HUNK = re.compile(r"^@@ ")
_C_SUFFIXES = (".c", ".h")


## @brief The function-level changes of every C file a patch touches.
## @param text The patch (a unified diff, possibly with a mail header).
## @return One row per C file with any: {file, added, removed, modified}, in patch order.
## @version 1
## @req REQ-DDB-GUARD-010
def patch_functions(text: str) -> list[dict[str, Any]]:
    """@brief Read a patch. @return Rows."""
    rows = []
    for path, hunks in _files(text):
        if not path.endswith(_C_SUFFIXES):
            continue
        found = {"added": set(), "removed": set(), "modified": set()}
        for hunk in hunks:
            _classify(path, hunk, found)
        if any(found.values()):
            rows.append({"file": path, **{k: sorted(v) for k, v in found.items()}})
    return rows


## @brief Each file's hunks, as lists of (marker, text) lines.
## @param text The patch.
## @return [(new path, [hunk lines])].
## @version 1
## @utility
def _files(text: str) -> list[tuple[str, list[list[tuple[str, str]]]]]:
    """@brief Split a patch. @return Files."""
    out: list[tuple[str, list[list[tuple[str, str]]]]] = []
    hunk: list[tuple[str, str]] | None = None
    for line in text.splitlines():
        m = _FILE.match(line)
        if m:
            out.append((m["new"], []))
            hunk = None
        elif out and _HUNK.match(line):
            hunk = []
            out[-1][1].append(hunk)
        elif (
            hunk is not None and line[:1] in (" ", "+", "-") and not line.startswith(("+++", "---"))
        ):
            hunk.append((line[:1], line[1:]))
        elif hunk is not None and line == "":
            hunk.append((" ", ""))
    return out


## @brief Classify one hunk's functions into added / removed / modified.
## @param path The file.
## @param hunk (marker, text) lines.
## @param found The accumulating sets.
## @return None.
## @version 1
## @utility
def _classify(path: str, hunk: list[tuple[str, str]], found: dict[str, set[str]]) -> None:
    """@brief Classify. @return None."""
    old = [(m, t) for m, t in hunk if m != "+"]
    new = [(m, t) for m, t in hunk if m != "-"]
    before = _defined(path, old)
    after = _defined(path, new)
    for name, (changed_def, changed_body) in after.items():
        if name not in before and changed_def:
            found["added"].add(name)
        elif name in before and (changed_body or before[name][1]):
            found["modified"].add(name)
    for name, (changed_def, _body) in before.items():
        if name not in after and changed_def:
            found["removed"].add(name)


## @brief The functions one side of a hunk defines.
## @param path The file (chooses the parser).
## @param side (marker, text) lines of that side.
## @return {name: (its definition line changed, a line inside it changed)}.
## @version 1
## @utility
def _defined(path: str, side: list[tuple[str, str]]) -> dict[str, tuple[bool, bool]]:
    """@brief Parse one side. @return Functions."""
    from .config import _fresh_defaults, parse_content_for_file

    text = "\n".join(t for _m, t in side) + "\n"
    ## THE GATE'S DEFAULTS, not the repository's config: a hunk is parsed for what it defines,
    ## whatever this repository's own language settings say about its checked files.
    functions = parse_content_for_file(path, text, _fresh_defaults()) or []
    marks = [m for m, _t in side]
    out = {}
    for f in functions:
        body = marks[f.def_line : f.body_end + 1]
        out[f.name] = (marks[f.def_line] != " ", any(m != " " for m in body))
    return out
