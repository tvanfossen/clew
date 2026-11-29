# SPDX-License-Identifier: MIT
"""Constructor call edges beyond make_unique (#79, approved 2026-11-29).

entropic constructs the classes its impact report left unmapped in ways the harvest did not record
as calls: a member initialiser list (`engine.cpp:145` `token_counter_(...)`), a local declaration
with arguments (`engine.cpp:3292` `DelegationManager mgr(...)`), a temporary
(`server_manager.cpp:1070` `ReconnectPolicy(...)`), and fields never named in an init list, which
the language default-constructs (`server_manager.h:501` `PermissionManager permissions_;`).

@brief Tests for the #79 construction forms.
@version 1
"""

from __future__ import annotations

from pathlib import Path

from clew.call_edges import _ast_harvest_calls
from clew.harvest import _ast_parse_one_file

_FORMS = """\
namespace entropic {
Engine::Engine(const Config& c)
    : Base(c.base),
      token_counter_(c.context_length),
      compaction_manager_(c.compaction, token_counter_) {
    DelegationManager mgr(run_child, this);
    auto p = ReconnectPolicy(c.reconnect);
    auto q = ReconnectPolicy{c.reconnect};
    Sampler* s = new Sampler(c.sampler);
    int n(3);
}
}
"""


def _sites(tmp_path: Path) -> list[list]:
    """@brief Harvest the fixture. @return Sites."""
    path = tmp_path / "e.cpp"
    path.write_text(_FORMS, encoding="utf-8")
    parsed = _ast_parse_one_file("e.cpp", path, {})
    assert parsed is not None
    tree, src = parsed
    return _ast_harvest_calls(tree, src)


def _constructions(sites: list[list]) -> dict[str, list]:
    """@brief Construction sites by callee. @return Map."""
    return {s[0]: s for s in sites if len(s) > 6 and s[6]}


def test_a_local_declaration_with_arguments_constructs_its_type(tmp_path: Path) -> None:
    """@brief `DelegationManager mgr(run_child, this);` is a call to DelegationManager's
    constructor with two arguments.
    """
    built = _constructions(_sites(tmp_path))
    assert "DelegationManager" in built, sorted(built)
    assert built["DelegationManager"][5] == 2


def test_a_braced_temporary_constructs_its_type(tmp_path: Path) -> None:
    """@brief `ReconnectPolicy{x}` constructs ReconnectPolicy at harvest. The parenthesised
    `ReconnectPolicy(x)` is an ordinary call there; the fold recognises it (below).
    """
    sites = [s for s in _sites(tmp_path) if s[0] == "ReconnectPolicy"]
    assert sorted(bool(s[6]) for s in sites) == [False, True], sites


def test_new_constructs_its_type(tmp_path: Path) -> None:
    """@brief `new Sampler(c.sampler)` constructs Sampler with one argument."""
    built = _constructions(_sites(tmp_path))
    assert "Sampler" in built and built["Sampler"][5] == 1, sorted(built)


def test_a_builtin_declaration_constructs_nothing(tmp_path: Path) -> None:
    """@brief `int n(3);` names no class: no construction site."""
    assert "int" not in _constructions(_sites(tmp_path))


def test_an_init_list_entry_is_a_field_construction_site(tmp_path: Path) -> None:
    """@brief `token_counter_(c.context_length)` is recorded as the construction of FIELD
    `token_counter_`. Its class is resolved at fold time from the field's declared type, which
    usually lives in another file (the header).
    """
    fields = [s for s in _sites(tmp_path) if len(s) > 9 and s[9] == "field"]
    assert {s[4] for s in fields} == {"Base", "token_counter_", "compaction_manager_"}, fields


# ── the fold: sites → edges, against hand-built index maps ─────────────────────────────

## Rowids: 1 Engine::Engine (the caller, lines 2-10), 10 TokenCounter::TokenCounter,
## 11 CompactionManager::CompactionManager, 12 DelegationManager ctor, 13/14 ReconnectPolicy
## overloads, 15 Sampler ctor, 16 PermissionManager ctor, 17 a free function `helper`.
_DEFINITIONS = {
    1: "entropic::Engine::Engine",
    10: "entropic::TokenCounter::TokenCounter",
    11: "entropic::CompactionManager::CompactionManager",
    12: "entropic::DelegationManager::DelegationManager",
    13: "entropic::ReconnectPolicy::ReconnectPolicy",
    14: "entropic::ReconnectPolicy::ReconnectPolicy",
    15: "entropic::Sampler::Sampler",
    16: "entropic::PermissionManager::PermissionManager",
    17: "void entropic::helper",
    18: "entropic::Base::Base",
    19: "void other::Base",
}
_NAMES = {
    "Engine": [1],
    "TokenCounter": [10],
    "CompactionManager": [11],
    "DelegationManager": [12],
    "ReconnectPolicy": [13, 14],
    "Sampler": [15],
    "PermissionManager": [16],
    "helper": [17],
    "Base": [18, 19],
}
_FIELDS = {
    "entropic::Engine": {
        "token_counter_": "TokenCounter",
        "compaction_manager_": "CompactionManager",
        "permissions_": "PermissionManager",
    }
}


