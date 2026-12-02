# SPDX-License-Identifier: MIT
"""CLI entry point for clew guard.

@brief Argument parsing, file iteration, and subcommand dispatch.
@version 1.1
"""

from __future__ import annotations

import argparse
import logging
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from ..gitenv import git_argv, git_env
from .checks import (
    Violation,
    check_duplicate_tags,
    check_file_presence,
    check_presence,
    check_bus_tags,
    check_exemption_reasons,
    check_removed_tags,
    check_req_coverage,
    check_fails_when_exists,
    check_fails_when_markers,
    check_req_exists,
    check_kernel_doc,
    check_patch_header,
    check_satisfies,
    profile_match,
    check_return_presence,
    check_tags,
    check_unknown_tags,
    check_version_staleness,
)
from .config import (
    REPORT_JSON,
    REPORT_MARKDOWN,
    get_requirements,
    impact_base,
    report_dir,
    get_validate,
    load_config,
    parse_content_for_file,
    parse_source_file,
    unconfigured_language,
    validate_output_path,
)
from .errors import ConfigError, GuardError
from .filters import excluded_by, gate_exclusion
from .git import get_branch_diff_range, get_file_at_revision, git_add
from .report_formats import FORMATS, render
from .impact import (
    format_json,
    format_markdown,
    impact_report,
    format_report,
)

logger = logging.getLogger(__name__)

_SUBCOMMANDS = {"validate", "impact", "coverage", "config", "files", "doxyfile"}
_FLAGS_WITH_VALUE = {"--config"}

# Retired subcommands are rejected explicitly so an upgrade cannot silently
# reinterpret them as file paths and exit 0.
_RETIRED_SUBCOMMANDS = {
    "trace": "sequence diagram generation is out of scope for this tool",
}


## @brief Create argparse parser with validate/impact/coverage subcommands.
#  @version 1.5
#  @utility
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clew guard",
        description="Validate doxygen comments for presence, version staleness, and custom tags",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to the .clew.yaml whose `guard:` section configures the gate "
        "(default: .clew.yaml in cwd)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose output")

    subparsers = parser.add_subparsers(dest="command")
    _add_validate_parser(subparsers)
    _add_impact_parser(subparsers)
    _add_coverage_parser(subparsers)
    _add_config_parser(subparsers)
    _add_files_parser(subparsers)
    _add_doxyfile_parser(subparsers)
    return parser


## @brief Add the validate subcommand to the parser.
#  v1.2: --format text|sarif|gitlab|github (2.0.0, S1)
#  @version 1.2
#  @utility
def _add_validate_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("validate", help="Validate doxygen comments (pre-commit gate)")
    p.add_argument("files", nargs="*", help="Files to validate (passed by pre-commit)")
    p.add_argument("--no-git", action="store_true", help="Skip git-based staleness checks")
    p.add_argument("--exclude", action="append", default=[], help="Exclude patterns (repeatable)")
    p.add_argument(
        "--format",
        dest="output_format",
        default="text",
        choices=list(FORMATS),
        help="text (stderr, the default) or a machine format on stdout: sarif, gitlab, github",
    )


## @brief Add the impact subcommand to the parser.
#  v1.2: --write and --format (2.0.0, R5-CFG F9)
#  @version 1.2
#  @utility
def _add_impact_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("impact", help="Change-impact analysis from git diff")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--staged", action="store_true", help="Analyze staged changes")
    group.add_argument("--range", dest="diff_range", help="Git revision range (e.g., HEAD~3..HEAD)")
    p.add_argument("files", nargs="*", help="Files to analyze")
    p.add_argument(
        "--write",
        action="store_true",
        help="Write impact.md and impact.json into guard.impact.report_dir instead of printing",
    )
    p.add_argument(
        "--format", dest="output_format", default="markdown", choices=["markdown", "json", "text"]
    )


