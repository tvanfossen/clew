"""Per-path guard profiles and the kernel-doc profile (clew#69 items 1-2, 2.8).

docs/proposals/69-guard-profiles.md (owner Q/A 2026-12-02). `guard.validate.paths` maps globs to a
profile (`doxygen` the default, `kernel-doc`, `patch`, `none`); the first matching glob wins. `none`
is not checked and is counted and named in the skip report. Under `kernel-doc` a C function needs a
kernel-doc block naming it, with a description, every parameter documented and none extra, and a
`Return:` section when it returns a value. `@version` and `@req` are not required.

@brief Tests for per-path profiles and kernel-doc checking.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import pytest

GOOD = """/**
 * add() - add two numbers
 * @a: the first
 * @b: the second
 *
 * Return: the sum
 */
int add(int a, int b) { return a + b; }

/**
 * reset() - clear the state
 * @dev: the device
 */
void reset(struct dev *dev) { (void)dev; }
"""


def _check(
    tmp_path: Path, source: str, paths: str = '"drivers/**": kernel-doc'
) -> tuple[list[str], list[str]]:
    """@brief Validate drivers/x.c under a config. @return (violation messages, skip reasons)."""
    from clew.guard.config import load_config
    from clew.guard.main import validate_file

    (tmp_path / "drivers").mkdir(exist_ok=True)
    target = tmp_path / "drivers" / "x.c"
    target.write_text(source)
    cfg = tmp_path / ".clew.yaml"
    cfg.write_text(f"guard:\n  validate:\n    paths: {{{paths}}}\n")
    import os

    here = os.getcwd()
    os.chdir(tmp_path)
    try:
        skipped: list[str] = []
        out = validate_file("drivers/x.c", load_config(cfg), no_git=True, skipped=skipped)
    finally:
        os.chdir(here)
    return [v.message for v in out], skipped


def test_the_first_matching_glob_wins_and_unmatched_is_doxygen() -> None:
    """@brief Order is the declaration's; a file no glob names keeps the default."""
    from clew.guard.checks import profile_for

    paths = {"drivers/legacy/**": "none", "drivers/**": "kernel-doc"}
    assert profile_for("drivers/legacy/a.c", paths) == "none"
    assert profile_for("drivers/b.c", paths) == "kernel-doc"
    assert profile_for("scripts/c.py", paths) == "doxygen"


def test_none_is_not_checked_but_is_named_in_the_skip_report(tmp_path: Path) -> None:
    """@brief An undocumented file under `none`: no violation, and the skip report says why."""
    messages, skipped = _check(tmp_path, "int a(void) { return 0; }\n", '"drivers/**": none')
    assert messages == [] and any("profile none" in s for s in skipped)


def test_a_good_kernel_doc_file_passes_without_version_or_req(tmp_path: Path) -> None:
    """@brief Both functions documented in kernel-doc, no @brief/@version/@req anywhere: clean."""
    assert _check(tmp_path, GOOD)[0] == []


@pytest.mark.parametrize(
    "broken,word",
    [
        (GOOD.replace(" * add() - add two numbers\n", " * add()\n"), "description"),
        (GOOD.replace(" * @b: the second\n", ""), "b"),
        (
            GOOD.replace(
                " * @dev: the device\n", " * @dev: the device\n * @ghost: not a parameter\n"
            ),
            "ghost",
        ),
        (GOOD.replace(" *\n * Return: the sum\n", ""), "Return"),
        (
            GOOD.replace(
                "/**\n * add() - add two numbers\n * @a: the first\n * @b: the second\n *\n * Return: the sum\n */\n",
                "",
            ),
            "kernel-doc",
        ),
    ],
)
def test_each_kernel_doc_rule_is_named_when_broken(tmp_path: Path, broken: str, word: str) -> None:
    """@brief No description; an undocumented parameter; an extra `@arg:`; no `Return:` on a non-void
    function; no block at all: each is one violation naming what is wrong.
    """
    messages = _check(tmp_path, broken)[0]
    assert len(messages) == 1 and word in messages[0], messages


