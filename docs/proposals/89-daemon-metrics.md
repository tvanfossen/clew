# #89 The shared daemon counts its own use

status: landed (2.5)
milestone: v2.5.0

## Problem
One daemon serves every project on a machine (2.3), and a shared host (#71) serves many users.
Nothing records what it does: how often each tool is asked, for which project, how long it
takes, how large the replies are, how often it errors, or what refreshes cost. Scraping `ps` and
transcripts cannot attribute load when one process serves every project. The 3.0.0 field soak
(#90) needs these figures as its primary data.

## Change
- The daemon records, per minute bucket:
  - per project and tool: request count, total and maximum latency, reply bytes, error count;
  - per target: refresh count and refresh CPU-seconds.
- Stored in `metrics.sqlite` beside `daemon.json` (0600), pruned past 7 days. Request text and
  arguments are never stored, only counts, sizes and times.
- Read back by `index(action='metrics', since=...)`, an index action and not a new tool, and by
  `clew host metrics --since <time>` for scripts and the soak. Figures are totals over the window
  with per-minute series. A window with no requests says so (absent, never zero-filled).

## Not changed
- No telemetry leaves the machine.
- No per-user identity beyond the project the request names (and, under #71 part C, the token's
  label).

## Tests (RED first)
- Two tool calls for two projects are counted separately, with bytes and latency.
- An error is counted.
- A refresh's CPU-seconds are recorded against its target.
- Buckets past 7 days are pruned.
- The file is created 0600.
- No argument text appears anywhere in the file.
- `index(action='metrics')` over an empty window reports no data, not zeros.

## Measurement
The daemon under a scripted load (two sessions, two projects): the counts match the requests
sent; overhead per request is measured, with a target well under 1 ms.

## Decisions (owner Q/A 2026-11-30)
1. Read back through `index(action='metrics')` and a `clew host metrics` command.
2. Kept 7 days in per-minute buckets.
3. (owner Q/A 2026-12-01) `index(action='metrics')` reports a FIXED 24 h; `clew host metrics --since
   <hours>` takes any window. A `since` parameter measured 9,930 bytes of served tool surface against
   the 2.0.0 ceiling of 9,826 (tests/test_surface_2_0.py); the action alone measures 9,814.

## As built
- `clew/mcp_server/metrics.py`: `Metrics` (one connection, one lock), `record_call`,
  `record_refresh`, `window`, `report`. `metrics.sqlite` is created 0600, its WAL side files too.
- Calls are counted in the query-tool wrapper (`server._answering_with_refresh`) and around `index`,
  as tool name, project (the request's, else its `target`), latency, reply JSON bytes and an error
  flag. A metering failure is logged and never fails the call.
- Refresh CPU-seconds are `time.thread_time()` on the build's own thread (`server._metered`, through
  `_off_loop`), for both the fast tier and the full build.
- Only the daemon sets `server.METRICS` (`daemon._serve_locked`); a stdio server keeps nothing and
  says so.
- `clew host metrics [--since HOURS]` (`clew/host_command.py`) reads the daemon directory of this
  clew version and never creates the file.

## Measured
- Overhead, `.claude/tmp/r5/metrics_overhead.py` (2,000 `_meter_call`s, about 8 KB replies, two
  projects and two tools, a fresh store on this machine's disk, load 0.6). The default rollback
  journal gave a 4.107 ms median and 6.897 ms p95, because every commit fsyncs. With WAL and
  `synchronous=NORMAL` it is a 0.054 ms median and 0.060 ms p95 (max 13.6 ms, one checkpoint).
  2,000 of 2,000 calls were counted.
- Counts: `tests/test_shared_proxy.py::test_the_daemon_counts_two_sessions_requests_per_project`.
  Two proxies for two projects send 3 and 2 dossier calls through one real daemon, and `clew host
  metrics` reports {alpha: 3, beta: 2}.
