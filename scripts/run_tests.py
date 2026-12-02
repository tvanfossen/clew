"""THE ONE DEFINITION OF "RUN THE TESTS". Everything else calls this.

WHY IT EXISTS. The test command used to live as a literal `entry:` string in
`.pre-commit-config.yaml`. That is a fine single source for the GATE — CI runs
`pre-commit run --all-files` against a `.venv` built from each matrix interpreter, so local
and CI genuinely share one definition. What it is NOT is a single source for a HUMAN or an
agent, and that gap has cost this project twice:

  - running `pytest tests/ -q` by hand silently deselects the integration tier, reporting
    green on a tree the gate rejects. That cost most of one session.
  - reproducing a CI matrix leg locally meant re-typing the arguments against a different
    interpreter, which is the same duplication one directory over.

So the arguments live here, once, and `--python` makes "run the gate's suite on 3.10" a named
operation instead of an ad-hoc command someone has to get right from memory.

WHAT IT DOES NOT DO: replace the gate. `pre-commit run --all-files` is still the contract,
because pytest is one hook of many. This is the pytest hook's body and a way to aim it at
another interpreter.

WHY BOTH TIERS, ALWAYS. The integration tier was opt-in behind `--integration` and nothing in
the gate ran it, so a red test survived a release. There is deliberately no way to ask this
script for the unit tier alone.

A LOCAL PASS DOES NOT PROVE THE MATRIX. `.venv` is one interpreter — normally the system one.
CI's job is the other supported versions, and a green local gate says nothing about them: 1.0.8
was tagged with CI red on 3.10 because a 3.12-only gate looked like proof. Use `--python` before
a release, or trust CI and wait for it.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

## THE ARGUMENTS, ONCE. `--integration` is not optional: see the module docstring.
## JUNIT ON EVERY RUN (round 3, P6c): clew's own wiki reads `build/junit.xml` for its requirement
## tiers, so the gate's run IS the evidence; writing it costs nothing measurable.
PYTEST_ARGS = ["-m", "pytest", "tests/", "-q", "--integration", "--junitxml=build/junit.xml"]

## COVERAGE IS OPT-IN (`--coverage`): CI's wiki job asks for it. Not in the gate, where tracing
## every line would slow every commit for a figure only the published wiki reads.
## PER-TEST CONTEXTS (round 4): `--cov-context=test` records which test ran each line in
## coverage's own data file (`.coverage`), which the wiki reads, so a test is linked to a
## requirement by what it EXECUTED — no tag, no call-depth guess. Not the JSON report: with
## contexts it measured 3.9 GB on this suite.
COVERAGE_ARGS = ["--cov=clew", "--cov-context=test", "--cov-report=xml:build/coverage.xml"]

## clew#94 (owner Q/A 2026-12-01): the INTEGRATION TIER'S AREAS, one CI job each, run in parallel.
## Every integration file is listed BY NAME (tests/test_ci_tiers.py fails on one listed in no area
## or in two), so a new file is assigned deliberately and can never run in no job. Sized from the
## measured durations (build/junit.xml, 2026-12-01): `races` is the two whole-checkout
## concurrent-build tests (~520 s); `trees` builds real trees (~330 s); `pipeline` is the rest
## (~460 s), including the integration-marked tests that live in default files.
_INT = "tests/integration/"
AREAS: dict[str, tuple[str, ...]] = {
    "races": (_INT + "test_concurrent_builds.py",),
    "trees": (_INT + "test_mattermost_tree.py", _INT + "test_conceptual_search.py"),
    "pipeline": tuple(
        _INT + name
        for name in (
            "test_aborted_build_cache.py",
            "test_build_log.py",
            "test_c_error_recovery.py",
            "test_doxygen_splice.py",
            "test_export_roundtrip.py",
            "test_fixture_fidelity.py",
            "test_gate_coverage_integration.py",
            "test_in_scope_count.py",
            "test_incremental_pipeline.py",
            "test_indexcache_integration.py",
            "test_manifest_replay_integration.py",
            "test_parallel_shared_parse.py",
            "test_rebuild_invariance.py",
            "test_richness.py",
            "test_robustness_integration.py",
            "test_self_index.py",
            "test_splice_inheritance.py",
            "test_stdio_probe.py",
            "test_sub_index_build.py",
            "test_wheel_contents.py",
        )
    )
    + ("tests/test_buildlock.py", "tests/test_macro_recovery.py"),
}
TIERS = ("all", "unit", "integration")


##
# @brief The pytest selection for a tier, and optionally one integration area.
# @param tier all | unit | integration.
# @param area An AREAS key (integration only), or None.
# @return pytest arguments (paths, `--integration`, the marker expression).
# @version 1
def tier_args(tier: str, area: str | None = None) -> list[str]:
    """THE MARKER, NOT THE DIRECTORY: every test under tests/integration/ carries `integration`
    (tests/conftest.py), as do the marked tests in default files, so `-m integration` is the whole
    tier and `-m "not integration"` the rest.

    @brief Tier selection.
    @return Arguments.
    """
    if area is not None and tier != "integration":
        raise SystemExit("--area selects within --tier integration")
    paths = list(AREAS[area]) if area is not None else ["tests/"]
    marker = {"all": [], "unit": ["-m", "not integration"], "integration": ["-m", "integration"]}[
        tier
    ]
    return [*paths, "--integration", *marker]


## The interpreter the gate uses. Kept as the default so `run_tests.py` with no arguments is
## exactly what the pre-commit hook runs, rather than approximately it.
DEFAULT_PYTHON = REPO / ".venv" / "bin" / "python"


##
# @brief Resolve the interpreter to run the suite with.
# @param spec An explicit interpreter path or version like "3.10", or None for the venv's.
# @return Path to a usable interpreter.
# @version 1
def _interpreter(spec: str | None) -> Path:
    """A BARE VERSION IS ACCEPTED because that is how the CI matrix names its legs, and making
    the caller remember where 3.10 lives on this machine is how they end up not checking it.

    Refuses rather than falling back to the current interpreter: silently testing 3.12 when
    3.10 was asked for would report the exact false green this script exists to prevent.

    @brief Find the requested interpreter.
    @return Its path.
    @version 1
    """
    if spec is None:
        if not DEFAULT_PYTHON.exists():
            raise SystemExit(f"no venv interpreter at {DEFAULT_PYTHON} — create .venv first")
        return DEFAULT_PYTHON
    direct = Path(spec)
    if direct.exists():
        return direct
    from shutil import which

    found = which(spec) or which(f"python{spec}")
    if not found:
        raise SystemExit(
            f"no interpreter found for {spec!r}. Tried it as a path, as {spec!r} on PATH, and "
            f"as 'python{spec}'. Refusing to fall back to this process's interpreter, because "
            f"testing the wrong version is worse than not testing."
        )
    ## FOUND IS NOT ENOUGH — IT NEEDS THE DEPS. A bare `python3.10` on PATH resolves fine and then
    ## dies with "No module named pytest", which reads as a broken runner rather than as a missing
    ## environment. That happened the first time this was used for real. Say what to do instead.
    probe = subprocess.run([found, "-c", "import pytest"], capture_output=True, check=False)
    if probe.returncode != 0:
        raise SystemExit(
            f"{found} has no pytest, so it cannot run this suite. It is a bare interpreter, not a\n"
            f"prepared environment. Create one and pass its python:\n"
            f"    {found} -m venv /tmp/clew-{spec}\n"
            f"    /tmp/clew-{spec}/bin/pip install -e '.[dev]'\n"
            f"    .venv/bin/python scripts/run_tests.py --python /tmp/clew-{spec}/bin/python\n"
            f"'.[dev]' matters: without it `build` is missing and the wheel test fails for an\n"
            f"unrelated reason."
        )
    return Path(found)


##
# @brief Run the gate's pytest invocation, optionally under another interpreter.
# @return The suite's exit status.
# v2: clew#94: --tier and --area, each writing its own JUnit; the default is the gate's run, unchanged
# @version 2
def main() -> int:
    """@brief Run both test tiers.
    @return Exit status from pytest.
    @version 1
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--python",
        default=None,
        metavar="VERSION_OR_PATH",
        help=(
            "interpreter to run under: '3.10', 'python3.10', or a path. Defaults to .venv's, "
            "which is what the pre-commit hook uses. Use this to reproduce a CI matrix leg."
        ),
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="also write build/coverage.xml (Cobertura) for the wiki; CI's wiki job uses it",
    )
    parser.add_argument(
        "--tier", choices=TIERS, default="all", help="unit | integration | all (the gate)"
    )
    parser.add_argument("--area", choices=sorted(AREAS), help="one integration area (CI's shards)")
    parser.add_argument(
        "extra",
        nargs=argparse.REMAINDER,
        help="further pytest arguments, appended after the mandatory ones",
    )
    args = parser.parse_args()

    python = _interpreter(args.python)
    ## The gate (`--tier all`, the default) runs exactly what it always has; a tier or area run
    ## writes its own JUnit, so CI's shards can be merged without overwriting each other.
    if args.tier == "all" and args.area is None:
        selection = PYTEST_ARGS
    else:
        name = "-".join(x for x in (args.tier, args.area) if x)
        selection = [
            "-m",
            "pytest",
            *tier_args(args.tier, args.area),
            "-q",
            f"--junitxml=build/junit-{name}.xml",
        ]
    cmd = [str(python), *selection, *(COVERAGE_ARGS if args.coverage else []), *args.extra]
    ## PRINTED, so the command in the scrollback is the command that ran. A wrapper that hides
    ## its invocation makes "what did you actually run?" unanswerable after the fact.
    print(f"$ {' '.join(cmd)}", flush=True)
    if args.python is not None:
        version = subprocess.run(
            [str(python), "-c", "import sys; print(sys.version.split()[0])"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        print(f"  interpreter: {python} ({version})", flush=True)
    return subprocess.run(cmd, cwd=str(REPO), check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
