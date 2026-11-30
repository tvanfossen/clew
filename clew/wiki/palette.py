# SPDX-License-Identifier: MIT
"""A wiki palette derived from a few OKLCH base colours and a contrast target (clew#73).

2.4, owner-approved 2026-11-29 (docs/proposals/73-oklch-theming.md): "far easier to apply end user
specific themes". A theme declares `surface`, `ink` and `accent` (and optionally the four status
hues, a `contrast` target and an explicit `dark:` base). Every one of the 22 palette tokens, in both
modes, is derived:

- NEUTRALS AT FIXED CONTRAST RATIOS from the surface, toward the ink (`paper` toward the light,
  as raised panels are in both modes). The ratios are the 2.0 palette's own, measured per mode
  (light: muted 1.10, rule2 1.18, inset 1.26, rule 1.46, paper 1.09; dark: 1.26, 1.37, 1.43,
  1.71, 1.08), so the default theme stays close to today's.
- TEXT ROLES MEET THEIR TARGETS by moving only lightness, the hue kept (greenwood-clock's
  `ui_theme_text_on` rule): ink at `contrast` (default 7.0), ink_soft at AA 4.5, faint at 3:1,
  accent and each status colour at 4.5. This fixes two failures in today's light palette: faint
  was 2.79 and warning 1.86.
- TINTS (`*_bg`) take their token's hue at low chroma, at a fixed small contrast from the surface
  (light 1.05, dark 1.38: the 2.0 tints' own), and `accent_ink` meets 7.0 on `accent_bg`.
- DARK MODE, unless a `dark:` base is declared, MIRRORS each base colour's lightness about
  L = 0.575, the 2.0 palette's own midpoint (light surface 0.929 -> 0.221 against today's 0.220;
  a mirror about 0.5 would give 0.071, a near-black), then derives as above, so every pair is
  validated on the dark surface (owner: "mirror L, then validate").
- STATUS HUES default to fixed angles (error 33, warning 80, success 150, info 244). A status
  colour too close to the accent (OKLab distance under 0.08) is turned away from it in steps of
  15 degrees. Today, success and accent are the same colour in both modes.

WCAG 2 ratios are guaranteed; APCA Lc is reported beside them (owner: both).

@brief Derive the 22 palette tokens from OKLCH base colours.
@version 1
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .oklch import Oklch, apca, contrast, gamut_map, meet, to_hex

## The default base colours: clew's own look (the 2.0 palette, read back as OKLCH).
DEFAULT_BASE: dict[str, Oklch] = {
    "surface": (0.929, 0.039, 89.1),
    "ink": (0.255, 0.021, 66.6),
    "accent": (0.479, 0.104, 138.6),
}
DEFAULT_STATUS: dict[str, Oklch] = {
    "error": (0.490, 0.140, 33.0),
    "warning": (0.640, 0.130, 80.0),
    "success": (0.500, 0.110, 150.0),
    "info": (0.493, 0.089, 244.2),
}
DEFAULT_CONTRAST = 7.0
## Neutral role -> (contrast ratio from the surface, direction): +1 toward the light, -1 toward ink.
_NEUTRALS = {
    "light": {
        "paper": (1.09, 1),
        "muted": (1.10, -1),
        "rule_strong": (1.18, -1),
        "inset": (1.26, -1),
        "rule": (1.46, -1),
    },
    "dark": {
        "paper": (1.08, 1),
        "muted": (1.26, -1),
        "rule_strong": (1.37, -1),
        "inset": (1.43, -1),
        "rule": (1.71, -1),
    },
}
_TINT = {"light": 1.05, "dark": 1.38}
## The WCAG floor of each text role (the rest AA 4.5): what the report warns under.
## `warning` is a NON-TEXT colour (fills, borders, chips: WCAG 1.4.11's 3:1; owner Q/A 2026-11-30):
## at AA as text, the light amber became a muddy olive on every fill that uses it.
FLOORS = {"ink": 7.0, "faint": 3.0, "warning": 3.0}
## Text roles' ratios from the surface, per mode: the 2.0 palette's own, never below their floors
## (ink_soft AA 4.5, faint 3:1, accent and status AA 4.5). Dark runs higher, as today's does.
_TEXT = {
    "light": {"ink_soft": 5.3, "faint": 3.0, "accent": 4.5, "status": 4.5, "warning": 3.0},
    "dark": {"ink_soft": 8.5, "faint": 4.6, "accent": 6.5, "status": 6.5, "warning": 6.5},
}
## A mirrored SURFACE carries about a third of the light surface's chroma (today: 0.039 -> 0.013).
_DARK_SURFACE_CHROMA = 0.35
_MIRROR = 1.15
_DISTINCT = 0.08


## @brief The base colours a theme declares, with every default filled in.
## @version 1
@dataclass(frozen=True)
class Base:
    """@brief surface, ink, accent, status hues, contrast target."""

    surface: Oklch
    ink: Oklch
    accent: Oklch
    status: dict[str, Oklch] = field(default_factory=lambda: dict(DEFAULT_STATUS))
    contrast: float = DEFAULT_CONTRAST


## @brief A colour at a target contrast from a background, along lightness only.
## @param bg The background.
## @param hue_chroma (C, h) to keep.
## @param target The ratio to reach.
## @param direction +1 to lighten, -1 to darken.
## @return The colour.
## @version 1
## @utility
def _at_ratio(bg: Oklch, hue_chroma: tuple[float, float], target: float, direction: int) -> Oklch:
    """@brief Step lightness until the ratio is reached. @return Oklch."""
    lum = bg[0]
    candidate = gamut_map((lum, hue_chroma[0], hue_chroma[1]))
    ## THE WHOLE LIGHTNESS RANGE: 500 steps of 0.002 span L 0..1, so any reachable target is reached
    ## (a first cut of 200 steps covered only 0.4 and left light ink_soft at 4.32, under AA).
    for _ in range(500):
        if contrast(candidate, bg) >= target or lum in (0.0, 1.0):
            break
        lum = min(1.0, max(0.0, lum + direction * 0.002))
        candidate = gamut_map((lum, hue_chroma[0], hue_chroma[1]))
    return candidate


## @brief OKLab distance between two colours (0..~1; 0.08 is the distinctness floor used here).
## @param a A colour.
## @param b A colour.
## @return Distance.
## @version 1
## @utility
def distance(a: Oklch, b: Oklch) -> float:
    """@brief Delta E OK. @return Float."""

    def lab(c: Oklch) -> tuple[float, float, float]:
        return c[0], c[1] * math.cos(math.radians(c[2])), c[1] * math.sin(math.radians(c[2]))

    (l1, a1, b1), (l2, a2, b2) = lab(gamut_map(a)), lab(gamut_map(b))
    return math.sqrt((l1 - l2) ** 2 + (a1 - a2) ** 2 + (b1 - b2) ** 2)


## How far a status hue may turn from its declared hue to be told apart: success stays green-teal.
_TURN = 45


## @brief A status colour, its hue turned within +-45 degrees to be most distinct from the others.
## @param status The declared status colour.
## @param others The final colours already placed (the accent and earlier statuses).
## @param final Turns a candidate into its final colour (contrast met on the surface).
## @return The final colour: the declared hue when it already clears every other by 0.08, else
##         the hue in the window whose FINAL colour is farthest from its nearest neighbour.
## @version 1
## @utility
def _distinct(status: Oklch, others: list[Oklch], final: Any) -> Oklch:
    """MEASURED ON FINAL COLOURS: a colour's lightness moves to meet its contrast target, so two
    bases far apart can land close (dark accent and success did, at 0.076).

    WITHIN A WINDOW, so the meaning survives: unbounded, a success hue turned past every green and
    came out purple. A palette whose window cannot clear 0.08 is reported (`palette`'s report),
    never "fixed" by abandoning the hue.

    @brief Distinct status colour.
    @return Oklch.
    """
    lum, chroma, hue = status
    best, best_gap = final(status), -1.0
    for turn in sorted(range(-_TURN, _TURN + 1, 5), key=abs):
        candidate = final((lum, chroma, (hue + turn) % 360))
        gap = min((distance(candidate, c) for c in others), default=1.0)
        if gap >= _DISTINCT:
            return candidate
        if gap > best_gap:
            best, best_gap = candidate, gap
    return best


## @brief Mirror a colour's lightness for dark mode, about L = 0.575.
## @param c A colour.
## @return The mirrored colour.
## @version 1
## @utility
def mirror(c: Oklch) -> Oklch:
    """@brief Mirror. @return Oklch."""
    return min(1.0, max(0.0, _MIRROR - c[0])), c[1], c[2]


## @brief The 22 tokens for one mode, as OKLCH.
## @param base The base colours for this mode.
## @param mode "light" or "dark".
## @return {token word: colour}.
## @version 1
## @req REQ-DDB-WIKI-003
def derive(base: Base, mode: str) -> dict[str, Oklch]:
    """@brief Derive a mode's palette. @return Mapping."""
    surface = gamut_map(base.surface)
    out: dict[str, Oklch] = {"surface": surface}
    for role, (ratio, direction) in _NEUTRALS[mode].items():
        toward = direction if direction > 0 else (1 if mode == "dark" else -1)
        out[role] = _at_ratio(surface, (surface[1], surface[2]), ratio, toward)
    ink = meet(gamut_map(base.ink), surface, base.contrast)
    out["ink"] = ink
    toward_ink = 1 if mode == "dark" else -1
    text = _TEXT[mode]
    out["ink_soft"] = _at_ratio(surface, (ink[1], ink[2]), text["ink_soft"], toward_ink)
    out["faint"] = _at_ratio(surface, (ink[1], ink[2]), text["faint"], toward_ink)
    accent = meet(gamut_map(base.accent), surface, text["accent"])
    _role(out, "accent", accent, surface, mode)
    out["accent_ink"] = meet((ink[0], accent[1], accent[2]), out["accent_bg"], 7.0)
    placed = [accent]
    for word, colour in base.status.items():
        target = text.get(word, text["status"])
        final = _distinct(colour, placed, lambda c, t=target: meet(gamut_map(c), surface, t))
        placed.append(final)
        _role(out, word, final, surface, mode)
    error = out["error"]
    root = (error[0], error[1] * 0.9, (error[2] + 9) % 360)
    _role(out, "root", meet(root, surface, text["status"]), surface, mode)
    return out


## @brief A role and its `*_bg` tint.
## @param out The palette (mutated).
## @param word The role.
## @param colour Its colour.
## @param surface The surface.
## @param mode "light" or "dark".
## @return None.
## @version 1
## @utility
def _role(out: dict[str, Oklch], word: str, colour: Oklch, surface: Oklch, mode: str) -> None:
    """@brief Role plus tint. @return None."""
    out[word] = colour
    toward = 1 if mode == "dark" else -1
    out[f"{word}_bg"] = _at_ratio(surface, (min(colour[1], 0.045), colour[2]), _TINT[mode], toward)


## @brief Both modes' tokens as `#RRGGBB`, and the contrast report.
## @param light The light-mode base.
## @param dark The dark-mode base, None to mirror the light one.
## @return ({mode: {token: hex}}, [(mode, text token, on token, WCAG ratio, APCA Lc)], warnings): a
##         warning names each text pair under its floor and each status pair under 0.08 apart.
## @version 1
## @req REQ-DDB-WIKI-003
def palette(
    light: Base, dark: Base | None = None
) -> tuple[dict[str, dict[str, str]], list[tuple], list[str]]:
    """@brief Hex palettes and report. @return Pair."""
    if dark is None:
        surface = mirror(light.surface)
        dark = Base(
            (surface[0], surface[1] * _DARK_SURFACE_CHROMA, surface[2]),
            mirror(light.ink),
            mirror(light.accent),
            {k: mirror(v) for k, v in light.status.items()},
            light.contrast,
        )
    modes = {"light": derive(light, "light"), "dark": derive(dark, "dark")}
    report = []
    for mode, tokens in modes.items():
        for text, on in _TEXT_PAIRS:
            report.append(
                (
                    mode,
                    text,
                    on,
                    round(contrast(tokens[text], tokens[on]), 2),
                    round(apca(tokens[text], tokens[on]), 1),
                )
            )
    warnings = [
        f"{mode}: {text} on {on} is {ratio}:1, under its floor {FLOORS.get(text, 4.5)}"
        for mode, text, on, ratio, _ in report
        if ratio < FLOORS.get(text, 4.5)
    ]
    words = ("accent", "error", "warning", "success", "info")
    for mode, tokens in modes.items():
        for i, a in enumerate(words):
            for b in words[i + 1 :]:
                gap = distance(tokens[a], tokens[b])
                if gap < _DISTINCT:
                    warnings.append(f"{mode}: {a} and {b} are {gap:.3f} apart, under {_DISTINCT}")
    return {m: {k: to_hex(v) for k, v in t.items()} for m, t in modes.items()}, report, warnings


## The text-on-background pairs the report covers.
_TEXT_PAIRS = (
    ("ink", "surface"),
    ("ink_soft", "surface"),
    ("faint", "surface"),
    ("accent", "surface"),
    ("accent_ink", "accent_bg"),
    ("error", "surface"),
    ("warning", "surface"),
    ("success", "surface"),
    ("info", "surface"),
    ("root", "surface"),
)
