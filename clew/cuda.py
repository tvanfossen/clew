# SPDX-License-Identifier: MIT
"""CUDA source read as C++: the launch syntax and qualifiers blanked before the parse (clew#81).

2.4, owner-approved 2026-11-29 (docs/proposals/81-cpp-dialect-suffixes.md). CUDA is C++ plus a
kernel-launch configuration (`kernel<<<grid, block>>>(args)`) and function and variable
qualifiers (`__global__`, `__device__`, ...), none of which the C++ grammar knows. Measured on
ggml-cuda's 76 top-level `.cu` files (entropic's vendored llama.cpp): parsed as written, 70 files
had errors (845 error nodes); with the launches and qualifiers masked, 26 (247, the rest
ordinary macro noise).

EQUAL-LENGTH SPACES, never deletion. Every byte offset and every newline stays where it was, so
every layer's line attribution holds, and `kernel<<<g, b>>>(args)` reads as the call
`kernel(args)`, which it is. The qualifiers are not recorded: a `__global__` kernel is an
ordinary function to clew.

ONE helper for the index's parse (`harvest._ast_parse_one_file`) and the gate's
(`guard.config.parse_content_for_file`), so both see the same text and find the same functions.

@brief CUDA masking for the C++ grammar.
@version 1
"""

from __future__ import annotations

import re

## The suffixes masked. Only these: a `.cpp` holding the same text is parsed as written.
CUDA_SUFFIXES = (".cu", ".cuh")
_LAUNCH = r"<<<.*?>>>"
_QUALIFIERS = (
    r"\b(?:__global__|__device__|__host__|__forceinline__|__noinline__|__shared__|__constant__"
    r"|__managed__|__restrict__|__launch_bounds__\s*\([^)]*\))"
)
_PATTERNS = (re.compile(_LAUNCH.encode(), re.S), re.compile(_QUALIFIERS.encode()))


## @brief Whether a path is CUDA source.
## @param path Any path.
## @return True for `.cu` / `.cuh`.
## @version 1
## @utility
def is_cuda(path: str) -> bool:
    """@brief Suffix test. @return Bool."""
    return path.lower().endswith(CUDA_SUFFIXES)


## @brief CUDA source with its launches and qualifiers blanked, at the same length.
## @param source The file's bytes.
## @return The masked bytes.
## @version 1
## @req REQ-DDB-PIPE-003
def mask_cuda(source: bytes) -> bytes:
    """@brief Mask bytes. @return Bytes."""
    for pattern in _PATTERNS:
        source = pattern.sub(lambda m: re.sub(rb"[^\n]", b" ", m.group(0)), source)
    return source


## @brief CUDA text with its launches and qualifiers blanked, at the same length.
## @param text The file's text.
## @return The masked text.
## @version 1
## @req REQ-DDB-GUARD-018
def mask_cuda_text(text: str) -> str:
    """THROUGH THE BYTES, so there is one masking rule. Every newline survives either way, which
    is what the gate's line numbers need.

    @brief Mask text (the gate reads str).
    @return Str.
    """
    return mask_cuda(text.encode("utf-8")).decode("utf-8", errors="replace")
