# #72 Declared cross-system flows (items 1–3)

status: landed (2.6)
milestone: v2.6.0

## Problem
Every wiki flow is derived from the index (`clew/wiki/flow.py`: "EVERY STEP IS AN INDEX EDGE").
Its lanes are files, packages, threads or blocks of ONE repository.

The pilot repository behind #67 and #72 shows behaviour that crosses processes and machines:
app → cloud → library → device MCU, over MQTT topics and a device command interface. A call graph
can't derive that.
- It keeps about 105 such diagrams as structured YAML (`*.flow.yaml`) or PlantUML.
- It loses them all on adopting `clew wiki`.

Its own finding: matching a step to code by topic alone over-matches. One topic carries many
payloads, so unrelated requirements landed on one step.

What clew already has: author-declared `@emits` / `@handles` (and the `event_tags:` vocabulary),
imported from doxygen xrefitems into `shared_key_edges` with `edge_kind='event'` and the topic as
the key (`clew/event_edges.py`).

## Change
1. **Declared flow files.** `wiki.flows_declared: [docs/flows/**/*.flow.yaml]` (glob, in-tree).
   One file is one flow:
   ```yaml
   title: Device provisioning
   intent: how a new device is claimed     # optional, as on derived flows
   participants:
     - {id: app,   kind: actor,   label: Mobile app}
     - {id: cloud, kind: system,  label: Cloud}
     - {id: lib,   kind: library}            # this repository
     - {id: mcu,   kind: system,  label: MCU, box: Device}
   sequence:
     - step: {from: app, to: cloud, label: POST /provision}
     - step: {from: cloud, to: lib, bus: "MQTT:dev/+/provision", context: "op:claim"}
     - frame: {kind: loop, label: until acked, sequence: [ ... ]}  # loop|alt|opt|par|group
     - note: {over: [lib, mcu], text: keys never leave the device}
     - separator: Phase 2
     - activate: lib                    # and deactivate
   ```
   - Validated by one schema. Unknown keys are refused by name, with file:line.
   - Rendered by the existing sequence renderer, player, Mermaid, PUML and DOT exports, so a
     declared flow looks and plays like a derived one.
   - It is marked `declared` on its page. The `Flow` wire contract gains `declared: true` and
     `participants[].kind`, both additive.
2. **`clew wiki migrate-puml <in.puml>... --out DIR`.** It maps:
   - participant/actor/boundary/control/entity/database/collections/queue declarations, `as`
     aliases and `box`;
   - `->`/`-->`/`->>` messages with labels;
   - `loop`/`alt`/`else`/`opt`/`par`/`group`/`end`;
   - `note over|left|right` (one-line and blocks);
   - `== separator ==` and `activate`/`deactivate`;
   - `@startuml`/`@enduml`/`title`/`autonumber`, which are kept or ignored as stated.

   ANY OTHER LINE FAILS the file with its line number; nothing is written for it.
3. **Step → implementation.** A step whose `to` or `from` lane is `kind: library` and which names
   a `bus` resolves to this repository's functions with that topic:
   - `@handles` for an incoming step, `@emits` for an outgoing one, read from `shared_key_edges`
     event rows;
   - `context: "key:value"` narrows them to functions whose doc carries
     `@context <REQ-id> key:value`, a new tag, read the same way `@req` is;
   - then, as on derived flows: those functions' `@req` ids, the requirements' tests, and this
     run's results.

   Three cases are shown, never hidden:
   - a library step that resolves to nothing is an UNRESOLVED step, listed per flow and counted;
   - a step between two non-library lanes is labelled "outside this repository";
   - a step whose topic matches several functions with no `context` is listed as AMBIGUOUS, with
     the candidates.
4. **The ratchet.** `wiki.check.unresolved_steps: <N>`. `clew wiki check` fails when the measured
   count of unresolved library steps exceeds N. The repository lowers N as it closes gaps. Absent
   means reported, never enforced.
