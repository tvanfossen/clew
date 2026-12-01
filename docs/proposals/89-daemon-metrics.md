# #89 The shared daemon counts its own use

status: approved (owner Q/A 2026-11-30)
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
