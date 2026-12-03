# SPDX-License-Identifier: MIT
"""A repository's raw HTML renders as text in its wiki (2.9, clew#93 I1, the build-time layer).

Owner Q/A 2026-12-02: neutralise at build AND a CSP at serve time. The repository's own prose
(README, docs, decision records) is copied under `prose/`; raw HTML in it (a MyST html block or
inline tag, an rst `.. raw:: html`, an .html doc embedded verbatim) reached the page as markup.
It now renders as visible text. clew's own generated pages keep their raw HTML (diagrams, the
players), and the players reach the page byte for byte, which is what the hub's CSP hashes.

@brief Tests for neutralising raw HTML in repository prose.
@version 1
"""

from __future__ import annotations

from pathlib import Path

from clew.cli import _build_argparser, _run_pipeline

_PY = '''\
def load():
    """Load the data. REQ-W-001"""
    return parse("x")


def parse(raw):
    return raw
'''

_WIKI = """\
wiki:
  title: Demo Wiki
  docs: [README.md, docs/raw.rst, docs/page.html]
  flows:
    - entry: load
      depth: 2
"""


def test_raw_html_in_repository_prose_renders_as_text(tmp_path: Path) -> None:
    """@brief A README's script and handler, an rst raw block and an .html doc's script appear as
    text, never as markup; the flow page still carries clew's player verbatim.
    """
    from clew.wiki.build import build_wiki
    from clew.wiki.flowpage import _SCRIPT

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "src" / "data.py").write_text(_PY)
    (repo / "README.md").write_text(
        "# Demo\n\n<script>alert('readme')</script>\n\nSee <b onclick=\"steal()\">this</b>.\n"
    )
    (repo / "docs" / "raw.rst").write_text(
        "Raw\n===\n\n.. raw:: html\n\n   <script>alert('rst')</script>\n"
    )
    (repo / "docs" / "page.html").write_text(
        "<html><head><title>Page</title></head><body><script>alert('html')</script></body></html>"
    )
    (repo / ".clew.yaml").write_text(_WIKI)
    out = tmp_path / "clew.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(out), "--repo-root", str(repo)]))
    site = build_wiki(repo, out, tmp_path / "site")
    pages = {p.relative_to(site).as_posix(): p.read_text() for p in site.rglob("*.html")}
    prose = {k: v for k, v in pages.items() if k.startswith("prose/")}
    assert prose, sorted(pages)
    joined = "\n".join(prose.values())
    for marker in ("alert('readme')", "alert('rst')", "alert('html')"):
        assert f"<script>{marker}" not in joined, marker
    ## As text the handler reads `onclick=&quot;...`; only the live attribute is forbidden.
    assert 'onclick="' not in joined
    assert "&lt;script&gt;" in joined, "the repository's HTML is shown as text, not dropped"
    flow = next(text for name, text in pages.items() if name.startswith("flow-"))
    assert _SCRIPT in flow, "clew's player must reach the page byte for byte (the CSP hashes it)"
