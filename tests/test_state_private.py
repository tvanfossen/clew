# SPDX-License-Identifier: MIT
"""The state root is private to its user (2.9, clew#93 I5/H7).

The state root (every index, host clone, comment store and metrics database) was created with
the default umask: 0775 on the machine the #93 pass ran on, `clew.db` 0644. Another local user
could read every index, which on a shared host bypasses the per-repository grants entirely. The
root is now created 0700, so nothing under it is reachable whatever each file's own mode. A
pre-existing default root that is wider is narrowed and said; an explicitly chosen
`CLEW_STATE_HOME` that is wider is only warned about.

@brief Tests for a private state root.
@version 1
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest


def _mode(path: Path) -> int:
    """@brief Permission bits. @return Mode."""
    return stat.S_IMODE(path.stat().st_mode)


def test_a_new_state_root_is_created_private(tmp_path: Path) -> None:
    """@brief A registry over a root that does not exist yet creates it 0700."""
    from clew.mcp_server.state import TargetRegistry

    home = tmp_path / "state"
    TargetRegistry(home)
    assert _mode(home) == 0o700


def test_a_wider_default_root_is_narrowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:  # noqa: ANN001
    """@brief The default location (clew's own) at 0775 becomes 0700, with a warning."""
    from clew.mcp_server.state import TargetRegistry

    monkeypatch.delenv("CLEW_STATE_HOME", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    home = tmp_path / "xdg" / "clew"
    home.mkdir(parents=True)
    home.chmod(0o775)
    with caplog.at_level("WARNING"):
        TargetRegistry()
    assert _mode(home) == 0o700
    assert "0o775" in caplog.text or "775" in caplog.text


def test_a_wider_chosen_root_is_warned_not_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:  # noqa: ANN001
    """@brief An explicit CLEW_STATE_HOME at 0755 is left as chosen, and the reader is told."""
    from clew.mcp_server.state import TargetRegistry

    home = tmp_path / "chosen"
    home.mkdir()
    home.chmod(0o755)
    monkeypatch.setenv("CLEW_STATE_HOME", str(home))
    with caplog.at_level("WARNING"):
        TargetRegistry()
    assert _mode(home) == 0o755
    assert "readable by other users" in caplog.text