## @brief Add the coverage subcommand to the parser.
#  v1.1: --variant (clew#85 item 1)
#  @version 1.1
#  @utility
def _add_coverage_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("coverage", help="Report requirement coverage gaps")
    p.add_argument("source_dirs", nargs="*", default=["."], help="Source directories to scan")
    p.add_argument(
        "--format", dest="output_format", default="text", choices=["text", "json", "markdown"]
    )
    ## clew#85 item 1 (2.7): count one build variant's requirements.
    p.add_argument("--variant", help="count only this variant's requirements (catalog `variant:`)")


## @brief Add the config subcommand exposing the machine-readable consumer contract.
#  @version 1.0
#  @utility
def _add_config_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("config", help="Emit the consumer contract as JSON")
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--schema",
        action="store_true",
        help="Emit the config schema, defaults and catalog constants",
    )
    group.add_argument(
        "--effective",
        action="store_true",
        help="Emit the merged config actually in force and what it resolved to",
    )


## @brief Add the doxyfile subcommand emitting a Doxyfile fragment.
#  @version 1.0
#  @utility
def _add_doxyfile_parser(subparsers: argparse._SubParsersAction) -> None:
    subparsers.add_parser(
        "doxyfile",
        help="Emit Doxyfile settings that make this tool's tags valid doxygen",
    )


## @brief Add the files subcommand exposing the exact post-exclude file set.
#  @version 1.0
#  @utility
def _add_files_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("files", help="Emit the file set the gate walks, as JSON")
    p.add_argument("source_dirs", nargs="*", default=["."], help="Source directories to scan")


## @brief Orchestrate presence, staleness, and tag checks for one file.
#  @details Skips files the shared toolchain config ignores and binary files (filters.py).
#  @param skipped Optional sink; each shared-config skip appends its reason here so the
#  caller can report what it did not check. A `validate.exclude` match is NOT recorded:
#  that pattern is stated in the gate's own config, in front of the owner reading it,
#  where `toolchain.toml` is a statement made for every tool in the repo.
#  @details v1.15: runs the bus-tag rule (W10).
#  v1.16: excludes are globs, re: for a regex (2.0.0, R5-CFG F18)
#  v1.17: check_removed_tags (2.0.0, PG1)
#  v1.18: a validate.exclude match is counted as not checked (2.0.0, PG6)
#  v1.19: check_exemption_reasons (2.0.0, PG3b)
#  v1.20: check_fails_when_exists, against the catalogue's declared failure modes (2.2)
#  v1.21: check_fails_when_markers, the inline per-assertion form (2.2, flowchart F2)
#  v1.22: per-path profiles: `none` skipped and named, `kernel-doc` checked as kernel-doc, `patch`
#  checked by its header (clew#69)
#  @version 1.22
#  @req REQ-DDB-GUARD-001
def validate_file(
    file_path: str,
    config: dict[str, Any],
    no_git: bool = False,
    req_ids: set[str] | None = None,
    skipped: list[str] | None = None,
    mode_ids: set[str] | None = None,
) -> list[Violation]:
    validate = get_validate(config)
    pattern = excluded_by(file_path, validate.get("exclude", []))
    if pattern is not None:
        ## COUNTED (2.0.0, PG6): a declared exclusion is a file the gate did not check, and the
        ## report says so every run. It returned silently, so an excluded file vanished.
        logger.info("Skipping %s — matches exclude pattern '%s'", file_path, pattern)
        if skipped is not None:
            skipped.append("excluded by validate.exclude")
        return []
    skip = gate_exclusion(file_path)
    if skip is not None:
        logger.info("Skipping %s — %s", file_path, skip)
        if skipped is not None:
            skipped.append(skip)
        return []

    ## clew#69: the file's profile. `none` is not checked and is named in the skip report.
    profile, chosen_by = profile_match(file_path, validate.get("paths"))
    if profile == "none":
        logger.info("Skipping %s — profile none (%s)", file_path, chosen_by)
        if skipped is not None:
            skipped.append(f"profile none ({chosen_by})")
        return []

    if profile == "patch":
        return check_patch_header(
            file_path,
            Path(file_path).read_text(errors="replace"),
            validate.get("patches") or {},
            req_ids,
        )
    functions = parse_source_file(file_path, config)
    if profile == "kernel-doc" and functions is not None:
        return check_kernel_doc(functions, file_path, Path(file_path).read_text(errors="replace"))
    if functions is None:
        logger.debug("Skipping %s — no matching language config", file_path)
        ## REPORTED ONLY WHEN THE GATE SHIPS A LANGUAGE FOR IT (group A, 1.1.0 merge review).
        ## `rust`, `javascript` and `typescript` are opt-in, so a repository with `.rs` files
        ## and no `rust:` in its `guard:` section was checked by nothing and told so by
        ## nothing. A README is not something the gate failed to check, which is why this asks
        ## `unconfigured_language` rather than reporting every unmatched extension.
        unconfigured = unconfigured_language(config, file_path)
        if unconfigured is not None and skipped is not None:
            skipped.append(f"no `{unconfigured}` language configured — the gate ships one")
        return []

    violations: list[Violation] = []
    content: str | None = None
    try:
        content = Path(file_path).read_text(errors="replace")
        violations.extend(check_file_presence(file_path, content, config))
    except OSError:
        pass
    violations.extend(check_presence(functions, file_path, config, content))
    if content is not None:
        violations.extend(check_return_presence(functions, file_path, config, content))
    violations.extend(check_tags(functions, file_path, config))
    violations.extend(check_req_coverage(functions, file_path, config))
    if content is not None:
        violations.extend(check_bus_tags(functions, file_path, config, content.splitlines()))
    for func in functions:
        violations.extend(check_unknown_tags(func, file_path, config))
        violations.extend(check_removed_tags(func, file_path, config))
        violations.extend(check_exemption_reasons(func, file_path, config))
        violations.extend(check_duplicate_tags(func, file_path, config))
        violations.extend(check_req_exists(func, file_path, config, req_ids))
        violations.extend(check_fails_when_exists(func, file_path, config, mode_ids))
        if content is not None:
            violations.extend(
                check_fails_when_markers(func, file_path, content.splitlines(), mode_ids)
            )

    if not no_git and content is not None:
        head_content = get_file_at_revision(file_path)
        head_functions = (
            parse_content_for_file(file_path, head_content, config)
            if head_content is not None
            else None
        )
        violations.extend(
            check_version_staleness(
                functions, file_path, config, content, head_functions, head_content
            )
        )

    return violations


