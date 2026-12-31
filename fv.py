#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: fv.py, a pager-based text file viewer CLI with filtering.

PURPOSE & SCOPE
- Implement fv.py (version "2.1.0"), a single-file Python 3.11+ CLI that displays text files
  (or stdin, gzip files) through the system pager with line selection, grep with context,
  line numbers, wrapping, tab expansion, ANSI stripping and optional pygments syntax
  colouring, plus a tail-like follow mode.
- Third-party deps: pygments (styles enumerated at import time), argcomplete (autocomplete
  hook), loguru (lazy, logging). tomllib from the stdlib.

MODULE CONSTANTS
- DEFAULT_CONFIG: Path = Path.home() / ".config" / "pager" / "config.toml"; STDIN: Path =
  Path("-"); ANSI_RE: re.Pattern[str] = re.compile over ESC "[" then [0-9;?]* then [ -/]* then
  [@-~] (CSI-sequence matcher); CONFIGURABLE: frozenset with exactly "encoding", "strict",
  "number", "wrap", "tabs", "context", "workers", "pager", "color", "theme"; STYLES: list[str]
  = sorted(pygments.styles.get_all_styles()); Entry = tuple[int, str]; Painter =
  Callable[[str], str].

OPTIONS MODEL
- @dataclass(frozen=True, slots=True) Options with fields: encoding: str, strict: bool,
  max_bytes: int | None, lines: tuple[int | None, int | None] | None, goto: int | None,
  head: int | None, tail: int | None, grep: str | None, ignore_case: bool, context: int,
  number: bool, wrap: bool, tabs: int, raw: bool, colour: bool, theme: str, pager: str |
  None, no_pager: bool, follow: bool, workers: int; classmethod from_args(cls, args:
  argparse.Namespace) -> Options maps every field from the namespace (colour comes from
  resolve_colour(args.color)).
