# SPDX-License-Identifier: MIT
"""One clew MCP server per machine, shared by every session through a thin stdio proxy.

2.3 (owner, 2026-11-27): "very broken to have that many distinct processes each eating system
resources passively". Measured that day: six clew servers, one per Claude Code session, holding
5-373 MB each. Owner Q/A: ONE daemon per machine per clew version, reached by a thin stdio proxy
per session (`clew.mcp_server.proxy`), because the client documents no ordering between a
plugin's SessionStart hook and its MCP connection, and a failed first HTTP connection stays
failed until a manual reconnect. The proxy starts this daemon when none answers.

THE TRANSPORT IS STATELESS Streamable HTTP on 127.0.0.1, so nothing is kept per connection and a
restarted daemon serves the next request as if nothing happened. Each request names its session's
project in `X-Clew-Project`; `server.REQUEST_PROJECT` carries it to the default target, the
per-project call times and the background set.

LOOPBACK IS NOT A BOUNDARY ON A SHARED MACHINE, so every request needs the bearer token, written
0600 beside `daemon.json`; the Host header must be loopback (DNS rebinding), and a browser Origin
is refused. Only the daemon's lock holder writes `daemon.json`, so two proxies starting at once
leave one daemon.

THE DAEMON GOES AWAY WHEN NOBODY USES IT: after `CLEW_DAEMON_IDLE_SECONDS` (default 1800) with no
request it exits, and the next request starts a fresh one.

@brief The shared MCP daemon: stateless HTTP on loopback, token-gated, idle-exiting.
@version 1
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import time
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as metadata_version
from pathlib import Path
from typing import Any

import anyio

from .._common import logger
from .state import state_home

## The header each request names its session's project in.
PROJECT_HEADER = "x-clew-project"
## How long the daemon lives with no request at all.
DAEMON_IDLE_ENV = "CLEW_DAEMON_IDLE_SECONDS"
DEFAULT_DAEMON_IDLE_SECONDS = 1800.0
## The one HTTP path the daemon serves MCP on.
MCP_PATH = "/mcp"
INFO_NAME = "daemon.json"
TOKEN_NAME = "token"
LOCK_NAME = "daemon.lock"


## @brief Where a running daemon is described.
## @version 1
## @utility
@dataclass(frozen=True)
class DaemonInfo:
    """@brief A daemon's pid, port and token."""

    pid: int
    port: int
    token: str


## @brief This clew's version, which names its daemon directory.
## @return The installed version, or "dev" from a source tree without metadata.
## @version 1
## @utility
def clew_version() -> str:
    """@brief Installed clew-trace version. @return The version string."""
    try:
        return metadata_version("clew-trace")
    except PackageNotFoundError:
        return "dev"


## @brief The directory the daemon of this clew version lives in.
## @param home The clew state root; None for the per-user one.
## @return The directory (not created).
## @version 1
## @req REQ-DDB-MCP-001
def daemon_dir(home: Path | None = None) -> Path:
    """ONE PER VERSION: sessions on two plugin versions during an upgrade each reach the daemon
    their own code expects, and the older one idles out.

    @brief The per-version daemon directory.
    @return Path.
    """
    return (home if home is not None else state_home()) / "daemon" / clew_version()


## @brief The idle lifetime in force.
## @param env Environment to read; None for os.environ.
## @return Seconds without a request before the daemon exits.
## @version 1
## @utility
def daemon_idle(env: dict[str, str] | None = None) -> float:
    """@brief Read CLEW_DAEMON_IDLE_SECONDS. @return Seconds."""
    raw = (env if env is not None else os.environ).get(DAEMON_IDLE_ENV, "")
    try:
        return max(1.0, float(raw)) if raw.strip() else DEFAULT_DAEMON_IDLE_SECONDS
    except ValueError:
        logger.warning("%s=%r is not a number of seconds; using the default", DAEMON_IDLE_ENV, raw)
        return DEFAULT_DAEMON_IDLE_SECONDS


## @brief The running daemon described in a directory, if its description is complete.
## @param directory The daemon directory.
## @return DaemonInfo, or None when there is none or it is unreadable.
## @version 1
## @utility
def read_info(directory: Path) -> DaemonInfo | None:
    """@brief Read daemon.json and the token. @return DaemonInfo or None."""
    try:
        data = json.loads((directory / INFO_NAME).read_text(encoding="utf-8"))
        token = (directory / TOKEN_NAME).read_text(encoding="utf-8").strip()
        return DaemonInfo(pid=int(data["pid"]), port=int(data["port"]), token=token)
    except (OSError, ValueError, KeyError, TypeError):
        return None


## @brief Write the daemon's token (0600) and its description.
## @param directory The daemon directory.
## @param port The bound port.
## @param token The bearer token.
## @return None.
## @version 1
## @utility
def _write_info(directory: Path, port: int, token: str) -> None:
    """THE TOKEN IS CREATED 0600, never chmod-ed after: there is no moment it is readable.

    @brief Publish the daemon.
    @return None.
    """
    path = directory / TOKEN_NAME
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    info = {"pid": os.getpid(), "port": port, "version": clew_version(), "started": time.time()}
    tmp = directory / f"{INFO_NAME}.{os.getpid()}"
    tmp.write_text(json.dumps(info), encoding="utf-8")
    tmp.replace(directory / INFO_NAME)


## @brief Hold the daemon directory's lock for this process's lifetime.
## @param directory The daemon directory.
## @return The open lock file, or None when another daemon holds it.
## @version 1
## @utility
def _take_lock(directory: Path) -> Any:
    """@brief Exclusive, non-blocking flock. @return File object or None."""
    import fcntl

    handle = open(directory / LOCK_NAME, "a+")  # noqa: SIM115 -- held for the daemon's life
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


