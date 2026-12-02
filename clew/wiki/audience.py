# SPDX-License-Identifier: MIT
"""Audiences that select content: dropped sections and internal-only prose (clew#85 item 2, 2.7).

docs/proposals/85-variants-audiences.md (owner Q/A 2026-12-01). A partner site leaves whole sections
out. Its pages are removed from the Sphinx source before the render, so they are in neither the site
nor its search index, and the section leaves the nav. A link a kept page carried into a dropped page
is unwrapped to its text after the render: no 404 on a partner site, and the words stay.

@brief Drop sections and unwrap links into them.
@version 1
"""

from __future__ import annotations

import re
from pathlib import Path

from .config import DROPPABLE


## @brief Whether a page name belongs to one of the dropped sections.
## @param name A page name without its extension.
## @param drop The dropped sections.
## @return True when it does.
## @version 1
## @utility
def dropped(name: str, drop: tuple[str, ...]) -> bool:
    """A NAME ending in `-` IS A PREFIX; any other is the page itself.

    @brief Dropped page?
    @return Bool.
    """
    return any(
        (name.startswith(n) if n.endswith("-") else name == n) for d in drop for n in DROPPABLE[d]
    )


## @brief Remove the dropped sections' pages from the source and their names from the nav.
## @param source The Sphinx source directory.
## @param sections The section names the index links.
## @param drop The dropped sections.
## @return The sections kept.
## @version 1
## @req REQ-DDB-WIKI-001
def drop_sections(source: Path, sections: list[str], drop: tuple[str, ...]) -> list[str]:
    """@brief Drop sections. @return Kept names."""
    if not drop:
        return sections
    for page in Path(source).glob("*.md"):
        if dropped(page.stem, drop):
            page.unlink()
    return [s for s in sections if s and s not in drop]


_LINK = re.compile(r'<a\b[^>]*\bhref="(?P<href>[^"]*)"[^>]*>(?P<text>.*?)</a>', re.S)


## @brief The page an href names: `x.html`, `x.md`, `#x.md` (MyST's form for a link it could not
## resolve, which a dropped page is), with or without an anchor.
## @param href The href.
## @return The page name, or "" for an external or in-page link.
## @version 1
## @utility
def page_name(href: str) -> str:
    """@brief Page of a link. @return Name."""
    if "://" in href or href.startswith("mailto:"):
        return ""
    path = href[1:] if href.startswith("#") else href.split("#", 1)[0]
    name = Path(path).name
    for suffix in (".html", ".md"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return ""


## @brief Unwrap every link into a dropped page, keeping its text.
## @param html The rendered site.
## @param drop The dropped sections.
## @return How many links were unwrapped.
## @version 1
## @req REQ-DDB-WIKI-001
def unwrap_dropped(html: Path, drop: tuple[str, ...]) -> int:
    """ONLY LINKS INTO A DROPPED SECTION: a link to any other missing page is a real defect and is
    left for the site's own checks to find.

    @brief Unwrap links.
    @return Count.
    """
    if not drop:
        return 0
    count = 0
    for page in Path(html).rglob("*.html"):
        text = page.read_text(encoding="utf-8", errors="replace")

        def unwrap(m: re.Match) -> str:
            nonlocal count
            if not dropped(page_name(m["href"]), drop):
                return m.group(0)
            count += 1
            return m["text"]

        new = _LINK.sub(unwrap, text)
        if new != text:
            page.write_text(new, encoding="utf-8")
    return count


## @brief Whether a flow is shown to an audience.
## @param flow A FlowSpec or a DeclaredFlow (anything with `internal`).
## @param audience The audience, or None for the default site.
## @return True unless the flow is internal and the audience is not.
## @version 1
## @req REQ-DDB-WIKI-001
def visible_to(flow: object, audience: object) -> bool:
    """THE DEFAULT SITE IS NOT INTERNAL: an internal flow appears only where an audience says
    `internal: true`, so publishing the default site never leaks it.

    @brief Flow visibility.
    @return Bool.
    """
    return not getattr(flow, "internal", False) or bool(getattr(audience, "internal", False))
