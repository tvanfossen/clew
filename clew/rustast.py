# SPDX-License-Identifier: MIT
"""Rust definitions from the parse, for a repository the rustdoc tier does not build (clew#91).

2.4, owner Q/A 2026-11-30 (docs/proposals/91-rust-front-end.md). The rustdoc tier runs only for a
ROOT Cargo.toml with no Doxyfile, so a mixed repository on the doxygen tier had no Rust rows at all:
sassafras-class's portal/ crate (47 .rs files) had 0 path rows, and no AST layer saw them.

This walker feeds the parse-built front end (clew/synth.py) as jsast/shast/cmakeast do. It returns
the shared `{functions, classes}` payload plus `impls`, the `impl Trait for Type` pairs, which the
writer links across files once every compound is known.

ITEMS: `fn` (with a body, or a trait's bodiless signature written as a declaration), methods in
`impl` and `trait` blocks (owned by the impl's type or the trait), `struct`, `enum`, `trait` and
`mod`. `///` comments above an item are its documentation. Macro-generated items are not seen
(no expansion), which is disclosed.

NAMES ARE RUSTDOC'S: the caller supplies the file's module path (`crate::a::b`, from the nearest
Cargo.toml and the file's place in the crate), and an inline `mod x { ... }` extends it, so a
repository that moves to the rustdoc tier keeps its names.

@brief Rust definitions harvested from the syntax tree.
@version 1
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

## tree-sitter-rust's root node.
RUST_ROOT = "source_file"
## The compound kinds, as the rustdoc tier writes them (`rustdoc._COMPOUND_KIND_MAP`), plus `mod`.
_COMPOUND = {
    "struct_item": "struct",
    "enum_item": "enum",
    "trait_item": "interface",
    "mod_item": "namespace",
}
_PACKAGE_NAME = re.compile(r'^\s*name\s*=\s*"([^"]+)"', re.MULTILINE)


## @brief Whether a tree is Rust.
## @param tree A parsed tree.
## @return True for a `source_file` root holding a Rust item.
## @version 1
## @utility
def is_rust_tree(tree: Any) -> bool:
    """CMake's root is also `source_file`, so a Rust-only node kind settles it.

    @brief Rust test.
    @return Bool.
    """
    kinds = getattr(tree, "kinds", None) or ()
    rust = (
        "function_item",
        "struct_item",
        "enum_item",
        "trait_item",
        "mod_item",
        "impl_item",
        "use_declaration",
    )
    return tree.root_node.type == RUST_ROOT and any(k in kinds for k in rust)


## @brief Text of a node.
## @param node A node or None.
## @param src The file's bytes.
## @return Its text, '' for None.
## @version 1
## @utility
def _text(node: Any, src: bytes) -> str:
    """@brief Text. @return Str."""
    return "" if node is None else src[node.start_byte : node.end_byte].decode("utf-8", "replace")


## @brief The `///` documentation directly above an item.
## @param node The item.
## @param src The file's bytes.
## @return The comment text without its markers, '' when none.
## @version 1
## @utility
def _doc(node: Any, src: bytes) -> str:
    """Contiguous `///` lines immediately above, attributes (`#[...]`) skipped.

    @brief Doc comment.
    @return Text.
    """
    lines: list[str] = []
    prev = node.prev_sibling
    while prev is not None and prev.type in ("line_comment", "attribute_item"):
        text = _text(prev, src)
        if prev.type == "line_comment":
            if not text.startswith("///") or text.startswith("////"):
                break
            lines.append(text[3:].strip())
        prev = prev.prev_sibling
    return "\n".join(reversed(lines))


## @brief One function record in the shared payload shape.
## @param node A `function_item` or `function_signature_item`.
## @param src The file's bytes.
## @param owner The owning type or trait, '' for a free function.
## @param module The module path the item lives in.
## @return The record.
## @version 1
## @utility
def _function(node: Any, src: bytes, owner: str, module: str) -> dict[str, Any]:
    """@brief Function record. @return Dict."""
    return {
        "name": _text(node.child_by_field_name("name"), src),
        "cls": owner,
        "module": module,
        "line": node.start_point[0] + 1,
        "end": node.end_point[0] + 1,
        "col": node.start_point[1],
        "args": _text(node.child_by_field_name("parameters"), src),
        "ret": _text(node.child_by_field_name("return_type"), src),
        "static": 0,
        "doc": _doc(node, src),
        "decl": node.type == "function_signature_item",
    }


## @brief One compound record in the shared payload shape.
## @param node A struct, enum, trait or mod item.
## @param src The file's bytes.
## @param module The module path the item lives in.
## @return The record.
## @version 1
## @utility
def _compound(node: Any, src: bytes, module: str) -> dict[str, Any]:
    """@brief Compound record. @return Dict."""
    return {
        "name": _text(node.child_by_field_name("name"), src),
        "kind": _COMPOUND[node.type],
        "module": module,
        "line": node.start_point[0] + 1,
        "col": node.start_point[1],
        "outer": "",
        "doc": _doc(node, src),
        "bases": [],
    }


## @brief The bare type name an `impl` names: `impl<T> Foo<T>` -> `Foo`, `impl a::Foo` -> `Foo`.
## @param node A type node or None.
## @param src The file's bytes.
## @return The name, '' when none.
## @version 1
## @utility
def _type_name(node: Any, src: bytes) -> str:
    """@brief Type name. @return Str."""
    return _text(node, src).split("<", 1)[0].rsplit("::", 1)[-1].strip()


## @brief Every Rust definition in a tree.
## @param tree A Rust tree.
## @param src_bytes The file's bytes.
## @param module The file's module path (`crate::a::b`), '' when unknown.
## @return {functions, classes, impls}, rowid-free.
## @version 1
## @req REQ-DDB-PIPE-012
def harvest_definitions(tree: Any, src_bytes: bytes, module: str = "") -> dict[str, list[Any]]:
    """@brief Harvest Rust definitions. @return Payload."""
    out: dict[str, list[Any]] = {"functions": [], "classes": [], "impls": []}
    if tree.root_node.type != RUST_ROOT:
        return out
    stack: list[tuple[Any, str, str]] = [(c, module, "") for c in tree.root_node.named_children]
    while stack:
        node, mod, owner = stack.pop()
        _visit(node, src_bytes, mod, owner, out, stack)
    for key in ("functions", "classes"):
        out[key].sort(key=lambda r: (r["line"], r["name"]))
    return out


## @brief Record one item and queue its children.
## @param node The item.
## @param src The file's bytes.
## @param mod The module path in force.
## @param owner The enclosing impl type or trait, '' outside one.
## @param out The payload (mutated).
## @param stack The walk's work list (mutated).
## @return None.
## @version 1
## @utility
def _visit(node: Any, src: bytes, mod: str, owner: str, out: dict, stack: list) -> None:
    """@brief Visit one item. @return None."""
    kind = node.type
    if kind in ("function_item", "function_signature_item"):
        out["functions"].append(_function(node, src, owner, mod))
        return
    body = node.child_by_field_name("body")
    if kind in _COMPOUND:
        record = _compound(node, src, mod)
        out["classes"].append(record)
        inner = (
            (f"{mod}::{record['name']}" if mod else record["name"]) if kind == "mod_item" else mod
        )
        child_owner = record["name"] if kind == "trait_item" else ""
        if body is not None:
            stack.extend(
                (c, inner if kind == "mod_item" else mod, child_owner) for c in body.named_children
            )
        return
    if kind == "impl_item":
        target = _type_name(node.child_by_field_name("type"), src)
        trait = _type_name(node.child_by_field_name("trait"), src)
        if trait and target:
            out["impls"].append([target, trait])
        if body is not None:
            stack.extend((c, mod, target) for c in body.named_children)


## @brief A Cargo manifest's package name.
## @param text The Cargo.toml text.
## @return The `[package]` name with `-` as `_` (as rustc names the crate), '' when none.
## @version 1
## @utility
def crate_name(text: str) -> str:
    """READ BY PATTERN, NOT BY A TOML PARSER: the local gate is Python 3.10, which has no `tomllib`,
    and a package name is one `name = "..."` line under `[package]`.

    @brief Package name.
    @return Name.
    """
    section = text.split("[package]", 1)
    if len(section) < 2:
        return ""
    match = _PACKAGE_NAME.search(section[1].split("\n[", 1)[0])
    return match.group(1).replace("-", "_") if match else ""


## @brief A Rust file's module path within its crate.
## @param rel The file, relative to the crate's directory (`src/a/b.rs`).
## @param crate The crate name.
## @return `crate::a::b`; `src/lib.rs` / `src/main.rs` are the crate root, `x/mod.rs` is `x`.
## @version 1
## @utility
def module_path(rel: str, crate: str) -> str:
    """A file outside `src/` (an integration test, an example) is named by its path under the
    crate, which rustdoc would name as a separate crate; disclosed in the proposal.

    @brief Module path.
    @return Path.
    """
    parts = list(PurePosixPath(rel).with_suffix("").parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] in ("lib", "main", "mod"):
        parts = parts[:-1]
    return "::".join([crate, *parts]) if crate else "::".join(parts)
