# SPDX-License-Identifier: MIT
"""Repository-authored script never runs on the hub's origin (2.9, clew#93 I1).

The hub serves every indexed repository's wiki on one origin, beside `/api/` (every repository's
dossiers) and the comment POST. A repository's own HTML (raw HTML in its README or docs, an
.html doc embedded verbatim) or a .js file its docs link reached the browser as script on that
origin: it could read other repositories and post comments framed as the person's own.

Owner Q/A 2026-12-02: neutralise at build AND a CSP at serve time. Every hub response carries a
Content-Security-Policy whose `script-src` is the hub's own origin plus the hashes of clew's own
inline flow players, with no 'unsafe-inline'. Under `/r/`, a `.js` file is served only when it is
one of Sphinx's or clew's own named scripts.

@brief Tests for the hub's CSP and script allowlist.
@version 1
"""

from __future__ import annotations

import base64
import hashlib
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from clew.mcp_server.state import TargetRegistry


def _get(url: str, cookie: str) -> tuple[int, str, dict]:
    """@brief GET with the cookie. @return (status, body, headers)."""
    request = urllib.request.Request(url, headers={"Cookie": cookie})
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.status, reply.read().decode(), dict(reply.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), dict(exc.headers)


def _site(target, out: Path) -> Path:  # noqa: ANN001
    """@brief A built 'site': a page, clew's own script, a repository-linked script. @return It."""
    html = out / "html"
    (html / "_static").mkdir(parents=True, exist_ok=True)
    (html / "prose").mkdir(parents=True, exist_ok=True)
    (html / "index.html").write_text(
        "<html><body><h1>wiki</h1><script>alert(1)</script></body></html>"
    )
    (html / "_static" / "clew.js").write_text("/* clew */")
    (html / "prose" / "evil.js").write_text("fetch('/')")
    (html / "_static" / "evil.js").write_text("fetch('/')")
    return html


@pytest.fixture
def served(tmp_path: Path):  # noqa: ANN201
    """@brief A running hub over one built target. @return (base url, cookie)."""
    from clew.mcp_server.wikihub import WikiHub

    repo = tmp_path / "repo"
    repo.mkdir()
    target = TargetRegistry(tmp_path / "state").register(repo)
    hub = WikiHub(tmp_path / "state", builder=_site)
    hub.start()
    ## SPEC CHANGED (2.9, clew#93 I4, owner Q/A 2026-12-03): every hub URL is under the hub's
    ## per-session prefix (`.base`); the property each test checks is unchanged.
    base = f"http://127.0.0.1:{hub.port}{hub.base}/r/{target.slug}/"
    cookie = f"clew_wiki={hub.token}"
    for _ in range(200):
        if _get(base, cookie)[0] == 200:
            break
        threading.Event().wait(0.05)
    yield base, cookie
    hub.stop()


def test_a_served_page_carries_a_csp_that_forbids_inline_script(served) -> None:  # noqa: ANN001
    """@brief The page's CSP limits script to the hub's origin and clew's own inline hashes."""
    base, cookie = served
    status, _body, headers = _get(base, cookie)
    csp = headers.get("Content-Security-Policy", "")
    assert status == 200
    assert (
        "script-src 'self'" in csp
        and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
    )
    assert "object-src 'none'" in csp and "base-uri 'none'" in csp


def test_clews_own_inline_players_are_allowed_by_hash(served) -> None:  # noqa: ANN001
    """@brief The flow and flowchart players' exact inline text is in the CSP as a sha256 hash."""
    from clew.wiki.flowchart import _PLAYER
    from clew.wiki.flowpage import _SCRIPT

    base, cookie = served
    csp = _get(base, cookie)[2].get("Content-Security-Policy", "")
    for script in (_PLAYER, _SCRIPT):
        inner = script[len("<script>") : -len("</script>")]
        digest = base64.b64encode(hashlib.sha256(inner.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in csp


def test_only_clews_and_sphinxs_own_scripts_are_served(served) -> None:  # noqa: ANN001
    """@brief `_static/clew.js` is served; a repository-linked .js, in prose/ or under an unknown
    `_static` name, is refused.
    """
    base, cookie = served
    assert _get(base + "_static/clew.js", cookie)[0] == 200
    assert _get(base + "prose/evil.js", cookie)[0] == 403
    assert _get(base + "_static/evil.js", cookie)[0] == 403


def test_every_executable_inline_script_clew_writes_is_hashed_in_the_csp() -> None:
    """A NEW INLINE SCRIPT WOULD BE SILENTLY BLOCKED by the hub's CSP, so the set is pinned: every
    `<script>` literal in the wiki generator is either a data block (`type="application/json"`),
    an external `src=` script, or one of the two players the CSP hashes.

    @brief No unhashed inline script in the generator.
    """
    import re

    sources = Path(__file__).resolve().parents[1] / "clew" / "wiki"
    found = []
    for path in sorted(sources.glob("*.py")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            found += [
                (path.name, m)
                for m in re.findall(
                    r"(?<!`)<script(?![^>]*\b(?:src=|type=\"application/json\"))[^>]*>", line
                )
            ]
    assert sorted(found) == [("flowchart.py", "<script>"), ("flowpage.py", "<script>")]
