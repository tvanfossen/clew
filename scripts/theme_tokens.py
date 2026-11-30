# SPDX-License-Identifier: MIT
"""WRITE THE DEFAULT THEME'S PALETTE INTO clew.css FROM ITS OKLCH BASE COLOURS (clew#73, 2.4).

The default theme's 22 tokens, in both modes, are DERIVED (`clew.wiki.palette`), never hand-picked.
`clew.css` stays a static file so a site needs no build step to style itself, and
`tests/test_wiki_oklch.py::test_clew_css_holds_the_default_palette` pins it to the derivation. When
the default base colours or the rules change, this rewrites the two token blocks in place:

    .venv/bin/python scripts/theme_tokens.py          # print the derived blocks and the report
    .venv/bin/python scripts/theme_tokens.py --write  # rewrite clew.css's :root and dark blocks
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "clew" / "wiki" / "themes" / "clew" / "static" / "clew.css"
_DARK = '@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){'


## @brief The default palette's two token blocks.
## @return ({mode: "--a:#hex;--b:#hex"}, report rows, warnings).
## @version 1
## @utility
def blocks() -> tuple[dict[str, str], list, list[str]]:
    """@brief Derived blocks. @return Triple."""
    sys.path.insert(0, str(ROOT))
    from clew.wiki.config import PALETTE
    from clew.wiki.palette import DEFAULT_BASE, Base, palette

    hexes, report, warnings = palette(Base(**DEFAULT_BASE))
    return (
        {m: ";".join(f"--{PALETTE[w]}:{v}" for w, v in t.items()) for m, t in hexes.items()},
        report,
        warnings,
    )


## @brief Replace each `--token:#hex` in one block of the stylesheet, leaving everything else.
## @param css The stylesheet text.
## @param start The text that opens the block.
## @param tokens The derived `--a:#hex;...` block.
## @return The stylesheet with that block's colours replaced.
## @version 1
## @utility
def _replace(css: str, start: str, tokens: str) -> str:
    """@brief Rewrite one block's colours. @return Str."""
    head, rest = css.split(start, 1)
    body, tail = rest.split("}", 1)
    values = dict(re.findall(r"--([a-z0-9]+):(#[0-9A-Fa-f]{6})", tokens))
    body = re.sub(
        r"--([a-z0-9]+):#[0-9A-Fa-f]{6}",
        lambda m: f"--{m.group(1)}:{values.get(m.group(1), '')}",
        body,
    )
    return head + start + body + "}" + tail


## @brief Print, or write, the derived palette.
## @return 0.
## @version 1
## @utility
def main() -> int:
    """@brief CLI. @return Exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="rewrite clew.css's token blocks")
    args = parser.parse_args()
    derived, report, warnings = blocks()
    for row in report:
        print("  %-5s %-10s on %-9s WCAG %5.2f  APCA %6.1f" % row)
    for warning in warnings:
        print("WARNING", warning)
    if args.write:
        css = CSS.read_text(encoding="utf-8")
        css = _replace(css, ":root{", derived["light"])
        css = _replace(css, _DARK, derived["dark"])
        CSS.write_text(css, encoding="utf-8")
        print(f"wrote {CSS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