def _fold(tmp_path: Path, fields=_FIELDS, scope="entropic::Engine") -> tuple[list, list]:
    """@brief Fold the fixture's sites for the Engine constructor. @return (resolved, fuzzy)."""
    from clew.call_edges import _fold_call_payload

    resolved: list = []
    fuzzy: list = []
    _fold_call_payload(
        _sites(tmp_path),
        [(1, "Engine", 2, 11)],
        _NAMES,
        resolved,
        fuzzy,
        _DEFINITIONS,
        scope_of={1: scope},
        fields_of=fields,
        bases_of={"entropic::Engine": {"entropic::Base"}},
    )
    return resolved, fuzzy


def test_every_form_reaches_its_constructor(tmp_path: Path) -> None:
    """@brief Init list (A), local declaration (B), temporaries (C), `new`, and the field the
    init list omits (D, owner Q/A: an edge from the owning constructor) all reach the class's
    constructor. One constructor is resolved; ReconnectPolicy's two overloads are fuzzy.
    """
    resolved, fuzzy = _fold(tmp_path)
    targets = {callee for _, callee, _ in resolved}
    assert {10, 11, 12, 15, 16} <= targets, resolved
    assert {13, 14} <= {callee for _, callee, _ in fuzzy}, fuzzy
    assert all(caller == 1 for caller, _, _ in resolved + fuzzy)


def test_a_free_function_sharing_no_class_name_is_untouched(tmp_path: Path) -> None:
    """@brief bare_construction needs EVERY candidate to be `T::T`; nothing here calls helper."""
    resolved, fuzzy = _fold(tmp_path)
    assert 17 not in {c for _, c, _ in resolved + fuzzy}


def test_init_list_fields_resolve_only_within_the_constructors_own_class(tmp_path: Path) -> None:
    """@brief The same field names declared by ANOTHER class give no init-list or implicit edges."""
    resolved, _ = _fold(tmp_path, fields={"other::Thing": _FIELDS["entropic::Engine"]})
    assert not {10, 11, 16} & {c for _, c, _ in resolved}, resolved


def test_a_delegating_constructor_constructs_no_field_implicitly() -> None:
    """@brief `Engine() : Engine(cfg) {}` hands field construction to the target constructor."""
    from clew.construction import implicit_fields

    assert implicit_fields("entropic::Engine", {"Engine"}, _FIELDS) == []
    assert implicit_fields("entropic::Engine", {"token_counter_"}, _FIELDS) == [
        "CompactionManager",
        "PermissionManager",
    ]


def test_a_base_class_entry_constructs_the_base(tmp_path: Path) -> None:
    """@brief `: Base(c.base)` constructs the declared base. The bare name `Base` is shared with
    a free function, so only the `Base::Base` qualifier the init-list rewrite adds resolves it.
    """
    resolved, fuzzy = _fold(tmp_path)
    assert (1, 18) in {(a, b) for a, b, _ in resolved}, resolved
    assert 19 not in {c for _, c, _ in resolved + fuzzy}


def test_a_field_the_init_list_names_is_constructed_once(tmp_path: Path) -> None:
    """@brief Named in the init list (A) means NOT also implicitly default-constructed (D)."""
    resolved, _ = _fold(tmp_path)
    assert [c for _, c, _ in resolved].count(10) == 1, resolved


def test_bare_construction_needs_every_candidate_to_be_the_constructor() -> None:
    """@brief `T(args)` is a temporary only when every same-named candidate is `T::T`."""
    from clew.construction import bare_construction

    assert bare_construction("Sampler", [15], _DEFINITIONS) == "Sampler::Sampler"
    assert bare_construction("Base", [18, 19], _DEFINITIONS) == ""
    assert bare_construction("helper", [17], _DEFINITIONS) == ""
    assert bare_construction("Nothing", [], _DEFINITIONS) == ""


def test_c_code_yields_no_construction_sites(tmp_path: Path) -> None:
    """@brief C's `event_t ev;` has the shape of C++'s `Foo x;`. A tree with no C++-only syntax
    gets no construction sites at all (the C-harvest pin in test_python_ast caught 4 on csample).
    """
    path = tmp_path / "m.c"
    path.write_text("int main(void) { event_t ev; struct box b; return 0; }\n", encoding="utf-8")
    tree, src = _ast_parse_one_file("m.c", path, {})
    assert not [s for s in _ast_harvest_calls(tree, src) if len(s) > 6 and s[6]]
