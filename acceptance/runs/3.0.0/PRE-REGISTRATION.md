# 3.0.0 — pre-registration

Written BEFORE generation, from docs/proposals/86-preregistration-3-0.md (owner Q/A 2026-12-04).
`tests/test_run_records.py::test_the_3_0_0_preregistration_pins_what_the_grid_runs` reads the
grader fingerprint, each rubric's judge, version and commit, and every command in RUN-COMMAND.md
from the tree, so this file cannot disagree with what the grid will run.

## What runs

- **clew under test:** 2.9.2, release commit `3877b9029b30d63c7912d1226d3c0f6ec9184fd4`. The
  harness records the tool commit as `clew_commit`, and a dirty tree is refused.
  The grid RUNS FROM the feat/2.1.0 commit that carries this file, so the records' `clew_commit`
  names that commit, not 3877b902. Its `clew/` tree is identical to 3877b902's:
  `git diff 3877b902 <clew_commit> -- clew/ pyproject.toml` is empty (checked 2026-12-06 at
  fd8c9952). Only acceptance data, tests and docs differ.
- **Answering models:** `claude-sonnet-5-5` and `claude-haiku-5-5`, both in one grid. Both are
  provider-canonical and float (`acceptance/modelpin.py`): disclosed, not controlled.
- **Judge:** `claude-sonnet-5-5`, k=3 (unchanged from 2.0.0; floats, disclosed).
- **Grader** fingerprint `1ac344ae8cf3` (unchanged from 2.0.0).
- **Arms:** baseline, index_only, index, for both models.
- **Targets and rubrics:** mattermost 2.0.0, mbedtls 4.0.0, entropic 4.0.0, self 8.0.0.
  - Self is re-pinned to the 2.9.2 release commit (rubric 8.0.0). Its old pin, a6dd8ed, was
    clew 1.0.39, so serving it would have measured 1.0.39 (owner 2026-12-04). Every self mark
    was re-verified at the new pin (#88's pre-grid step); the rubric's changelog lists each change.
  - The other three rubrics are unchanged.
- **Seed** 7.
- **Replicates 5, run to completion, no time bound** (owner 2026-12-04: "take it through
  completion fully"). The first pass is a ONE-REPLICATE DRY RUN of every cell (4 targets × 3
  arms × 2 models, every question). It is kept as replicate 1. Its throughput (cells per hour,
  and tokens per cell by model and arm) is recorded below before replicate 2 starts. Never fewer
  than 3 replicates.

## Dry-run throughput

Recorded after the dry run, before replicate 2. Started 2026-12-06 (owner: "Already reset — start now"), right after a weekly usage reset.

## What is reported — figures, not verdicts

Per repository and per answering model, for index_only and index against baseline:
- total tokens, and output / cache-read / cache-create separately;
- separation (arm score − baseline score, points), overall and per question;
- wall time;
- judge error rate (repair passes until ≤ 2%) and split rate.

Model-against-model differences are context, never folded into a separation. The release decision
is the owner's; this run states no pass or miss and no tolerance band.

## The audit (#88)

After grading, every question below target, for both models and both clew arms, is audited on
three things: how it is built, the answer as executed, and the judge's grading. Below target
means a negative separation on a question, or tokens above baseline for a repository. An
instrument fault found there is corrected in its rubric (sourced, version bumped) and regraded,
and the figures are reported before and after the correction, side by side.