## @brief The ASGI gate in front of the MCP session manager: token, project, last request.
## @version 1
class Gate:
    """A REQUEST WITHOUT THE TOKEN NEVER REACHES MCP. The project header is set for the
    request's whole call tree (tasks the SDK starts inherit the context), then reset.

    @brief Authenticate and scope one HTTP request.
    """

    ## @brief Wrap the session manager.
    ## @param manager The SDK's StreamableHTTPSessionManager.
    ## @param token The bearer token every request must carry.
    ## @version 1
    ## @utility
    def __init__(self, manager: Any, token: str) -> None:
        self.manager = manager
        self._expected = f"Bearer {token}".encode()
        self.last_request = time.monotonic()

    ## @brief Serve one ASGI call.
    ## @param scope ASGI scope.
    ## @param receive ASGI receive.
    ## @param send ASGI send.
    ## @return None.
    ## @version 1
    ## @req REQ-DDB-MCP-001
    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        """@brief Gate, scope, and hand to MCP. @return None."""
        from .server import REQUEST_PROJECT

        if scope.get("type") != "http":
            return
        headers = dict(scope.get("headers") or [])
        if scope.get("path") != MCP_PATH or not secrets.compare_digest(
            headers.get(b"authorization", b""), self._expected
        ):
            await _plain(send, 401 if scope.get("path") == MCP_PATH else 404)
            return
        self.last_request = time.monotonic()
        project = headers.get(PROJECT_HEADER.encode(), b"").decode("utf-8", "replace") or None
        token = REQUEST_PROJECT.set(project)
        try:
            await self.manager.handle_request(scope, receive, send)
        finally:
            REQUEST_PROJECT.reset(token)
            self.last_request = time.monotonic()


## @brief Answer a refused request with a bare status.
## @param send ASGI send.
## @param status The HTTP status.
## @return None.
## @version 1
## @utility
async def _plain(send: Any, status: int) -> None:
    """@brief An empty response. @return None."""
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": b""})


## @brief Run the shared daemon until it has been idle for its lifetime.
## @param mcp The MCP server.
## @param state Its server state.
## @param interval Background refresh interval; 0 disables the loop.
## @param home The clew state root; None for the per-user one.
## @param idle Idle lifetime in seconds; None reads CLEW_DAEMON_IDLE_SECONDS.
## @return None; immediately when another daemon of this version already runs.
## @version 1
## @req REQ-DDB-MCP-001
async def run_daemon(
    mcp: Any, state: Any, interval: float, home: Path | None = None, idle: float | None = None
) -> None:
    """THE LOCK DECIDES WHO SERVES: a second daemon started by a racing proxy returns at once and
    the proxy reads the winner's `daemon.json`. The description is removed on the way out only
    by the process that wrote it.

    @brief Serve MCP over loopback HTTP for every session.
    @return None.
    """
    directory = daemon_dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    lock = _take_lock(directory)
    if lock is None:
        logger.info("clew daemon: another daemon holds %s; leaving it to serve", directory)
        return
    try:
        await _serve_locked(
            mcp, state, interval, directory, daemon_idle() if idle is None else idle
        )
    finally:
        (directory / INFO_NAME).unlink(missing_ok=True)
        lock.close()


## @brief Bind, publish and serve, with the refresh loop and the idle exit beside it.
## @param mcp The MCP server.
## @param state Its server state.
## @param interval Background refresh interval.
## @param directory The daemon directory (its lock is held).
## @param idle Idle lifetime in seconds.
## @return None.
## v2: clew#89: daemon self-metrics: the daemon opens its metrics store
## @version 2
## @utility
async def _serve_locked(
    mcp: Any, state: Any, interval: float, directory: Path, idle: float
) -> None:
    """@brief The daemon's serving body. @return None."""
    import uvicorn
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from mcp.server.transport_security import TransportSecuritySettings

    from ._sdk import lowlevel

    token = secrets.token_urlsafe(32)
    manager = StreamableHTTPSessionManager(
        lowlevel(mcp),
        stateless=True,
        json_response=True,
        security_settings=TransportSecuritySettings(
            allowed_hosts=["127.0.0.1:*", "localhost:*"], allowed_origins=[]
        ),
    )
    gate = Gate(manager, token)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(64)
    server = uvicorn.Server(uvicorn.Config(gate, log_level="warning", lifespan="off"))
    _write_info(directory, listener.getsockname()[1], token)
    ## A DAEMON HAS NO CLIENT PROCESS: it is detached on purpose, so no parent check applies.
    state._parent = None
    ## clew#89: the daemon, and only the daemon, counts its own use.
    from . import server as _server
    from .metrics import Metrics

    _server.METRICS = Metrics(directory)
    logger.info("clew daemon %s on 127.0.0.1:%d", clew_version(), listener.getsockname()[1])
    async with manager.run(), anyio.create_task_group() as tg:
        if interval > 0:
            tg.start_soon(state.keep_current, interval)
        tg.start_soon(_exit_when_idle, gate, server, idle)
        await server.serve(sockets=[listener])
        tg.cancel_scope.cancel()


## @brief Tell the HTTP server to stop once no request has arrived for `idle` seconds.
## @param gate The gate recording the last request.
## @param server The uvicorn server.
## @param idle Seconds.
## @return None, once the server was told to stop.
## @version 1
## @utility
async def _exit_when_idle(gate: Gate, server: Any, idle: float) -> None:
    """@brief Idle exit. @return None."""
    while time.monotonic() - gate.last_request < idle:
        await anyio.sleep(min(60.0, max(0.05, idle - (time.monotonic() - gate.last_request))))
    logger.info("clew daemon: no request for %.0f s; exiting", idle)
    server.should_exit = True
