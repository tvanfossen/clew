# SPDX-License-Identifier: MIT
"""A repository's own Sphinx extensions and settings (clew#85 item 4, 2.7).

docs/proposals/85-variants-audiences.md (owner Q/A 2026-12-01: allowed, the trust stated): prose
written against Sphinx directives clew does not load (a repository's own, or Breathe's) builds once
the repository names its extensions. `wiki.sphinx: {extensions, conf, paths}`.
- `paths` resolve inside the repository and go first on sys.path.
- `conf` may not override a setting clew owns.
- An extension is the repository's own code running at build time, the same trust as `clew index`.

@brief Tests for wiki.sphinx.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import pytest

EXT = """from docutils import nodes
from docutils.parsers.rst import Directive


class Hello(Directive):
    def run(self):
        return [nodes.paragraph(text="hello from the repository extension " + self.state.document.settings.env.config.greeting_suffix)]


def setup(app):
    app.add_config_value("greeting_suffix", "", "env")
    app.add_directive("hello", Hello)
    return {"parallel_read_safe": True}
"""


def test_the_section_parses_and_refuses_what_it_must(tmp_path: Path) -> None:
    """@brief extensions / conf / paths read. Refused: a path outside the repository, and a conf key
    clew owns (`extensions`, `html_copy_source`), each named.
    """
    from clew.wiki.config import load_wiki_config

    (tmp_path / "docs" / "ext").mkdir(parents=True)
    (tmp_path / ".clew.yaml").write_text(
        "wiki:\n  sphinx: {extensions: [hello_ext], conf: {greeting_suffix: '!'}, paths: [docs/ext]}\n"
    )
    config, problems = load_wiki_config(tmp_path)
    assert not problems
    assert config.sphinx.extensions == ("hello_ext",) and config.sphinx.conf == {
        "greeting_suffix": "!"
    }
    for bad, word in (
        ("paths: [../outside]", "outside"),
        ("conf: {extensions: [x]}", "extensions"),
        ("conf: {html_copy_source: true}", "html_copy_source"),
    ):
        (tmp_path / ".clew.yaml").write_text(f"wiki:\n  sphinx: {{{bad}}}\n")
        problems = load_wiki_config(tmp_path)[1]
        assert problems and word in " ".join(problems), bad


def test_a_repositorys_own_extension_renders_its_directive(tmp_path: Path) -> None:
    """@brief A guide using a `hello` directive from docs/ext/hello_ext.py, with a conf value the
    extension reads: the built page carries the directive's output, so both were loaded.
    """
    from clew.cli import _build_argparser, _run_pipeline
    from clew.wiki.build import build_wiki

    repo = tmp_path / "repo"
    (repo / "docs" / "ext").mkdir(parents=True)
    (repo / "docs" / "ext" / "hello_ext.py").write_text(EXT)
    (repo / "docs" / "guide.md").write_text("# Guide\n\n```{hello}\n```\n")
    (repo / "a.c").write_text("/** @brief A. */\nint a(void) { return 0; }\n")
    (repo / ".clew.yaml").write_text(
        "wiki:\n  docs: [docs/guide.md]\n  sphinx: {extensions: [hello_ext], conf: {greeting_suffix: 'ok'}, paths: [docs/ext]}\n"
    )
    db = tmp_path / "clew.db"
    _run_pipeline(_build_argparser().parse_args(["--output", str(db), "--repo-root", str(repo)]))
    html = build_wiki(repo, db, tmp_path / "out")
    guide = next(p for p in html.rglob("*guide*.html")).read_text()
    ## FIXTURE: no apostrophe in the text. Sphinx smart-quotes renders one as a typographic quote.
    assert "hello from the repository extension ok" in guide


def test_without_the_section_the_conf_is_unchanged(tmp_path: Path) -> None:
    """@brief No `wiki.sphinx`: the extension list is clew's own two, and sys.path is not touched."""
    from clew.wiki.config import load_wiki_config

    config, _ = load_wiki_config(tmp_path)
    assert config.sphinx.extensions == () and config.sphinx.paths == () and config.sphinx.conf == {}
    pytest.importorskip("sphinx")