## @brief Report, on the default surface, the files the gate did not check.
#  @details A skip is logged at INFO and `_setup_logging` pins WARNING without `-v`, so
#  before 1.1.0 the gate exited 0 in silence for a tree it had never read. The exit code is
#  what an owner acts on; anything that narrows what the code covers has to arrive beside it.
#  Phrased after the index's `_apply_toolchain_exclusions` line, which reports the same
#  decision for the same reason on the build side.
#  @version 1.0
#  @utility
def _report_skips(skipped: list[str]) -> None:
    if not skipped:
        return
    counts = Counter(skipped)
    detail = ", ".join(f"{count} {reason}" for reason, count in sorted(counts.items()))
    print(f"clew guard: {len(skipped)} file(s) not checked ({detail})", file=sys.stderr)


## @brief Validate a list of files and report violations.
#  @details The choke point both entry paths use (`validate` and pre-commit mode), which is
#  why the skip report lives here rather than in either caller.
#  v1.4: external catalogues' ids join the local catalogue's (GH #68).
#  v1.5: the local catalogue's `satisfies` links are checked (GH #68).
#  v1.6: reads the top-level requirements: section (2.0.0, R5-CFG F7)
#  v1.7: an absent parent catalogue's links are unchecked, not refused (2.1, #73 item 3)
#  v1.8: loads the catalogue's declared failure modes for `@fails_when` (2.2)
#  v1.9: the master table's row ids are known `satisfies` targets (clew#85 item 3)
#  @version 1.9
#  @utility
def _validate_files(
    file_paths: list[str],
    config: dict[str, Any],
    no_git: bool = False,
) -> list[Violation]:
    from .impact import (
        load_external_requirements,
        load_failure_mode_ids,
        load_master_ids,
        load_requirements_full,
    )

    # THE LOCAL CATALOGUE AND EVERY EXTERNAL ONE (GH #68). The set is passed even when EMPTY —
    # catalogues were looked for and none exists — so the check reports each tag as uncheckable
    # rather than passing it; None is reserved for "no catalogue information supplied".
    local = load_requirements_full(config)
    ## #73 item 3 (2.1): a parent catalogue not cloned here is recorded, not refused.
    unchecked: list[str] = []
    req_ids = set(local) | set(load_external_requirements(config, unchecked))
    ## clew#85 item 3: a `satisfies` link may name a row of the in-repository product table.
    req_ids |= load_master_ids(config)
    # GH #68: every `satisfies` link of the local catalogue must land in some catalogue.
    catalog_file = get_requirements(config).get("file", "")
    violations: list[Violation] = check_satisfies(local, req_ids, catalog_file, unchecked)
    ## 2.2: the failure modes the local catalogue declares, for `@fails_when`.
    mode_ids = load_failure_mode_ids(config)
    skipped: list[str] = []
    for file_path in file_paths:
        if not Path(file_path).exists():
            logger.warning("File not found: %s", file_path)
            continue
        violations.extend(
            validate_file(
                file_path,
                config,
                no_git=no_git,
                req_ids=req_ids,
                skipped=skipped,
                mode_ids=mode_ids,
            )
        )
    _report_skips(skipped)
    return violations


