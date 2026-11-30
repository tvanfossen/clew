# SPDX-License-Identifier: MIT
"""Colour math for OKLCH themes: OKLab/OKLCH <-> sRGB, WCAG 2 contrast, APCA Lc, gamut mapping.

clew#73 (2.4, owner-approved 2026-11-29: docs/proposals/73-oklch-theming.md). A theme declares a
few base colours in OKLCH and a contrast target; every palette token is derived from them. This
module is the arithmetic only, with no knowledge of tokens.

- OKLab per Björn Ottosson (2020), the reference matrices.
- WCAG 2 relative luminance and contrast ratio (WCAG 2.2, section 1.4.3).
- APCA Lc, the SAPC-APCA 0.0.98G-4g constants, reported beside WCAG (owner: guarantee WCAG,
  report APCA).
- Gamut mapping: chroma is reduced at the same L and h until the colour is inside sRGB, by
  bisection. Contrast is always computed on the MAPPED colour.

@brief OKLCH colour arithmetic.
@version 1
"""

from __future__ import annotations

import math

Oklch = tuple[float, float, float]
Rgb = tuple[float, float, float]


## @brief sRGB channel (0..1, gamma-encoded) to linear light.
## @param c The channel.
## @return Linear value.
## @version 1
## @utility
def _linear(c: float) -> float:
    """@brief Decode. @return Float."""
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


## @brief Linear light to an sRGB channel.
## @param c Linear value.
## @return Gamma-encoded channel.
## @version 1
## @utility
def _encode(c: float) -> float:
    """@brief Encode. @return Float."""
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


## @brief OKLCH to (unclamped) sRGB.
## @param lch (L 0..1, C, h degrees).
## @return sRGB channels; outside 0..1 when out of gamut.
## @version 1
## @utility
def oklch_to_srgb(lch: Oklch) -> Rgb:
    """@brief Convert. @return Rgb."""
    lum, chroma, hue = lch
    a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
    l_ = (lum + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lum - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lum - 0.0894841775 * a - 1.2914855480 * b) ** 3
    r = 4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
    g = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
    bl = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_
    return _encode_signed(r), _encode_signed(g), _encode_signed(bl)


## @brief Encode a possibly negative linear value, keeping its sign (for the gamut test).
## @param c Linear value.
## @return Encoded value.
## @version 1
## @utility
def _encode_signed(c: float) -> float:
    """@brief Signed encode. @return Float."""
    return math.copysign(_encode(abs(c)), c)


## @brief sRGB to OKLCH.
## @param rgb Gamma-encoded channels 0..1.
## @return (L, C, h degrees).
## @version 1
## @utility
def srgb_to_oklch(rgb: Rgb) -> Oklch:
    """@brief Convert. @return Oklch."""
    r, g, b = (_linear(c) for c in rgb)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    lum = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return lum, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


## @brief Whether sRGB channels are displayable.
## @param rgb Channels.
## @return True inside 0..1 (with a small tolerance).
## @version 1
## @utility
def in_gamut(rgb: Rgb) -> bool:
    """@brief Gamut test. @return Bool."""
    return all(-1e-4 <= c <= 1 + 1e-4 for c in rgb)


## @brief An OKLCH colour brought inside sRGB by reducing chroma at the same L and h.
## @param lch The requested colour.
## @return The displayable OKLCH colour (the request itself when already inside).
## @version 1
## @utility
def gamut_map(lch: Oklch) -> Oklch:
    """@brief Map into sRGB. @return Oklch."""
    lum = min(1.0, max(0.0, lch[0]))
    if in_gamut(oklch_to_srgb((lum, lch[1], lch[2]))):
        return lum, lch[1], lch[2]
    low, high = 0.0, lch[1]
    for _ in range(24):
        mid = (low + high) / 2
        low, high = (mid, high) if in_gamut(oklch_to_srgb((lum, mid, lch[2]))) else (low, mid)
    return lum, low, lch[2]


## @brief A displayable colour as `#RRGGBB`.
## @param lch An OKLCH colour (mapped first).
## @return Hex text.
## @version 1
## @utility
def to_hex(lch: Oklch) -> str:
    """@brief Hex. @return Str."""
    rgb = oklch_to_srgb(gamut_map(lch))
    return "#" + "".join(f"{round(min(1, max(0, c)) * 255):02X}" for c in rgb)


## @brief `#RRGGBB` to OKLCH.
## @param text Hex text.
## @return (L, C, h).
## @version 1
## @utility
def from_hex(text: str) -> Oklch:
    """@brief Parse hex. @return Oklch."""
    h = text.lstrip("#")
    return srgb_to_oklch(tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)))


## @brief WCAG 2 relative luminance of a displayable colour.
## @param lch An OKLCH colour (mapped first).
## @return Luminance 0..1.
## @version 1
## @utility
def luminance(lch: Oklch) -> float:
    """@brief Y. @return Float."""
    r, g, b = (_linear(min(1, max(0, c))) for c in oklch_to_srgb(gamut_map(lch)))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


## @brief WCAG 2 contrast ratio between two colours.
## @param a First colour.
## @param b Second colour.
## @return Ratio 1..21.
## @version 1
## @utility
def contrast(a: Oklch, b: Oklch) -> float:
    """@brief Ratio. @return Float."""
    ya, yb = sorted((luminance(a), luminance(b)), reverse=True)
    return (ya + 0.05) / (yb + 0.05)


## @brief APCA Lc of text on a background (SAPC-APCA 0.0.98G-4g).
## @param text The text colour.
## @param background The background colour.
## @return Lc, signed (positive: dark text on light), magnitude 0..~108.
## @version 1
## @utility
def apca(text: Oklch, background: Oklch) -> float:
    """@brief Lc. @return Float."""

    def _y(lch: Oklch) -> float:
        r, g, b = (min(1, max(0, c)) for c in oklch_to_srgb(gamut_map(lch)))
        y = 0.2126729 * r**2.4 + 0.7151522 * g**2.4 + 0.0721750 * b**2.4
        return y if y > 0.022 else y + (0.022 - y) ** 1.414

    yt, yb = _y(text), _y(background)
    if abs(yb - yt) < 0.0005:
        return 0.0
    if yb > yt:
        sapc = (yb**0.56 - yt**0.57) * 1.14
        return 0.0 if sapc < 0.1 else (sapc - 0.027) * 100
    sapc = (yb**0.65 - yt**0.62) * 1.14
    return 0.0 if sapc > -0.1 else (sapc + 0.027) * 100


## @brief A colour's lightness moved, at its hue and chroma, until it meets a contrast target.
## @param fg The colour to adjust.
## @param bg The background it must contrast with.
## @param target The WCAG ratio to reach.
## @return The nearest-lightness colour that reaches it, or the extreme in the better direction.
## @version 1
## @utility
def meet(fg: Oklch, bg: Oklch, target: float) -> Oklch:
    """THE HUE IS KEPT AND ONLY LIGHTNESS MOVES (greenwood-clock's `ui_theme_text_on` rule). The
    search runs away from the background's lightness first, since that is the side contrast grows
    on, and stops at the first L that reaches the target.

    @brief Reach a contrast target.
    @return Oklch.
    """
    if contrast(fg, bg) >= target:
        return fg
    away = -1.0 if bg[0] > 0.5 else 1.0
    lum = fg[0]
    for _ in range(100):
        lum = min(1.0, max(0.0, lum + away * 0.01))
        candidate = (lum, fg[1], fg[2])
        if contrast(candidate, bg) >= target or lum in (0.0, 1.0):
            return candidate
    return (lum, fg[1], fg[2])
