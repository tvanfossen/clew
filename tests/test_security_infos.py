# SPDX-License-Identifier: MIT
"""Three info-level #93 findings, each a small hardening (2.9).

- X9: `protocol.ext.allow=` (empty) is an INVALID value; git refused `ext::` only by exiting on
  the config error. It is disarmed as `never`.
- I8: `_discard` let a registry row naming the state root ITSELF (`db_path: <home>/clew.db`)
  through to `rmtree(home)`, the exact case its comment says it guards against.
- I8: the hub's token compare raised TypeError on a non-ASCII `?t=` or cookie.

@brief Tests for three info-level hardenings.
@version 1
"""

from __future__ import annotations

import urllib.error
import urllib.request
from pathlib import Path


def test_ext_transport_is_disarmed_as_never() -> None:
    """@brief Every git argv names `protocol.ext.allow=never`, never the invalid empty value."""
    from clew.gitenv import git_argv

    argv = git_argv("status")
    assert "protocol.ext.allow=never" in argv and "protocol.ext.allow=" not in argv


def test_a_row_naming_the_state_root_itself_does_not_delete_it(tmp_path: Path) -> None:
    """@brief Dropping a tampered record whose db_path sits directly in the state root leaves the
    root and its other contents in place.
    """
    from clew.mcp_server.state import TargetRegistry

    home = tmp_path / "state"
    registry = TargetRegistry(home)
    (home / "keep.txt").write_text("keep")
    registry.save(
        {"evil": {"repo_path": "/nowhere", "slug": "evil", "db_path": str(home / "clew.db")}}
    )
    registry.drop("/nowhere")
    assert (home / "keep.txt").exists()


def test_a_non_ascii_token_is_refused_not_crashed(tmp_path: Path) -> None:
    """@brief `?t=é` gets an ordinary refusal, never an exception in the handler."""
    from clew.mcp_server.wikihub import WikiHub

    home = tmp_path / "state"
    hub = WikiHub(home, builder=lambda t, out: out)
    hub.start()
    try:
        url = f"http://127.0.0.1:{hub.port}/?t=%C3%A9"
        try:
            with urllib.request.urlopen(url, timeout=10) as reply:
                status = reply.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except (ConnectionError, urllib.error.URLError):
            status = -1
        assert status == 403
    finally:
        hub.stop()


def test_a_database_under_a_path_with_uri_characters_opens_read_only(tmp_path: Path) -> None:
    """#93 I8 (2.9): `f"file:{path}?mode=ro"` let `?`, `#` or `%` in a path change the parsed
    URI; `ro_uri` quotes the path.

    @brief A `?#%` path opens through ro_uri and not through the old spelling.
    """
    import sqlite3

    import pytest

    from clew._common import ro_uri

    folder = tmp_path / "a?b#c%d"
    folder.mkdir()
    db = folder / "clew.db"
    sqlite3.connect(db).execute("CREATE TABLE t (x)").connection.commit()
    conn = sqlite3.connect(ro_uri(db), uri=True)
    assert conn.execute("SELECT count(*) FROM t").fetchone() == (0,)
    conn.close()
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(f"file:{db}?mode=ro", uri=True).execute("SELECT count(*) FROM t")


def test_every_git_argv_subprocess_passes_the_git_environment() -> None:
    """#93 X9 (2.9): `git_argv` disarms the tree's config, and `git_env` drops the overrides a hook
    EXPORTS (GIT_DIR above all). `requirements.git_text` and three wiki build calls passed no
    `env=`, so an inherited GIT_DIR repointed them. Every `subprocess` call whose argv is
    `git_argv(...)` now passes `env=`.

    @brief No git_argv subprocess without env=.
    """
    import ast

    package = Path(__file__).resolve().parents[1] / "clew"
    missing = []
    for path in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            first = node.args[0]
            if (
                isinstance(first, ast.Call)
                and isinstance(first.func, ast.Name)
                and first.func.id in ("git_argv", "git_network_argv")
                and not any(k.arg == "env" for k in node.keywords)
            ):
                missing.append(f"{path.relative_to(package.parent)}:{node.lineno}")
    assert missing == [], missing