## @brief Print violations and return exit code.
#  v1.1: a machine format (sarif, gitlab, github) goes to stdout, whole, even when empty; the
#  human lines and the count stay on stderr. The exit code is the same either way (2.0.0, S1).
#  @version 1.1
#  @utility
def _report_violations(violations: list[Violation], output_format: str = "text") -> int:
    if output_format != "text":
        sys.stdout.write(render(violations, output_format))
    else:
        for v in violations:
            print(v, file=sys.stderr)
    if violations:
        print(f"\nclew guard: {len(violations)} violation(s) found", file=sys.stderr)
    return 1 if violations else 0


## @brief Run validation checks on all specified files and report violations.
#  v1.5: routes --format; no files still emits an empty document (2.0.0, S1)
#  @version 1.5
#  @req REQ-DDB-GUARD-001
#  @return Exit code: 0 if no violations, 1 if violations found
def run_validate(args: argparse.Namespace, config: dict[str, Any]) -> int:
    files = args.files or []
    if not files:
        logger.warning("No files specified for validation")
        # Still a document in a machine format: an empty log, not a missing one.
        return _report_violations([], getattr(args, "output_format", "text"))
    # Resolve here too: this path previously skipped resolution entirely, so the
    # documented `doxygen-guard validate` invocation ran with no @req coverage gate.
    resolve_version_gate(config)
    cli_excludes = getattr(args, "exclude", [])
    if cli_excludes:
        validate = config.setdefault("validate", {})
        existing = validate.get("exclude", [])
        validate["exclude"] = existing + cli_excludes
    return _report_violations(
        _validate_files(files, config, no_git=args.no_git),
        getattr(args, "output_format", "text"),
    )


## @brief Detect version from git describe --tags.
#  @version 2.2
#  @utility
def _detect_git_version() -> str | None:
    try:
        result = subprocess.run(
            ## `git_argv`, found by `tests/test_security_surface.py` rather than by reading:
            ## this site was missed when the other four were routed, which is the whole reason
            ## that test asserts over the source instead of per call site.
            git_argv("describe", "--tags", "--abbrev=0"),
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
            env=git_env(),
        )
        return result.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        logger.warning("Could not detect version from git tags")
        return None


## @brief Detect version from CMakeLists.txt project() directive.
#  @version 2.1
#  @utility
def _detect_cmake_version() -> str | None:
    try:
        cmake = Path("CMakeLists.txt").read_text()
        match = re.search(r"project\s*\([^)]*VERSION\s+([\d.]+)", cmake)
        return f"v{match.group(1)}" if match else None
    except (OSError, re.error):
        logger.warning("Could not detect version from CMakeLists.txt")
        return None


