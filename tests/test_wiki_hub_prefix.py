# SPDX-License-Identifier: MIT
"""The hub lives under a per-session path prefix, and its cookie is scoped to it (2.9, clew#93 I4).

The cookie was `Path=/` on 127.0.0.1, and cookies do not isolate by port: every local server (a
dev server for some other project) received the hub's token, and two hubs overwrote each
other's cookie. Owner Q/A 2026-12-03: every hub URL sits under a random per-session prefix and
the cookie is scoped to that path, so no other server's URLs match it.

@brief Tests for the hub's path prefix.
@version 1
"""

from __future__ import annotations

import threading
import urllib.error
import urllib.request
from pathlib import Path

from clew.mcp_server.state import TargetRegistry


def _get(url: str, cookie: str = "") -> tuple[int, dict]:
    """@brief GET. @return (status, headers)."""
    request = urllib.request.Request(url, headers={"Cookie": cookie} if cookie else {})
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.status, dict(reply.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers)


def _site(target, out: Path) -> Path:  # noqa: ANN001
    """@brief A one-page site. @return It."""
    html = out / "html"
    html.mkdir(parents=True, exist_ok=True)
    (html / "index.html").write_text("<html><body>wiki</body></html>")
    return html


def test_the_hub_is_under_its_prefix_and_its_cookie_is_scoped_to_it(tmp_path: Path) -> None:
    """@brief The session link and every page are under `/<prefix>/`; the cookie's Path is that
    prefix; the same request without the prefix is not served.
    """
    from clew.mcp_server.wikihub import WikiHub

    repo = tmp_path / "repo"
    repo.mkdir()
    target = TargetRegistry(tmp_path / "state").register(repo)
    hub = WikiHub(tmp_path / "state", builder=_site)
    hub.start()
    try:
        base = hub.base
        assert len(base) > 10 and base.startswith("/") and f"{base}/" in hub.url
        status, headers = _get(hub.url)
        assert status == 200
        assert f"Path={base}/" in headers.get("Set-Cookie", ""), headers.get("Set-Cookie")
        cookie = f"clew_wiki={hub.token}"
        root = f"http://127.0.0.1:{hub.port}"
        for _ in range(200):
            if _get(f"{root}{base}/r/{target.slug}/", cookie)[0] == 200:
                break
            threading.Event().wait(0.05)
        assert _get(f"{root}{base}/r/{target.slug}/", cookie)[0] == 200
        assert _get(f"{root}/r/{target.slug}/", cookie)[0] == 404
    finally:
        hub.stop()
