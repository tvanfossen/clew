# SPDX-License-Identifier: MIT
"""A `##` block between a decorator and its `def` documents that function (2.3).

FOUND MEASURING the doxygen 1.9.8 gap: clew's own tests write `@pytest.mark.anyio` then
`## @req REQ-…` then `async def test_…`, and doxygen reads that block; the gate's parser looked
only ABOVE the decorators, so `tests/test_mcp_server.py` read as 0 tagged functions of 122, and
impact and coverage missed every such test.

@brief Tests the decorated-Python doc block placement.
@version 1
"""

from __future__ import annotations

from pathlib import Path

SRC = '''"""@brief M."""
import pytest


@pytest.mark.anyio
## @brief After the decorator.
## @req REQ-A-002
async def after():
    """@brief After."""


## @brief Above the decorator.
## @req REQ-A-003
@pytest.mark.anyio
async def above():
    """@brief Above."""
'''


def test_a_block_after_the_decorator_and_one_above_it_both_document_the_function(
    tmp_path: Path,
) -> None:
    """@brief Both placements carry their tags."""
    from clew.guard.config import load_config, parse_source_file

    path = tmp_path / "m.py"
    path.write_text(SRC)
    funcs = {f.name: f for f in parse_source_file(str(path), load_config(tmp_path / "x.yaml"))}
    assert funcs["after"].doxygen.tags.get("req") == ["REQ-A-002"]
    assert funcs["above"].doxygen.tags.get("req") == ["REQ-A-003"]
