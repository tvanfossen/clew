# SPDX-License-Identifier: MIT
"""OKLCH theming: a palette derived from a few base colours and a contrast target (clew#73, 2.4).

Owner-approved 2026-11-29 (docs/proposals/73-oklch-theming.md): "far easier to apply end user
specific themes". WCAG 2 contrast guaranteed and APCA reported; the default theme's drift from
today's look is accepted, each token beyond ΔE 2 disclosed; dark mode mirrors lightness, then
validates. Today's palette has two text pairs under their floors (light faint 2.79:1, warning
1.86:1) and accent == success in both modes.

@brief Tests for OKLCH colour math and palette derivation.
@version 1
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from clew.wiki.oklch import apca, contrast, from_hex, gamut_map, in_gamut, oklch_to_srgb, to_hex
from clew.wiki.palette import DEFAULT_BASE, Base, distance, palette

ROOT = Path(__file__).resolve().parents[1]
## `warning` is non-text (WCAG 1.4.11's 3:1; owner Q/A 2026-11-30).
_FLOORS = {"ink": 7.0, "faint": 3.0, "warning": 3.0}


@pytest.mark.parametrize(
    "hex_", ["#F2E7CB", "#2A2118", "#3D6B2E", "#A03A26", "#2F6690", "#000000", "#FFFFFF"]
)
def test_hex_round_trips_through_oklch(hex_: str) -> None:
    """@brief sRGB -> OKLCH -> sRGB returns the same colour."""
    assert to_hex(from_hex(hex_)) == hex_


def test_contrast_and_apca_reference_values() -> None:
    """@brief Black on white is 21:1 (WCAG) and about Lc 106 (APCA)."""
    black, white = from_hex("#000000"), from_hex("#FFFFFF")
    assert contrast(black, white) == pytest.approx(21.0, abs=0.01)
    assert apca(black, white) == pytest.approx(106.0, abs=0.5)


def test_an_out_of_gamut_colour_is_mapped_keeping_lightness_and_hue() -> None:
    """@brief Chroma drops until it is displayable; L and h stay."""
    vivid = (0.7, 0.4, 140.0)
    assert not in_gamut(oklch_to_srgb(vivid))
    mapped = gamut_map(vivid)
    assert in_gamut(oklch_to_srgb(mapped)) and mapped[0] == 0.7 and mapped[2] == 140.0


def test_the_default_palette_meets_every_floor_in_both_modes() -> None:
    """@brief ink 7:1, faint 3:1, every other text pair AA, light and dark."""
    _, report, warnings = palette(Base(**DEFAULT_BASE))
    under = [r for r in report if r[3] < _FLOORS.get(r[1], 4.5)]
    assert under == [] and warnings == [], (under, warnings)


def test_status_colours_are_distinct_from_the_accent_and_each_other() -> None:
    """@brief OKLab distance >= 0.08; today success IS the accent in both modes."""
    hexes, _, _ = palette(Base(**DEFAULT_BASE))
    for mode, tokens in hexes.items():
        words = ["accent", "error", "warning", "success", "info"]
        for i, a in enumerate(words):
            for b in words[i + 1 :]:
                gap = distance(from_hex(tokens[a]), from_hex(tokens[b]))
                assert gap >= 0.08, (mode, a, b, gap)


def test_clew_css_holds_the_default_palette() -> None:
    """@brief The stylesheet's tokens are the derivation's output, in both modes: the file cannot
    drift from the rule that made it.
    """
    from clew.wiki.config import PALETTE

    css = (ROOT / "clew" / "wiki" / "themes" / "clew" / "static" / "clew.css").read_text()
    hexes, _, _ = palette(Base(**DEFAULT_BASE))
    light = css.split(":root{", 1)[1].split("}", 1)[0]
    dark = css.split('@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){', 1)[
        1
    ].split("}", 1)[0]
    for mode, block in (("light", light), ("dark", dark)):
        found = dict(re.findall(r"--([a-z0-9]+):(#[0-9A-Fa-f]{6})", block))
        expected = {PALETTE[word]: value for word, value in hexes[mode].items()}
        assert found == expected, (
            mode,
            {k: (found.get(k), v) for k, v in expected.items() if found.get(k) != v},
        )


def test_a_theme_of_base_colours_parses(tmp_path: Path) -> None:
    """@brief Lists are OKLCH base colours, strings stay explicit tokens; contrast and dark are
    accepted, a malformed base colour is refused by name.
    """
    from clew.wiki.config import load_wiki_config

    (tmp_path / ".clew.yaml").write_text(
        "wiki:\n  theme:\n    palette:\n      surface: [0.97, 0.01, 85]\n      ink: [0.22, 0.02, 70]\n"
        "      accent: [0.62, 0.12, 250]\n      contrast: 7.5\n      rule: '#123456'\n"
        "      dark: {surface: [0.2, 0.01, 85]}\n"
    )
    config, problems = load_wiki_config(tmp_path)
    assert problems == [], problems
    assert dict(config.theme.base)["accent"] == (0.62, 0.12, 250.0)
    assert config.theme.contrast == 7.5 and dict(config.theme.base_dark)["surface"] == (
        0.2,
        0.01,
        85.0,
    )
    (tmp_path / ".clew.yaml").write_text("wiki:\n  theme:\n    palette:\n      accent: [2, 0.1]\n")
    _, problems = load_wiki_config(tmp_path)
    assert any("accent" in p and "OKLCH" in p for p in problems), problems


def test_a_base_colour_theme_writes_both_modes_and_explicit_tokens_win(tmp_path: Path) -> None:
    """@brief clew-theme.css carries a derived light and dark palette; a hex token overrides."""
    from clew.wiki.config import ThemeSpec
    from clew.wiki.theme import _clew_assets

    spec = ThemeSpec(
        base=(
            ("surface", (0.97, 0.01, 85.0)),
            ("ink", (0.22, 0.02, 70.0)),
            ("accent", (0.62, 0.12, 250.0)),
        ),
        palette=(("rule", "#123456"),),
        fonts=False,
    )
    css_files = _clew_assets(spec, tmp_path)
    text = (tmp_path / "clew-theme.css").read_text()
    assert css_files == ["clew-theme.css"]
    ## The stylesheet's own structure: light in :root, dark under the media query (the site sets
    ## data-theme only to force light).
    assert "prefers-color-scheme:dark" in text and ':root:not([data-theme="light"])' in text
    assert text.rstrip().endswith("--rule:#123456}") or "--rule:#123456" in text.rsplit("{", 1)[1]


def test_warning_is_a_non_text_colour_and_its_text_use_is_not() -> None:
    """@brief Owner Q/A 2026-11-30: `warning` meets 3:1 (it fills bars, chips and borders), so the
    light amber stays amber, and the one text rule that used it reads in ink_soft instead.
    """

    hexes, report, _ = palette(Base(**DEFAULT_BASE))
    light = {r[1]: r[3] for r in report if r[0] == "light"}
    assert 3.0 <= light["warning"] < 4.5, light["warning"]
    css = (ROOT / "clew" / "wiki" / "themes" / "clew" / "static" / "clew.css").read_text()
    rule = css.split(".pin-not-attributed{", 1)[1].split("}", 1)[0]
    assert "color:var(--ink2)" in rule and "var(--warn)" in rule
