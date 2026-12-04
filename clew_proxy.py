# SPDX-License-Identifier: MIT
"""The thin stdio proxy a Claude Code session runs in front of the one shared clew daemon.

2.3 (owner Q/A 2026-11-27). Each session used to run a whole clew MCP server: the pipeline
imported, a file watcher, background builds. Now it runs this: a relay of newline-delimited
JSON-RPC from stdin to the daemon's stateless HTTP endpoint and back, with the session's project
in `X-Clew-Project`. The daemon is started here when none answers (and again if it idled out), so
a session never depends on something else having started it first.

A TOP-LEVEL MODULE, NOT `clew.*`, AND STDLIB ONLY, for the same reason `clew_hook` is: importing
anything under `clew` runs `clew/__init__`, measured at +63 MB on top of the interpreter, which is
the per-session cost this exists to remove. So the state root and the daemon directory are
computed here a second time; `tests/test_shared_proxy.py` pins them equal to
`clew.mcp_server.state.state_home` and `clew.mcp_server.daemon.daemon_dir`.

THE PROTOCOL REVISION IS FORWARDED AS A HEADER. Over stdio it lives in the messages: the
`initialize` result for 2025 revisions, `params._meta["io.modelcontextprotocol/protocolVersion"]`
on every request for 2026-07-28. Streamable HTTP routes on `MCP-Protocol-Version`, so the proxy
copies whichever it has seen.

@brief Session-side relay to the shared clew MCP daemon.
@version 1
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as metadata_version
from pathlib import Path
from typing import Any

## Mirrors of clew.mcp_server.state / daemon (pinned equal by tests/test_shared_proxy.py).
STATE_HOME_ENV = "CLEW_STATE_HOME"
STATE_DIR_NAME = "clew"
PROJECT_DIR_ENV = "CLAUDE_PROJECT_DIR"
PROJECT_HEADER = "x-clew-project"
PV_META_KEY = "io.modelcontextprotocol/protocolVersion"
## How long a tool call may take: an explicit full build of a large repository runs for minutes.
_CALL_TIMEOUT_SECONDS = 1800
## How long a freshly started daemon may take to publish itself.
_START_TIMEOUT_SECONDS = 60


## @brief The per-user clew state root, exactly as the server resolves it.
## @return The path.
## @version 1
## @utility
def state_home() -> Path:
    """@brief CLEW_STATE_HOME, else $XDG_STATE_HOME/clew, else ~/.local/state/clew. @return Path."""
    override = os.environ.get(STATE_HOME_ENV)
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / STATE_DIR_NAME


## @brief Create the state root 0700 when it does not exist yet (2.9.1).
## @return The state root.
## @version 1
## @utility
def _private_root() -> Path:
    """THE PROXY IS THE FIRST WRITER (found by the 2.9.0 release smoke test): its `daemon_dir`
    mkdir created a missing root with the default mode, and clew later took a `CLEW_STATE_HOME` it
    had itself created for one the user chose, and only warned. Born private here instead.

    @brief Private state root.
    @return Path.
    """
    root = state_home()
    if not root.exists():
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        root.chmod(0o700)
    return root


## @brief The daemon directory for this clew version.
## @return The path.
## @version 1
## @utility
def daemon_dir() -> Path:
    """@brief <state root>/daemon/<version>. @return Path."""
    try:
        version = metadata_version("clew-trace")
    except PackageNotFoundError:
        version = "dev"
    return state_home() / "daemon" / version


## @brief The running daemon's port and token, when it is published and listening.
## @return (port, token), or None.
## v2: a listener must prove the token (2.9, #93 H4)
## v3: reports why the daemon check failed (2.9)
## @version 3
## @utility
def _live() -> tuple[int, str] | None:
    """@brief Read daemon.json and check the port answers. @return (port, token) or None."""
    directory = daemon_dir()
    _LAST_CHECK["reason"] = "no daemon.json"
    try:
        port = int(json.loads((directory / "daemon.json").read_text(encoding="utf-8"))["port"])
        token = (directory / "token").read_text(encoding="utf-8").strip()
        ## 2.9 (#93 H4): a listener on the port is trusted only when it proves the token. After
        ## an unclean exit another local user can bind the freed port and would receive every
        ## request and answer as clew.
        return (port, token) if _proves(port, token) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


## @brief Whether the listener on a port holds the token (HMAC of a fresh nonce).
## @param port The loopback port.
## @param token The daemon token.
## @return True only for the right answer.
## v2: reports why the daemon check failed (2.9)
## @version 2
## @utility
def _proves(port: int, token: str) -> bool:
    """@brief Challenge the listener. @return Proven."""
    nonce = secrets.token_hex(16)
    url = f"http://127.0.0.1:{port}/clew-proof?nonce={nonce}"
    try:
        with urllib.request.urlopen(url, timeout=2) as reply:
            answer = reply.read(128).decode("ascii", "replace").strip()
    except (OSError, ValueError) as exc:
        _LAST_CHECK["reason"] = f"port {port} did not answer the proof: {exc}"
        return False
    expected = hmac.new(token.encode(), nonce.encode(), hashlib.sha256).hexdigest()
    proven = hmac.compare_digest(answer, expected)
    _LAST_CHECK["reason"] = "" if proven else f"port {port} answered the proof wrongly"
    return proven


## Why the last liveness check failed, for the error a failed start reports (2.9).
_LAST_CHECK: dict[str, str] = {"reason": ""}


## @brief The daemon's address, starting one when none answers.
## @return (port, token).
## v2: reports why the daemon check failed (2.9)
## @version 2
## @req REQ-DDB-MCP-001
def ensure_daemon() -> tuple[int, str]:
    """STARTED DETACHED, in its own session, with this interpreter (so the same clew), without
    this session's project in its environment (it serves every project), logging to
    `daemon.log` beside its description. Two proxies racing here start two daemons; the daemon's
    lock keeps one, and both proxies then read the winner.

    @brief Find or start the shared daemon.
    @return (port, token).
    """
    live = _live()
    if live is not None:
        return live
    directory = daemon_dir()
    _private_root()
    directory.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != PROJECT_DIR_ENV}
    with open(directory / "daemon.log", "ab") as log:
        subprocess.Popen(  # noqa: S603 -- our own interpreter and module, no shell
            [sys.executable, "-m", "clew.mcp_server", "--daemon"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log,
            env=env,
            start_new_session=True,
        )
    deadline = time.monotonic() + _START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        live = _live()
        if live is not None:
            return live
        time.sleep(0.1)
    raise RuntimeError(
        f"the clew daemon did not start; see {directory / 'daemon.log'} "
        f"(last check: {_LAST_CHECK['reason'] or 'none'})"
    )


## @brief Relays one session's JSON-RPC to the daemon.
## @version 1
class Relay:
    """THREADS, NOT AN EVENT LOOP: stdlib only, and a long tool call must not hold up another, so
    each message is forwarded on a worker and replies are written whole under one lock.

    @brief The relay.
    """

    ## @brief Prepare a relay for one session.
    ## @param project The session's project directory, or None.
    ## @param out Where replies are written.
    ## @version 1
    ## @utility
    def __init__(self, project: str | None, out: Any) -> None:
        self.project = project
        self.out = out
        self.protocol: str | None = None
        self._write = threading.Lock()
        self._address: tuple[int, str] | None = None
        self._failure = ""

    ## @brief Forward one stdin line and write the reply, if it has one.
    ## @param line One JSON-RPC message.
    ## @return None.
    ## v2: reports why the daemon check failed (2.9)
    ## @version 2
    ## @req REQ-DDB-MCP-001
    def forward(self, line: str) -> None:
        """A REQUEST GETS ONE ANSWER, ALWAYS: a daemon that cannot be reached, or refuses, is
        reported as a JSON-RPC error on that id rather than left unanswered.

        @brief Relay one message.
        @return None.
        """
        try:
            message = json.loads(line)
        except ValueError:
            return
        status, body = self._send(message)
        if body is None and isinstance(message, dict) and "id" in message and status != 202:
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {
                        "code": -32603,
                        "message": f"clew daemon: HTTP {status}"
                        + (f" ({self._failure})" if self._failure else ""),
                    },
                }
            ).encode()
        if body:
            self._note_protocol(message, body)
            with self._write:
                self.out.write(body.decode("utf-8").strip() + "\n")
                self.out.flush()

    ## @brief POST a message, starting or re-reading the daemon once on a refused connection.
    ## @param message The JSON-RPC message.
    ## @return (HTTP status, body bytes or None).
    ## v2: a daemon start failure is answered as 503, never left unanswered (2.9)
    ## @version 2
    ## @utility
    def _send(self, message: Any) -> tuple[int, bytes | None]:
        """A RESTARTED DAEMON has a new port and token: on a refused connection or a 401 the
        address is re-read (starting a daemon if none answers) and the message sent once more.

        @brief Send with one retry.
        @return (status, body).
        """
        for attempt in (0, 1):
            if self._address is None or attempt:
                ## A START FAILURE IS ANSWERED (2.9, found by the gate): a RuntimeError here used to
                ## escape and kill the worker, leaving the request unanswered forever. Said on
                ## stderr (the client's log) and answered as 503.
                try:
                    self._address = ensure_daemon()
                except RuntimeError as exc:
                    sys.stderr.write(f"clew proxy: {exc}\n")
                    self._failure = str(exc)
                    return 503, None
            try:
                return self._post(message)
            except urllib.error.HTTPError as exc:
                if exc.code != 401 or attempt:
                    return exc.code, None
            except OSError:
                if attempt:
                    return 503, None
        return 503, None

    ## @brief One HTTP POST to the daemon.
    ## @param message The JSON-RPC message.
    ## @return (status, body).
    ## @version 1
    ## @utility
    def _post(self, message: Any) -> tuple[int, bytes | None]:
        """@brief POST /mcp. @return (status, body)."""
        port, token = self._address
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}",
        }
        if self.project:
            headers[PROJECT_HEADER] = self.project
        version = _meta_protocol(message) or self.protocol
        if version:
            headers["MCP-Protocol-Version"] = version
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp", data=json.dumps(message).encode(), headers=headers
        )
        with urllib.request.urlopen(request, timeout=_CALL_TIMEOUT_SECONDS) as response:
            return response.status, response.read() or None

    ## @brief Remember the revision an `initialize` negotiated.
    ## @param message The request.
    ## @param body Its reply.
    ## @return None.
    ## @version 1
    ## @utility
    def _note_protocol(self, message: Any, body: bytes) -> None:
        """@brief Read result.protocolVersion from an initialize reply. @return None."""
        if not (isinstance(message, dict) and message.get("method") == "initialize"):
            return
        try:
            self.protocol = json.loads(body)["result"]["protocolVersion"]
        except (ValueError, KeyError, TypeError):
            pass


## @brief The 2026-07-28 revision a request names in its `_meta`, if it names one.
## @param message The JSON-RPC message.
## @return The revision, or None.
## @version 1
## @utility
def _meta_protocol(message: Any) -> str | None:
    """@brief params._meta[protocolVersion]. @return str or None."""
    try:
        value = message["params"]["_meta"][PV_META_KEY]
    except (KeyError, TypeError):
        return None
    return value if isinstance(value, str) else None


## @brief Relay stdin to the daemon until stdin closes.
## @return Exit code 0.
## @version 1
## @req REQ-DDB-MCP-001
def main() -> int:
    """THE SESSION'S PROJECT is `--repo PATH` when given, else `$CLAUDE_PROJECT_DIR`. Ends when
    the client closes stdin, after the replies in flight are written.

    @brief Run the proxy.
    @return 0.
    """
    args = sys.argv[1:]
    project = args[args.index("--repo") + 1] if "--repo" in args[:-1] else None
    project = project or os.environ.get(PROJECT_DIR_ENV) or None
    relay = Relay(project, sys.stdout)
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="clew-proxy") as pool:
        for line in sys.stdin:
            if line.strip():
                pool.submit(relay.forward, line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
