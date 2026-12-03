# SPDX-License-Identifier: MIT
"""A Kconfig parse never changes the rest of the process's environment (2.9, clew#93 X9).

`parse_environment` replaced the WHOLE of `os.environ` for the duration of a parse, so any other
thread of the shared daemon starting a subprocess in that window got the parse's minimal
environment (no PATH beyond the inherited few, no HOME of its own choosing, `srctree` set).
kconfiglib now sees the minimal environment through its own module globals, and the process's
`os.environ` is untouched.

@brief Tests for Kconfig environment isolation.
@version 1
"""

from __future__ import annotations

import os
from pathlib import Path


def test_the_process_environment_is_untouched_while_kconfiglib_sees_the_minimal_one(
    tmp_path: Path, monkeypatch
) -> None:  # noqa: ANN001
    """@brief Inside the parse: os.environ keeps its variables, kconfiglib's view does not, and
    kconfiglib sees `srctree`; afterwards kconfiglib's globals are restored.
    """
    import kconfiglib

    from clew.kconfig_env import parse_environment

    monkeypatch.setenv("CLEW_TEST_SENTINEL", "kept")
    real_os, real_expand = kconfiglib.os, kconfiglib.expandvars
    with parse_environment(tmp_path):
        assert os.environ.get("CLEW_TEST_SENTINEL") == "kept"
        assert kconfiglib.os.getenv("CLEW_TEST_SENTINEL") is None
        assert "CLEW_TEST_SENTINEL" not in kconfiglib.os.environ
        assert kconfiglib.os.getenv("srctree") == str(tmp_path)
        assert (
            kconfiglib.expandvars("$CLEW_TEST_SENTINEL/$srctree")
            == f"$CLEW_TEST_SENTINEL/{tmp_path}"
        )
        assert kconfiglib.os.path is os.path
    assert kconfiglib.os is real_os and kconfiglib.expandvars is real_expand
