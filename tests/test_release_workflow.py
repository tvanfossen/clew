# SPDX-License-Identifier: MIT
"""The release workflow's publishing identity touches no unpinned code (2.9, clew#93 S1, S3).

S1: the publish job installed `build` and `twine` unpinned and built with unbounded `hatchling`
while holding `id-token: write`, so a compromised release of any of them could mint the OIDC
token and publish as clew-trace. The build now runs in a job without the identity, with exact
pins, and the publishing job only downloads the built files and runs the pinned publish action.

S3: the gate counted a successful CI run "on main" by `head_branch`, which a fork's pull request
from a branch named `main` also has, with its own copy of ci.yml. It now counts only `push` runs
of this repository.

@brief Tests for the release workflow's shape.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _jobs() -> dict:
    """@brief release.yml's jobs. @return Mapping."""
    return yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())["jobs"]


def test_only_the_publish_job_holds_the_identity_and_it_runs_no_code() -> None:
    """@brief `id-token: write` appears on one job, which has no `run:` step and no checkout, and
    whose only actions are the pinned artifact download and the pinned PyPI publisher.
    """
    jobs = _jobs()
    holders = [
        name
        for name, job in jobs.items()
        if (job.get("permissions") or {}).get("id-token") == "write"
    ]
    assert holders == ["publish"], holders
    steps = jobs["publish"]["steps"]
    assert all("run" not in step for step in steps)
    uses = [step["uses"].split("@")[0] for step in steps]
    assert uses == ["actions/download-artifact", "pypa/gh-action-pypi-publish"], uses
    assert all(len(step["uses"].split("@")[1].split()[0]) == 40 for step in steps)


def test_the_build_installs_exact_versions() -> None:
    """@brief The build job pins `build` and `twine` exactly, and the build backend is pinned."""
    run = "\n".join(step.get("run", "") for step in _jobs()["build"]["steps"])
    assert "build==" in run and "twine==" in run and "--upgrade" not in run
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'requires = ["hatchling==' in pyproject


def test_the_gate_counts_only_push_runs_of_this_repository() -> None:
    """@brief The gate's query names `event=push` and filters on the head repository."""
    run = "\n".join(step.get("run", "") for step in _jobs()["gate"]["steps"])
    assert "event=push" in run and "head_repository.full_name" in run


def test_the_wiki_action_pastes_no_input_into_a_script() -> None:
    """#93 S8 (2.9): `${{ inputs.version }}` was interpolated straight into a `run:` script, so a
    caller wiring an untrusted value into it injected shell. Every input reaches a script through
    `env:`.

    @brief No `${{ inputs.* }}` in a run: block of the wiki action.
    """
    action = yaml.safe_load((ROOT / ".github" / "actions" / "wiki" / "action.yml").read_text())
    for step in action["runs"]["steps"]:
        assert "${{ inputs." not in step.get("run", ""), step.get("name")