def test_a_void_function_needs_no_return_section(tmp_path: Path) -> None:
    """@brief `reset` returns void and has no `Return:`; it passes (the GOOD file already shows it)."""
    assert not any("reset" in m for m in _check(tmp_path, GOOD)[0])


def test_an_unknown_profile_is_refused_by_name(tmp_path: Path) -> None:
    """@brief `paths: {x: kerneldoc}` (a typo) is a config error naming the known profiles."""
    from clew.guard.config import load_config

    cfg = tmp_path / ".clew.yaml"
    cfg.write_text('guard:\n  validate:\n    paths: {"x/**": kerneldoc}\n')
    with pytest.raises(Exception, match="kernel-doc"):
        load_config(cfg)


PATCH = """From 1234 Mon Sep 17 00:00:00 2001
From: A Dev <a@example.com>
Subject: [PATCH] drivers: fix the thing
Upstream-Status: Pending
Tracking-Id: REQ-DRV-001
Remove-When: merged upstream
---
 drivers/x.c | 2 +-
diff --git a/drivers/x.c b/drivers/x.c
+Tracking-Id: REQ-NOPE-999
"""
PATCHES = (
    '    patches:\n      fields: {Upstream-Status: "^(Pending|Submitted|Accepted)$", '
    'Tracking-Id: "^REQ-[A-Z]+-[0-9]+$", Remove-When: ".+"}\n      catalog_field: Tracking-Id\n'
)


def _patch(tmp_path: Path, text: str, catalog: str = "- id: REQ-DRV-001\n  name: d\n") -> list[str]:
    """@brief Validate patches/0001.patch under the patch profile. @return Violation messages."""
    import os

    from clew.guard.config import load_config
    from clew.guard.main import _validate_files

    (tmp_path / "patches").mkdir(exist_ok=True)
    (tmp_path / "patches" / "0001.patch").write_text(text)
    (tmp_path / "requirements.yaml").write_text(catalog)
    cfg = tmp_path / ".clew.yaml"
    cfg.write_text(
        "requirements:\n  file: requirements.yaml\nguard:\n  validate:\n"
        '    paths: {"patches/*.patch": patch}\n' + PATCHES
    )
    here = os.getcwd()
    os.chdir(tmp_path)
    try:
        return [
            v.message
            for v in _validate_files(["patches/0001.patch"], load_config(cfg), no_git=True)
        ]
    finally:
        os.chdir(here)


def test_a_patch_whose_header_carries_every_field_passes(tmp_path: Path) -> None:
    """@brief All three fields present and matching, the tracking id in the catalog: clean."""
    assert _patch(tmp_path, PATCH) == []


@pytest.mark.parametrize(
    "broken,word",
    [
        (PATCH.replace("Remove-When: merged upstream\n", ""), "Remove-When"),
        (PATCH.replace("Upstream-Status: Pending", "Upstream-Status: Someday"), "Upstream-Status"),
        (PATCH.replace("Tracking-Id: REQ-DRV-001", "Tracking-Id: REQ-DRV-002"), "REQ-DRV-002"),
    ],
)
def test_each_patch_header_rule_is_named_when_broken(
    tmp_path: Path, broken: str, word: str
) -> None:
    """@brief A missing field, a value its regex refuses, a tracking id naming no requirement: each one
    violation naming the patch's field.
    """
    messages = _patch(tmp_path, broken)
    assert len(messages) == 1 and word in messages[0], messages


def test_the_header_ends_at_the_first_separator(tmp_path: Path) -> None:
    """@brief A field only in the diff body (after `---`) does not count: removing the header's
    Tracking-Id fails even though `+Tracking-Id:` appears in a hunk.
    """
    messages = _patch(tmp_path, PATCH.replace("Tracking-Id: REQ-DRV-001\n", ""))
    assert len(messages) == 1 and "Tracking-Id" in messages[0]
