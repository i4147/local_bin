#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
from pathlib import Path
import random
import sys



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
