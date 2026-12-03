# SPDX-License-Identifier: MIT
"""The Azure wiki template never pushes with the job token after running untrusted code (2.9, clew#93 S4, S8).

The template builds the wiki (indexing runs the repository's code: cargo build.rs, the Doxyfile,
the repository's own Sphinx extensions) and then pushes with SYSTEM_ACCESSTOKEN in the same job.
On a pull-request build, the PR author's code could write a global git config or hook that the
push step then ran with the token in its environment, and the token sat in git's argv, visible
to `ps` on a self-hosted agent. It is a steps template inside the consumer's job, so splitting
it into two jobs would break every pipeline that includes it. Instead:
- the publish step is skipped on pull-request builds;
- git runs with global and system config and hooks disabled;
- the token reaches git through GIT_CONFIG_* environment variables, never argv;
- parameters reach the scripts as environment variables, not interpolated into script text;
- `wikiPath` refuses `..`.

@brief Tests for the Azure wiki template's publish step.
@version 1
"""

from __future__ import annotations

from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "azure-pipelines-wiki.yml"


def _steps() -> list[dict]:
    """@brief The template's steps. @return List."""
    return yaml.safe_load(TEMPLATE.read_text())["steps"]


def _publish() -> dict:
    """@brief The step that pushes. @return It."""
    return next(s for s in _steps() if "push" in s.get("script", ""))


def test_the_publish_step_never_runs_on_a_pull_request_build() -> None:
    """@brief Its condition excludes Build.Reason PullRequest."""
    condition = _publish().get("condition", "")
    assert "Build.Reason" in condition and "PullRequest" in condition and "ne(" in condition


def test_the_token_never_reaches_argv_and_git_ignores_planted_config() -> None:
    """@brief No `-c http.extraheader` in the script; the header goes through GIT_CONFIG_*; global
    and system config and hooks are off.
    """
    step = _publish()
    script = step["script"]
    assert "http.extraheader=" not in script and "$auth" not in script
    env = step.get("env", {})
    assert env.get("GIT_CONFIG_GLOBAL") == "/dev/null" and env.get("GIT_CONFIG_NOSYSTEM") == "1"
    assert "GIT_CONFIG_COUNT" in script and "core.hooksPath" in script


def test_no_parameter_is_interpolated_into_script_text() -> None:
    """@brief Every `${{ parameters.* }}` sits in an env value, never in a script body, and the
    wiki path refuses `..`.
    """
    for step in _steps():
        assert "${{ parameters." not in step.get("script", ""), step.get("displayName")
    assert ".." in _publish()["script"] and "WIKI_PATH" in _publish()["script"]
