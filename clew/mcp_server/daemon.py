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

import hashlib
import hmac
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
## 2.9 (#93 H4): where the daemon proves it holds the token, for the proxy's liveness check.
PROOF_PATH = "/clew-proof"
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


## @brief The daemon directory, created, under a state root created private (2.9.1).
## @param home The clew state root; None for the per-user one.
## @return The directory.
## @version 1
## @utility
def prepared_daemon_dir(home: Path | None = None) -> Path:
    """@brief Daemon directory, private root. @return Path."""
    from .state import private_state_root

    root = home if home is not None else state_home()
    private_state_root(root, home is None)
    directory = daemon_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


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


## What a host token may send (clew#71 part C, owner Q/A 2026-12-01: dossier and search only). An
## ALLOW-LIST, so a method, tool, resource or prompt added later is refused until listed here.
HOST_METHODS: frozenset[str] = frozenset(
    {"initialize", "notifications/initialized", "notifications/cancelled", "ping", "tools/list"}
)
HOST_TOOLS: frozenset[str] = frozenset({"dossier", "search"})
## The largest request body a host token may send; a dossier or search call is a few hundred bytes.
HOST_BODY_LIMIT = 64 * 1024


## @brief Whether one JSON-RPC message is something a host token may send.
## @param body The raw request body.
## @return True when it is one message, of an allowed method, naming an allowed tool.
## @version 1
## @req REQ-DDB-MCP-001
def host_allows(body: bytes) -> bool:
    """ONE MESSAGE, NOT A BATCH, so each request is checked whole. Anything unparseable is refused.

    @brief Check a host-token request's message.
    @return Allowed.
    """
    try:
        message = json.loads(body)
    except ValueError:
        return False
    if not isinstance(message, dict):
        return False
    method = message.get("method")
    if method == "tools/call":
        params = message.get("params")
        return isinstance(params, dict) and params.get("name") in HOST_TOOLS
    return method in HOST_METHODS


## THE SIZE ARGUMENTS A HOST TOKEN MAY ASK FOR (2.9, #93 H9 b): four times the served defaults
## (search 25 rows, a 120-line body, 25 neighbours). Unbounded, they were a per-request CPU and
## memory cost a remote client chose. Local sessions are not clamped.
HOST_ARGUMENT_CAPS: dict[str, int] = {"limit": 100, "max_body_lines": 480, "max_neighbors": 100}


