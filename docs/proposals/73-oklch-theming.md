# #73 OKLCH theming: a few base colours, every token derived

status: landed (2.4)
milestone: v2.4.0

## Problem
A wiki theme today is 22 palette tokens (`clew/wiki/config.py` `PALETTE`) written by hand for each
mode: 44 hex values in `themes/clew/static/clew.css`, lines 9-10. Two consequences:
- **Hard to apply an end user's own theme.** Rebranding means picking 44 colours and checking each
  contrast by eye. Nothing verifies them.
- **Collisions slip through.** In dark mode `accent` and `success` are both `#8DBE72` (clew.css:10),
  so a passed state cannot be told from a link.

#73 item 4 asks for `*_bg` tints to be derived. The owner (2026-11-29): an OKLCH approach, aligned
with greenwood-clock's `ui_theme` ("far easier to apply end user specific themes").

## Change
`wiki.theme.palette` accepts **base colours** in OKLCH, plus a contrast target. The build derives
every token from them.

```yaml
wiki:
  theme:
    palette:
      surface: [0.97, 0.01, 85]     # OKLCH: L 0..1, C, h in degrees
      ink:     [0.22, 0.02, 70]
      accent:  [0.62, 0.12, 140]
      contrast: 7.0                 # WCAG ratio primary text reaches; default 7.0
      # optional:
      error:   [0.55, 0.16, 28]     # status hues; defaults are fixed hue angles
      warning: [0.75, 0.14, 80]
      success: [0.60, 0.13, 150]
      info:    [0.62, 0.09, 240]
      dark: {surface: [...], ink: [...], accent: [...]}   # optional explicit dark base
      ink_soft: "#5a4e3c"           # any of today's 22 tokens, given explicitly, wins
```

How each token is derived (pure Python in a new `clew/wiki/oklch.py`, about 60 lines, no new
dependency):

| Token | Derived from |
|---|---|
| `paper`, `muted`, `inset`, `rule`, `rule_strong` | surface, stepped in L, the direction set by the surface's polarity |
| `ink` | the ink colour, its L moved only as far as `contrast` against surface needs |
| `ink_soft` / `faint` | ink, at AA (4.5) / 3:1 |
| `accent_bg` / `accent_ink` | a tint of the accent toward surface, and accent text legible on that tint |
| each status colour / its `*_bg` | same rule as accent |
| `root` / `root_bg` | the error hue, rotated toward warning (today: terracotta) |
| dark mode | the explicit `dark:` base, else L mirrored around the midpoint, then validated against the dark surface |

Every derived colour is **gamut-mapped to sRGB** by reducing its chroma at the same L and h, and
contrast is computed on the MAPPED value. The stylesheet receives hex values. CSS `oklch()` cannot
enforce a contrast ratio, so the guarantee has to be computed at build time.

Checks at build time:
- Every text and background pair meets its target.
- Status hues are distinct from each other and from the accent, by OKLab ΔE with a
  colourblind-separation floor.
- A failure names the token and the ratio. It is a build warning, or an error under
  `wiki check`.

clew's default theme becomes base colours that reproduce today's look as closely as the rules
allow. Every token that changes beyond a ΔE of 2 is disclosed in the commit with before and after.

## Not changed
- The 22 token names and their CSS properties: the semver-covered words stay.
- Explicit hex palettes keep working unchanged.
- Markdown output stays unthemed (the host decides).
- No CSS relative-colour syntax at runtime.

## Tests (RED first)
- OKLCH↔sRGB round trip against reference values.
- WCAG contrast against known pairs.
- A gamut-mapped colour stays in sRGB, keeps its L and h, and meets its target.
- Derived ink meets `contrast` on surface, in light and dark.
- `accent == success` is refused when explicit, and is impossible when derived.
- An explicit token wins over the derived one.
- A palette mixing an old hex token with base colours still validates.
- The default theme's 44 values are each reported with their ΔE against today's.

## Measurement
- The clew wiki is built with the default theme and with two sample end-user themes, one light
  and one dark.
- Each is screenshotted at 1440 and 390 px.
- Every token pair's contrast is printed.
- This is a single wiki build per theme, run after quiet hours.

## Decisions (owner Q/A 2026-11-29)
1. **Contrast metric: BOTH.** WCAG 2 ratios are guaranteed (7.0 / 4.5 / 3:1). The APCA Lc of
   every text pair is computed and reported beside them, and a pair below Lc 60 (body text) is
   flagged.
2. **Default theme drift: ACCEPTED.** The defaults are derived from base colours, and every
   value that moves by more than ΔE 2 is disclosed with its before and after.
3. **Dark default: MIRROR L, THEN VALIDATE.** An explicit `dark:` base overrides it.

## As built (2.4)
- Calibrated to the 2.0 palette. The neutrals sit at its measured contrast ratios per mode. The
  text roles sit at its ratios (ink_soft 5.3 / 8.5, faint 3.0 / 4.6, accent and status 4.5 /
  6.5), never under their floors. The dark surface keeps a third of the light surface's chroma.
  The mirror is about L = 0.575: a mirror about 0.5 gave a near-black surface.
- `warning` is a non-text colour (owner Q/A 2026-11-30): at AA the default light amber became
  olive on every fill. It meets WCAG 1.4.11's 3:1, and `.pin-not-attributed`, the one text use,
  reads in ink_soft with a wavy warning underline.
- Status colours turn at most 45 degrees to be told apart, measured on final colours. Unbounded,
  success went purple; measured on base colours, dark accent and success landed 0.076 apart.
- Default drift beyond dE 2, 8 tokens per mode:
  - light: faint, accent_ink, root, warning, warning_bg, success, success_bg, info_bg
  - dark: ink, accent, accent_ink, error_bg, warning, success, success_bg, info
  Neutrals are within dE 2.