5. **The guard rule.** `guard.validate.bus_calls: [mqtt_publish, ...]`, declared. A function that
   calls one of these must carry an event tag (`@emits` / `@handles` or the repo's `event_tags:`),
   or the commit is refused with the call line. Without it, step linking degrades quietly.

Build version moves (`@context` rows). Served wire keys: none, except the additive `Flow` fields
above.

## Not changed
- Derived flows are unchanged. A declared flow never borrows index edges to fill a step.
- Matching never guesses: no topic wildcard expansion beyond MQTT `+`/`#` as written, and no name
  similarity.

## Tests
- Schema: a valid file round-trips; an unknown key fails with file:line.
- A declared flow renders: lanes, frames, notes, separator, activation; the Mermaid/PUML/DOT
  exports.
- `migrate-puml`: each construct maps; an unmappable line fails the file and writes nothing.
- Step resolution covers resolved, unresolved and ambiguous cases, `context` narrowing two
  same-topic handlers to one, and "outside this repository".
- Ratchet: N passes, N+1 fails, absent reports.
- Guard: a function calling a declared bus API without a tag is refused; with one it passes.

## Measurement
- No public repository with declared cross-system flows is in the measured set. Measurement is a
  fixture repo modelled on the issue's description, plus the pilot's own run if its owner shares
  the counts: flows migrated, steps resolved / unresolved / ambiguous.
- Derived flows on the four repositories render byte-identical before and after.

## Decisions for the owner
1. File shape: as above (participants plus a `sequence:` of step/note/frame/separator/activate,
   modelled on the pilot's) (recommended), or the pilot's exact schema if it can be shared.
2. Discriminator: a new `@context <REQ> key:value` tag as the issue proposes (recommended), or
   `context` matched against the existing `@req` id alone.
3. Ratchet storage: a number declared in `.clew.yaml` (recommended; a reviewed edit), or a
   generated baseline file the check rewrites.
4. Guard rule scope: declared bus-call names only (recommended), or also inferred from functions
   already tagged.

Owner Q/A 2026-12-01: approved as drafted. 1. the file shape above; 2. `@context <REQ> key:value`; 3. the ratchet is a number in `.clew.yaml`; 4. the guard rule covers declared bus-call names only.


## As built (in progress)
- D1 7b4d581a: the schema and its exports. D2 9c34abf0: pages. D3 d0e0bc73: `migrate-puml`.
- D4, DEVIATION FROM "read from `shared_key_edges` event rows", found while building it. Those
  rows are writer->reader PAIRS, and a cross-system step is ONE-SIDED inside the repository: the
  library `@handles` what the cloud emits, so no pair exists and the step could never resolve.
  `event_edges.import_event_edges` now also stores each function's own topic and role
  (`event_roles`) from the same harvest, plus every `@context` (`event_contexts`, read from the
  doc text as `@fails_when` is). Build version 15 -> 16, which this proposal already provided for.
- D4: five statuses (resolved, ambiguous, unresolved, outside, untagged). `untagged` is new: a
  library step that names no bus has nothing to resolve by, which is neither "unresolved" nor
  "outside".
- D5 (owner Q/A 2026-12-01): NO NEW KEY. The rule decision 4 asked for has shipped since 1.4.0 (W10,
  REQ-DDB-GUARD-026): `guard.validate.bus: {senders, handlers, vocabulary}`. A function calling a
  declared sender, or matching a handler glob, must carry an event tag or an exemption, naming a
  bus in the vocabulary. My proposal missed it because I did not check the guard before drafting;
  `guard.validate.bus_calls` would have been a second spelling of `validate.bus.senders`. Its
  tests are tests/guard/test_guard_bus.py. WIKI.md now points at it.
- D5 fix, found reading that rule. The gate takes a tag's bus as its FIRST WORD (`@handles MQTT
  dev/+/claim`), which the importer stores as "MQTT dev/+/claim". D4's matcher split the bus on
  `:` only, so a step written `MQTT:dev/+/claim` could never resolve against a tag written the
  gate's way. `stepresolve.bus_topic` now reads the bus as the first word or the text before `:`,
  case-insensitively.