## @brief A host-token message with its size arguments clamped to HOST_ARGUMENT_CAPS.
## @param body The request body (one JSON-RPC message).
## @return The body, re-encoded only when an argument was clamped.
## @version 1
## @utility
def host_clamped(body: bytes) -> bytes:
    """@brief Clamp a host request. @return Body."""
    try:
        message = json.loads(body)
        arguments = (
            message["params"]["arguments"] if message.get("method") == "tools/call" else None
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return body
    if not isinstance(arguments, dict):
        return body
    clamped = False
    for key, cap in HOST_ARGUMENT_CAPS.items():
        value = arguments.get(key)
        if isinstance(value, int) and value > cap:
            arguments[key] = cap
            clamped = True
    return json.dumps(message).encode() if clamped else body


## @brief The ASGI gate in front of the MCP session manager: token, project, last request.
## v2: clew#71 part C: host tokens, with a method allow-list and a grant per request
## @version 2
class Gate:
    """A REQUEST WITHOUT A TOKEN NEVER REACHES MCP. The local token (this daemon's own, 0600 beside
    daemon.json) is unrestricted, as in 2.3. A host token (`grants`, on a `--host` daemon) reaches MCP
    only with one allowed message, a POST, its body buffered, checked and replayed, and with its grant
    set for the request so `server.resolve_target` holds it to its repositories. Its project header
    is ignored: a remote client has no project on this machine.

    @brief Authenticate and scope one HTTP request.
    """

    ## @brief Wrap the session manager.
    ## @param manager The SDK's StreamableHTTPSessionManager.
    ## @param token The local bearer token.
    ## @param grants Host-token lookup, token -> Grant or None; None when not a host daemon.
    ## v3: keeps the token for the proof (2.9, #93 H4)
    ## v4: the local listener's port (2.9, #93 H8)
    ## @version 4
    ## @utility
    def __init__(
        self, manager: Any, token: str, grants: Any = None, local_port: int | None = None
    ) -> None:
        self.manager = manager
        ## 2.9 (#93 H8): on a host daemon, the ONE listener that takes the local token. The
        ## forwarded port (and a unix socket) take host tokens alone. None outside host mode.
        self._local_port = local_port
        self._expected = f"Bearer {token}".encode()
        self._token = token.encode()
        self._grants = grants
        self.last_request = time.monotonic()

    ## @brief Serve one ASGI call.
    ## @param scope ASGI scope.
    ## @param receive ASGI receive.
    ## @param send ASGI send.
    ## @return None.
    ## v3: answers the proxy's liveness challenge (2.9, #93 H4)
    ## v4: a host request's size arguments are clamped (2.9, #93 H9 b)
    ## v5: the local token only on the local listener (2.9, #93 H8)
    ## @version 5
    ## @req REQ-DDB-MCP-001
    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        """@brief Gate, scope, and hand to MCP. @return None."""
        if scope.get("type") != "http":
            return
        if scope.get("path") == PROOF_PATH:
            await self._prove(scope, send)
            return
        if scope.get("path") != MCP_PATH:
            await _plain(send, 404)
            return
        offered = dict(scope.get("headers") or []).get(b"authorization", b"")
        if secrets.compare_digest(offered, self._expected) and self._local_listener(scope):
            await self._serve(scope, receive, send, _project(scope), None)
            return
        grant = self._grant(offered)
        if grant is None:
            await _plain(send, 401)
            return
        body = await _body(receive) if scope.get("method") == "POST" else None
        if body is None or not host_allows(body):
            logger.warning("clew daemon: host token %s sent a request it may not send", grant.label)
            await _plain(send, 403)
            return
        await self._serve(scope, _replay(host_clamped(body), receive), send, None, grant)

    ## @brief Answer a liveness challenge with HMAC-SHA256(token, nonce) (2.9, #93 H4).
    ## @param scope ASGI scope (the nonce is its query string's `nonce`).
    ## @param send ASGI send.
    ## @return None.
    ## @version 1
    ## @utility
    async def _prove(self, scope: dict[str, Any], send: Any) -> None:
        """A LISTENER ON THE PORT IS NOT THE DAEMON: after an unclean exit, `daemon.json` names a
        port another local user can bind. The proxy sends a fresh nonce and accepts only its HMAC
        under the shared token, which a squatter does not hold. The answer reveals nothing about
        the 256-bit token.

        @brief Prove.
        @return None.
        """
        from urllib.parse import parse_qs

        query = parse_qs((scope.get("query_string") or b"").decode("ascii", "replace"))
        nonce = (query.get("nonce") or [""])[0][:128]
        body = hmac.new(self._token, nonce.encode(), hashlib.sha256).hexdigest().encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    ## @brief Whether a request arrived on the listener that takes the local token (2.9, #93 H8).
    ## @param scope ASGI scope (`server` is the listening address).
    ## @return True outside host mode, or on the host daemon's local listener.
    ## @version 1
    ## @utility
    def _local_listener(self, scope: dict[str, Any]) -> bool:
        """@brief On the local listener. @return Bool."""
        if self._local_port is None:
            return True
        server = scope.get("server") or ()
        return len(server) == 2 and server[1] == self._local_port

    ## @brief The grant a bearer header carries, when this is a host daemon.
    ## @param offered The Authorization header.
    ## @return Grant or None.
    ## @version 1
    ## @utility
    def _grant(self, offered: bytes) -> Any:
        """A TOKEN FILE THAT CANNOT BE TRUSTED REFUSES EVERY HOST TOKEN (logged), never all of
        them through.

        @brief Look a host token up.
        @return Grant or None.
        """
        if self._grants is None or not offered.startswith(b"Bearer "):
            return None
        try:
            return self._grants(offered[len(b"Bearer ") :].decode("utf-8", "replace"))
        except (OSError, ValueError) as exc:
            logger.error("clew daemon: host tokens unavailable: %s", exc)
            return None

    ## @brief Hand one authenticated request to MCP with its project and grant set.
    ## @param scope ASGI scope.
    ## @param receive ASGI receive.
    ## @param send ASGI send.
    ## @param project The request's project, or None.
    ## @param grant A host token's grant, or None.
    ## @return None.
    ## @version 1
    ## @utility
    async def _serve(self, scope: Any, receive: Any, send: Any, project: Any, grant: Any) -> None:
        """@brief Scope and serve. @return None."""
        from .server import REQUEST_GRANT, REQUEST_PROJECT

        self.last_request = time.monotonic()
        project_reset = REQUEST_PROJECT.set(project)
        grant_reset = REQUEST_GRANT.set(grant)
        try:
            await self.manager.handle_request(scope, receive, send)
        finally:
            REQUEST_GRANT.reset(grant_reset)
            REQUEST_PROJECT.reset(project_reset)
            self.last_request = time.monotonic()


## @brief The project a local request names.
## @param scope ASGI scope.
## @return The project directory, or None.
## @version 1
## @utility
def _project(scope: dict[str, Any]) -> str | None:
    """@brief Read the project header. @return Project or None."""
    headers = dict(scope.get("headers") or [])
    return headers.get(PROJECT_HEADER.encode(), b"").decode("utf-8", "replace") or None


## @brief Read a request body whole, up to the host limit.
## @param receive ASGI receive.
## @return The body, or None when it is over the limit or the client went away.
## @version 1
## @utility
async def _body(receive: Any) -> bytes | None:
    """@brief Buffer a body. @return Bytes or None."""
    body = b""
    while True:
        message = await receive()
        if message.get("type") != "http.request":
            return None
        body += message.get("body", b"")
        if len(body) > HOST_BODY_LIMIT:
            return None
        if not message.get("more_body", False):
            return body


## @brief A receive that hands back a buffered body first.
## @param body The body already read.
## @param receive The original receive, for what follows (a disconnect).
## @return The replaying receive.
## @version 1
## @utility
def _replay(body: bytes, receive: Any) -> Any:
    """@brief Replay a body. @return Callable."""
    pending = [{"type": "http.request", "body": body, "more_body": False}]

    async def replayed() -> dict[str, Any]:
        return pending.pop() if pending else await receive()

    return replayed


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
## @param host A `--host` daemon (clew#71 part C), or None for the per-machine one.
## @return None; immediately when another daemon of this version already runs.
## v2: clew#71 part C: host mode
## v3: the state root is created private where it is born (2.9.1)
## @version 3
## @req REQ-DDB-MCP-001
async def run_daemon(
    mcp: Any,
    state: Any,
    interval: float,
    home: Path | None = None,
    idle: float | None = None,
    host: HostMode | None = None,
) -> None:
    """THE LOCK DECIDES WHO SERVES: a second daemon started by a racing proxy returns at once and
    the proxy reads the winner's `daemon.json`. The description is removed on the way out only
    by the process that wrote it.

    @brief Serve MCP over loopback HTTP for every session.
    @return None.
    """
    directory = prepared_daemon_dir(home)
    lock = _take_lock(directory)
    if lock is None:
        logger.info("clew daemon: another daemon holds %s; leaving it to serve", directory)
        return
    try:
        ## A HOST NEVER IDLES OUT: remote clients reach it through a reverse proxy at any hour.
        lifetime = float("inf") if host is not None else daemon_idle() if idle is None else idle
        await _serve_locked(mcp, state, interval, directory, lifetime, host, home)
    finally:
        (directory / INFO_NAME).unlink(missing_ok=True)
        lock.close()


## @brief Bind, publish and serve, with the refresh loop and the idle exit beside it.
## @param mcp The MCP server.
## @param state Its server state.
## @param interval Background refresh interval.
## @param directory The daemon directory (its lock is held).
## @param idle Idle lifetime in seconds.
## @param host Host mode, or None.
## @param home The clew state root, for the host token file.
## @return None.
## v2: clew#89: daemon self-metrics: the daemon opens its metrics store
## v3: clew#71 part C: a host daemon binds its port (and socket) and accepts host tokens
## v4: a host daemon's second, local listener (2.9, #93 H8)
## @version 4
## @utility
async def _serve_locked(
    mcp: Any,
    state: Any,
    interval: float,
    directory: Path,
    idle: float,
    host: HostMode | None = None,
    home: Path | None = None,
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
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", host.port if host is not None else 0))
    listener.listen(64)
    sockets = [listener] + ([_unix_listener(host.unix)] if host is not None and host.unix else [])
    ## 2.9 (#93 H8): a HOST daemon gets a second loopback listener for this machine's sessions.
    ## daemon.json publishes it, and only it takes the local token; the fixed host port the
    ## reverse proxy forwards (and the unix socket) take host tokens alone.
    published = listener
    if host is not None:
        published = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        published.bind(("127.0.0.1", 0))
        published.listen(64)
        sockets.append(published)
    gate = Gate(
        manager,
        token,
        grants=_host_grants(home) if host is not None else None,
        local_port=published.getsockname()[1] if host is not None else None,
    )
    server = uvicorn.Server(uvicorn.Config(gate, log_level="warning", lifespan="off"))
    _write_info(directory, published.getsockname()[1], token)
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
        await server.serve(sockets=sockets)
        tg.cancel_scope.cancel()


## @brief How a `--host` daemon listens (clew#71 part C).
## @version 1
@dataclass(frozen=True)
class HostMode:
    """LOOPBACK ONLY, ALWAYS: the reverse proxy is the public listener and terminates TLS (owner
    Q/A 2026-11-30). `port` is fixed so the proxy's upstream is stable; `unix` is an optional socket
    beside it, for a proxy on the same machine.

    @brief Host listening options.
    """

    port: int
    unix: str | None = None


## @brief The host-token lookup a host daemon's gate uses.
## @param home The clew state root.
## @return token -> Grant or None.
## @version 1
## @utility
def _host_grants(home: Path | None) -> Any:
    """READ PER REQUEST, so `clew host token add/revoke` takes effect without a restart.

    @brief Host-token lookup.
    @return Callable.
    """
    from ..hosttokens import grant_for

    return lambda token: grant_for(token, home)


## @brief Bind the host daemon's unix socket, 0660, replacing a stale one.
## @param path The socket path.
## @return The listening socket.
## v2: bound under a 0117 umask (2.9, #93 H9 d)
## @version 2
## @utility
def _unix_listener(path: str) -> socket.socket:
    """GROUP-READABLE, NOT WORLD: the reverse proxy runs as its own user, in the socket's group.

    @brief Unix listener.
    @return Socket.
    """
    Path(path).unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ## 2.9 (#93 H9 d): CREATED 0660 under a 0117 umask, not chmod-ed after bind, so the socket
    ## never exists at a wider mode. The chmod stays as belt and braces.
    previous = os.umask(0o117)
    try:
        listener.bind(path)
    finally:
        os.umask(previous)
    os.chmod(path, 0o660)
    listener.listen(64)
    return listener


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
