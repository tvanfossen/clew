# #90 Field soak of the release candidate

status: approved in outline (owner Q/A 2026-12-04); after 3.0.0
milestone: v3.1.0

## Problem
The grid measures answers to fixed questions, one agent at a time, against pinned checkouts. It
says nothing about clew as it actually runs: several sessions at once on several repositories,
sharing one daemon, editing their trees while the index keeps up. Three of the 3.0.0 release
criteria are about exactly that, and no grid figure answers them:
- no heavy CPU load from stale processes across repositories;
- updates cleanly, quickly, efficiently;
- indexes efficiently.

## Change
A live soak on the release candidate, after the grid (roadmap order, step 7). It reports
telemetry and observations, never hypothesis figures.

1. **Sessions.** Each runs a real task in its own worktree of a real repository: a small fix or
   feature that edits code and asks questions about it. Three sessions per repository:
   - **Haiku, clew only:** the clew tools, no shell search;
   - **Haiku, blended:** clew plus shell;
   - **Sonnet, shell only:** no clew tools, as the reference.
2. **Repositories.** The four grid targets at their current heads, not the grid's pins.
3. **Phases**, one shared daemon throughout:
   - **idle:** sessions open and waiting;
   - **moderate:** one task at a time per repository;
   - **heavy:** every session working at once;
   - **cool-down:** all sessions idle until the daemon and its builds go quiet.
4. **Measured,** with the methods already in the tree:
   - cpu-s per phase, from the 2.3 quiet-bench method: the daemon, its builds, and any process
     that outlives its session;
   - refresh latency after each edit, in the fast and full tiers, from the daemon's own metrics
     (`index(action='metrics')`, clew#89);
   - full and cold build time and peak RSS per repository, with `refresh_bench`;
   - an upgrade from a 2.x index and daemon to the candidate with no manual step: does the
     first query rebuild, and does the old daemon idle out?
5. **One document per session,** from one template and stamped with the candidate's sha:
   - the task and its outcome;
   - the tool calls, by kind;
   - anything that went wrong (a stale answer, a refusal, a hang), with evidence;
   - the session's own notes on what clew did well and badly.

   A pinned judge (the grid's, `claude-sonnet-5-5`) reads every document against the same short
   rubric. Its notes are reported beside the session's own, never merged into a score.

## Not changed
- No figure from the soak enters the grid's hypothesis tables.
- The candidate is not patched during the soak; a defect found becomes a v2.10.0 row.

## Tests
- The session template and the telemetry collector are scripts in `acceptance/operational/`, with
  a test on a fixture: a session document renders with every field, and a phase's cpu-s is
  computed from a recorded sample.

## Measurement
Per phase: cpu-s, refresh latency (median and worst), and processes alive after cool-down. Per
repository: build time and peak RSS, and the upgrade path's result. Per session: the document.

## Decisions for the owner
1. **Repositories.** The four grid targets at head (recommended: they already have checkouts and
   known scale), or others you name.
2. **Tasks.** I propose one task per repository from its open issues or roadmap, and you approve
   the list before the soak (recommended), or you supply the tasks.
3. **Phase lengths.** 30 minutes idle, 1 hour moderate, 1 hour heavy, 30 minutes cool-down
   (recommended: long enough for the 30-minute daemon idle-out to show), or other lengths.
4. **When.** After the grid's report, on the release candidate (recommended, the roadmap's
   order), or overlapping the grid's grading.

## Owner's answers (2026-12-04), which reshape the draft above
- **Not acceptance.** "This was more of an actual usage question/plan than an acceptance grid":
  it runs after 3.0.0, and nothing from it enters a grid.
- **Tasks are real.** The repository's own open Claude session creates real tasks. Each session
  type implements a task independently of the others, and the owning session accepts one
  session's change as a genuine piece of work it needed done.
- **Phases** 30 minutes idle, 1 hour moderate, 1 hour heavy, 30 minutes cool-down.
- Repositories: not chosen; settled when the soak is planned, with the owning sessions.
