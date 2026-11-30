# SPDX-License-Identifier: MIT
"""A source listing per file: the whole file, numbered, every line anchored (clew#84, PAPI gap 4).

2.4, owner-approved 2026-11-29 (docs/proposals/84-source-listing.md). entropic's PAPI gap report:
"SOURCE_BROWSER gave a code view per file", lost when they dropped doxygen's HTML. One page per file
in scope (`wiki.source_listing`: `api` by default, the `wiki.api` files; `all`; `none`), named
`listing-<path>.html`:

- every line carries `id="L<n>"`, so `listing-x.html#L42` lands on line 42;
- a declaration line links its name to the symbol's entry (the API page's `#api-<name>`, or the
  symbol page's section), and each entry links back with "source";
- withheld under an audience's `exclude_bodies`, as function bodies are;
- kept out of the main search (`_sphinxsymbols._UNSEARCHED_PAGES`), as test pages are.

Plain escaped text in a `<pre>`, as the symbol pages' bodies are: no highlighter runs, so a
listing renders exactly the bytes on disk.

@brief Per-file source listing pages.
@version 1
"""

from __future__ import annotations

import re
from html import escape
from pathlib import Path

## The listing scopes `wiki.source_listing` accepts.
SCOPES = ("api", "all", "none")
DEFAULT_SCOPE = "api"


## @brief The page name of a file's listing.
## @param rel The file, repo-relative.
## @return `listing-<slug>` (no extension).
## @version 1
## @utility
def listing_name(rel: str) -> str:
    """The same slug rule as the API pages (`api-<slug>`), so the two names line up.

    @brief Listing page name.
    @return Name.
    """
    return "listing-" + re.sub(r"[^A-Za-z0-9]+", "-", rel).strip("-")


## @brief The listing's HTML: a numbered, line-anchored `<pre>`, declaration lines linked.
## @param rel The file, repo-relative (shown as the heading).
## @param lines The file's lines.
## @param links {line: [(name, href), ...]} for the declarations on each line.
## @return HTML.
## @version 1
## @utility
def listing_html(rel: str, lines: list[str], links: dict[int, list[tuple[str, str]]]) -> str:
    """@brief Listing HTML. @return Str."""
    width = len(str(len(lines)))
    rows = []
    for number, text in enumerate(lines, start=1):
        anchor = f'<a class="ln" href="#L{number}">{str(number).rjust(width)}</a>'
        targets = links.get(number, ())
        decl = "".join(
            f' <a class="decl" href="{escape(href)}">{escape(name)}</a>' for name, href in targets
        )
        rows.append(f'<span id="L{number}">{anchor} {escape(text)}{decl}</span>')
    return f'<pre class="listing" data-file="{escape(rel)}">' + "\n".join(rows) + "</pre>"


## @brief Write one listing page per file.
## @param repo_root The repository.
## @param files {rel: {line: [(name, href)]}} the files in scope and their declaration links.
## @param source The Sphinx source directory.
## @return The page names written, in path order.
## @version 1
## @req REQ-DDB-WIKI-053
def listing_pages(
    repo_root: Path, files: dict[str, dict[int, list[tuple[str, str]]]], source: Path
) -> list[str]:
    """A file that cannot be read is skipped and named in the log, never written empty.

    @brief Write listings.
    @return Names.
    """
    from .._common import logger

    written = []
    for rel in sorted(files):
        try:
            lines = (
                (Path(repo_root) / rel).read_text(encoding="utf-8", errors="replace").splitlines()
            )
        except OSError as exc:
            logger.warning("wiki: no source listing for %s (%s)", rel, exc)
            continue
        name = listing_name(rel)
        text = [
            "---",
            "orphan: true",
            "---",
            "",
            f"# {rel}",
            "",
            "```{raw} html",
            listing_html(rel, lines, files[rel]),
            "```",
            "",
        ]
        (Path(source) / f"{name}.md").write_text("\n".join(text), encoding="utf-8")
        written.append(name)
    return written


## @brief The files a build lists, each with its declaration links.
## @param db The index.
## @param config The wiki config (`source_listing`, `api`).
## @param rules The audience's rules (`exclude_bodies` withholds every listing).
## @return {rel: {line: [(name, href)]}}; empty for `none` or a body-excluding audience.
## @version 1
## @req REQ-DDB-WIKI-053
def listed_files(
    db: Path, config: object, rules: object
) -> dict[str, dict[int, list[tuple[str, str]]]]:
    """`api`: the `wiki.api` headers, a declaration linked to its API entry. `all`: every indexed
    source file holding a symbol, linked to the symbol page's section (an API header still to its
    API entry).

    @brief Listing scope.
    @return Files and links.
    """
    scope = getattr(config, "source_listing", DEFAULT_SCOPE)
    if scope == "none" or getattr(rules, "exclude_bodies", False):
        return {}
    from ..query._common import connect
    from .apiref import header_symbols
    from .symbols import symbol_href

    files: dict[str, dict[int, list[tuple[str, str]]]] = {}
    with connect(db) as conn:
        for rel, symbols in header_symbols(conn, tuple(getattr(config, "api", ()))).items():
            page = "api-" + listing_name(rel)[len("listing-") :]
            links = files.setdefault(rel, {})
            for s in symbols:
                if s.line:
                    links.setdefault(s.line, []).append((s.name, f"{page}.html#api-{s.name}"))
        if scope == "all":
            api_files = set(files)
            for name, rel, line in conn.execute(
                "SELECT m.name, p.name, m.line FROM memberdef m JOIN path p ON p.rowid = m.file_id "
                "WHERE m.kind = 'function' AND COALESCE(m.line, 0) > 0"
            ):
                if rel in api_files:
                    continue
                files.setdefault(str(rel), {}).setdefault(int(line), []).append(
                    (str(name), symbol_href(str(name), str(rel)))
                )
    return files
