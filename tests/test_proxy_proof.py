# SPDX-License-Identifier: MIT
"""The proxy trusts only a daemon that proves it holds the token (2.9, clew#93 H4/S7).

`clew_proxy._live` accepted any listener on the port `daemon.json` names. After a daemon dies
without a clean exit, `daemon.json` and `token` stay behind. Another local user can then bind
the freed port and receive every request, with the bearer token and the project path, and the
proxy relays that user's replies into the session as clew tool results. Two reviewers found it;
one reproduced attacker-controlled tool results. The proxy now asks the listener for
HMAC-SHA256(token, nonce) and accepts only the right answer.

@brief Tests for the proxy's daemon proof.
@version 1
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest


def _serve(answer) -> ThreadingHTTPServer:  # noqa: ANN001
    """@brief A loopback listener answering every GET with answer(nonce). @return It, running."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonce = parse_qs(urlsplit(self.path).query).get("nonce", [""])[0]
            body = answer(nonce).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a) -> None:  # noqa: ANN002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _publish(tmp_path: Path, monkeypatch, port: int, token: str) -> None:  # noqa: ANN001
    """@brief A daemon.json and token as a crashed daemon leaves them."""
    import clew_proxy

    directory = tmp_path / "daemon"
    directory.mkdir()
    (directory / "daemon.json").write_text(json.dumps({"port": port}))
    (directory / "token").write_text(token)
    monkeypatch.setattr(clew_proxy, "daemon_dir", lambda: directory)


@pytest.mark.parametrize(
    "answer",
    [
        lambda n: "ok",
        lambda n: "",
        lambda n: hmac.new(b"wrong", n.encode(), hashlib.sha256).hexdigest(),
    ],
)
def test_a_listener_that_cannot_prove_the_token_is_not_trusted(
    tmp_path: Path, monkeypatch, answer
) -> None:  # noqa: ANN001
    """@brief A squatter on the stale port (any answer but the token's HMAC) is not the daemon."""
    import clew_proxy

    server = _serve(answer)
    try:
        _publish(tmp_path, monkeypatch, server.server_address[1], "secret-token")
        assert clew_proxy._live() is None
    finally:
        server.shutdown()


def test_a_listener_that_proves_the_token_is_trusted(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """@brief The right HMAC of the proxy's nonce is accepted."""
    import clew_proxy

    server = _serve(lambda n: hmac.new(b"secret-token", n.encode(), hashlib.sha256).hexdigest())
    try:
        _publish(tmp_path, monkeypatch, server.server_address[1], "secret-token")
        assert clew_proxy._live() == (server.server_address[1], "secret-token")
    finally:
        server.shutdown()
