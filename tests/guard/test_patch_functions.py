"""The C functions a patch adds, removes and modifies, from the patch alone (clew#69 item 4, 2.8).

docs/proposals/69-guard-profiles.md (owner Q/A 2026-12-02: reported, not gated). A patch series is
the unit of work in a kernel carry repository, and the tree it applies to is often not checked out.
The hunks hold enough to say which functions the patch defines, removes or changes, read with the
gate's own C parser on each side of each hunk.

@brief Tests for patch_functions and its impact.json key.
@version 1
"""

from __future__ import annotations

import json
from pathlib import Path

PATCH = """From 1 Mon Sep 17 00:00:00 2001
Subject: [PATCH] drivers: rework
---
diff --git a/drivers/x.c b/drivers/x.c
--- a/drivers/x.c
+++ b/drivers/x.c
@@ -1,12 +1,13 @@
 #include <linux/x.h>

-static int bar(int v)
-{
-	return v;
-}
-
 static int baz(int v)
 {
-	return v + 1;
+	return v + 2;
 }
+
+static int foo(int v)
+{
+	return v * 2;
+}
diff --git a/README b/README
--- a/README
+++ b/README
@@ -1 +1 @@
-old
+new
"""


def test_a_patch_reports_added_removed_and_modified_functions() -> None:
    """@brief foo added, bar removed, baz modified, all in drivers/x.c; the README hunk names none."""
    from clew.guard.patchfuncs import patch_functions

    assert patch_functions(PATCH) == [
        {"file": "drivers/x.c", "added": ["foo"], "removed": ["bar"], "modified": ["baz"]}
    ]


def test_a_patch_touching_no_c_function_reports_nothing() -> None:
    """@brief Only the README hunk: an empty list, not a row of empty lists."""
    from clew.guard.patchfuncs import patch_functions

    readme = PATCH[PATCH.index("diff --git a/README") :]
    assert patch_functions(readme) == []


def test_impact_json_carries_patch_functions_for_a_changed_patch_file(
    tmp_path: Path, monkeypatch
) -> None:  # noqa: ANN001
    """@brief `clew guard impact` with a changed `.patch` file lists `patch_functions` (additive; the
    schema_version is unchanged).
    """
    from clew.guard.impact import IMPACT_SCHEMA_VERSION, ImpactExtras, format_json

    extras = ImpactExtras(
        patch_functions=[
            {
                "patch": "patches/0001.patch",
                "file": "drivers/x.c",
                "added": ["foo"],
                "removed": [],
                "modified": [],
            }
        ]
    )
    data = json.loads(format_json([], extras))
    assert data["schema_version"] == IMPACT_SCHEMA_VERSION
    assert data["patch_functions"][0]["added"] == ["foo"]
