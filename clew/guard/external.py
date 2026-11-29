# SPDX-License-Identifier: MIT
"""Why a changed function nothing in the repository calls has no caller (clew#80, 2.4).

docs/proposals/80-external-entry-reasons.md (owner-approved 2026-11-29). On entropic, 9 of the 52
unmapped `include/` functions were `entropic_inference_*`. They are declared inside the
`extern "C" {` block of `include/entropic/interfaces/i_inference_backend.h`, the C ABI a backend
PLUGIN implements outside the repository, and the tree holds no definition and no caller.
"no @req caller within 3 calls" read exactly like a missed edge.

Two reasons, and only for a function with NO caller at all. One whose callers merely carry no
`@req` keeps "no @req caller":
- `declared here, defined outside the repository`: no index row of the function has a body.
- `public entry point, called from outside the repository`: defined, and declared inside an
  `extern "C"` span or in a file the repository declares public (`wiki.api` globs). The owner
  ruled that `extern "C"` alone counts: C linkage exists to be called across a boundary.

The rows STAY unmapped: this explains them, it does not cover them.

`extern "C"` SPANS ARE FOUND BY COUNTING BRACES, not by the syntax tree. The usual header idiom
puts `extern "C" {` and its `}` in two separate `#ifdef __cplusplus` blocks, which tree-sitter
cannot read as one linkage block. Brace counting from the opener over the raw text spans it,
and a single-line `extern "C" T f();` counts as a span of its own line.

@brief Reasons for exported functions with no caller in the repository.
@version 1
"""

from __future__ import annotations

import fnmatch
import re

DECLARED_ELSEWHERE = "declared here, defined outside the repository"
PUBLIC_ENTRY = "public entry point, called from outside the repository"
_OPENER = re.compile(r'extern\s+"C"\s*\{')
_SINGLE = re.compile(r'extern\s+"C"(?!\s*\{)')


## @brief The 1-based line spans `extern "C"` covers in a file's text.
## @param text The file's text.
## @return Inclusive (first, last) spans, in file order.
## @version 1
## @utility
def extern_c_spans(text: str) -> list[tuple[int, int]]:
    """A block runs from its opener to the brace that closes it (to the end of the file when
    none does). A single declaration spans its own line. Braces inside comments or literals are
    not special-cased: headers declaring a C ABI rarely carry any, and the measurement on
    entropic is checked against its source.

    @brief extern "C" spans.
    @return Spans.
    """
    lines = text.splitlines()
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if _OPENER.search(line):
            end = _block_end(lines, index, line[_OPENER.search(line).end() :])
            spans.append((index + 1, end + 1))
            index = end + 1
            continue
        if _SINGLE.search(line):
            spans.append((index + 1, index + 1))
        index += 1
    return spans


## @brief The 0-based line where a block opened on `start` closes.
## @param lines The file's lines.
## @param start The opener's line.
## @param rest The opener line's text after its `{`.
## @return The closing line, or the last line when the block never closes.
## @version 1
## @utility
def _block_end(lines: list[str], start: int, rest: str) -> int:
    """@brief Brace count from depth 1. @return Line."""
    depth = 1 + rest.count("{") - rest.count("}")
    index = start
    while depth > 0 and index + 1 < len(lines):
        index += 1
        code = lines[index]
        if code.lstrip().startswith("#"):
            continue
        depth += code.count("{") - code.count("}")
    return index


## @brief The reason a function with no caller has none, when it is one of the two above.
## @param has_body Whether any index row of the function has a body.
## @param declared_in The file its declaration is in (repo-relative), and that file's text.
## @param line The declaration's line.
## @param api_globs The repository's declared public-API globs.
## @param public Whether the declaration is public (a private method is never an entry point).
## @return DECLARED_ELSEWHERE, PUBLIC_ENTRY, or None.
## @version 1
## @req REQ-DDB-GUARD-010
def external_reason(
    has_body: bool,
    declared_in: tuple[str, str],
    line: int,
    api_globs: tuple[str, ...],
    public: bool = True,
) -> str | None:
    """@brief Pick the reason. @return Reason or None."""
    if not has_body:
        return DECLARED_ELSEWHERE
    if not public:
        return None
    path, text = declared_in
    if any(fnmatch.fnmatch(path, g) for g in api_globs):
        return PUBLIC_ENTRY
    if line > 0 and any(a <= line <= b for a, b in extern_c_spans(text)):
        return PUBLIC_ENTRY
    return None
