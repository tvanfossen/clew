# SPDX-License-Identifier: MIT
"""C++ construction as call edges: every way a constructor is called, not only `make_unique<T>`.

#79 (2.4, owner-approved 2026-11-29, docs/proposals/79-constructor-call-edges.md). `clew guard
impact` on entropic listed 12 constructors among the 52 unmapped `include/` functions, each "no
@req caller within 3 calls", because nothing recorded a call INTO them. gh#15 covered
`std::make_unique<T>` / `make_shared<T>`. The forms entropic actually uses were left out:

| form | entropic example (806c87e) |
|---|---|
| a member initialiser list | `engine.cpp:145` `token_counter_(loop_config.context_length)` |
| a local declaration | `engine.cpp:3292` `DelegationManager mgr(run_child_loop_trampoline, ...)` |
| a temporary | `server_manager.cpp:1070` `ReconnectPolicy(mcp_config_.reconnect)` |
| `new T(...)` | |
| a field the init list never names | `server_manager.h:501` `PermissionManager permissions_;` |

EVERY FORM IS A STATED FACT, never an inferred type. The class is written at the site (`T x(..)`,
`T(..)`, `new T`), or it is a field's DECLARED type read from the index. Each site is handed to
the existing gh#15 construction path with the qualifier `T::T`, which only a constructor of that
class can match. So a C file (no `::` names) and a class the index does not hold both produce
nothing, exactly as a qualified miss does: fail closed. One constructor gives a resolved edge,
several overloads give fuzzy edges, and a decl/def pair collapses to one.

`DelegationManager mgr(a, b);` IS THE MOST VEXING PARSE: tree-sitter reads it as a function
declaration with two parameters. Inside a function body a nested function declaration is
essentially never meant, so a declaration there is read as a construction. At namespace scope
it is left alone, where it really is a declaration.

DESTRUCTORS GET NO EDGE (owner): they run at scope exit or with their owner, and an edge from
every scope exit would be noise. The impact report names that reason instead.

@brief Construction sites (harvest) and their resolution to constructors (fold).
@version 1
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .vocabulary import CALL_SOURCE_AST

## The tenth element of a harvested site marking an init-list entry that names a FIELD (or a
## base class, or the class itself for a delegating constructor). Its class is resolved at fold
## time, because the field's declared type usually lives in another file (the header).
FIELD_SITE = "field"
## Node kinds only C++ produces. A tree holding none of them gets NO construction sites: C's
## `event_t ev;` has the same shape as C++'s `Foo x;` (the C-harvest pin caught 4 on csample),
## and Rust shares `field_initializer` for struct literals. A `.cpp` with none of these misses
## its declaration sites, which fails closed.
CPP_EVIDENCE = frozenset(
    {
        "namespace_definition",
        "class_specifier",
        "field_initializer_list",
        "qualified_identifier",
        "template_declaration",
        "template_function",
        "template_type",
        "new_expression",
        "delete_expression",
        "reference_declarator",
        "using_declaration",
        "alias_declaration",
        "access_specifier",
        "lambda_expression",
        "this",
        "nullptr",
        "destructor_name",
        "operator_name",
        "try_statement",
        "throw_statement",
        "for_range_loop",
        "placeholder_type_specifier",
        "raw_string_literal",
        "condition_clause",
    }
)
## Declaration types that name no class.
_NOT_A_CLASS_TYPES = frozenset(
    {"primitive_type", "placeholder_type_specifier", "sized_type_specifier"}
)
## Declarator kinds that hold an object (not a pointer or reference to one).
_OBJECT_DECLARATORS = frozenset({"identifier", "init_declarator", "function_declarator"})


## @brief The unqualified class name inside a written type, which is what `memberdef.name` holds.
## @param text A type as written, e.g. 'std::vector<int>'.
## @return The bare class name, e.g. 'vector'.
## @version 1
## @utility
def class_tail(text: str) -> str:
    """TEMPLATE ARGUMENTS ARE CUT BEFORE THE NAMESPACE TAIL IS TAKEN: `std::vector<int>` split on
    `::` last would yield `vector<int>`, and split on `<` last would reach into the argument and
    yield `int`. Cutting at the first `<` leaves `std::vector`, whose tail is the class.

    @brief Reduce a written type to its bare class name.
    @return The class name, possibly ''.
    """
    return text.split("<", 1)[0].strip().rsplit("::", 1)[-1].strip()


## @brief The qualifier that only a constructor of the written class can match.
## @param written The class as written, e.g. 'ns::Policy'.
## @return e.g. 'ns::Policy::Policy', or '' when no class name survives.
## @version 1
## @utility
def constructor_qualifier(written: str) -> str:
    """@brief `T::T`. @return Qualifier."""
    tail = class_tail(written)
    return f"{written.split('<', 1)[0].strip()}::{tail}" if tail else ""


## @brief Node text.
## @param node A node, or None.
## @param src_bytes The file's bytes.
## @return Its text, '' for None.
## @version 1
## @utility
def _text(node: Any, src_bytes: bytes) -> str:
    """@brief Text. @return Str."""
    if node is None:
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


## @brief How many arguments an argument or initialiser list carries.
## @param args The list node, or None.
## @return The count; 0 for None (a declaration with no list constructs with none).
## @version 1
## @utility
def _argc(args: Any) -> int:
    """@brief Named children. @return Count."""
    return 0 if args is None else sum(1 for c in args.children if c.is_named)


## @brief Whether a node sits inside a function body.
## @param node The node.
## @return True when a `compound_statement` encloses it.
## @version 1
## @utility
def _in_body(node: Any) -> bool:
    """@brief Inside a body. @return Bool."""
    parent = node.parent
    while parent is not None:
        if parent.type == "compound_statement":
            return True
        parent = parent.parent
    return False


## @brief One construction site in the harvested shape.
## @param written The class as written.
## @param node The node the construction is at.
## @param argc Its argument count.
## @return The site, or None when no class name survives.
## @version 1
## @utility
def _site(written: str, node: Any, argc: int) -> list[Any] | None:
    """@brief A gh#15-shaped site. @return Site or None."""
    qualifier = constructor_qualifier(written)
    if not qualifier:
        return None
    return [
        class_tail(written),
        node.start_point[0] + 1,
        CALL_SOURCE_AST,
        qualifier,
        "",
        argc,
        True,
    ]


