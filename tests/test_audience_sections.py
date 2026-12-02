# SPDX-License-Identifier: MIT
"""Audiences that select content, not only redact (clew#85 item 2, 2.7).

docs/proposals/85-variants-audiences.md (owner Q/A 2026-12-01). `audiences.<name>.drop` names whole
sections a partner site leaves out: never generated, so absent from the pages, the nav and search,
and a link into one from a kept page is unwrapped to its text. `internal: true` marks an audience
that sees internal-only prose: the repository's own `{only} internal` blocks, through Sphinx's tag.

@brief Tests for section-dropping and internal-only audiences.
@version 1
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WIKI = """\
requirements:
  file: docs/requirements.yaml
wiki:
  title: Aud
  docs: [docs/guide.md]
  audiences:
    partner: {drop: [requirements, impact]}
    staff: {internal: true}
"""
GUIDE = """# Guide

Shared text. See [the claim requirement](req-REQ-A.md).

```{only} internal
Internal-only text.
```
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, str]]:
    """@brief One repository, three builds: default, partner, staff. @return {audience: {page: html}}."""
    from clew.cli import _build_argparser, _run_pipeline
    from clew.wiki.build import build_wiki

    root = tmp_path_factory.mktemp("aud")
    repo = root / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "requirements.yaml").write_text("- id: REQ-A\n  name: a requirement\n")
    (repo / "docs" / "guide.md").write_text(GUIDE)
    (repo / "a.c").write_text("/** @brief A. @req REQ-A */\nint a(void) { return 0; }\n")
    (repo / ".clew.yaml").write_text(WIKI)
    db = root / "clew.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    out = {}
    for audience in (None, "partner", "staff"):
        html = build_wiki(repo, db, root / f"out-{audience}", audience=audience)
        out[audience or "default"] = {
            p.relative_to(html).as_posix(): p.read_text(errors="replace")
            for p in html.rglob("*")
            if p.suffix in (".html", ".js")
        }
    return out


def test_drop_and_internal_are_parsed_and_an_unknown_section_is_refused(tmp_path: Path) -> None:
    """@brief `drop` is a list of known section names; `internal` a boolean; `drop: [wat]` a problem
    naming the known sections.
    """
    from clew.wiki.config import load_wiki_config

    (tmp_path / ".clew.yaml").write_text(
        "wiki:\n  audiences:\n    p: {drop: [requirements], internal: false}\n"
    )
    config, problems = load_wiki_config(tmp_path)
    assert (
        not problems
        and config.audiences["p"].drop == ("requirements",)
        and config.audiences["p"].internal is False
    )
    (tmp_path / ".clew.yaml").write_text("wiki:\n  audiences:\n    p: {drop: [wat]}\n")
    problems = load_wiki_config(tmp_path)[1]
    assert problems and "wat" in problems[0] and "requirements" in problems[0]


def test_a_dropped_section_is_absent_from_pages_nav_and_search(built: dict) -> None:
    """@brief The default site has requirement pages; the partner site has none, no Requirements
    nav entry, and no requirement in the search index.
    """
    default, partner = built["default"], built["partner"]
    assert any(re.match(r"req-REQ-A", p) for p in default)
    assert not any(p.startswith("req-") or p == "requirements.html" for p in partner)
    assert not any(p.startswith("impact") for p in partner)
    assert 'href="requirements.html"' not in partner["index.html"]
    assert "REQ-A" not in partner.get("searchindex.js", "")


def test_a_link_into_a_dropped_section_is_unwrapped_to_its_text(built: dict) -> None:
    """@brief The guide links REQ-A's page. On the partner site no page links into the dropped
    requirements section, and the guide keeps the link's text.
    """
    for name, html in built["partner"].items():
        assert not re.search(r'href="[^"]*req-REQ-A[^"]*"', html), name
    assert "the claim requirement" in _guide(built["partner"])


def test_internal_prose_is_shown_only_to_an_internal_audience(built: dict) -> None:
    """@brief `{only} internal` renders for `staff` (internal: true) and nowhere else."""
    assert "Internal-only text." in _guide(built["staff"])
    assert "Internal-only text." not in _guide(built["default"])
    assert "Internal-only text." not in _guide(built["partner"])
    assert "Shared text." in _guide(built["partner"])


def test_the_default_site_does_link_the_requirement_so_the_unwrap_test_can_fail(
    built: dict,
) -> None:
    """@brief Guard against a vacuous pass: without `drop`, the guide links REQ-A's page. (First
    written against symbol pages, which on this site carry requirements in a modal, not a link: the
    guard failed, which is what it is for.)
    """
    assert re.search(r'href="[^"]*req-REQ-A[^"]*"', _guide(built["default"]))


def _guide(site: dict) -> str:
    """@brief The guide page's html. @return Html."""
    return next(v for k, v in site.items() if "guide" in k and k.endswith(".html"))


def test_an_internal_flow_is_kept_from_non_internal_audiences(tmp_path: Path) -> None:
    """@brief `internal: true` on a `wiki.flows` entry and on a declared flow: both parse, and
    `visible_to` hides them from an audience that is not internal and from the default site.
    """
    from clew.wiki.config import Audience, load_wiki_config
    from clew.wiki.declared import load_declared_flow

    (tmp_path / ".clew.yaml").write_text("wiki:\n  flows:\n    - {entry: main, internal: true}\n")
    config, problems = load_wiki_config(tmp_path)
    assert not problems and config.flows[0].internal is True
    flow = tmp_path / "x.flow.yaml"
    flow.write_text(
        "title: t\ninternal: true\nparticipants: [{id: a, kind: actor}]\nsequence: []\n"
    )
    declared = load_declared_flow(flow, "x.flow.yaml")
    from clew.wiki.audience import visible_to

    for item in (config.flows[0], declared):
        assert visible_to(item, Audience(internal=True))
        assert not visible_to(item, Audience())
        assert not visible_to(item, None)