- positive_int(value: str) -> int: int() must be >= 1 else argparse.ArgumentTypeError("must
  be >= 1, got {value}"); non_negative_int: >= 0 else "must be >= 0, got {value}".
- parse_range(spec: str) -> tuple[int | None, int | None]: "START:END" (either side
  optional); no colon -> ArgumentTypeError("expected START:END, e.g. 10:50 or 10: or :50");
  start < 1 -> "line numbers start at 1"; end < start -> "END must be greater than or equal
  to START".
- resolve_colour(mode: str) -> bool: "always" -> True; "never" -> False; "auto" ->
  sys.stdout.isatty() and "NO_COLOR" not in os.environ.

CLI SURFACE (exact argparse; description "Display text files through the system pager, with
filtering, colour, and rendering options.")
- positional paths: nargs="*", metavar="FILE", help "Files to display; '-' reads standard
  input."; -V/--version: action="version", version f"%(prog)s {__version__}".
- Group "input": -e/--encoding default "utf-8" help "Text encoding (default: utf-8).";
  -s/--strict store_true help "Fail on decoding errors instead of replacing them.";
  -m/--max-bytes type=positive_int default=None help "Read at most N bytes per file.";
  -w/--workers type=positive_int default=4 help "Worker processes for multiple files
  (default: 4)."; -c/--config type=Path default=DEFAULT_CONFIG help "TOML config file with
  default options.".
- Group "selection": -l/--lines type=parse_range default=None metavar="START:END" help "Show
  a line range (1-based, inclusive)."; -G/--goto type=positive_int default=None
  metavar="LINE" help "Start display at LINE."; --head type=positive_int default=None
  metavar="N" help "Show the first N selected lines."; -t/--tail type=positive_int
  default=None metavar="N" help "Show the last N selected lines."; -g/--grep default=None
  metavar="PATTERN" help "Show only lines matching a regular expression."; -i/--ignore-case
  store_true help "Case-insensitive grep."; -C/--context type=non_negative_int default=0
  metavar="N" help "Lines of context around grep matches."; -f/--follow store_true help
  "Keep watching a single file for appended content.".
- Group "display": -n/--number store_true help "Prefix each line with its line number.";
  -W/--wrap action=argparse.BooleanOptionalAction default=True help "Wrap long lines
  (default: on)."; -T/--tabs type=positive_int default=4 metavar="N" help "Tab width
  (default: 4)."; -r/--raw store_true help "Keep ANSI escape sequences from the input.";
  -o/--color choices=["auto", "always", "never"] default="auto" help "Syntax colouring
  (default: auto; honours NO_COLOR)."; -H/--theme choices=STYLES default="monokai" help
  "Pygments colour style (default: monokai)."; -p/--pager default=None metavar="CMD" help
  "Pager command, e.g. 'less -R'."; -N/--no-pager store_true help "Write to stdout instead
  of paging.".
- Group "operations": -d/--dry-run store_true help "List the resolved inputs and exit.";
  -v/--verbose store_true help "Enable debug logging."; -j/--json-logs store_true help
  "Emit log records as JSON lines."; -L/--log-file type=Path default=None metavar="PATH"
  help "Also write logs to a rotating file.".

CONFIG & LOGGING
- load_config(path: Path) -> dict[str, Any]: tomllib; missing file -> {}; keep only keys in
  CONFIGURABLE.
- configure_logging(verbose: bool, json_logs: bool, log_file: Path | None) -> None: loguru;
  logger.remove(); level "DEBUG" when verbose else "WARNING"; json_logs ->
  logger.add(sys.stderr, level=level, serialize=True); otherwise logger.add(sys.stderr,
  level=level, format="<level>{level: <8}</level> | {message}"); log_file adds
  logger.add(str(log_file), level="DEBUG", rotation="10 MB", retention="7 days",
  encoding="utf-8").

READING
- read_bytes(path: Path, limit: int) -> bytes: suffix ".gz" -> gzip.open(path, "rb").read(
  limit); else open("rb").read(limit). load_text(source, opts): limit -1 when max_bytes is
  None; STDIN reads sys.stdin.buffer.read(limit); decode with opts.encoding and errors
  "strict"/"replace" per opts.strict.
- @dataclass(frozen=True, slots=True) Result: index: int, source: Path, text: str | None,
  error: str | None. load_task(task: tuple[int, Path, Options]) -> Result wraps load_text;
  OSError/LookupError/UnicodeDecodeError become Result(..., None, str(exc)).
- load_all(paths: list[Path], opts: Options) -> list[Result]: serial when one path or
  workers == 1; otherwise multiprocessing.Pool(processes=opts.workers) with imap_unordered
  over (index, path, opts) tasks, results re-sorted by index.

SELECTION & RENDERING
- select_entries(text: str, opts: Options) -> list[Entry]: entries = enumerate(
  text.splitlines(), 1); when lines or goto given, filter by (start, end) = opts.lines or
  (goto, None) keeping start <= lineno <= end (None = unbounded); when grep given, compile
  with re.IGNORECASE if ignore_case, keep every entry whose index is within context entries
  of a match (indices sorted); then head takes the first N and tail the last N.
- make_painter(source: Path, opts: Options) -> Painter: _plain when colour is off; otherwise
  lexer = TextLexer() for STDIN else get_lexer_for_filename(source.name) with ClassNotFound
  falling back to TextLexer; formatter = Terminal256Formatter(style=opts.theme); painter =
  pygments.highlight(text, lexer, formatter).rstrip("\n").
- render(entries, opts, paint) -> str: "" for no entries; width = digits of the last line
  number; columns = shutil.get_terminal_size((80, 24)).columns; when grep is active and the
  current line number is not previous + 1, emit a "--" separator line; strip ANSI_RE from
  each line unless raw; expandtabs(opts.tabs); prefix f"{lineno:>{width}} | " when number;
  when wrap, textwrap.wrap(text, width=max(1, columns - len(prefix)), break_long_words=True,
  replace_whitespace=False, drop_whitespace=False) or [""]; continuation chunks are indented
  with len(prefix) spaces; every chunk passes through paint; join with "\n".
- emit(text: str, opts: Options) -> None: with no_pager or non-tty stdout, write text +
  "\n" and flush; with opts.pager use pydoc.pipepager(text, opts.pager); else pydoc.pager.
- follow_file(path: Path, opts: Options) -> int: log "Following {} (Ctrl+C to stop)";
  start at the current st_size; every 0.5 s poll st_size: truncation (size < position) logs
  "File was truncated; reading from the start" and resets to 0; growth reads the new bytes,
  decodes (strict/replace), prints each line through the painter and flushes; Ctrl-C
  returns 0.

MAIN FLOW (main(argv: list[str] | None = None) -> int)
- Pre-parse with a bare ArgumentParser(add_help=False) defining "-O"/"--config" (type=Path,
  default=DEFAULT_CONFIG) via parse_known_args to locate the config file BEFORE full
  parsing; load_config errors (OSError, tomllib.TOMLDecodeError) yield an empty config and
  a warning message f"Ignoring config {known.config}: {exc}".
- Build the full parser, parser.set_defaults(**config) so config keys become defaults,
  call argcomplete.autocomplete(parser), parse_args(argv), configure_logging, then log the
  config warning (if any) via loguru.
- paths = [Path(p) for p in args.paths] or [STDIN]; "-" mixed with other files ->
  parser.error("standard input ('-') cannot be combined with other files"); --dry-run
  prints each path and returns 0.
- opts = Options.from_args(args); --follow requires exactly one non-stdin, non-.gz path
  else parser.error("--follow needs exactly one plain (non-gzip) file").
- load_all; per-result errors are logged as "{source}: {error}"; successful results are
  rendered (painter per source) and, with multiple files, prefixed with a
  "==> {source} <==" header line; sections joined with "\n\n"; follow mode first emits the
  initial view with no_pager forced on, then returns follow_file(paths[0], opts); otherwise
  emit normally. Return 1 when any result failed, else 0.
- Entry point: "if __name__ == '__main__': raise SystemExit(main())".

EDGE CASES & NON-FUNCTIONAL
- Empty selection renders as empty string; binary/undecodable input degrades to replacement
  characters unless --strict; gzip detected purely by suffix; ANSI stripping by default;
  the "-" stdin pseudo-file is only readable as the sole input; workers only engage for 2+
  files; the config file supplies defaults for the CONFIGURABLE keys only and a broken
  config never aborts the run."""

from __future__ import annotations
import argparse
from collections.abc import Callable
from dataclasses import dataclass
import gzip
import os
from pathlib import Path
import re
import shutil
import sys
import textwrap
import time
from typing import TYPE_CHECKING, Any

from pygments.styles import get_all_styles


if TYPE_CHECKING:
    from pygments.lexer import Lexer


__version__: str = "2.1.0"

DEFAULT_CONFIG: Path = Path.home() / ".config" / "pager" / "config.toml"
STDIN: Path = Path("-")
ANSI_RE: re.Pattern[str] = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
CONFIGURABLE: frozenset[str] = frozenset({
    "encoding",
    "strict",
    "number",
    "wrap",
    "tabs",
    "context",
    "workers",
    "pager",
    "color",
    "theme",
})
STYLES: list[str] = sorted(get_all_styles())

Entry = tuple[int, str]
Painter = Callable[[str], str]

# ---------------------------------------------------------------------------
# Options and argument validation
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Options:
    encoding: str
    strict: bool
    max_bytes: int | None
    lines: tuple[int | None, int | None] | None
    goto: int | None
    head: int | None
    tail: int | None
    grep: str | None
    ignore_case: bool
    context: int
    number: bool
    wrap: bool
    tabs: int
    raw: bool
    colour: bool
    theme: str
    pager: str | None
    no_pager: bool
    follow: bool
    workers: int

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> Options:
        return cls(
            encoding=args.encoding,
            strict=args.strict,
            max_bytes=args.max_bytes,
            lines=args.lines,
            goto=args.goto,
            head=args.head,
            tail=args.tail,
            grep=args.grep,
            ignore_case=args.ignore_case,
            context=args.context,
            number=args.number,
            wrap=args.wrap,
            tabs=args.tabs,
            raw=args.raw,
            colour=resolve_colour(args.color),
            theme=args.theme,
            pager=args.pager,
            no_pager=args.no_pager,
            follow=args.follow,
            workers=args.workers,
        )


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        msg = f"must be >= 1, got {value}"
        raise argparse.ArgumentTypeError(msg)
    return number


def non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        msg = f"must be >= 0, got {value}"
        raise argparse.ArgumentTypeError(msg)
    return number


def parse_range(spec: str) -> tuple[int | None, int | None]:
    start_text, sep, end_text = spec.partition(":")
    if not sep:
        msg = "expected START:END, e.g. 10:50 or 10: or :50"
        raise argparse.ArgumentTypeError(msg)
    start = int(start_text) if start_text else None
    end = int(end_text) if end_text else None
    if start is not None and start < 1:
        msg = "line numbers start at 1"
        raise argparse.ArgumentTypeError(msg)
    if start is not None and end is not None and end < start:
        msg = "END must be greater than or equal to START"
        raise argparse.ArgumentTypeError(msg)
    return start, end


def resolve_colour(mode: str) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


# ---------------------------------------------------------------------------
# CLI construction and configuration
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Display text files through the system pager, with filtering, colour, and rendering options."
    )
    parser.add_argument("paths", nargs="*", metavar="FILE", help="Files to display; '-' reads standard input.")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")

    reading = parser.add_argument_group("input")
    reading.add_argument("-e", "--encoding", default="utf-8", help="Text encoding (default: utf-8).")
    reading.add_argument(
        "-s", "--strict", action="store_true", help="Fail on decoding errors instead of replacing them."
    )
    reading.add_argument("-m", "--max-bytes", type=positive_int, default=None, help="Read at most N bytes per file.")
    reading.add_argument(
        "-w", "--workers", type=positive_int, default=4, help="Worker processes for multiple files (default: 4)."
    )
    reading.add_argument(
        "-c", "--config", type=Path, default=DEFAULT_CONFIG, help="TOML config file with default options."
    )

    selection = parser.add_argument_group("selection")
    selection.add_argument(
        "-l",
        "--lines",
        type=parse_range,
        default=None,
        metavar="START:END",
        help="Show a line range (1-based, inclusive).",
    )
    selection.add_argument(
        "-G", "--goto", type=positive_int, default=None, metavar="LINE", help="Start display at LINE."
    )
    selection.add_argument(
        "--head", type=positive_int, default=None, metavar="N", help="Show the first N selected lines."
    )
    selection.add_argument(
        "-t", "--tail", type=positive_int, default=None, metavar="N", help="Show the last N selected lines."
    )
    selection.add_argument(
        "-g", "--grep", default=None, metavar="PATTERN", help="Show only lines matching a regular expression."
    )
    selection.add_argument("-i", "--ignore-case", action="store_true", help="Case-insensitive grep.")
    selection.add_argument(
        "-C", "--context", type=non_negative_int, default=0, metavar="N", help="Lines of context around grep matches."
    )
    selection.add_argument(
        "-f", "--follow", action="store_true", help="Keep watching a single file for appended content."
    )

    display = parser.add_argument_group("display")
    display.add_argument("-n", "--number", action="store_true", help="Prefix each line with its line number.")
    display.add_argument(
        "-W", "--wrap", action=argparse.BooleanOptionalAction, default=True, help="Wrap long lines (default: on)."
    )
    display.add_argument("-T", "--tabs", type=positive_int, default=4, metavar="N", help="Tab width (default: 4).")
    display.add_argument("-r", "--raw", action="store_true", help="Keep ANSI escape sequences from the input.")
    display.add_argument(
        "-o",
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Syntax colouring (default: auto; honours NO_COLOR).",
    )
    display.add_argument(
        "-H", "--theme", choices=STYLES, default="monokai", help="Pygments colour style (default: monokai)."
    )
    display.add_argument("-p", "--pager", default=None, metavar="CMD", help="Pager command, e.g. 'less -R'.")
    display.add_argument("-N", "--no-pager", action="store_true", help="Write to stdout instead of paging.")

    operations = parser.add_argument_group("operations")
    operations.add_argument("-d", "--dry-run", action="store_true", help="List the resolved inputs and exit.")
    operations.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging.")
    operations.add_argument("-j", "--json-logs", action="store_true", help="Emit log records as JSON lines.")
    operations.add_argument(
        "-L", "--log-file", type=Path, default=None, metavar="PATH", help="Also write logs to a rotating file."
    )
    return parser


def load_config(path: Path) -> dict[str, Any]:
    import tomllib

    if not path.is_file():
        return {}
    with path.open("rb") as fh:
        data: dict[str, Any] = tomllib.load(fh)
    return {key: value for key, value in data.items() if key in CONFIGURABLE}


def configure_logging(verbose: bool, json_logs: bool, log_file: Path | None) -> None:
    from loguru import logger

    logger.remove()
    level = "DEBUG" if verbose else "WARNING"
    if json_logs:
        logger.add(sys.stderr, level=level, serialize=True)
    else:
        logger.add(sys.stderr, level=level, format="<level>{level: <8}</level> | {message}")
    if log_file is not None:
        logger.add(str(log_file), level="DEBUG", rotation="10 MB", retention="7 days", encoding="utf-8")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def read_bytes(path: Path, limit: int) -> bytes:
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as gz:
            return gz.read(limit)
    with path.open("rb") as fh:
        return fh.read(limit)


def load_text(source: Path, opts: Options) -> str:
    limit = -1 if opts.max_bytes is None else opts.max_bytes
    raw = sys.stdin.buffer.read(limit) if source == STDIN else read_bytes(source, limit)
    errors = "strict" if opts.strict else "replace"
    return raw.decode(opts.encoding, errors=errors)


@dataclass(frozen=True, slots=True)
class Result:
    index: int
    source: Path
    text: str | None
    error: str | None


def load_task(task: tuple[int, Path, Options]) -> Result:
    index, source, opts = task
    try:
        return Result(index, source, load_text(source, opts), None)
    except (OSError, LookupError, UnicodeDecodeError) as exc:
        return Result(index, source, None, str(exc))


def load_all(paths: list[Path], opts: Options) -> list[Result]:
    import multiprocessing as mp

    tasks = [(index, path, opts) for index, path in enumerate(paths)]
    if len(paths) == 1 or opts.workers == 1:
        return [load_task(task) for task in tasks]
    with mp.Pool(processes=opts.workers) as pool:
        results = list(pool.imap_unordered(load_task, tasks))
    return sorted(results, key=lambda result: result.index)


# ---------------------------------------------------------------------------
# Selection and rendering
# ---------------------------------------------------------------------------


def select_entries(text: str, opts: Options) -> list[Entry]:
    entries: list[Entry] = list(enumerate(text.splitlines(), start=1))

    if opts.lines is not None or opts.goto is not None:
        start, end = opts.lines if opts.lines is not None else (opts.goto, None)
        entries = [
            entry for entry in entries if (start is None or entry[0] >= start) and (end is None or entry[0] <= end)
        ]

    if opts.grep is not None:
        pattern = re.compile(opts.grep, re.IGNORECASE if opts.ignore_case else 0)
        keep: set[int] = set()
        for index, (_, line) in enumerate(entries):
            if pattern.search(line):
                keep.update(range(max(0, index - opts.context), min(len(entries), index + opts.context + 1)))
        entries = [entries[index] for index in sorted(keep)]

    if opts.head is not None:
        entries = entries[: opts.head]
    if opts.tail is not None:
        entries = entries[-opts.tail :]
    return entries


def make_painter(source: Path, opts: Options) -> Painter:
    from pygments import highlight
    from pygments.formatters import Terminal256Formatter
    from pygments.lexers import TextLexer, get_lexer_for_filename
    from pygments.util import ClassNotFound

    if not opts.colour:
        return _plain
    try:
        lexer: Lexer = TextLexer() if source == STDIN else get_lexer_for_filename(source.name)
    except ClassNotFound:
        lexer = TextLexer()
    formatter = Terminal256Formatter(style=opts.theme)

    def paint(text: str) -> str:
        return highlight(text, lexer, formatter).rstrip("\n")

    return paint


def _plain(text: str) -> str:
    return text


def render(entries: list[Entry], opts: Options, paint: Painter) -> str:

    if not entries:
        return ""
    width = len(str(entries[-1][0]))
    columns = shutil.get_terminal_size((80, 24)).columns
    output: list[str] = []
    previous: int | None = None

    for lineno, text in entries:
        if opts.grep is not None and previous is not None and lineno != previous + 1:
            output.append("--")
        previous = lineno

        if not opts.raw:
            text = ANSI_RE.sub("", text)
        text = text.expandtabs(opts.tabs)

        prefix = f"{lineno:>{width}} | " if opts.number else ""
        if opts.wrap:
            chunks = textwrap.wrap(
                text,
                width=max(1, columns - len(prefix)),
                break_long_words=True,
                replace_whitespace=False,
                drop_whitespace=False,
            ) or [""]
        else:
            chunks = [text]

        for position, chunk in enumerate(chunks):
            lead = prefix if position == 0 else " " * len(prefix)
            output.append(lead + paint(chunk))
    return "\n".join(output)


def emit(text: str, opts: Options) -> None:
    import pydoc

    if opts.no_pager or not sys.stdout.isatty():
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        return
    if opts.pager:
        pydoc.pipepager(text, opts.pager)
    else:
        pydoc.pager(text)


def follow_file(path: Path, opts: Options) -> int:
    from loguru import logger

    logger.info("Following {} (Ctrl+C to stop)", path)
    position = path.stat().st_size
    errors = "strict" if opts.strict else "replace"
    paint = make_painter(path, opts)
    try:
        while True:
            size = path.stat().st_size
            if size < position:
                logger.warning("File was truncated; reading from the start")
                position = 0
            if size > position:
                with path.open("rb") as fh:
                    fh.seek(position)
                    chunk = fh.read()
                position += len(chunk)
                text = chunk.decode(opts.encoding, errors=errors)
                for line in text.splitlines():
                    sys.stdout.write(paint(line) + "\n")
                sys.stdout.flush()
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    # Pre-parse --config so the file can supply defaults before full parsing.
    import dataclasses
    import tomllib

    import argcomplete
    from loguru import logger

    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("-O", "--config", type=Path, default=DEFAULT_CONFIG)
    known, _ = pre.parse_known_args(argv)

    config_error: str | None = None
    try:
        config = load_config(known.config)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        config = {}
        config_error = f"Ignoring config {known.config}: {exc}"

    parser = build_parser()
    parser.set_defaults(**config)
    argcomplete.autocomplete(parser)
    args = parser.parse_args(argv)
    configure_logging(args.verbose, args.json_logs, args.log_file)
    if config_error:
        logger.warning(config_error)

    paths: list[Path] = [Path(item) for item in args.paths] or [STDIN]
    if len(paths) > 1 and STDIN in paths:
        parser.error("standard input ('-') cannot be combined with other files")

    if args.dry_run:
        for path in paths:
            sys.stdout.write(f"{path}\n")
        return 0

    opts = Options.from_args(args)
    if opts.follow and (len(paths) != 1 or paths[0] == STDIN or paths[0].suffix == ".gz"):
        parser.error("--follow needs exactly one plain (non-gzip) file")

    results = load_all(paths, opts)
    failures = [result for result in results if result.error is not None]
    for failure in failures:
        logger.error("{}: {}", failure.source, failure.error)

    sections: list[str] = []
    for result in results:
        if result.text is None:
            continue
        paint = make_painter(result.source, opts)
        body = render(select_entries(result.text, opts), opts, paint)
        if len(paths) > 1:
            body = f"==> {result.source} <==\n{body}"
        sections.append(body)

    if sections:
        if opts.follow:
            emit("\n\n".join(sections), dataclasses.replace(opts, no_pager=True))
            return follow_file(paths[0], opts)
        emit("\n\n".join(sections), opts)

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
