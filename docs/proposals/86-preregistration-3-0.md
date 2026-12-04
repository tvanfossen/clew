# #86 Pre-registration for the 3.0.0 grid

status: landed (2.9.2)
milestone: v3.0.0

## Problem
The 3.0.0 regrade is the one grid this release line plans, run on 2.9 after the #93 security
pass. Owner 2026-11-29: Sonnet and Haiku as graded models, about a week of wall clock, and
everything that decides the figures recorded before generation starts. The 2.0.0 grid left three
gaps that this pre-registration has to close:
- **One graded model.** The 2.0.0 grid answered with `claude-haiku-5-5` only. 3.0.0's criteria
  ask for Sonnet and Haiku figures.
- **Self's index arms queried a different clew than the rubric graded.** Provisioning writes an
  MCP config whose command is the running venv's `clew-mcp`, which is the working tree, while the
  self rubric grades a pinned commit (2.0.0 grid review: an agent probed the live tool on self Q2).
- **N was not fitted to time.** Replicates were fixed at 5, and the grid spilled across several
  usage windows, with grading repaired in four passes.

## Change
1. **Models.** `--models claude-sonnet-5-5 claude-haiku-5-5` (the harness takes several). Both
   are provider-canonical and float (`acceptance/modelpin.py`); this is disclosed, not controlled,
   as in 2.0.0. The judge is unchanged, `claude-sonnet-5-5`, k=3.
2. **Arms, targets, seed.** As 2.0.0: baseline, index_only, index; mattermost, mbedtls, self,
   entropic; seed 7. Rubrics at their current versions, corrected by #88's audit before the run
   if it finds anything (the audit, not this proposal, decides rubric changes).
3. **Self re-pinned to 2.9 (owner Q/A 2026-12-04).** The self rubric pinned clew at a6dd8ed,
   clew 1.0.39 (2026-10-18). Serving that commit would have measured 1.0.39, not 2.9. Instead the
   self rubric's commit moves to the 2.9 release commit, with a version bump. Every self mark is
   re-verified at the new pin, as part of #88's audit. The tree's clew then serves questions about
   its own code: no skew, and no provisioning change.
4. **Run to completion, N = 5 (owner Q/A 2026-12-04: no time bound).** One replicate of every
   cell for both models (4 targets × 3 arms × 5 questions × 2 models = 120 cells) runs first. It
   measures throughput (cells per hour, and tokens per cell by model and arm) and is kept as
   replicate 1. The grid then runs to N = 5, the 2.0.0 grid's count, however long that takes,
   with grading repaired until judge errors are ≤ 2%. The dry run's figures go into the
   pre-registration before replicate 2.
5. **Recorded before generation.** `acceptance/runs/3.0.0/PRE-REGISTRATION.md` names the
   following, pinned by a test like 2.0.0's
   (`test_the_2_0_0_preregistration_pins_what_the_grid_runs`):
   - models, judge, grader fingerprint;
   - each rubric's version, the seed and N;
   - the clew commit and build version, and each rubric's pinned commit (self's is 2.9's).
6. **Reported: figures, no verdicts.** Per repo and per model, at hypothesis level:
   - total tokens and their parts against baseline;
   - separation per repo and per question;
   - wall time;
   - judge error rate (repair passes until ≤ 2%) and split rate.

   Model-against-model differences are reported as context, never folded into a separation.

## Not changed
- The grader and the judge prompt. Any change re-fingerprints the grader and is its own decision.
- The rubrics' questions, unless #88's audit changes them, with each change sourced.

## Tests
- The self rubric's commit is the 2.9 release commit, and the rubric validates at it
  (`acceptance.grader.rubric validate`), after #88 re-verifies its marks.
- RED: a pre-registration test that reads the models, N, rubric versions and commits and grader fingerprint from the tree and from RUN-COMMAND.md, as 2.0.0's does.

## Measurement
- The dry run's throughput, recorded in the pre-registration.
- The grid's own figures, reported as above.

## Decisions for the owner (taken 2026-12-04)
1. **The week.** Generation plus grading inside 7 days of wall clock, starting after a usage
   reset (recommended), or a different bound.
2. **Dry-run cells as replicate 1.** Keep them (recommended: same harness, same pins, nothing
   differs), or discard them and generate N fresh replicates.
3. **N floor.** If the fitted N comes out below 3, run 3 anyway and accept a longer wall clock
   (recommended: fewer than 3 replicates cannot show a spread), or run the fitted N.
4. **The `index` arm.** Keep all three arms for both models (recommended: it is the arm that
   tests a grep-trained model with clew added), or drop `index` for Sonnet to fit a larger N.

Answered:
1. No time bound: "take it through completion fully". N = 5, the 2.0.0 count, stated by me
   when the bound was removed; the owner may change it before replicate 2.
2. The dry-run cells are kept as replicate 1.
3. Never fewer than 3 replicates.
4. All three arms for both models.
5. Self is re-pinned to the 2.9 release commit rather than served at 1.0.39 (a6dd8ed).

## As built
- acceptance/runs/3.0.0/PRE-REGISTRATION.md and RUN-COMMAND.md:
  - clew 2.9.2 (3877b902), the models, judge, grader and rubric versions;
  - seed 7, N = 5 with the dry run kept as replicate 1;
  - the dry-run throughput section waits for the run.
- tests/test_run_records.py::test_the_3_0_0_preregistration_pins_what_the_grid_runs reads every
  pinned value from the tree. RED seen without the files.
- The self rubric is 8.0.0 at the 2.9.2 release commit. Every mark was re-verified there by three
  read-only reviews, each of the 93 refs was checked mechanically, and each changed mark was
  re-read. The re-verification found a real defect: an empty code search claimed a definitive
  absence. It was fixed and released as 2.9.2 first, so the rubric pins the fixed commit.