## @brief Resolve the current project version from config, git tag, or CMake.
#  v1.4: reads validate.current_version (2.0.0, R5-CFG F14)
#  @version 1.4
#  @utility
def _detect_current_version(config: dict[str, Any]) -> str | None:
    version_str = get_validate(config).get("current_version")
    if not version_str:
        return None
    detectors = {"auto:git": _detect_git_version, "auto:cmake": _detect_cmake_version}
    detector = detectors.get(version_str)
    return detector() if detector else version_str


## @brief Resolve the version gate in place, failing if it is declared but unresolvable.
#  v1.1: reads validate.current_version (2.0.0, R5-CFG F14)
#  @version 1.1
#  @req REQ-DDB-GUARD-014
def resolve_version_gate(config: dict[str, Any]) -> None:
    declared = get_validate(config).get("current_version")
    if not declared:
        logger.info("No version gate declared; all catalogued requirements are active")
        return

    resolved = _detect_current_version(config)
    if not resolved:
        # Previously this just skipped, leaving current_version as the literal
        # "auto:git". parse_version then failed, every requirement filtered out as
        # not-yet-active, and the @req coverage gate silently disabled itself while
        # reporting success — worst on shallow CI clones with no tags.
        logger.error("Version gate %r declared but could not be resolved", declared)
        raise ConfigError(
            f"validate.current_version is {declared!r} but no version "
            f"could be resolved. On a shallow or tagless clone, fetch tags "
            f"(git fetch --tags) or set a literal version."
        )

    logger.info("Version gate resolved: %s -> %s", declared, resolved)
    config.setdefault("validate", {})["_current_version_resolved"] = resolved


## @brief Run all configured checks in pre-commit mode (no subcommand).
#  v2.7: one report directory, guard.impact.report_dir; the writer is shared (2.0.0, R5-CFG F9)
#  v2.8: diffs against guard.impact.base (2.0.0, R5-CFG W8)
#  v2.9: runs the coverage gate (2.0.0, PG3)
#  v2.10: writes the full report: tests, via, unmapped (entropic)
#  @version 2.10
#  @req REQ-DDB-GUARD-001
#  @return Exit code: 0 if no violations, 1 if violations found
def run_precommit(file_paths: list[str], config: dict[str, Any]) -> int:
    logger.info("Pre-commit mode: %d file(s)", len(file_paths))
    logger.info("Config: impact.report_dir=%s", report_dir(config))

    resolve_version_gate(config)

    rc = _report_violations(_validate_files(file_paths, config))

    base_dir = report_dir(config)
    validate_output_path(base_dir)

    if get_requirements(config):
        ## THE HOOK WRITES THE SUBCOMMAND'S REPORT (2.2; entropic, after clew#74): it built the
        ## 2.0.0 entries alone, so its impact.json had no covering tests, `via` or unmapped lists.
        diff_range = get_branch_diff_range(impact_base(config))
        entries, extras = impact_report(
            file_paths, config, staged=not diff_range, diff_range=diff_range or None
        )
        ## THE FULL WRITE PATH IS VALIDATED, not just `output_dir` (1.1.0 audit, M5). The
        ## check above covers `out/`; the writes land in `out/impact/`, so a committed
        ## `out/impact -> ../../elsewhere` passed it, `mkdir(exist_ok=True)` followed the
        ## symlink, and the gate wrote the report outside the repository and `git add`ed it —
        ## as the committing user, configured by the branch under review. Same validation the
        ## sibling in `_run_impact_command` already applies to its `output.file`.
        git_add([str(p) for p in _write_report(entries, base_dir, extras)])
        print(format_markdown(entries, extras), file=sys.stderr)

    ## COVERAGE IS PART OF THE HOOK (2.0.0, PG3, owner): uncovered catalog entries, `req` tag naming
    ## no entry, and a ratio below the declared floor fail the commit, so coverage is never a
    ## separate manual step. Run over the repository (pre-commit's working directory).
    return max(rc, _coverage_gate(config))


