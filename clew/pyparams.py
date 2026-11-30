# SPDX-License-Identifier: MIT
"""Python parameters from the parse, where doxygen's parameter rows disagree with the signature.

clew#78 part 2 (2.4, owner Q/A 2026-11-29: recover from the syntax tree). doxygen's sqlite3
output loses Python parameters, on a fresh build too. In its raw db for clew itself:
- `check(self, column: str)` has one row, `self`;
- `declaration_origin(source, section)` has `section` with no name;
- `__init__(self, name: str, event: bool, ...)` has no `str name`;
- `list[str] writers` is typed `list`.
`argsstring` is right in every case. clew inherits the loss, and `argc_of` (overload
narrowing in call_edges) counts these rows.

The parse is the authority for a Python `def`: its parameters are read here (name, annotation,
default, `*`/`**` prefix) and compared with doxygen's rows for the same function (file, `def`
line, name). Where they disagree in count or names, the function's `memberdef_param` rows are
rewritten from the parse, in doxygen's own shape for a parameter it does get right (`type` the
annotation as written, `declname` the name, `defval` the default). `defname` stays NULL, so no row
can collide on doxygen's unique `(type, defname)` index. The rewrite count is recorded in
`build_meta` (`py_params.rewritten`), so the index says how much of this layer is the parse's.

@brief Python parameter rows from the parse, where doxygen's are wrong.
@version 1
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ._common import logger
from .harvest import Harvester, run_harvest
from .vocabulary import STAGE_PY_PARAMS

## The build_meta key carrying how many functions' parameters came from the parse.
META_REWRITTEN = "py_params.rewritten"
_PREFIX = {"list_splat_pattern": "*", "dictionary_splat_pattern": "**"}
_SKIP = frozenset({"keyword_separator", "positional_separator", ",", "(", ")", "comment"})


## @brief Per-file harvester for Python parameters.
## @version 1
class _ParamHarvester(Harvester):
    """Rowid-free `[def line, name, [[name, annotation, default], ...]]`, cached on content.

    @brief Python parameter harvester.
    @version 1
    """

    stage = STAGE_PY_PARAMS
    stage_version = 1
    label = "python parameters"

    ## @brief Harvest one file's function parameters.
    ## @param tree The parsed tree.
    ## @param src_bytes The file's bytes.
    ## @return Definitions, empty for a non-Python tree.
    ## @version 1
    ## @req REQ-DDB-PIPE-013
    def harvest(self, tree: Any, src_bytes: bytes) -> Any:
        from .pyast import is_python_tree

        return harvest_params(tree, src_bytes) if is_python_tree(tree) else []


## @brief The parameter stage's harvester.
## @return A Harvester; built one way everywhere so the cache key agrees.
## @version 1
## @req REQ-DDB-PIPE-013
def param_harvester() -> Harvester:
    """@brief Build this stage's harvester."""
    return _ParamHarvester()


## @brief Text of a node.
## @param node A node or None.
## @param src_bytes The file's bytes.
## @return Its text, '' for None.
## @version 1
## @utility
def _text(node: Any, src_bytes: bytes) -> str:
    """@brief Text. @return Str."""
    if node is None:
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


## @brief One parameter node as [name, annotation, default].
## @param node A child of `parameters`.
## @param src_bytes The file's bytes.
## @return The triple, or None for a separator.
## @version 1
## @utility
def _param(node: Any, src_bytes: bytes) -> list[str] | None:
    """`x`, `x: T`, `x=v`, `x: T = v`, `*args`, `**kw` (and their typed forms).

    @brief One parameter.
    @return [name, annotation, default] or None.
    """
    kind = node.type
    if kind in _SKIP or not node.is_named:
        return None
    if kind == "identifier":
        return [_text(node, src_bytes), "", ""]
    if kind in _PREFIX:
        return [_PREFIX[kind] + _text(node.named_children[0], src_bytes), "", ""]
    name_node = node.child_by_field_name("name")
    if name_node is None and node.named_children:
        name_node = node.named_children[0]
    name = _text(name_node, src_bytes)
    if name_node is not None and name_node.type in _PREFIX:
        name = _PREFIX[name_node.type] + _text(name_node.named_children[0], src_bytes)
    return [
        name,
        _text(node.child_by_field_name("type"), src_bytes),
        _text(node.child_by_field_name("value"), src_bytes),
    ]


