# #88 Audit of every below-target question in the 3.0.0 grid

status: approved (owner Q/A 2026-12-04)
milestone: v3.0.0

## Problem
The 2.0.0 grid had faults in its instrument that no one caught until a later review:
- self's index arms queried a different clew than the rubric graded;
- a share of self's marks were reached by almost no cell of any arm, though the facts were
  present at the pin (the 2.0.0 grid review; figures in acceptance/runs/2.0.0/).

Both were faults of the measurement, not of clew, and both read as clew losing points. Owner
2026-11-29: the next grid audits every question that scores below its target hypothesis value,
on three things: how the question is built, the answer as executed, and the judge's grading.

## Change
1. **Before the grid: self at its new pin.** #86 re-pins the self rubric to the 2.9 release
   commit. Every self mark is re-verified there: each fact and each set member is read at the pin,
   with file and line; marks that no longer hold are corrected and sourced; the rubric version
   bumps. `acceptance.grader.rubric validate` passes at the new pin. Other targets' rubrics are
   unchanged unless the audit below finds a fault.
2. **After grading: the below-target list.** For each repository, each graded model (Sonnet and
   Haiku) and each clew arm (index_only and index), against baseline on the same questions:
   - **quality:** a question whose separation is negative;
   - **cost:** a repository whose total tokens are above baseline.
3. **Three checks per below-target question,** each by reading, never by re-running generation:
   - **Construction:** does the question ask what its marks grade? Is every mark's fact present
     and reachable at the pin, by a shell agent and by an index agent? Are the marks no arm
     reaches listed, as the 2.0.0 review did?
   - **The answer as executed:** read the transcripts of the below-target cells. What did the
     agent call, what did the tools return, and where did the answer lose the mark? The outcome
     is one of: clew returned the wrong thing, clew lacked the fact, or the agent stopped early or
     misread a correct reply.
   - **The judge's grading:** re-read each lost mark against the answer. Was it lost fairly? Where
     a split vote or a wrong call shows, regrade (grading is additive, so the old pass stays).
4. **The report.** For each below-target question, the three findings with evidence (file:line,
   transcript excerpt, grade-pass id), each classed as:
   - an instrument fault (question, mark or judge);
   - a clew gap;
   - agent behaviour.
5. **What follows from it.**
   - Instrument faults are corrected in the rubric (sourced, version bumped) and regraded, and
     the figures are reported before and after the correction, side by side.
   - Clew gaps become v2.10.0 rows, each with its own proposal, and a second grid runs only if
     the owner decides those fixes warrant one (the roadmap's existing rule).
   - Agent behaviour is reported, not fixed by changing the instrument.

## Not changed
- Generation is never re-run for the audit; it reads what was generated.
- No question is dropped or re-weighted to raise a figure. A mark is changed only when it is
  shown wrong at the pin, with its source.

## Tests
- The self rubric validates at the 2.9 pin (`rubric validate`), and the pre-registration test
  (#86) reads its commit and version.
- A script that produces the below-target list from the grid's figures (`gate_figures`'s data),
  with a test on a fixture grid: the same list from the same figures, and both quality and cost
  rows.

## Measurement
Figures per repository and per model: how many questions were below target, and how many of
each class. Separations are reported before and after any rubric correction, never only after.

## Decisions for the owner (taken 2026-12-04)
1. **The target.** Per question, a negative index_only separation, and per repository,
   index_only tokens above baseline (recommended: the hypothesis is "no worse, for fewer
   tokens"). The alternatives are the pre-registered projections, or a band you name.
2. **Both models.** Audit the below-target questions for Sonnet and Haiku alike (recommended),
   or Haiku only, the model the hypothesis was first stated for.
3. **The `index` arm.** Audit index_only only (recommended: it is the hypothesis arm), or also
   `index`.

Answered: 1. a negative separation per question and tokens above baseline per repository;
2. Sonnet and Haiku; 3. both clew arms, index_only and index.
