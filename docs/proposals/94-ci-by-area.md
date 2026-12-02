# #94 CI split by functional area; the suite runs once per need, not once per leg

status: landed (2.6)
milestone: v2.6.0

## Problem
Measured on 2.5.0 (3fbffef3):
- **Per push.** The `gate` matrix (3.10 / 3.11 / 3.12) runs EVERY pre-commit hook, the full
  pytest included (both tiers), on each leg. The `wiki` job then runs the full suite a fourth
  time under coverage: 935–937 s on a normal runner and 1504 s on a slow one. The slow run hit the
  30-minute timeout, and a re-run passed.
- **Per release.** The release sha was tested three times: on the `main` push, on a pushed
  `release/2.5.0` branch (a process error, now a memory rule), and by `release.yml` calling
  `ci.yml` (`uses:`). That is 12 full-suite executions of one commit.
- **Where the time goes.** Locally (build/junit.xml, the D3 gate) the suite is 1,657 s. The
  integration tier is 984 s (59%), and four tests are 840 s:
  - the two opportunistic concurrent-build tests, 268 s and 252 s. They spawn `clew`
    subprocesses that index the whole checkout, which coverage does not trace, and they carry no
    `@req`;
  - conceptual search, 176 s;
  - the mattermost tree, 144 s.

  No other test file reaches 2%.

The matrix is intentional (`requires-python >=3.10`; 3.11 and 3.12 resolve different dependencies,
such as Sphinx 8.2.3, which has caught real defects). Running every hook and the integration
tier on every leg is not.

## Change
`.github/workflows/ci.yml`, with `scripts/run_tests.py` gaining tier and shard selection:

| job | what | runs on |
|---|---|---|
| `static` | `pre-commit run --all-files` with `SKIP=pytest` (every other hook) | py3.12, once |
| `unit` | `run_tests.py --tier unit` | matrix 3.10 / 3.11 / 3.12 |
| `integration (<area>)` | `run_tests.py --tier integration --area <area>`; areas named in `run_tests.py`, sized from measured durations | py3.12, one job per area, in parallel |
| `wiki` | `run_tests.py --tier unit --coverage`, plus the integration jobs' `junit` artifacts merged, then the site | py3.12, `needs: integration` |

- Each job's timeout is set from its own measured time, with the margin stated in a comment.
- The local gate is unchanged: the pre-commit `pytest` hook still runs both tiers, as AGENTS.md
  requires.
- `release.yml` stops calling `ci.yml`. It checks through the API that CI for the tagged sha
  completed `success` on `main`, and refuses to publish otherwise.

## Not changed
- No test is removed or skipped: every test still runs on every push, once.
- The wiki's evidence is the same tests' results: the unit tier with per-test coverage, and the
  integration tier's results from its own jobs.

## Tests
- `run_tests.py --tier/--area` selection is tested: every test file belongs to exactly one area,
  and an unassigned file fails the test, so a new integration file cannot silently run nowhere.
- The merged junit equals the union of the shards: no test is lost or counted twice.

## Measurement
The first run on a branch with `--durations=0` in every job gives each job's time and each area's
size before the timeouts are set. Then, per push: the wall clock to the slowest job, and the total
runner minutes, before and after.

## Decisions (owner Q/A 2026-12-01)
1. Split by area: static once; unit on the matrix; integration once, sharded; the wiki reuses
   the evidence.
2. Release reuses main's green CI run, and no release branch is pushed.
3. On the roadmap now, before 2.7.

## As built
- 17487e61: the layout. Pushed on feat/2.1.0 (owner Q/A 2026-12-01) for the measured first run.
- First run, 46809192485 on 17487e61, every job green:

  | job | minutes | tests |
  |---|---|---|
  | static (every hook but pytest) | 4.1 | — |
  | unit py3.10 / 3.11 / 3.12 | 4.3 / 6.7 / 6.8 | 3,929 passed + 2 skipped each, 81 deselected |
  | integration races / trees / pipeline | 8.4 / 6.1 / 3.7 | 3 / 12 / 66 |
  | wiki (after integration) | 9.8 | unit tier under coverage, 370 s |

  `merge_junit`: 4,012 cases from 4 shards, which is 3,931 unit + 81 integration. None lost, none
  doubled.
- Before and after, the 2.5.0 release-branch run (the fast one) against the run above:
  - wall clock to the last job: 21.8 min -> 18.2 min;
  - runner minutes summed: 76.8 -> 50.4;
  - longest job: 21.8 -> 9.8 min;
  - full-suite executions per push: 4 -> 1.

  At release, the 3 CI runs of one sha (12 suite runs) become 1 CI run: release.yml checks main's.
- Timeouts, set from that run at about 2.5x each job's time, which covers the 1.6x slow runner
  measured at 2.5.0:
  - static 15 min (measured 4.1);
  - unit 20 (6.8);
  - integration 20 (8.4);
  - wiki 25 (9.8).
