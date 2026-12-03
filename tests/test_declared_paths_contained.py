# SPDX-License-Identifier: MIT
"""Paths a repository declares in `.clew.yaml` stay inside the repository (2.9, clew#93 X7).

`requirements.file`, the declared manifests (`data_model`) and `enrich` were resolved against
the repository and never contained, so `../outside/hosts.yml` (or an absolute path) opened a file
outside the tree. The #93 pass confirmed the catalog read from the build log. On a shared host a
clone's depth under the state root is predictable, so `../` reliably reaches the operator's
files. Each now goes through `within_repo`, as `.clew.yaml`'s own `doxyfile:` key always has.
Paths a CALLER passes as options are the operator's own, and are unchanged.

@brief Tests for containing declared paths.
@version 1
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path]:
    """@brief A repository and a sibling directory holding a 'secret' YAML. @return (repo, secret)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    secret = tmp_path / "outside" / "hosts.yml"
    secret.parent.mkdir()
    secret.write_text("github.com:\n  oauth_token: SECRET\n")
    return repo, secret


@pytest.mark.parametrize("spelling", ["../outside/hosts.yml", "{abs}"])
def test_a_declared_catalog_outside_the_repository_is_refused(layout, spelling: str) -> None:  # noqa: ANN001
    """@brief `requirements.file` naming a file outside the repository resolves to nothing."""
    from clew.requirements import declared_catalog_path

    repo, secret = layout
    value = spelling.format(abs=secret)
    assert declared_catalog_path({"requirements": {"file": value}}, repo) is None


def test_a_declared_manifest_outside_the_repository_is_refused(layout) -> None:  # noqa: ANN001
    """@brief `data_model: ../outside/hosts.yml` resolves to nothing."""
    from clew.declaration import declared_path

    repo, _secret = layout
    assert declared_path({"data_model": "../outside/hosts.yml"}, "data_model", repo) is None


def test_a_declared_enrich_outside_the_repository_is_not_applied(layout) -> None:  # noqa: ANN001
    """@brief `enrich: ../outside/hosts.yml` from the declaration supplies nothing."""
    from clew.cli import _apply_declared_paths

    repo, _secret = layout
    args = argparse.Namespace(enrich=None)
    assert _apply_declared_paths(args, {"enrich": "../outside/hosts.yml"}, repo) == []
    assert args.enrich is None


def test_an_in_repository_catalog_still_resolves(layout) -> None:  # noqa: ANN001
    """@brief A catalog inside the repository is unaffected."""
    from clew.requirements import declared_catalog_path

    repo, _secret = layout
    (repo / "reqs.yml").write_text("requirements: []\n")
    assert (
        declared_catalog_path({"requirements": {"file": "reqs.yml"}}, repo)
        == (repo / "reqs.yml").resolve()
    )