## @brief Run the coverage gate for the pre-commit hook.
#  @details Only when the repository declares a catalog or a ratio floor: without either there is
#  nothing to cover. The traceability line is printed every run, pass or fail; the full report
#  only when the gate fails.
#  @version 1.0
#  @req REQ-DDB-GUARD-022
#  @return 1 when the gate fails, else 0
def _coverage_gate(config: dict[str, Any]) -> int:
    from .coverage import analyze_coverage, coverage_gaps, format_coverage_text, traceability_line

    floor = (config.get("coverage") or {}).get("min_req_ratio")
    if not get_requirements(config) and floor is None:
        return 0
    report = analyze_coverage(["."], config)
    failed = coverage_gaps(report)
    print(
        format_coverage_text(report) if failed else traceability_line(report["traceability"]),
        file=sys.stderr,
    )
    return 1 if failed else 0


_HELP_FLAGS = frozenset(("-h", "--help"))


## @brief Detect whether the first positional arg is a known subcommand.
#  @version 1.1
#  @utility
def _has_subcommand(raw_argv: list[str]) -> bool:
    return _first_positional(raw_argv) in _SUBCOMMANDS


## @brief Return the first positional arg, ignoring flags and their values.
#  @version 1.0
#  @utility
#  @return The first positional argument, or None if the argv is all flags
def _first_positional(raw_argv: list[str]) -> str | None:
    skip_next = False
    for arg in raw_argv:
        if skip_next:
            skip_next = False
            continue
        if arg in _FLAGS_WITH_VALUE:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        return arg
    return None


## @brief Reject retired subcommands loudly instead of treating them as file paths.
#  @version 1.0
#  @req REQ-DDB-GUARD-013
#  @return Exit code 1 if a retired subcommand was invoked, else None
def _check_retired_subcommand(raw_argv: list[str]) -> int | None:
    first = _first_positional(raw_argv)
    reason = _RETIRED_SUBCOMMANDS.get(first) if first else None
    if reason is None:
        return None
    logger.error("Retired subcommand invoked: %s", first)
    print(f"clew guard: the '{first}' subcommand was removed — {reason}", file=sys.stderr)
    return 1


## @brief Parse pre-commit mode args (no subcommand) into components.
#  @version 1.0
#  @utility
def _parse_precommit_args(
    raw_argv: list[str],
) -> tuple[Path | None, list[str], bool]:
    config_path = None
    file_paths: list[str] = []
    verbose = False
    i = 0
    while i < len(raw_argv):
        if raw_argv[i] == "--config" and i + 1 < len(raw_argv):
            config_path = Path(raw_argv[i + 1])
            i += 2
        elif raw_argv[i] in ("-v", "--verbose"):
            verbose = True
            i += 1
        elif raw_argv[i].startswith("-"):
            i += 1
        else:
            file_paths.append(raw_argv[i])
            i += 1
    return config_path, file_paths, verbose


## @brief Execute the impact subcommand.
#  v1.5: prints by default, --write writes into report_dir (2.0.0, R5-CFG F9)
#  v1.6: the full report — covering tests, `via`, unmapped (2.1, clew#74)
#  @version 1.6
#  @req REQ-DDB-GUARD-010
#  @return Exit code: 0 on success, 1 if output path is invalid
def _run_impact_command(args: argparse.Namespace, config: dict[str, Any]) -> int:
    file_paths = args.files or []
    entries, extras = impact_report(
        file_paths=file_paths,
        config=config,
        staged=args.staged,
        diff_range=args.diff_range,
    )
    if args.write:
        for written in _write_report(entries, report_dir(config), extras):
            print(f"Wrote report: {written.resolve()}")
    else:
        print(format_report(entries, args.output_format, extras))
    return 0


## @brief Write the impact report's markdown and JSON into the report directory.
#  @details THE FULL WRITE PATH IS VALIDATED, not just the directory (1.1.0 audit, M5): a
#  committed `out/impact -> ../../elsewhere` passed a directory-only check, `mkdir` followed the
#  symlink, and the gate wrote outside the repository as the committing user. One writer now
#  serves the hook and `clew guard impact --write`, so the two cannot drift (R5-CFG F9).
#  v1.1: the extras (unmapped changes and files) are written too (2.1, clew#74)
#  @version 1.1
#  @utility
#  @return The two paths written
def _write_report(entries: list[Any], base_dir: str, extras: Any = None) -> list[Path]:
    out = Path(base_dir)
    md_path, json_path = out / REPORT_MARKDOWN, out / REPORT_JSON
    validate_output_path(str(md_path))
    validate_output_path(str(json_path))
    out.mkdir(parents=True, exist_ok=True)
    md_path.write_text(format_markdown(entries, extras))
    json_path.write_text(format_json(entries, extras))
    return [md_path, json_path]


