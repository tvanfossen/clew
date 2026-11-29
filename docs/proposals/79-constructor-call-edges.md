# #79 Call edges to constructors

status: landed (2.4, see the commit 'feat(index): constructor call edges')
milestone: v2.4.0

## Problem
`clew guard impact` on entropic (clone 0e16557, whole history, at 2.3.0's C2 commit;
scratchpad c2-after.json) lists 52 unmapped functions under `include/`. 12 of them are
constructors, and 1 is a destructor (`~AuditLogger`). In every case the reason is "no @req caller
within 3 calls", because nothing records a call INTO a constructor.

The ways entropic constructs those 12 classes (grep of entropic 806c87e, `src/` and `include/`):

| Form | Example | Classes |
|---|---|---|
| A. member initialiser list | `engine.cpp:145` `token_counter_(loop_config.context_length)`; field `engine.h:2212` `TokenCounter token_counter_;` | TokenCounter, CompactionManager, ContextManager, ResponseGenerator |
| B. local declaration with arguments | `engine.cpp:3292` `DelegationManager mgr(run_child_loop_trampoline, ...)` | DelegationManager |
| C. temporary / functional cast | `server_manager.cpp:1070` `ReconnectPolicy(mcp_config_.reconnect)` | ReconnectPolicy |
| D. implicit default construction (a field never named in the init list) | `server_manager.h:501` `PermissionManager permissions_;` | PermissionManager, likely others |
| E. `std::make_unique<T>` (handled since gh#15) | `server_manager.cpp:1517` `make_unique<ExternalMCPClient>` | ExternalMCPClient: its edge exists, so it is unmapped for another reason, to be checked |
| F. implicit destruction | `~AuditLogger` | AuditLogger |

What exists today (`clew/call_edges.py`): `make_unique<T>` / `make_shared<T>` produce construction
edges (gh#15, fuzzy across overloads, with the decl/def pair collapsed to one resolved edge), and
`_auto_type` reads `new T` / casts, but only to infer a receiver's type, not to make an edge.

## Change
New construction call sites in the C++ AST harvest, all through the existing `construction=True`
path, so confidence follows gh#15's rule: a single constructor is `resolved`, and several overloads
of a constructor are `fuzzy`. A class no indexed constructor belongs to produces nothing (fail
closed, like a qualified miss).
- **A.** `field_initializer` in a constructor's `field_initializer_list`. The field's declared
  type is read from the class's field declarations (the C2 field harvest already parses them),
  then `T::T`. `std::unique_ptr<T>` / `optional<T>` fields produce no edge here; their
  construction is the `make_unique` site.
- **B.** `declaration` with an `init_declarator` whose value is an argument list or an initialiser
  list, and whose type is an indexed class.
- **C.** `call_expression` whose callee names an indexed class (functional cast), and `T{...}`
  compound literals.
- **new T(...)** produces an edge as well as the type inference it feeds today.
- **D / F (implicit lifetime)**: see the decisions below.

The shared-parse payload version is bumped (call_edges stage_version), so cached payloads are
re-parsed. `CLEW_BUILD_VERSION` does not move unless a table changes shape; it should not. The
edge `source` stays the AST source, and no served key is added.

## Not changed
- C has no constructors.
- Python `Cls()` already resolves to `__init__`. That is checked once and recorded, not changed.
- Implicit copies and moves are not modelled.

## Tests (RED first)
On a richdb C++ fixture, one test per form A, B, C and `new`: an edge from the enclosing function
to `T::T`. Two overloads give fuzzy edges, one gives a resolved edge. An unindexed class gives no
edge. A `unique_ptr<T>` field produces no init-list edge.

## Measurement
- entropic, whole history: unmapped `include/` 52 → ?, and the 12 constructors one by one.
- Call edges before and after on all 4 repositories; every edge lost or gained is vetted on a
  sample.
- Build time delta.
- Run after quiet hours.

## Decisions (owner Q/A 2026-11-29)
1. **Implicit default construction (D): EDGE** from each of the owning class's constructors to the
   field type's default constructor. A constructor that names the field in its init list takes
   form A instead.
2. **Destructors (F): REASON ONLY.** Reported as unmapped with the reason "destroyed implicitly
   (scope or owner)", and no edge.