## @brief Every function's parameters in a Python tree.
## @param tree A Python tree.
## @param src_bytes The file's bytes.
## @return [[def line, name, params]], the line being the `def` line doxygen records.
## @version 1
## @req REQ-DDB-PIPE-013
def harvest_params(tree: Any, src_bytes: bytes) -> list[list[Any]]:
    """@brief Collect parameters. @return Definitions."""
    out: list[list[Any]] = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.type != "function_definition":
            continue
        name = node.child_by_field_name("name")
        params = node.child_by_field_name("parameters")
        if name is None or params is None:
            continue
        found = [p for p in (_param(c, src_bytes) for c in params.children) if p is not None]
        out.append([node.start_point[0] + 1, _text(name, src_bytes), found])
    return out


## @brief The parameter names doxygen recorded for one function, in link order.
## @param conn Open connection.
## @param rowid The function's memberdef row.
## @return Names (declname, else defname, else type).
## @version 1
## @utility
def _doxygen_names(conn: sqlite3.Connection, rowid: int) -> list[str]:
    """@brief Doxygen's names. @return Names."""
    return [
        str(declname or defname or type_ or "")
        for declname, defname, type_ in conn.execute(
            "SELECT p.declname, p.defname, p.type FROM memberdef_param x JOIN param p "
            "ON p.rowid = x.param_id WHERE x.memberdef_id = ? ORDER BY x.rowid",
            (rowid,),
        )
    ]


## @brief Replace one function's parameter rows with the parsed ones.
## @param conn Open connection.
## @param rowid The function's memberdef row.
## @param params [[name, annotation, default]].
## @return None.
## @version 1
## @utility
def _rewrite(conn: sqlite3.Connection, rowid: int, params: list[list[str]]) -> None:
    """A row is reused when one with the same values exists; `defname` NULL never collides.

    @brief Rewrite parameter rows.
    @return None.
    """
    conn.execute("DELETE FROM memberdef_param WHERE memberdef_id = ?", (rowid,))
    for name, annotation, default in params:
        row = conn.execute(
            "SELECT rowid FROM param WHERE type IS ? AND declname IS ? AND defname IS NULL "
            "AND defval IS ? AND attributes IS NULL AND array IS NULL AND briefdescription IS NULL",
            (annotation or None, name, default or None),
        ).fetchone()
        pid = (
            row[0]
            if row
            else conn.execute(
                "INSERT INTO param(type, declname, defval) VALUES (?, ?, ?)",
                (annotation or None, name, default or None),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO memberdef_param(memberdef_id, param_id) VALUES (?, ?)", (rowid, pid)
        )


## @brief Write the parse's parameters where doxygen's rows disagree with them.
## @param db_path The index being built.
## @param repo_root The repository.
## @param cache The incremental cache, or None.
## @return How many functions were rewritten.
## @version 1
## @req REQ-DDB-PIPE-013
def recover_python_params(db_path: Path, repo_root: Path, cache: Any = None) -> int:
    """@brief Recover Python parameters. @return Count."""
    conn = sqlite3.connect(str(db_path))
    rewritten = 0
    try:
        if not all(_table(conn, t) for t in ("param", "memberdef_param")):
            logger.info("python parameters: no doxygen parameter tables; nothing to recover")
            return 0
        ## The same DDL signature.py uses; this stage runs before it creates the table.
        conn.execute("CREATE TABLE IF NOT EXISTS build_meta (key TEXT PRIMARY KEY, value TEXT)")
        located: dict[tuple[int, int, str], list[int]] = {}
        for rowid, file_id, line, name in conn.execute(
            "SELECT rowid, COALESCE(NULLIF(bodyfile_id, 0), file_id), line, name FROM memberdef "
            "WHERE kind = 'function'"
        ):
            located.setdefault((int(file_id or 0), int(line or 0), str(name)), []).append(
                int(rowid)
            )
        for path_rowid, payload in run_harvest(conn, repo_root, param_harvester(), cache):
            for line, name, params in payload or ():
                for rowid in located.get((int(path_rowid), int(line), str(name)), ()):
                    if _doxygen_names(conn, rowid) != [p[0] for p in params]:
                        _rewrite(conn, rowid, params)
                        rewritten += 1
        ## A row no function links (the rewrite's leftovers, or a subset doxygen run's) is dead
        ## data, and it made a rebuilt index differ from a fresh one (clew#78 repro: 1 row).
        conn.execute("DELETE FROM param WHERE rowid NOT IN (SELECT param_id FROM memberdef_param)")
        conn.execute(
            "INSERT OR REPLACE INTO build_meta(key, value) VALUES (?, ?)",
            (META_REWRITTEN, str(rewritten)),
        )
        conn.commit()
    finally:
        conn.close()
    if rewritten:
        logger.info("python parameters: %d function(s) re-read from the parse", rewritten)
    return rewritten


## @brief Whether a table exists.
## @param conn Open connection.
## @param name Table name.
## @return Bool.
## @version 1
## @utility
def _table(conn: sqlite3.Connection, name: str) -> bool:
    """@brief Exists. @return Bool."""
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )
