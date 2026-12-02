# SPDX-License-Identifier: MIT
"""Export the catalog to an issue tracker, as a sync target (clew#68 item 4, 2.7).

docs/proposals/68-tracker-export.md (owner Q/A 2026-12-01, approved as drafted). One direction,
catalog to tracker:
- one marked item per requirement;
- edits in the tracker are overwritten (and say so);
- a removed requirement's item is closed with a note, never deleted;
- a dry run by default.

Tested against a fake tracker: nothing here reaches a network.

@brief Tests for the tracker export.
@version 1
"""

from __future__ import annotations

from pathlib import Path

from clew.tracker import Existing, Item, Tracker, catalog_items, marker_of


class FakeTracker(Tracker):
    """@brief An in-memory tracker recording every call."""

    def __init__(self, items: list[Existing] | None = None) -> None:
        self.items = {e.number: e for e in items or []}
        self.calls: list[tuple[str, str]] = []

    def list_items(self) -> list[Existing]:
        return [e for e in self.items.values() if marker_of(e.body)]

    def create(self, item: Item) -> None:
        number = str(len(self.items) + 100)
        self.items[number] = Existing(number, item.req_id, item.title, item.body, True)
        self.calls.append(("create", item.req_id))

    def update(self, existing: Existing, item: Item) -> None:
        self.items[existing.number] = Existing(
            existing.number, item.req_id, item.title, item.body, True
        )
        self.calls.append(("update", item.req_id))

    def close(self, existing: Existing, note: str) -> None:
        e = self.items[existing.number]
        self.items[existing.number] = Existing(e.number, e.req_id, e.title, e.body, False)
        self.calls.append(("close", existing.req_id))


def _items() -> list[Item]:
    """@brief Three catalog items. @return Items."""
    from clew.tracker import _body

    return [
        Item(r, f"{r} title {r}", _body(r, "", "", [], [])) for r in ("REQ-A", "REQ-B", "REQ-C")
    ]


def test_a_first_export_creates_one_marked_item_per_requirement() -> None:
    """@brief Empty tracker: three creates; every body carries its marker and the overwrite notice."""
    tracker = FakeTracker()
    plan = tracker.plan(_items())
    assert (
        [i.req_id for i in plan.create] == ["REQ-A", "REQ-B", "REQ-C"]
        and not plan.update
        and not plan.close
    )
    tracker.apply(plan)
    assert {marker_of(e.body) for e in tracker.items.values()} == {"REQ-A", "REQ-B", "REQ-C"}
    assert all("overwritten" in e.body for e in tracker.items.values())


def test_a_second_export_of_an_unchanged_catalog_does_nothing() -> None:
    """@brief Idempotent: the plan is empty."""
    tracker = FakeTracker()
    tracker.apply(tracker.plan(_items()))
    plan = tracker.plan(_items())
    assert not plan.create and not plan.update and not plan.close


def test_an_item_edited_in_the_tracker_is_restored_and_a_closed_one_reopened() -> None:
    """@brief A body edited in the tracker, and an item closed there: both are updated back."""
    tracker = FakeTracker()
    tracker.apply(tracker.plan(_items()))
    a = next(e for e in tracker.items.values() if e.req_id == "REQ-A")
    b = next(e for e in tracker.items.values() if e.req_id == "REQ-B")
    tracker.items[a.number] = Existing(
        a.number, "REQ-A", a.title, a.body + "\nsomeone edited this", True
    )
    tracker.items[b.number] = Existing(b.number, "REQ-B", b.title, b.body, False)
    plan = tracker.plan(_items())
    assert sorted(i.req_id for _e, i in plan.update) == ["REQ-A", "REQ-B"]
    assert "reopened" in "\n".join(plan.lines())
    tracker.apply(plan)
    assert all(e.open and "someone edited" not in e.body for e in tracker.items.values())


def test_a_removed_requirements_item_is_closed_never_deleted_and_foreign_items_are_left_alone() -> (
    None
):
    """@brief REQ-C leaves the catalog: its item is closed (still present); an issue without the marker
    is never planned for.
    """
    tracker = FakeTracker([Existing("7", "", "a human's issue", "no marker here", True)])
    tracker.apply(tracker.plan(_items()))
    plan = tracker.plan(_items()[:2])
    assert [e.req_id for e in plan.close] == ["REQ-C"]
    tracker.apply(plan)
    c = next(e for e in tracker.items.values() if e.req_id == "REQ-C")
    assert c.open is False and "7" in tracker.items and tracker.items["7"].open


def test_catalog_items_carry_implementers_and_tests_from_the_index(rich_db: Path) -> None:
    """@brief Items read from the index: one per requirement, the marker first, implementers named."""
    import sqlite3

    items = catalog_items(rich_db)
    count = sqlite3.connect(rich_db).execute("SELECT COUNT(*) FROM requirements").fetchone()[0]
    assert len(items) == count and all(marker_of(i.body) == i.req_id for i in items)
    import re

    counts = [
        int(m.group(1))
        for i in items
        for m in [re.search(r"\*\*Implemented by\*\* \((\d+)\)", i.body)]
        if m
    ]
    assert len(counts) == len(items) and any(n > 0 for n in counts)


def test_the_cli_is_a_dry_run_unless_told_to_apply(rich_db: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    """@brief `clew requirements export --to github --repo o/r` prints the plan and writes nothing;
    `--apply` writes. The tracker is the fake.
    """
    from clew import requirements_command

    fake = FakeTracker()
    monkeypatch.setattr(requirements_command, "tracker_for", lambda args: fake)
    assert (
        requirements_command.requirements_main(
            ["export", "--to", "github", "--repo", "o/r", "--index", str(rich_db)]
        )
        == 0
    )
    assert "create" in capsys.readouterr().out and fake.calls == []
    assert (
        requirements_command.requirements_main(
            ["export", "--to", "github", "--repo", "o/r", "--index", str(rich_db), "--apply"]
        )
        == 0
    )
    assert fake.calls and all(kind == "create" for kind, _r in fake.calls)
