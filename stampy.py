#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: stampy.py, a small CLI that renders a
4-character string as a two-line 200x200 PNG stamp image with Pillow, in a
random or user-chosen RGB color, using the Termux font by default.

PURPOSE & SCOPE
- Single-file image generator (Linux/Termux, Python 3.11+); sole
  third-party dependency Pillow, imported lazily inside render().

FUNCTIONAL REQUIREMENTS
- CLI: description "Render a 4-character string to a 200x200 PNG image.";
  positional 'text' help "exactly 4 characters to render"; '-c/--color'
  type=parse_color default None metavar "R,G,B" help "text color, e.g.
  '255,0,0'. Defaults to a random color."; '-o/--output' default
  "out.png" help "output image path (default: out.png)"; '-f/--font'
  type=font_path_arg default DEFAULT_FONT metavar "PATH" help "path to a
  .ttf/.otf font file (default: {DEFAULT_FONT.name} next to the script)".
- Rendering: white "RGB" canvas of IMAGE_SIZE; ImageFont.truetype at
  FONT_SIZE from the font path; line1 drawn at (0, TEXT_OFFSET_Y) and
  line2 at (0, FONT_SIZE + TEXT_OFFSET_Y), both filled with the color
  (random when not supplied); the image is saved to the output path.
- render() failures (ValueError, OSError) go to parser.error(str(exc)):
  usage plus message on stderr, exit 2; otherwise exit 0.

PUBLIC INTERFACE
- DEFAULT_FONT = Path.home() / ".termux" / "font.ttf"; FONT_SIZE = 100;
  IMAGE_SIZE = (200, 200); TEXT_OFFSET_Y = -20.
- random_color() -> tuple[int, int, int]: three random.randint(0, 255).
- split_text(txt: str) -> tuple[str, str]: require len(txt) == 4 else
  raise ValueError("text must be exactly 4 characters, got {n}: {txt!r}");
  return (txt[0::2][::-1], txt[1::2][::-1]) - even-index characters
  reversed, then odd-index characters reversed.
- parse_color(value: str) -> tuple[int, int, int]: split on ","; non-
  integer parts raise argparse.ArgumentTypeError("invalid color {value!r};
  expected 'R,G,B' with integers"); anything but exactly 3 values in
  [0, 255] raises argparse.ArgumentTypeError("invalid color {value!r};
  expected 3 integers in [0, 255]").
- font_path_arg(value: str) -> Path: expanduser; must be an existing file
  else argparse.ArgumentTypeError("font file not found: {path}").
- render(text: str, color: tuple[int, int, int] | None, output: str,
  font_path: Path) -> None: Pillow pipeline above.
- main(argv: list[str] | None = None) -> int; guard raises
  SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Must use argparse (custom type callables for --color and --font),
  pathlib, random, and Pillow's Image/ImageDraw/ImageFont imported inside
  render(); geometry fixed by the constants, no autosizing or centering.

EDGE CASES & ERROR HANDLING
- Text not exactly 4 characters: parser.error with the ValueError message
  (exit 2); malformed --color or nonexistent --font: argparse type errors
  (exit 2); a font that cannot be loaded raises OSError -> parser.error.

NON-FUNCTIONAL
- Output is a single image file; nothing else is written.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

from __future__ import annotations
import argparse
from pathlib import Path
import random


DEFAULT_FONT = Path.home() / ".termux" / "font.ttf"
FONT_SIZE = 100
IMAGE_SIZE = (200, 200)
TEXT_OFFSET_Y = -20


def random_color() -> tuple[int, int, int]:
    return tuple(random.randint(0, 255) for _ in range(3))


def split_text(txt: str) -> tuple[str, str]:
    if len(txt) != 4:
        msg = f"text must be exactly 4 characters, got {len(txt)}: {txt!r}"
        raise ValueError(msg)
    return txt[0::2][::-1], txt[1::2][::-1]


def parse_color(value: str) -> tuple[int, int, int]:
    try:
        parts = tuple(int(p) for p in value.split(","))
    except ValueError:
        msg = f"invalid color {value!r}; expected 'R,G,B' with integers"
        raise argparse.ArgumentTypeError(msg)
    if len(parts) != 3 or not all(0 <= c <= 255 for c in parts):
        msg = f"invalid color {value!r}; expected 3 integers in [0, 255]"
        raise argparse.ArgumentTypeError(msg)
    return parts


def font_path_arg(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_file():
        msg = f"font file not found: {path}"
        raise argparse.ArgumentTypeError(msg)
    return path


def render(text: str, color: tuple[int, int, int] | None, output: str, font_path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    color = color or random_color()
    line1, line2 = split_text(text)

    image = Image.new("RGB", IMAGE_SIZE, (255, 255, 255))
    font = ImageFont.truetype(str(font_path), FONT_SIZE)
    draw = ImageDraw.Draw(image)
    draw.text((0, TEXT_OFFSET_Y), line1, font=font, fill=color)
    draw.text((0, FONT_SIZE + TEXT_OFFSET_Y), line2, font=font, fill=color)
    image.save(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a 4-character string to a 200x200 PNG image.")
    parser.add_argument("text", help="exactly 4 characters to render")
    parser.add_argument(
        "-c",
        "--color",
        type=parse_color,
        default=None,
        metavar="R,G,B",
        help="text color, e.g. '255,0,0'. Defaults to a random color.",
    )
    parser.add_argument("-o", "--output", default="out.png", help="output image path (default: out.png)")
    parser.add_argument(
        "-f",
        "--font",
        type=font_path_arg,
        default=DEFAULT_FONT,
        metavar="PATH",
        help=f"path to a .ttf/.otf font file (default: {DEFAULT_FONT.name} next to the script)",
    )
    args = parser.parse_args(argv)

    try:
        render(args.text, args.color, args.output, args.font)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
