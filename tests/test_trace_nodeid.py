# SPDX-License-Identifier: MIT
"""A traced test's node id is a test, never a pytest option (2.9, clew#93 I2).

The wiki hub's trace endpoint handed its `test=` value to pytest as a positional argument with no
`--`. `--basetemp=<dir>` made pytest delete that directory, and any other option (`-p`, `-c`,
`-o`, `--rootdir`) could be injected the same way. The #93 pass reproduced the deletion.

@brief Tests for node id validation in trace_test.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import pytest


def _repo(tmp_path: Path) -> Path:
    """@brief A repository with one test. @return Its root."""
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    return root


@pytest.mark.parametrize(
    "nodeid",
    [
        "--basetemp={victim}",
        "-p",
        "-ofoo=bar",
        "../outside.py::test_x",
        "/etc/hostname::test_x",
        "tests/missing.py::test_x",
        "",
    ],
)
def test_a_node_id_that_is_not_a_test_in_the_repository_is_refused(
    tmp_path: Path, nodeid: str
) -> None:
    """@brief An option, a path outside the repository, a file that does not exist, and an empty
    id are each refused before any subprocess runs, and the victim directory survives.
    """
    from clew.wiki.tracerun import trace_test

    root = _repo(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")
    with pytest.raises(ValueError):
        trace_test(root, nodeid.format(victim=victim))
    assert (victim / "keep.txt").exists()


def test_a_valid_node_id_is_accepted(tmp_path: Path) -> None:
    """@brief `tests/test_a.py::test_a` passes validation and runs."""
    from clew.wiki.tracerun import trace_test

    root = _repo(tmp_path)
    run = trace_test(root, "tests/test_a.py::test_a")
    assert run["passed"] is True
