# SPDX-License-Identifier: MIT
"""The shared host keeps its own repositories (clew#71 part D, 2.5).

docs/proposals/71-shared-host.md (owner-approved 2026-11-30): `clew host add <remote>` clones and
registers; `clew host fetch` brings each current and builds the moved commit's index; part B's
eviction runs on the same rules. No webhook listener.

@brief Tests for host repository add and fetch.
@version 1
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from clew.gitenv import git_argv, git_env


def _git(repo: Path, *args: str) -> str:
    """@brief git in the fixture. @return stdout."""
    return subprocess.run(
        git_argv(*args), cwd=repo, env=git_env(), capture_output=True, text=True, check=True
    ).stdout.strip()


def _remote(tmp_path: Path) -> Path:
    """@brief An upstream repository with one commit. @return Its root."""
    up = tmp_path / "upstream" / "proj.git"
    up.mkdir(parents=True)
    (up / "a.c").write_text("int one(void) { return 1; }\n")
    _git(up, "init", "-q")
    _git(up, "add", "-A")
    _git(up, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    return up


def _commit(up: Path) -> str:
    """@brief A second upstream commit. @return Its sha."""
    (up / "b.c").write_text("int two(void) { return 2; }\n")
    _git(up, "add", "-A")
    _git(up, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "two")
    return _git(up, "rev-parse", "HEAD")


def test_add_clones_and_registers_under_the_remote_name(tmp_path: Path) -> None:
    """@brief `proj.git` is kept as `proj`, checked out, registered; a second add of it is refused."""
    from clew.hostrepos import add_repo, host_repos
    from clew.mcp_server.state import TargetRegistry

    up = _remote(tmp_path)
    home = tmp_path / "state"
    target = add_repo(str(up), home=home)
    assert Path(target.repo_path).name == "proj" and (Path(target.repo_path) / "a.c").exists()
    assert target.slug in {t.slug for t in TargetRegistry(home).targets()}
    assert list(host_repos(home)) == ["proj"]
    with pytest.raises(ValueError, match="already exists"):
        add_repo(str(up), home=home)


@pytest.mark.parametrize(
    "remote,name", [("--upload-pack=x", None), ("/x", "../evil"), ("/x", "-n")]
)
def test_option_shaped_remotes_and_unusable_names_are_refused(
    tmp_path: Path, remote: str, name: str | None
) -> None:
    """@brief Nothing option-shaped reaches git; a name cannot leave the host directory."""
    from clew.hostrepos import add_repo

    with pytest.raises(ValueError):
        add_repo(remote, name=name, home=tmp_path / "state")
    assert not (tmp_path / "state" / "host").exists() or not any(
        (tmp_path / "state" / "host").iterdir()
    )


def test_fetch_moves_to_the_new_commit_and_builds_only_when_it_moved(tmp_path: Path) -> None:
    """@brief First fetch builds (no index yet); an idle fetch builds nothing; an upstream commit is
    checked out and built.
    """
    from clew.hostrepos import add_repo, fetch_repos

    up = _remote(tmp_path)
    home = tmp_path / "state"
    add_repo(str(up), home=home)
    builds: list[Path] = []

    def build(repo: Path, db: Path) -> None:
        builds.append(repo)
        db.write_bytes(b"")

    first = fetch_repos(None, home, build)
    assert first[0]["built"] and len(builds) == 1
    assert not fetch_repos("proj", home, build)[0]["built"] and len(builds) == 1
    new = _commit(up)
    row = fetch_repos("proj", home, build)[0]
    assert row["after"] == new and row["built"] and len(builds) == 2
    assert _git(Path(builds[-1]), "rev-parse", "HEAD") == new


def test_one_unreachable_remote_is_its_own_row(tmp_path: Path) -> None:
    """@brief A remote that has gone away: that row carries an error, the run does not raise."""
    import shutil

    from clew.hostrepos import add_repo, fetch_repos

    up = _remote(tmp_path)
    home = tmp_path / "state"
    add_repo(str(up), home=home)
    shutil.rmtree(up)
    row = fetch_repos(None, home, lambda repo, db: None)[0]
    assert row["name"] == "proj" and row["error"]


def test_fetch_of_an_unknown_name_is_refused(tmp_path: Path) -> None:
    """@brief Named, with the known ones."""
    from clew.hostrepos import fetch_repos

    with pytest.raises(ValueError, match="No host repository named 'nope'"):
        fetch_repos("nope", tmp_path / "state", lambda repo, db: None)


def test_clew_host_add_then_fetch_builds_a_real_index(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """@brief The CLI end to end: add prints the clone, fetch builds the index with the real
    pipeline, and that index names the upstream commit (part A's stamp).
    """
    import io
    import json

    from clew.host_command import host_main
    from clew.mcp_server.state import TargetRegistry
    from clew.mcp_server.tools_query import revision_of

    up = _remote(tmp_path)
    monkeypatch.setenv("CLEW_STATE_HOME", str(tmp_path / "state"))
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    assert host_main(["add", str(up)]) == 0
    assert host_main(["fetch"]) == 0
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert replies[1]["fetched"][0]["built"] is True
    (target,) = TargetRegistry(tmp_path / "state").targets()
    assert revision_of(target.db_path) == {"commit": _git(up, "rev-parse", "HEAD"), "dirty": False}
    assert host_main(["fetch", "nope"]) == 2


def test_a_relative_local_remote_is_read_from_where_it_was_typed(
    tmp_path: Path, monkeypatch
) -> None:  # noqa: ANN001
    """@brief `clew host add ./up` clones the directory beside the caller, not one under the host
    directory git runs in (found running the CLI by hand).
    """
    from clew.hostrepos import add_repo

    up = _remote(tmp_path)
    monkeypatch.chdir(up.parent)
    target = add_repo(f"./{up.name}", home=tmp_path / "state")
    assert (Path(target.repo_path) / "a.c").exists()


def test_only_clone_roots_are_host_repositories(tmp_path: Path) -> None:
    """@brief A stray directory under the host root (no .git of its own, or dot-named) is never listed,
    so `fetch` never runs git in it, where git would climb to whatever checkout encloses it (found
    by hand: it fetched in the clew checkout itself).
    """
    from clew.hostrepos import add_repo, host_repos, host_root

    up = _remote(tmp_path)
    home = tmp_path / "state"
    add_repo(str(up), home=home)
    (host_root(home) / "stray").mkdir()
    (host_root(home) / ".hidden" / ".git").mkdir(parents=True)
    assert list(host_repos(home)) == ["proj"]


def test_a_relative_state_home_still_clones(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """@brief A relative state root: the clone lands at the host path, not nested under it."""
    from clew.hostrepos import add_repo, host_repos

    up = _remote(tmp_path)
    monkeypatch.chdir(tmp_path)
    add_repo(str(up), home=Path("state"))
    assert list(host_repos(Path("state"))) == ["proj"]


def test_the_network_argv_keeps_every_other_key_disarmed() -> None:
    """@brief Owner Q/A 2026-12-01: only clone and fetch keep the operator's ssh and credential
    settings. Exactly `core.sshCommand` and `credential.helper` are left to the operator's config;
    every other command-valued key is still emptied.
    """
    from clew.gitenv import GIT_COMMAND_VALUED_KEYS, NETWORK_KEYS, git_argv, git_network_argv

    assert set(NETWORK_KEYS) == {"core.sshCommand", "credential.helper"}
    argv = git_network_argv("fetch", "origin")
    for key in GIT_COMMAND_VALUED_KEYS:
        set_here = any(a.startswith(f"{key}=") for a in argv)
        assert set_here == (key not in NETWORK_KEYS), key
    assert argv[-2:] == ["fetch", "origin"] and git_argv("fetch")[0] == argv[0]


def test_a_clone_whose_own_config_sets_a_command_is_refused_and_never_runs_it(
    tmp_path: Path,
) -> None:
    """@brief A command-valued key in the clone's LOCAL config (here core.sshCommand, the one the
    network argv no longer blanks): that repository's fetch is refused naming the key, and the
    planted command never runs.
    """
    from clew.hostrepos import add_repo, fetch_repos

    up = _remote(tmp_path)
    home = tmp_path / "state"
    clone = Path(add_repo(str(up), home=home).repo_path)
    marker = tmp_path / "pwned"
    _git(clone, "config", "core.sshCommand", f"touch {marker}")
    _git(clone, "remote", "set-url", "origin", "ssh://example.invalid/x.git")
    row = fetch_repos(None, home, lambda repo, db: None)[0]
    assert "core.sshcommand" in row["error"].lower()
    assert not marker.exists()
