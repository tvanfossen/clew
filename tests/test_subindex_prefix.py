# SPDX-License-Identifier: MIT
"""Another repository's index is never listed as one of this repository's sub-indexes (2.9, clew#93 I7).

`repo_indexes` took any `targets/<slug>.<x>/clew.db` on disk as a sub-index of the repository
whose slug is `<slug>`. A second repository in a directory named `<repo>-<sha6>.first-party` has
a slug starting that way, so it was listed (and `sub_index=` answered from its database stamped
with the victim's path). The #93 pass reproduced it in pure Python. An on-disk database now
is never another registered repository's target.

@brief Tests for sub-index prefix matching.
@version 1
"""

from __future__ import annotations

from pathlib import Path


def _db(path: Path) -> None:
    """@brief An empty index file at path. @return None."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "clew.db").write_bytes(b"")


def test_another_registered_repository_is_not_a_sub_index(tmp_path: Path) -> None:
    """@brief A second repository registered from a directory named `<victim slug>.first-party`
    is not listed as the victim's sub-index; an unrecorded database built for the victim is.
    """
    from clew.mcp_server.routing import repo_indexes
    from clew.mcp_server.state import TargetRegistry

    home = tmp_path / "state"
    registry = TargetRegistry(home)
    victim = tmp_path / "proj"
    victim.mkdir()
    whole = registry.register(victim)
    attacker = tmp_path / f"{whole.slug}.first-party"
    attacker.mkdir()
    other = registry.register(attacker)
    assert other.slug.startswith(f"{whole.slug}."), other.slug
    _db(Path(other.db_path).parent)
    assert [t.name for t in repo_indexes(registry, str(victim)).sub_indexes] == []
    _db(home / "targets" / f"{whole.slug}.vendor")
    assert [t.name for t in repo_indexes(registry, str(victim)).sub_indexes] == ["vendor"]