## @brief Configure logging based on verbosity flag.
#  @version 1.0
#  @utility
def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")


## @brief Run the coverage subcommand.
#  v1.2: passes --variant (clew#85 item 1)
#  @version 1.2
#  @utility
def _run_coverage_command(args: argparse.Namespace, config: dict[str, Any]) -> int:
    from .coverage import run_coverage

    return run_coverage(
        args.source_dirs, config, args.output_format, getattr(args, "variant", None)
    )


## @brief Emit the consumer contract as JSON.
#  @version 1.0
#  @req REQ-DDB-GUARD-015
#  @return Exit code 0
def _run_config_command(args: argparse.Namespace, config: dict[str, Any]) -> int:
    from .contract import (
        build_effective_contract,
        build_schema_contract,
        render,
    )

    payload = build_schema_contract() if args.schema else build_effective_contract(config)
    print(render(payload))
    return 0


## @brief Emit the exact post-exclude file set the gate walks, as JSON.
#  @version 1.0
#  @req REQ-DDB-GUARD-015
#  @return Exit code 0
def _run_files_command(args: argparse.Namespace, config: dict[str, Any]) -> int:
    from .contract import build_files_contract, render

    print(render(build_files_contract(args.source_dirs, config)))
    return 0


## @brief Emit the Doxyfile fragment for the current config.
#  @version 1.0
#  @req REQ-DDB-GUARD-017
#  @return Exit code 0
def _run_doxyfile_command(_args: argparse.Namespace, config: dict[str, Any]) -> int:
    from .doxyfile import build_fragment

    print(build_fragment(config), end="")
    return 0


## @brief Dispatch an explicit subcommand to its handler.
#  @version 1.3
#  @utility
def _dispatch_subcommand(args: argparse.Namespace, config: dict[str, Any]) -> int:
    handlers = {
        "validate": lambda: run_validate(args, config),
        "impact": lambda: _run_impact_command(args, config),
        "coverage": lambda: _run_coverage_command(args, config),
        "config": lambda: _run_config_command(args, config),
        "files": lambda: _run_files_command(args, config),
        "doxyfile": lambda: _run_doxyfile_command(args, config),
    }
    handler = handlers.get(args.command)
    if handler:
        return handler()
    return 1


## @brief Parse arguments and dispatch to the appropriate subcommand.
#  @version 2.0
#  @utility
def main(argv: list[str] | None = None) -> int:
    raw_argv = list(argv if argv is not None else sys.argv[1:])

    retired = _check_retired_subcommand(raw_argv)
    if retired is not None:
        return retired

    try:
        return _run(raw_argv)
    except GuardError as e:
        print(f"clew guard: {e.details()}", file=sys.stderr)
        return 1


## @brief Load config and dispatch, letting GuardError propagate to the CLI boundary.
#  @details `--help` without a subcommand used to fall into pre-commit mode, which skips
#  unknown flags: asking for help ran the gate over nothing and wrote an impact report.
#  @version 1.1
#  @utility
def _run(raw_argv: list[str]) -> int:
    if not _has_subcommand(raw_argv) and _HELP_FLAGS.intersection(raw_argv):
        build_parser().print_help()
        return 0
    if not _has_subcommand(raw_argv):
        config_path, file_paths, verbose = _parse_precommit_args(raw_argv)
        _setup_logging(verbose)
        return run_precommit(file_paths, load_config(config_path))

    parser = build_parser()
    args = parser.parse_args(raw_argv)
    _setup_logging(args.verbose)
    return _dispatch_subcommand(args, load_config(args.config))


## @brief Wrapper for setuptools console_scripts entry point.
#  @version 1.0
#  @utility
def cli_main() -> None:
    sys.exit(main())


if __name__ == "__main__":
    cli_main()