## @brief The construction sites a local declaration states.
## @param node A `declaration` node.
## @param src_bytes The file's bytes.
## @return One site per object declarator; empty when the type names no class.
## @version 1
## @utility
def _declaration_sites(node: Any, src_bytes: bytes) -> list[list[Any]]:
    """`T a(1), b{2}, c;` constructs three objects. A pointer or reference declarator constructs
    nothing. `T x = expr;` is left to the expression: a temporary `T(..)` there is its own site.

    @brief Sites of one declaration.
    @return Sites.
    """
    type_node = node.child_by_field_name("type")
    if type_node is None or type_node.type in _NOT_A_CLASS_TYPES or not _in_body(node):
        return []
    written = _text(type_node, src_bytes)
    sites = []
    for declarator in node.children_by_field_name("declarator"):
        if declarator.type not in _OBJECT_DECLARATORS:
            continue
        argc = _declarator_argc(declarator)
        site = _site(written, declarator, argc) if argc is not None else None
        if site:
            sites.append(site)
    return sites


## @brief The arguments a declarator constructs its object with.
## @param declarator An object declarator.
## @return The count, or None when the declarator copies from an expression.
## @version 1
## @utility
def _declarator_argc(declarator: Any) -> int | None:
    """@brief Argc, or None for `= expr`. @return Count or None."""
    if declarator.type == "function_declarator":
        return _argc(declarator.child_by_field_name("parameters"))
    if declarator.type == "identifier":
        return 0
    value = declarator.child_by_field_name("value")
    if value is not None and value.type in ("argument_list", "initializer_list"):
        return _argc(value)
    return None


## @brief The construction sites one syntax node states, if it is a construction form.
## @param node Any node of a C/C++ tree.
## @param src_bytes The file's bytes.
## @return Sites in the harvested shape (empty for any other node).
## @version 1
## @req REQ-DDB-PIPE-003
def construction_sites(node: Any, src_bytes: bytes) -> list[list[Any]]:
    """A bare temporary `T(args)` is NOT handled here: it is an ordinary `call_expression`, and
    whether `T` is a class is only known at fold time (`bare_construction`).

    @brief Harvest-time construction sites.
    @return Sites.
    """
    kind = node.type
    if kind == "declaration":
        return _declaration_sites(node, src_bytes)
    if kind == "new_expression":
        site = _site(
            _text(node.child_by_field_name("type"), src_bytes),
            node,
            _argc(node.child_by_field_name("arguments")),
        )
        return [site] if site else []
    if kind == "compound_literal_expression":
        site = _site(
            _text(node.child_by_field_name("type"), src_bytes),
            node,
            _argc(node.child_by_field_name("value")),
        )
        return [site] if site else []
    if kind == "field_initializer":
        return _field_initializer_sites(node, src_bytes)
    return []


