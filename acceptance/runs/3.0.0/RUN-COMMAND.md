# The exact commands

Every command below runs only on the owner's explicit approval, after a confirmed usage reset.

## Pre-flight (no agent calls)

```bash
cd /home/tvanfossen/Projects/clew
.venv/bin/python -m acceptance.matrix --out acceptance/runs/3.0.0 \
    --only mbedtls entropic self mattermost --models claude-sonnet-5-5 claude-haiku-5-5 \
    --replicates 5 --seed 7 --provision-only
```

## The dry run: one replicate of every cell, kept as replicate 1

```bash
cd /home/tvanfossen/Projects/clew
.venv/bin/python -m acceptance.matrix --out acceptance/runs/3.0.0 \
    --only mbedtls entropic self mattermost --models claude-sonnet-5-5 claude-haiku-5-5 \
    --replicates 1 --seed 7 --jobs 4 --resume
```

Record its throughput in PRE-REGISTRATION.md before going on.

## The grid: to 5 replicates, resuming from the dry run

```bash
cd /home/tvanfossen/Projects/clew
.venv/bin/python -m acceptance.matrix --out acceptance/runs/3.0.0 \
    --only mbedtls entropic self mattermost --models claude-sonnet-5-5 claude-haiku-5-5 \
    --replicates 5 --seed 7 --jobs 4 --resume
```

## Repair passes (judge errors from a usage window), per target, repeat until ≤ 2%

```bash
for t in mbedtls entropic self mattermost; do
  .venv/bin/python -m acceptance grade --rubric acceptance/targets/$t/questions.yaml \
      --answers acceptance/runs/3.0.0/$t/answers --jobs 4
done
.venv/bin/python scripts/judge_error_rate.py acceptance/runs/3.0.0
.venv/bin/python scripts/prune_judge_sessions.py   # after EVERY grading pass
```

## The figures (per repository, per model)

```bash
.venv/bin/python scripts/gate_figures.py acceptance/runs/3.0.0
```
