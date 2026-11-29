# Proposals

Every roadmap item ([../ROADMAP.md](../ROADMAP.md)) gets a proposal before any code is written.
The proposal is the thing the owner approves. Name the file `<issue>-<slug>.md`, for example
`77-concurrent-build-race.md`, and set the ROADMAP row to `proposed` with a link to it.

## Template

```markdown
# #<issue> <title>

status: proposed | approved | landed (<commit>) | withdrawn (<reason>)
milestone: v2.x.0

## Problem
What is wrong or missing, with the measurement that shows it: the target, the method and the
figure. A figure whose method cannot be reproduced does not belong here.

## Change
What changes: the files, the config keys, the served keys and the index tables. Say whether the
build version moves and whether any wire key changes (anything but additive needs the owner's
explicit ruling).

## Not changed
What this item deliberately leaves alone.

## Tests
The RED test(s) that specify the behaviour, written and shown failing before the fix.

## Measurement
How the result is measured once it lands, on which repositories.

## Decisions for the owner
Each open choice, with a recommendation. They are asked through Q/A, and the answers are
recorded here.
```

When the work lands, update `status:` with the commit, and set the ROADMAP row to `landed`. The
proposal stays in the tree afterwards as the record of why the change was made.
