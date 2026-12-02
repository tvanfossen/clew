# SPDX-License-Identifier: MIT
"""Merge CI's JUnit shards into the one file the wiki reads (clew#94).

    merge_junit.py OUT SHARD [SHARD ...]

CI runs the unit tier and each integration area in its own job (docs/proposals/94-ci-by-area.md).
`.clew.yaml` `tests.junit` names `build/junit.xml`, the gate's single file, so the wiki job merges
the shards back into it. Every testcase is kept once; the totals are recomputed from the cases. A
shard that is missing FAILS the merge: a wiki built from fewer shards would present a partial run
as the whole one.

@brief Merge JUnit shards.
@version 1
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


##
# @brief Merge the shards into one `<testsuites>` file.
# @param out The merged file.
# @param shards The shard files.
# @return Exit status: 0 merged, 1 a shard missing or unreadable.
# @version 1
def merge(out: Path, shards: list[Path]) -> int:
    """@brief Merge. @return Status."""
    suite = ET.Element("testsuite", name="pytest")
    for shard in shards:
        try:
            root = ET.parse(shard).getroot()
        except (OSError, ET.ParseError) as exc:
            sys.stderr.write(f"merge_junit: cannot read {shard}: {exc}\n")
            return 1
        for case in root.iter("testcase"):
            suite.append(case)
    cases = list(suite.iter("testcase"))
    counts = {
        "tests": len(cases),
        "failures": sum(c.find("failure") is not None for c in cases),
        "errors": sum(c.find("error") is not None for c in cases),
        "skipped": sum(c.find("skipped") is not None for c in cases),
    }
    total = sum(float(c.get("time", 0) or 0) for c in cases)
    for key, value in counts.items():
        suite.set(key, str(value))
    suite.set("time", f"{total:.3f}")
    top = ET.Element("testsuites", {k: str(v) for k, v in counts.items()}, time=f"{total:.3f}")
    top.append(suite)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(top).write(out, encoding="utf-8", xml_declaration=True)
    print(f"merge_junit: {counts['tests']} cases from {len(shards)} shard(s) -> {out}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("usage: merge_junit.py OUT SHARD [SHARD ...]")
    sys.exit(merge(Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]))
