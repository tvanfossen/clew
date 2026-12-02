# SPDX-License-Identifier: MIT
"""A declared flow's wiki page: the same diagram, player and exports as a derived flow (clew#72 D2).

docs/proposals/72-declared-flows.md (owner-approved 2026-12-01). The page reuses the derived flow's
diagram block (`flowpage._block`, so the reading-paced player, present mode and live sync are
one code path), through an ADAPTER rather than a second renderer:

- participants become lanes;
- each declared step becomes a `Step` from its `from` lane to its `to` lane, labelled with its
  `label`, with the declared frames around it (an `alt accepted` frame is drawn as `alt accepted`);
- separators become the diagram's scenario bands (`segments`).

Notes and activation are carried by the exports and listed on the page; the SVG sequence draws
messages and frames only.

@brief Render declared flow pages.
@version 1
"""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from ..query.callsites import Frame as CallFrame
from .declared import Activation, DeclaredFlow, DeclaredStep, Frame, Note, Separator
from .flow import Flow, Lane, Step

## The flows-index role a declared flow is listed under.
DECLARED_ROLE = "systems"


## @brief A declared flow as the derived-flow model the diagram draws.
## @param flow The DeclaredFlow.
## @return (Flow, segments by step index).
## @version 1
## @req REQ-DDB-WIKI-001
def as_flow(flow: DeclaredFlow) -> tuple[Flow, dict[int, str]]:
    """@brief Adapt. @return Pair."""
    steps: list[Step] = []
    segments: dict[int, str] = {}
    _walk(flow, flow.sequence, (), steps, segments)
    lanes = tuple(Lane(p.id, p.label) for p in flow.participants)
    return Flow(
        entry=flow.title,
        entry_qualified=flow.source,
        depth=1,
        lane_strategy="declared",
        lanes=lanes,
        steps=tuple(steps),
    ), segments


## @brief Walk items into steps and segments.
## @param flow The flow (labels by id).
## @param sequence Items.
## @param frames Enclosing frames, outermost first.
## @param steps Appended.
## @param segments Appended.
## @return None.
## @version 1
## @utility
def _walk(flow: DeclaredFlow, sequence: Any, frames: tuple, steps: list, segments: dict) -> None:
    """@brief Walk. @return None."""
    for item in sequence:
        if isinstance(item, Separator):
            segments[len(steps)] = item.text
        elif isinstance(item, DeclaredStep):
            steps.append(_step(flow, item, frames))
        elif isinstance(item, Frame):
            here = CallFrame(f"{item.kind} {item.label}".strip(), item.line, 0)
            _walk(flow, item.sequence, (*frames, here), steps, segments)
            for label, branch in item.branches:
                other = CallFrame(f"else {label}".strip(), item.line, 0)
                _walk(flow, branch, (*frames, other), steps, segments)


## @brief One declared step as a diagram step.
## @param flow The flow.
## @param item The step.
## @param frames Enclosing frames.
## @return Step.
## @version 1
## @utility
def _step(flow: DeclaredFlow, item: DeclaredStep, frames: tuple) -> Step:
    """@brief Adapt a step. @return Step."""
    source = flow.lanes_by_id[item.frm].label
    return Step(
        caller=source,
        caller_qualified=flow.source,
        callee=item.label or f"{source} -> {flow.lanes_by_id[item.to].label}",
        callee_qualified="",
        from_lane=item.frm,
        to_lane=item.to,
        file=flow.source,
        line=item.line,
        depth=0,
        frames=frames,
        site_file=flow.source,
    )


## @brief The steps a declared flow marks as replies, for the diagram's dashed style.
## @param flow The DeclaredFlow.
## @return {step index: "reply"}.
## @version 1
## @utility
def reply_marks(flow: DeclaredFlow) -> dict[int, str]:
    """@brief Reply marks. @return Mapping."""
    return {i: "reply" for i, s in enumerate(flow.steps()) if s.reply}


## @brief The player's rows for a declared flow.
## @param flow The DeclaredFlow.
## @param template The source-link template.
## @param commit The commit.
## @return Rows, one per step, in the derived flow's row shape.
## @version 1
## @utility
def declared_rows(flow: DeclaredFlow, template: str, commit: str) -> list[dict[str, Any]]:
    """@brief Player rows. @return Rows."""
    from .htmltable import source_url

    rows = []
    for s in flow.steps():
        bus = " ".join(x for x in (s.bus, s.context and f"[{s.context}]") if x)
        rows.append(
            {
                "caller": flow.lanes_by_id[s.frm].label,
                "callee": s.label,
                "callee_qualified": "",
                "call": "",
                "signature": "",
                "brief": bus,
                "frames": "",
                "ambiguous": "",
                "site": f"{flow.source}:{s.line}",
                "link": source_url(template, commit, flow.source, s.line),
            }
        )
    return rows


## @brief The page's list of notes and activations, which the SVG does not draw.
## @param flow The DeclaredFlow.
## @return HTML, or "" when there are none.
## @version 1
## @utility
def asides(flow: DeclaredFlow) -> str:
    """@brief Notes and activations. @return HTML."""
    found: list[str] = []

    def walk(sequence: Any) -> None:
        for item in sequence:
            if isinstance(item, Note):
                lanes = ", ".join(flow.lanes_by_id[n].label for n in item.over)
                found.append(f"<li><b>Note</b> over {escape(lanes)}: {escape(item.text)}</li>")
            elif isinstance(item, Activation):
                verb = "active" if item.on else "inactive"
                found.append(f"<li>{escape(flow.lanes_by_id[item.lane].label)} {verb}</li>")
            elif isinstance(item, Frame):
                walk(item.sequence)
                for _label, branch in item.branches:
                    walk(branch)

    walk(flow.sequence)
    return f'<ul class="flow-asides">{"".join(found)}</ul>' if found else ""


