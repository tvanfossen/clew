# SPDX-License-Identifier: MIT
"""A full build over an existing index produces what a fresh full build produces (clew#78, 2.4).

The PR1 finding (2.0.0), reproduced on clew at e771557a (.claude/tmp/r5/repro78.py): after one
function was appended to a file, a rebuild over the previous index differed from a fresh build in
memberdef_param and xrefs. Three causes, each fixed in 2.4:
1. the splice relinked a NULL-defname parameter to another function's row;
2. doxygen's own Python parameter rows were lossy and varied with its input set (now from the
   parse);
3. references from the changed file to namespaces in other files were lost, because the subset
   lacked those files.
Through the real CLI and real doxygen, on a fixture holding all three shapes, the two databases
must agree table by table (`incremental_probe.whole_db_diff`, the repro's own comparison).

@brief The rebuild-over-existing invariance.
@version 1
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "incremental_probe", ROOT / "scripts" / "incremental_probe.py"
)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)

VOCAB = '''"""@brief The vocabulary."""

from . import context

## The context module, referenced from a variable initialiser (shape 3).
CONTEXT = context

## @brief A vocabulary.
## @version 1
## @utility
class Vocab:
    """@brief Vocab."""

    ## @brief One column (shape 2: doxygen drops `column`).
    ## @version 1
    ## @utility
    def check(self, column: str) -> str:
        """@brief Check. @return Str."""
        return column


## @brief Where it came from (shapes 1 and 2).
## @version 1
## @utility
def declaration_origin(source: object, section: str) -> str:
    """@brief Origin. @return Str."""
    return section
'''

CONTEXT = '''"""@brief Context."""


## @brief A page.
## @version 1
## @utility
def page_of(page: str, site: object) -> str:
    """@brief Page. @return Str."""
    return page
'''

ADDED = '''

## @brief Added by the edit.
## @version 1
## @utility
def added(x: int) -> int:
    """@brief Added. @return Int."""
    return x + 1
'''


def _repo(root: Path) -> Path:
    """@brief The fixture package. @return The repository."""
    pkg = root / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text('"""@brief Package."""\n')
    (pkg / "vocabulary.py").write_text(VOCAB)
    (pkg / "context.py").write_text(CONTEXT)
    return root


def _build(repo: Path, out: Path) -> None:
    """@brief One build through the CLI's pipeline. @return None."""
    from clew.cli import _build_argparser, _run_pipeline

    _run_pipeline(_build_argparser().parse_args(["--output", str(out), "--repo-root", str(repo)]))


def test_a_rebuild_over_an_existing_index_equals_a_fresh_build(tmp_path: Path) -> None:
    """@brief Build, edit (append a function), rebuild over it; against a fresh build of the
    edited tree: no table differs.
    """
    over = _repo(tmp_path / "over")
    _build(over, tmp_path / "over.db")
    with (over / "pkg" / "vocabulary.py").open("a") as fh:
        fh.write(ADDED)
    _build(over, tmp_path / "over.db")
    fresh = tmp_path / "fresh"
    shutil.copytree(over, fresh)
    _build(fresh, tmp_path / "fresh.db")
    assert probe.whole_db_diff(tmp_path / "over.db", tmp_path / "fresh.db") == []