## @brief The site an init-list entry states: a field, base or delegated constructor by name.
## @param node A `field_initializer` node.
## @param src_bytes The file's bytes.
## @return One FIELD_SITE site, resolved at fold time.
## @version 1
## @utility
def _field_initializer_sites(node: Any, src_bytes: bytes) -> list[list[Any]]:
    """@brief Init-list site. @return Sites."""
    named = [c for c in node.children if c.is_named]
    if not named:
        return []
    name = _text(named[0], src_bytes)
    args = named[1] if len(named) > 1 else None
    line = node.start_point[0] + 1
    return [[name, line, CALL_SOURCE_AST, "", name, _argc(args), True, None, "", FIELD_SITE]]


## @brief Declared class-typed, non-static member variables per owning scope.
## @param conn Open connection to the database being built.
## @return {scope: {field name: written type}}; empty when the columns are missing.
## @version 1
## @req REQ-DDB-PIPE-003
def field_types(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """BY VALUE ONLY. A pointer, reference or smart-pointer field constructs no `T` when its owner
    is constructed (`std::unique_ptr<T>` reduces to `unique_ptr`, a class no index holds, so it
    falls out on its own; `*` and `&` are refused here).

    @brief Field types by owner.
    @return Mapping.
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(memberdef)")}
    if not {"type", "scope", "kind", "name"} <= columns:
        return {}
    static = " AND COALESCE(static, 0) IN (0, '0', 'no', '')" if "static" in columns else ""
    fields: dict[str, dict[str, str]] = {}
    for name, type_text, scope in conn.execute(
        "SELECT name, COALESCE(type, ''), COALESCE(scope, '') FROM memberdef "
        "WHERE kind = 'variable' AND scope <> ''" + static
    ):
        written = str(type_text).replace("mutable ", "").replace("const ", "").strip()
        if written and "*" not in written and "&" not in written and class_tail(written):
            fields.setdefault(str(scope), {})[str(name)] = written
    return fields


## @brief The qualifier for a bare call that names a class, when every candidate is its constructor.
## @param callee_name The bare callee.
## @param candidates The rowids bearing that name.
## @param definition_of rowid → doxygen definition.
## @return `T::T` when the call is a temporary `T(args)`, else ''.
## @version 1
## @req REQ-DDB-PIPE-003
def bare_construction(
    callee_name: str, candidates: list[int], definition_of: dict[int, str]
) -> str:
    """IN C++ `T(args)` WHERE T IS A CLASS IS A CONSTRUCTION, a grammar fact. It is recognised
    when every same-named candidate is a constructor of `T` (its definition ends `T::T`); one
    free function of that name and the call stays an ordinary call.

    @brief Temporary construction.
    @return Qualifier or ''.
    """
    suffix = f"{callee_name}::{callee_name}"
    if not candidates or not callee_name:
        return ""
    if all(str(definition_of.get(r, "")).endswith(suffix) for r in candidates):
        return suffix
    return ""


## @brief The class an init-list entry constructs, from the constructor's own class.
## @param name The entry's name (a field, a base class, or the class itself).
## @param owner The constructor's owning scope, e.g. 'entropic::AgentEngine'.
## @param fields_of `field_types` output.
## @param bases_of class → declared bases.
## @return The class as written, or '' when the entry names nothing resolvable.
## @version 1
## @req REQ-DDB-PIPE-003
def init_entry_class(
    name: str, owner: str, fields_of: dict[str, dict[str, str]], bases_of: dict[str, set[str]]
) -> str:
    """A FIELD first (its declared type), then a BASE the class declares, then the class itself
    (a delegating constructor). Nothing else is guessed.

    @brief Init-list entry class.
    @return Written class or ''.
    """
    written = fields_of.get(owner, {}).get(name, "")
    if written:
        return written
    bases = bases_of.get(owner, set()) | bases_of.get(class_tail(owner), set())
    if any(class_tail(b) == class_tail(name) for b in bases) or class_tail(owner) == class_tail(
        name
    ):
        return name
    return ""


## @brief The fields a constructor default-constructs: every by-value field its init list omits.
## @param owner The constructor's owning scope.
## @param named The names its init list gives.
## @param fields_of `field_types` output.
## @return Written field types, in field-name order; empty for a delegating constructor.
## @version 1
## @req REQ-DDB-PIPE-003
def implicit_fields(owner: str, named: set[str], fields_of: dict[str, dict[str, str]]) -> list[str]:
    """THE LANGUAGE CALLS THESE (owner Q/A 2026-11-29: an edge from each owning constructor). A
    constructor that delegates (its init list names its own class) constructs no field itself.

    @brief Implicitly default-constructed field types.
    @return Types.
    """
    if class_tail(owner) in {class_tail(n) for n in named}:
        return []
    own = fields_of.get(owner, {})
    return [own[f] for f in sorted(own) if f not in named]
