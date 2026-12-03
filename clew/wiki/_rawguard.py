# SPDX-License-Identifier: MIT
"""A repository's raw HTML is shown as text in its wiki, never rendered (2.9, clew#93 I1).

The wiki hub serves every indexed repository's site on one origin, beside `/api/` and the comment
POST. A repository's own prose is copied under `prose/`, and raw HTML in it reached the page as
markup: a MyST html block or inline tag, an rst `.. raw:: html`, an .html doc embedded verbatim.
Owner Q/A 2026-12-02: neutralise at build AND a CSP at serve time. This is the build half. Every
raw HTML node in a `prose/` document becomes a literal block holding the same text, so the
reader still sees what the repository wrote. clew's own generated pages are not touched: their
raw HTML is clew's (diagrams, the players the hub's CSP hashes).

@brief Sphinx extension: repository prose renders raw HTML as text.
@version 1
"""

from __future__ import annotations

from typing import Any

from docutils import nodes

## Where the build copies a repository's own prose (`build.copy_prose`).
PROSE_PREFIX = "prose/"


## @brief Replace each raw HTML node in a repository prose document with its text.
## @param app The Sphinx application.
## @param doctree The document just read.
## @return None.
## @version 1
## @req REQ-DDB-WIKI-001
def neutralise(app: Any, doctree: nodes.document) -> None:
    """@brief Neutralise raw HTML in prose. @return None."""
    if not str(app.env.docname).startswith(PROSE_PREFIX):
        return
    for raw in list(doctree.findall(nodes.raw)):
        if "html" not in str(raw.get("format", "")).split():
            continue
        text = raw.astext()
        ## Inline raw (a tag inside a paragraph) stays inline; a block stays a block.
        inline = isinstance(raw.parent, nodes.TextElement)
        if inline:
            raw.replace_self(nodes.literal(text, text))
            continue
        block = nodes.literal_block(text, text)
        ## PLAIN TEXT, never a guessed highlighter: the reader sees exactly what was written.
        block["language"] = "text"
        raw.replace_self(block)


## @brief Sphinx entry point.
## @param app The Sphinx application.
## @return Extension metadata.
## @version 1
## @utility
def setup(app: Any) -> dict[str, Any]:
    """@brief Register. @return Metadata."""
    app.connect("doctree-read", neutralise)
    return {"version": "1", "parallel_read_safe": True, "parallel_write_safe": True}