## @brief Write one declared flow's page and its exports.
## @param flow The DeclaredFlow.
## @param source The Sphinx source directory.
## @param config The wiki config (link template).
## @param commit The commit.
## @param db The index, for step resolution (D4); None resolves nothing.
## @return The FlowPage the flows index and quick views list.
## v2: clew#72 D4: each step's status and the functions it resolves to
## @version 2
## @req REQ-DDB-WIKI-001
def declared_flow_page(
    flow: DeclaredFlow, source: Path, config: Any, commit: str, db: Path | None = None
) -> Any:
    """THE DERIVED FLOW'S BLOCK, not a copy of it: `flowpage._block` draws the diagram and carries
    the player, so present mode and live sync behave as on every other flow page.

    @brief Write a declared flow page.
    @return FlowPage.
    """
    from .flowpage import FlowPage, _block, _diagram_exports
    from .htmltable import table

    drawn, segments = as_flow(flow)
    name = page_name(flow)
    rows = declared_rows(flow, config.link_template, commit)
    from .stepresolve import resolve_steps

    found = resolve_steps(db, flow) if db is not None else []
    head = ["#", "from", "to", "message", "bus · context", "code", "line"]
    table_rows = [
        _table_row(i, r, flow.lanes_by_id[s.to].label, found[i - 1] if found else None)
        for i, (r, s) in enumerate(zip(rows, flow.steps(), strict=True), start=1)
    ]
    marks = [f' data-step="{i}"' for i in range(len(table_rows))]
    intent = f'<p class="flow-intent">{escape(flow.intent)}</p>' if flow.intent else ""
    lines = [
        f"# {flow.title}",
        "",
        "```{raw} html",
        intent,
        f'<p class="flow-declared">Declared in <code>{escape(flow.source)}</code>, not derived from the index.</p>',
        _resolution_summary(found),
        _block(drawn, rows, True, "", segments, reply_marks(flow)),
        asides(flow),
        table(head, table_rows, cls="steps", numeric=("#",), row_attrs=marks),
        "```",
        "",
    ]
    lines += _diagram_exports(flow, source, name)
    (source / f"{name}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return FlowPage(
        name, flow.title, frozenset({flow.source}), role=DECLARED_ROLE, steps=len(table_rows)
    )


## @brief One step-table row.
## @param i Its number.
## @param row The player row.
## @param to The receiving lane's label.
## @param found The step's resolution, or None.
## @return Cells.
## v2: clew#72 D4: the step's status and functions
## @version 2
## @utility
def _table_row(i: int, row: dict[str, Any], to: str, found: Any) -> list[str]:
    """@brief Table row. @return Cells."""
    site = escape(row["site"])
    cell = f'<a href="{escape(row["link"])}">{site}</a>' if row["link"] else site
    cells = [str(i), escape(row["caller"]), escape(to), escape(row["callee"]), escape(row["brief"])]
    return [*cells, _code_cell(found), cell]


## @brief A step's status and its functions, each linked to its symbol section.
## @param found The step's resolution, or None.
## @return HTML.
## @version 1
## @utility
def _code_cell(found: Any) -> str:
    """@brief Code cell. @return HTML."""
    from .symbols import symbol_href

    if found is None:
        return ""
    links = ", ".join(
        f'<a href="{escape(symbol_href(n, f))}"><code>{escape(n)}</code></a>'
        for n, f in found.functions
    )
    return f'<span class="step-{found.status}">{found.status}</span>' + (
        f" {links}" if links else ""
    )


## @brief How many library steps resolved.
## @param found Every step's resolution.
## @return HTML, or "" when nothing touches the library.
## @version 1
## @utility
def _resolution_summary(found: list[Any]) -> str:
    """THE GAP IS COUNTED, NOT HIDDEN: unresolved, ambiguous and untagged library steps are named.

    @brief Resolution summary.
    @return HTML.
    """
    library = [f for f in found if f.status != "outside"]
    if not library:
        return ""
    resolved = sum(f.status == "resolved" for f in library)
    others = {
        s: sum(f.status == s for f in library) for s in ("ambiguous", "unresolved", "untagged")
    }
    rest = ", ".join(f"{n} {s}" for s, n in others.items() if n)
    tail = f" ({rest})" if rest else ""
    return f'<p class="flow-resolution">{resolved} of {len(library)} library steps resolved to code{tail}.</p>'


## @brief A declared flow's page name, from its file.
## @param flow The DeclaredFlow.
## @return `flow-declared-<file stem>`.
## @version 1
## @utility
def page_name(flow: DeclaredFlow) -> str:
    """@brief Page name. @return Name."""
    import re

    stem = Path(flow.source).name.removesuffix(".flow.yaml")
    return "flow-declared-" + re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")


## @brief Every declared flow file a config names, loaded.
## @param repo_root The repository.
## @param globs `wiki.flows_declared`.
## @return Flows, by path.
## @version 1
## @req REQ-DDB-WIKI-001
def declared_flows(repo_root: Path, globs: tuple[str, ...]) -> list[DeclaredFlow]:
    """IN-TREE ONLY, and a schema error FAILS THE BUILD: the file is the repository's own statement,
    as a declared `wiki.flows` entry is.

    @brief Load declared flows.
    @return Flows.
    """
    from .._common import within_repo
    from .declared import load_declared_flow

    paths = sorted({p for g in globs for p in Path(repo_root).glob(g) if p.is_file()})
    flows = []
    for path in paths:
        rel = path.relative_to(repo_root).as_posix()
        if within_repo(path, Path(repo_root), setting=f"wiki.flows_declared {rel}") is not None:
            flows.append(load_declared_flow(path, rel))
    return flows
