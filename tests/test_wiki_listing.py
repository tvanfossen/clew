# SPDX-License-Identifier: MIT
"""A source listing per file (clew#84, PAPI gap 4, 2.4, owner-approved 2026-11-29).

entropic's gap report: "SOURCE_BROWSER gave a code view per file", lost with doxygen's HTML. One
page per file in scope (`wiki.source_listing`: `api` by default), every line anchored, declaration
lines linked to their entries and the entries back, withheld under `exclude_bodies`, out of the main
search. docs/proposals/84-source-listing.md.

@brief Tests for the source listing pages.
@version 1
"""

from __future__ import annotations

from pathlib import Path

from clew.wiki.listing import listing_html, listing_name, listing_pages


def test_every_line_is_anchored_and_a_declaration_links_to_its_entry() -> None:
    """@brief `id="L2"` on line 2; its declaration links to the API entry."""
    html = listing_html(
        "include/demo/api.h",
        ["#pragma once", "int demo_open(const char *path);"],
        {2: [("demo_open", "api-include-demo-api-h.html#api-demo_open")]},
    )
    assert 'id="L1"' in html and 'id="L2"' in html
    assert 'href="api-include-demo-api-h.html#api-demo_open"' in html
    assert "int demo_open(const char *path);" in html


def test_source_text_is_escaped() -> None:
    """@brief `<` in source is text, never markup."""
    assert "&lt;vector&gt;" in listing_html("a.h", ["#include <vector>"], {})


def test_a_page_is_written_per_file_named_like_the_api_pages(tmp_path: Path) -> None:
    """@brief `listing-include-demo-api-h.md`, holding the listing."""
    repo, source = tmp_path / "repo", tmp_path / "src"
    (repo / "include" / "demo").mkdir(parents=True)
    source.mkdir()
    (repo / "include" / "demo" / "api.h").write_text("int demo_open(void);\n")
    written = listing_pages(repo, {"include/demo/api.h": {}}, source)
    assert written == ["listing-include-demo-api-h"] == [listing_name("include/demo/api.h")]
    assert 'id="L1"' in (source / "listing-include-demo-api-h.md").read_text()


def test_an_api_entry_links_to_its_line_in_the_listing() -> None:
    """@brief With listings on, each API entry carries a "source" link to `#L<line>`."""
    from test_wiki_apiref import _conn

    from clew.wiki.apiref import api_html, header_classes, header_symbols

    conn = _conn()
    rel = "include/demo/api.h"
    html = api_html(
        rel, header_symbols(conn, ("include/**",))[rel], header_classes(conn, rel), listing=True
    )
    assert 'href="listing-include-demo-api-h.html#L10"' in html
    assert "listing-" not in api_html(
        rel, header_symbols(conn, ("include/**",))[rel], header_classes(conn, rel)
    )


def test_the_scope_is_configured_and_defaults_to_api(tmp_path: Path) -> None:
    """@brief `wiki.source_listing` is `api` unless declared; an unknown value is refused."""
    from clew.wiki.config import load_wiki_config

    (tmp_path / ".clew.yaml").write_text("wiki:\n  api: [include/**]\n")
    config, problems = load_wiki_config(tmp_path)
    assert problems == [] and config.source_listing == "api"
    (tmp_path / ".clew.yaml").write_text("wiki:\n  source_listing: everything\n")
    _, problems = load_wiki_config(tmp_path)
    assert any("source_listing" in p for p in problems), problems


def test_listing_pages_are_out_of_the_main_search() -> None:
    """@brief Like test pages: their text would dominate the search index."""
    from clew.wiki._sphinxsymbols import _UNSEARCHED_PAGES

    assert "listing-" in _UNSEARCHED_PAGES
