# SPDX-License-Identifier: MIT
"""The environment a `git` subprocess must NOT inherit.

A LEAF ON PURPOSE, like `vocabulary.py`: it imports `os` and nothing else, so the two
call sites that need it (`scope.py`'s ignore listing and gitlink probe,
`propose/notindexed.py`'s tracked-file listing) can share one rule without either of them
importing the other.

THE DEFECT, measured 2026-08-12. git EXPORTS `GIT_DIR` to its own hooks, and an absolute
`GIT_DIR` OUTRANKS both `git -C <root>` and `cwd=<parent>` — so every git query this
package makes from inside a hook answers about the repository running the hook rather than
the repository it was pointed at. `whole_repo_scope` then excluded the wrong tree's ignored
paths and `_is_submodule_of_parent` returned False for every real submodule.

WHY IT WAS INVISIBLE UNTIL A WORKTREE. In an ordinary checkout git exports the RELATIVE
`GIT_DIR=.git`, which resolves against each subprocess's own cwd and therefore lands on the
right repository by accident. A `git worktree` has no `.git` directory, so git exports an
ABSOLUTE path and the accident stops working: thirteen tests passed under
`pre-commit run --all-files` and failed under the real `git commit`, in a worktree only.
That is the same shape as this repo's recorded worktree/venv trap — a gate that cannot run
where the work is being done — and the same shape as its standing warning that a green
`--all-files` is necessary and not sufficient.

@brief The git-hook environment variables, and the config keys, a git subprocess must not obey.
@version 2
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

## Every variable git exports to a hook that REPOINTS a later git command. `GIT_DIR` is the
## fatal one; the rest are listed because they are the same class of override and a fix that
## removed only the one observed failing is a fix that waits for the next one.
##
## Deliberately NOT the whole `GIT_*` namespace: `GIT_AUTHOR_NAME`, `GIT_EDITOR` and
## friends are also exported and are harmless, and stripping an unknown variable by prefix
## is how a scrub starts breaking things it was never asked to touch.
GIT_HOOK_VARS: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
)


## HOW LONG ANY `git` CALL MAY RUN. git is normally instant, so this is a backstop against a
## pathological tree (a million untracked files, a network-backed filesystem that stalls), not a
## budget. The gate measured the need first — a hung `git diff` used to crash it — and
## `guard.git.DEFAULT_GIT_TIMEOUT_SECONDS` now aliases this so the two halves cannot drift.
GIT_TIMEOUT_SECONDS = 30


## Every git configuration key whose VALUE GIT RUNS AS A COMMAND. Set in a repository's own
## `.git/config`, each one turns an ordinary query — `git ls-files` — into arbitrary code
## execution by the tree being inspected. `core.fsmonitor` is the one an adversarial audit of
## 1.1.0 reproduced (twice, git 2.34.1): clone a repository, set it, and every clew git call runs
## the planted command, during an index build and during the pre-commit gate alike.
##
## ENUMERATED RATHER THAN NARROWED TO THE ONE OBSERVED FIRING, for the same reason
## `GIT_HOOK_VARS` is: a fix that covers only the reported key waits for the next one. These are
## the keys git documents as running a program, minus the ones that cannot reach a read-only
## query. `-c <key>=` on the command line outranks any config FILE, which is why this is argv and
## not environment — no scrub of `os.environ` can reach a value inside the tree.
GIT_COMMAND_VALUED_KEYS: tuple[str, ...] = (
    "core.fsmonitor",
    "core.hooksPath",
    "core.alternateRefsCommand",
    "core.sshCommand",
    "core.askPass",
    "core.editor",
    "core.pager",
    "diff.external",
    "uploadpack.packObjectsHook",
    "credential.helper",
    "protocol.ext.allow",
)

## THE KEYS WHOSE DISARMED VALUE IS NOT EMPTY. `core.hooksPath` empty falls back to the repository's
## own hooks directory. `protocol.ext.allow` empty is an INVALID value (2.9, #93 X9): git
## refused `ext::` only by exiting on the config error, so it is named `never`.
_DISARMED_VALUE: dict[str, str] = {"core.hooksPath": "/dev/null", "protocol.ext.allow": "never"}


## @brief One git argv with every command-valued configuration key disarmed.
## @param args The git arguments this call needs, without the leading `git`.
## @return The full argv to hand to `subprocess.run`.
## v2: `--no-ext-diff` on diff-family commands; `diff.external=` alone made git run "".
## v3: the repository's own filter/diff driver keys are read and blanked (2.9, #93 X1)
## @version 3
## @req REQ-DDB-CONFIG-001
def git_argv(*args: str) -> list[str]:
    """THE SINGLE PLACE THE RULE LIVES, so a new git call site inherits the defence instead of
    having to remember it — `tests/test_security_surface.py` asserts no site builds its own.
    `core.hooksPath=/dev/null` rather than empty, because an empty value makes git fall back to
    the repository's own hooks directory; the rest disarm by emptying.

    This is the ARGV half of the pair `git_env()` completes: `git_env` removes the overrides a
    hook EXPORTS, and this removes the commands a tree's own config FILE supplies. Neither
    substitutes for the other, and a call site needs both.

    @brief Build a git argv that cannot run commands from the inspected tree's config.
    @return The argv, ready for subprocess.
    """
    disarmed = _fixed_prefix()
    ## 2.9 (#93 X1): the inspected repository's own filter and diff DRIVERS. They are keyed by a
    ## name its `.gitattributes` chooses, so no fixed list can name them; they are read from its
    ## local config and each blanked.
    for key in repository_driver_keys(_target_dir(args)):
        disarmed.extend(["-c", f"{key}="])
    disarmed.extend(_no_ext_diff(list(args)))
    return disarmed


## @brief `git` plus the fixed list of command-valued keys, disarmed.
## @return The argv prefix.
## v2: protocol.ext.allow disarmed as never (2.9, #93 X9)
## @version 2
## @utility
def _fixed_prefix() -> list[str]:
    """@brief The fixed disarming prefix. @return Argv."""
    prefix: list[str] = ["git"]
    for key in GIT_COMMAND_VALUED_KEYS:
        prefix.extend(["-c", f"{key}={_DISARMED_VALUE.get(key, '')}"])
    return prefix


## The per-driver keys git runs as commands: a filter's clean / smudge / long-running process,
## and a diff driver's textconv and external command.
_DRIVER_PATTERN = r"^(filter\..+\.(clean|smudge|process)|diff\..+\.(textconv|command))$"


## @brief The command-valued filter and diff driver keys a repository's OWN config sets.
## @param repo The directory git runs in.
## @return Key names from the local and worktree scopes (never the operator's global ones).
## @version 1
## @req REQ-DDB-CONFIG-001
def repository_driver_keys(repo: str) -> list[str]:
    """`git config` READS configuration and runs nothing, so asking it is safe in a hostile tree.
    Only the LOCAL and WORKTREE scopes are taken: a driver the operator configured globally
    (git-lfs, typically) is the operator's choice and keeps working. A repository that is not a
    git work tree, or a git too old for `--show-scope`, answers nothing, and the fixed list
    still applies.

    @brief Read the repository's driver keys.
    @return Keys.
    """
    try:
        ## THE FIXED PREFIX, so this read is disarmed like every other call, without recursing.
        argv = [*_fixed_prefix(), "-C", repo, "config", "--show-scope", "--name-only"]
        done = subprocess.run(
            [*argv, "--get-regexp", _DRIVER_PATTERN],
            capture_output=True,
            text=True,
            timeout=30,
            env=git_env(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    keys = []
    for line in done.stdout.splitlines():
        scope, _, key = line.partition("\t")
        if scope in ("local", "worktree") and key:
            keys.append(key)
    return keys


## @brief The directory a git argv runs in: its `-C` argument, else the current directory.
## @param args The git arguments.
## @return The directory.
## @version 1
## @utility
def _target_dir(args: tuple[str, ...]) -> str:
    """@brief The -C directory. @return Path text."""
    for i, arg in enumerate(args[:-1]):
        if arg == "-C":
            return args[i + 1]
    return "."


## The porcelain commands that run an external diff program when one is configured.
## THE ONE EXCEPTION (owner Q/A 2026-12-01, clew#71 part D): a shared host's `clone` and `fetch`
## authenticate to remotes, and blanking these two keys made every ssh remote fail ("cannot run :
## ... unable to fork", measured against git@github.com) and every private https remote unable to
## authenticate. Only `git_network_argv` leaves them to the operator's own config, and its one caller
## (`hostrepos`) first refuses a clone whose LOCAL config sets any command-valued key, so the tree
## still cannot choose a command.
NETWORK_KEYS: tuple[str, ...] = ("core.sshCommand", "credential.helper")


## @brief `git_argv` for clone and fetch: the operator's ssh and credential settings kept.
## @param args The git arguments, without the leading `git`.
## @return The argv, every other command-valued key still disarmed.
## @version 1
## @req REQ-DDB-CONFIG-001
def git_network_argv(*args: str) -> list[str]:
    """BUILT FROM `git_argv`, NOT BESIDE IT, so a key added to the disarmed list is disarmed here
    too; only the `-c` pairs for `NETWORK_KEYS` are taken out.

    @brief The network-operation argv.
    @return The argv.
    """
    argv = git_argv(*args)
    dropped = {f"{key}=" for key in NETWORK_KEYS}
    out: list[str] = []
    index = 0
    while index < len(argv):
        if argv[index] == "-c" and index + 1 < len(argv) and argv[index + 1] in dropped:
            index += 2
            continue
        out.append(argv[index])
        index += 1
    return out


_EXT_DIFF_COMMANDS = frozenset(("diff", "log", "show"))


## @brief Insert `--no-ext-diff` after a diff-family subcommand.
## @param args The git arguments.
## @return The arguments, with the flag after `diff`, `log` or `show`.
## v2: --no-textconv too (2.9, #93 X1)
## @version 2
## @req REQ-DDB-CONFIG-001
def _no_ext_diff(args: list[str]) -> list[str]:
    """`-c diff.external=` ALONE BREAKS DIFF: git runs the empty string as the program (found
    dogfooding, round 3 P6c — every `git diff` here failed and the impact report read `[]`).
    `--no-ext-diff` forbids external diffs and drivers whatever the config says, so the empty
    key stays as defence in depth and the command works. Global options before the subcommand
    (`-C dir`, `-c k=v`) are skipped to find it.

    @brief Disable external diffs for diff-family commands.
    @return Arguments.
    """
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-C", "-c") else 1
    if i < len(args) and args[i] in _EXT_DIFF_COMMANDS:
        ## 2.9 (#93 X1): `--no-textconv` too; `--no-ext-diff` does not stop a textconv driver.
        return [*args[: i + 1], "--no-ext-diff", "--no-textconv", *args[i + 1 :]]
    return args


## @brief The current environment with git's hook-repository overrides removed.
## @return A copy of os.environ safe to pass to a `git` subprocess.
## @version 1
## @req REQ-DDB-CONFIG-001
def git_env() -> dict[str, str]:
    """A COPY, never a mutation of `os.environ`. This package runs inside a host process —
    a pre-commit hook, an MCP server, a test session — and clearing the variables globally
    would change how the HOST's own git commands behave, which is a far larger blast radius
    than the bug being fixed.

    Returns the full environment minus the overrides, rather than a minimal one: `PATH`,
    `HOME` and the git config variables all matter to the commands being run, and a
    hand-built environment would have to guess at them.

    @brief Build a git-safe subprocess environment.
    @return The environment without the hook overrides.
    @version 1
    """
    return {k: v for k, v in os.environ.items() if k not in GIT_HOOK_VARS}


## @brief Whether a directory is the root of a git work tree, asked of git itself.
## @param path The directory.
## @return True when `git rev-parse --show-toplevel` run there names exactly that directory.
## @version 1
## @req REQ-DDB-CONFIG-001
def is_work_tree_root(path: Path) -> bool:
    """A `.git` DIRECTORY TEST REFUSED EVERY LINKED WORKTREE (agent C's W10): `git worktree add`
    writes `.git` as a FILE pointing at the main repository. The filesystem cannot tell that file
    from a planted one-byte `.git`, and a planted one must never make a directory indexable — so
    git is asked. A planted file is not a valid gitdir, and git says so.

    @brief Work-tree root check.
    @return Bool.
    """
    import subprocess

    directory = Path(path)
    if not directory.is_dir():
        return False
    try:
        result = subprocess.run(
            git_argv("rev-parse", "--show-toplevel"),
            cwd=directory,
            env=git_env(),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("is_work_tree_root: git could not answer for %s (%s)", directory, exc)
        return False
    top = result.stdout.strip()
    return result.returncode == 0 and bool(top) and Path(top).resolve() == directory.resolve()
