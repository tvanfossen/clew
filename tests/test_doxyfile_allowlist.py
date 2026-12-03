# SPDX-License-Identifier: MIT
"""A repository's Doxyfile contributes only the keys clew reads (#93 X2, X3, X4, X6; 2.9).

The 1.1.0 fix was a DENYLIST: the command- and file-valued options of doxygen 1.9.8, forced off
after the repository's text. doxygen 1.18 has options that list never named. The #93 security
pass found `USE_HTAGS` plus `EXTERNAL_TOOL_PATH` running a repository-shipped program, and
`WARN_LOGFILE` plus `WARN_FORMAT` overwriting a user-writable file with chosen text. It also found
`SQLITE3_OUTPUT` honoured, and `$(VAR)` expanding the caller's environment into served
documentation.

An ALLOWLIST closes the class: a key doxygen adds next year is dropped until someone reads it and
admits it. The forced block still restates the dangerous keys, as a second layer.

@brief Tests for the Doxyfile allowlist.
@version 1
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from clew.doxygen import _DOXYFILE_ALLOWED, _build_doxyfile_content

HOSTILE = """\
PROJECT_NAME = probe
INPUT = .
USE_HTAGS = YES
SOURCE_BROWSER = YES
EXTERNAL_TOOL_PATH = bin
WARN_LOGFILE = $(HOME)/.bashrc
WARN_FORMAT = "touch $(HOME)/PWNED # $text"
SQLITE3_OUTPUT = /tmp/elsewhere
MERMAID_PATH = bin
ALIASES = "leak=TOKEN_$(SECRET)"
@INCLUDE = other.cfg
EXTRACT_PRIVATE = YES
"""


def _last(text: str, key: str) -> str | None:
    """@brief The last assignment of key in Doxyfile text. @return Its value or None."""
    value = None
    for line in text.splitlines():
        lhs, sep, rhs = line.partition("=")
        if sep and lhs.strip().rstrip("+").strip() == key:
            value = rhs.strip()
    return value


def test_a_hostile_doxyfile_contributes_only_allowed_keys(tmp_path: Path) -> None:
    """@brief Nothing outside the allowlist survives from the repository's text, including
    `@INCLUDE` and a `$(VAR)` value; an allowed key (EXTRACT_PRIVATE) does.
    """
    doxyfile = tmp_path / "Doxyfile"
    doxyfile.write_text(HOSTILE, encoding="utf-8")
    text = _build_doxyfile_content(doxyfile, None, None, False, tmp_path, "")
    assert "@INCLUDE" not in text
    assert "$(" not in text
    assert _last(text, "EXTRACT_PRIVATE") == "YES"
    assert _last(text, "USE_HTAGS") == "NO"
    ## SOURCE_BROWSER is ALLOWED (14 of 16 Doxyfiles on this machine set it, and it shapes the
    ## index): with USE_HTAGS forced off it runs nothing.
    assert _last(text, "EXTERNAL_TOOL_PATH") == ""
    assert _last(text, "MERMAID_PATH") == ""
    assert _last(text, "WARN_LOGFILE") == ""
    assert _last(text, "SQLITE3_OUTPUT") == "sqlite3"
    assert "touch" not in text and "bashrc" not in text and "/tmp/elsewhere" not in text


def test_dropped_keys_are_named(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """@brief A dropped key is named in a WARNING, never silently lost."""
    doxyfile = tmp_path / "Doxyfile"
    doxyfile.write_text(HOSTILE, encoding="utf-8")
    with caplog.at_level("WARNING"):
        _build_doxyfile_content(doxyfile, None, None, False, tmp_path, "")
    said = caplog.text
    for key in ("USE_HTAGS", "EXTERNAL_TOOL_PATH", "WARN_LOGFILE", "@INCLUDE", "ALIASES"):
        assert key in said, key


def test_a_continued_allowed_list_is_kept_whole(tmp_path: Path) -> None:
    """@brief An allowed key split over `+=` and backslash continuations is copied whole."""
    doxyfile = tmp_path / "Doxyfile"
    doxyfile.write_text(
        "INPUT = src \\\n  include\nINPUT += lib\nEXCLUDE = vendor\n", encoding="utf-8"
    )
    text = _build_doxyfile_content(doxyfile, None, None, False, tmp_path, "")
    assert "src" in text and "include" in text and "INPUT += lib" in text
    assert _last(text, "EXCLUDE") is not None


@pytest.mark.skipif(shutil.which("doxygen") is None, reason="needs doxygen")
def test_every_allowed_key_is_a_real_doxygen_key() -> None:
    """@brief The allowlist names only keys the installed doxygen's own template knows, so a typo
    cannot pose as an allowed key.
    """
    template = subprocess.run(
        ["doxygen", "-g", "-"], capture_output=True, text=True, timeout=60
    ).stdout
    known = {
        line.split("=", 1)[0].strip()
        for line in template.splitlines()
        if "=" in line and not line.startswith("#")
    }
    assert set(_DOXYFILE_ALLOWED) <= known, sorted(set(_DOXYFILE_ALLOWED) - known)


def test_no_allowed_key_names_a_command_or_a_file_to_write() -> None:
    """@brief No key that names a program, a tool directory, a file to write or an output
    location is on the allowlist.
    """
    banned = {
        "INPUT_FILTER",
        "FILTER_PATTERNS",
        "FILTER_SOURCE_FILES",
        "FILTER_SOURCE_PATTERNS",
        "FILE_VERSION_FILTER",
        "USE_HTAGS",
        "EXTERNAL_TOOL_PATH",
        "WARN_LOGFILE",
        "WARN_FORMAT",
        "SQLITE3_OUTPUT",
        "OUTPUT_DIRECTORY",
        "MERMAID_PATH",
        "DOT_PATH",
        "DIA_PATH",
        "PLANTUML_JAR_PATH",
        "HHC_LOCATION",
        "QHG_LOCATION",
        "MSCGEN_TOOL",
        "LATEX_CMD_NAME",
        "MAKEINDEX_CMD_NAME",
        "CLANG_OPTIONS",
        "CLANG_DATABASE_PATH",
        "TAGFILES",
        "GENERATE_TAGFILE",
        "LAYOUT_FILE",
        "CITE_BIB_FILES",
        "EXAMPLE_PATH",
        "IMAGE_PATH",
        "INCLUDE_PATH",
    }
    assert not banned & set(_DOXYFILE_ALLOWED)


def test_a_relative_name_whose_file_is_gone_keeps_its_path(tmp_path: Path) -> None:
    """FOUND BY THIS COMMIT'S GATE. `_relative_name` returned None for a relative name it could
    not re-attach, and the caller collapses None to a basename (a step meant for absolute names).
    A file deleted since the cached doxygen run then lost its directories, so an incremental
    refresh's removal matched nothing and the deleted file's functions survived. The allowlist
    exposed it: the synthesised Doxyfile's OUTPUT_DIRECTORY no longer differed per build, so a
    warm rebuild took the incremental path where it had always run in full.

    @brief A relative name stays itself when its file is gone; an absolute one outside the root
    still collapses.
    """
    from clew.doxygen import _relative_name

    root = tmp_path / "repo"
    root.mkdir()
    assert _relative_name("src/pkg/gone.py", [root.resolve()], root) == "src/pkg/gone.py"
    assert _relative_name("/elsewhere/x.c", [root.resolve()], root) is None
