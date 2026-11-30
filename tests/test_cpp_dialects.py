# SPDX-License-Identifier: MIT
"""`.tcc`, `.ino`, `.cu` and `.cuh` are C++ (clew#81, 2.4, owner-approved 2026-11-29).

Before this they reached neither doxygen (not in its default FILE_PATTERNS) nor any AST layer. CUDA
is masked before the parse: on ggml-cuda's 76 `.cu` files the C++ grammar errored in 70 files (845
error nodes); with every `<<<grid, block>>>` and CUDA qualifier replaced by equal-length spaces,
26 files (247 nodes, the rest macro noise). docs/proposals/81-cpp-dialect-suffixes.md.

@brief Tests for the C++ dialect suffixes and CUDA masking.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import pytest

from clew.call_edges import _ast_harvest_calls
from clew.harvest import _ast_parse_one_file, _ts_language_for

KERNEL = """#include <cuda_runtime.h>

__global__ void __launch_bounds__(256) scale(float * __restrict__ x, int n) {
    __shared__ float tile[256];
    x[threadIdx.x] *= 2.0f;
}

static __device__ __forceinline__ float twice(float v) { return v * 2.0f; }

void launch(float *x, int n) {
    scale<<<(n + 255) / 256, 256, 0, stream>>>(x, n);
}
"""


@pytest.mark.parametrize("suffix", [".tcc", ".ino", ".cu", ".cuh"])
def test_each_dialect_routes_to_the_cpp_grammar(suffix: str) -> None:
    """@brief The same grammar module as a `.cpp`."""
    ## By name: the router returns a fresh handle object per call, so identity never holds.
    assert _ts_language_for(f"x{suffix}").__name__ == _ts_language_for("x.cpp").__name__


def _errors(root) -> int:
    """@brief ERROR and MISSING nodes. @return Count."""
    count, stack = 0, [root]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        count += node.type == "ERROR" or node.is_missing
    return count


def test_a_cuda_file_parses_cleanly_and_its_launch_is_a_call(tmp_path: Path) -> None:
    """@brief Masked: no parse errors, `scale<<<...>>>(x, n)` harvested as a call to `scale` on
    its own line (11), and the bytes keep their length and every newline.
    """
    path = tmp_path / "k.cu"
    path.write_text(KERNEL, encoding="utf-8")
    tree, src = _ast_parse_one_file("k.cu", path, {})
    assert _errors(tree.root_node) == 0
    assert len(src) == len(KERNEL.encode()) and src.count(b"\n") == KERNEL.count("\n")
    calls = {(s[0], s[1]) for s in _ast_harvest_calls(tree, src)}
    assert ("scale", 11) in calls, calls


def test_a_cpp_file_is_never_masked(tmp_path: Path) -> None:
    """@brief Only `.cu` / `.cuh`: a `.cpp` holding the same text is parsed as written."""
    path = tmp_path / "k.cpp"
    path.write_text(KERNEL, encoding="utf-8")
    _, src = _ast_parse_one_file("k.cpp", path, {})
    assert src == KERNEL.encode()


def test_the_gate_parses_a_cuda_file_with_the_same_masking() -> None:
    """@brief The gate's parser sees the masked text too, so both find the same functions."""
    from clew.guard.config import VALIDATE_DEFAULTS, parse_content_for_file

    names = {
        f.name
        for f in parse_content_for_file("k.cu", KERNEL, {"validate": VALIDATE_DEFAULTS}) or []
    }
    assert {"scale", "twice", "launch"} <= names, names


def test_doxygen_reads_the_dialects_as_cpp() -> None:
    """@brief The forced flags add the four patterns and map them to C++, keeping a repository's
    own mappings (`+=`).
    """
    from clew.doxygen import _DOXYFILE_FORCED_FLAGS, DOXYGEN_DEFAULT_FILE_PATTERNS

    assert {"*.tcc", "*.ino", "*.cu", "*.cuh"} <= set(DOXYGEN_DEFAULT_FILE_PATTERNS)
    assert "EXTENSION_MAPPING += tcc=C++ ino=C++ cu=C++ cuh=C++" in _DOXYFILE_FORCED_FLAGS
