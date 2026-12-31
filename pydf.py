#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: pydf.py renders a colourised, df-style filesystem usage table.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI (classic "pydf" clone) that reads mounted
  filesystems, queries usage via os.statvfs, and prints a terminal-width-fitted table with
  usage bars and per-filesystem colouring. Supports inode display, size formats, mount-file
  overrides, bind-mount filtering, and black-and-white mode.
- Shebang "#!/data/data/com.termux/files/usr/bin/env python" (Linux/Termux).
- Stdlib: argparse, fcntl, math.log, os, pathlib.Path, re, struct, sys, termios,
  typing.Any, unicodedata. Third-party: loguru (from loguru import logger); at import time
  call logger.remove() then logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL",
  "INFO"), format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> |
  <level>{message}</level>" as a single template string). The logger is configured but no
  log calls are made.

PUBLIC INTERFACE (exact)
- COLOURS: dict[str, str] mapping names to ANSI escape strings: none "", default ESC[0m,
  bold ESC[1m, underline ESC[4m, blink ESC[5m, reverse ESC[7m, concealed ESC[8m, black
  ESC[30m, red ESC[31m, green ESC[32m, yellow ESC[33m, blue ESC[34m, magenta ESC[35m,
  cyan ESC[36m, white ESC[37m, on_black ESC[40m, on_red ESC[41m, on_green ESC[42m,
  on_yellow ESC[43m, on_blue ESC[44m, on_magenta ESC[45m, on_cyan ESC[46m, on_white
  ESC[47m, beep chr(7). (ESC is the chr(27) escape character.)
- BARCHAR: str = "#"; BAR_FILLCHAR: str = ".".
- class Bar: __init__(self, percentage: float = 0.0, width: int = 2, header: bool =
  False) -> None; __len__(self) -> int returns self.width; __str__(self) -> str returns
  self.format("l"); format(self, pos: str) -> str: when header return width spaces; else
  size = round(percentage * (width - 2)) and return "[" + manglestring(size * BARCHAR,
  width - 2, pos, BAR_FILLCHAR) + "]".
- def get_terminal_width_termios() -> int | None: ioctl TIOCGWINSZ on
  sys.stdout.fileno() with a zeroed struct "HHHH"; return cols, or None on
  OSError/AttributeError.
- def get_terminal_width_resize() -> int | None: subprocess.getstatusoutput("resize");
  non-zero status or no "COLUMNS=" line -> None; parse the value (strip trailing ";"),
  int() it, ValueError -> None.
- def get_terminal_width() -> int: try termios then resize; first truthy result wins;
  fallback 80.
- def find_mountpoint(path: str) -> str | None: when the path neither exists nor is a
  symlink write "pydf: {path!r}: No such file or directory\n" to stderr and return None;
  otherwise walk parents until Path.is_mount() (stop at root) and return the mountpoint
  string.
- def sanitize_output(s: str) -> str: per character: ord < 32 -> backslash-x with two
  lowercase hex digits; surrogates 0xDC80..0xDCFF -> backslash-x of (code - 0xDC00);
  Unicode category starting "C" or in ("Zl", "Zp") -> backslash-u (4 hex) when
  code <= 0xFFFF else backslash-U (8 hex); otherwise keep the character.
- def out(s: str) -> None: sys.stdout.write(s); on UnicodeEncodeError rewrite with
  s.encode("ascii", "ignore").decode().
- class DumbStatus: statvfs stand-in whose fields f_bsize, f_frsize, f_blocks,
  f_bfree, f_bavail, f_files, f_ffree, f_favail, f_flag, f_namemax all 0.
- def hfnum(size: int, base: int, inodes: bool) -> str: 0 -> "0"; negative -> "?";
  units = [""] + ["k","M","G","T","P","Z","Y"] for inodes, else ["B"] + the same
  suffixes; power = int(log(size) / log(base)) clamped to [0, len(units)-1]; nsize =
  round(size / base**power); when nsize < 10 and power >= 1, step power down once and
  recompute; return str(nsize) + units[power].
- def myformat(number: int, sizeformat: str, fs_blocksize: int, blocksize: int,
  inodes: bool) -> str: size = number * fs_blocksize; a non-zero blocksize -> str(int(
  round(size / blocksize))); else by sizeformat: "-k" -> str(round(size / 1024.0));
  "-m" -> str(round(size / 1048576.0)); "-g" -> str(round(size / 1073741824.0)); "-h"
  -> hfnum(size, 1024, inodes); "-H" -> hfnum(size, 1000, inodes); "--blocks" ->
  str(number); anything else raises ValueError(f"Impossible error, sizeformat=
  {sizeformat!r}").
- def manglestring(s: str, l: int, pos: str, fillchar: str = " ") -> str: pos "r"/"l"/
  "c" -> rjust/ljust/center to l with fillchar, else ValueError("Error in
  manglestring"); when the result exceeds l, keep int(l/2) head chars + "~" + the tail
  from index -int(l/2)+1.
- def makecolour(clist: str | list[str]) -> str: concatenate COLOURS[i] for each item
  present in COLOURS (a bare string is treated as a one-item list).
- def get_all_mountpoints(mountfile: str | list[str]) -> dict[str, tuple[str, str,
  list[str]]]: when mountfile is a path string that exists, open it binary; when it is a
  list, use the first existing path. With a file: decode each line with
  (sys.stdin.encoding or "utf-8") and "surrogateescape"; lines with fewer than 4 fields
  are skipped; fields device, mountpoint, fstype, opts = split()[0:4] (i.e. the file is
  expected in /proc/mounts layout); result maps mountpoint -> (device, fstype,
  opts.split(",")). With no file: run the "mount" command via
  subprocess.getstatusoutput; on failure return {"/": ("/", "", [])}; otherwise parse
  each line by splitting on " on ": device = first token, mountpoint = next token,
  opts = last token stripped of parentheses and split on ","; fstype slot empty; empty
  result falls back to the "/" dummy.
- def niceprint_fs(fs: str) -> str: regex ^/dev/mapper/(.*)-(.*) rewrites to
  "/dev/{group}/{volume}"; otherwise unchanged.
- def is_remote_fs(fs: str) -> bool: fs.lower() in {"nfs","smbfs","cifs","ncpfs","afs",
  "coda","ftpfs","mfs","sshfs","fuse.sshfs","nfs4"}.
- def is_special_fs(fs: str) -> bool: fs.lower() in {"tmpfs","devpts","devtmpfs",
  "proc","sysfs","usbfs","devfs","fdescfs","linprocfs"}.
- def build_parser() -> argparse.ArgumentParser and def main(argv: list[str] | None =
  None) -> None (see CLI section). Entry guard: raise SystemExit(main()).

CLI SURFACE (build_parser)
- description="df-style filesystem usage report with colourised terminal output.",
  add_help=False (help is a manual flag).
- -e/--help: action="help", help "show this help message and exit".
- -a/--all (dest="all_fss"): include filesystems having 0 blocks.
- --human-readable (dest="human_readable"): print sizes in human readable format.
- -H/--si: use powers of 1000 not 1024.
- -b/--block-size (dest="blocksize", type=int, default=0): use BLOCKSIZE-byte blocks.
- -l/--local (dest="local_only"): limit listing to local filesystems.
- -k/--kilobytes: like --block-size=1024. -m/--megabytes: like
  --block-size=1048576. -g/--gigabytes: like --block-size=1073741824.
- -L/--blocks: use filesystem native block size.
- -w/--bw: do not use colours.
- -M/--mounts (dest="mounts_file", default=None): file to get mount information from.
- -B/--show-binds (dest="show_binds", action=argparse.BooleanOptionalAction,
  default=True): show 'mount --bind' mounts (also --no-show-binds).
- -i/--inodes: show inode instead of block usage.
- positional "args" nargs="*": filesystems or mount points to display.

MAIN FLOW
- Sizeformat precedence: --human-readable "-h" (also the default), --si "-H",
  --kilobytes "-k", --megabytes "-m", --gigabytes "-g", --blocks "--blocks".
- Colour roles: normal "default", header "yellow", local "default", remote "green",
  special "blue", readonly "cyan", filled "red", full "on_red"; -w/--bw sets every role
  to "none".
- mountfile = --mounts or ["/etc/mtab", "/etc/mnttab", "/proc/mounts"]; terminal width
  via get_terminal_width().
- Column layout fmt_def (name, width, alignment): fs 10 l, size 5 r, used 5 r, avail
  5 r, perc 4 r, bar 0.1 l (fraction of terminal width: int(0.1 * width) - 1), on 11 l.
- Header labels: Filesystem, Nodes (--inodes) or Size, Used, Avail, Use%, Mounted on,
  and a header Bar (renders as blanks).
- Row construction per mountpoint: look up (device, fstype, opts) with fallback
  ("-","-","-"); device through niceprint_fs; rdonly = "ro" in opts or fstype in
  ("iso9660","udf"); bind = "bind" or "rbind" in opts; statvfs (OSError -> DumbStatus);
  fs_blocksize = f_bsize or f_frsize when zero. Skip the row when (f_blocks == 0 or
  special fs) unless -a, and when bind unless show_binds. used = blocks - free;
  inode variants from f_files/f_ffree/f_favail. Percentage = round(100 * used / size,
  1) (ZeroDivisionError -> 0 with "-"); inode mode uses inode numbers and passes
  fs_blocksize 1 to myformat. Base colour: local; remote fs -> remote colour;
  zero-size or special -> special colour. For the perc/avail/bar columns only, override
  to readonly colour when read-only, full colour (on_red) when perc > 99.0, filled
  (red) when perc > 95.0. The bar cell is Bar(perc / 100.0, computed width). Non-Bar
  cell text passes through sanitize_output(str(...)).
- With positional args: resolve each and map to its mountpoint via find_mountpoint
  (dropping None results); otherwise list all mountpoints, filter remote filesystems
  with -l, and sort. Unknown mountpoints still render with device "-".
- Table fitting (squeeze_table to terminal_width - 1): compute per-column max content
  widths; minimum widths from fmt_def (fractional bar width scaled); when total width
  plus separators exceeds the target, shrink the columns with the largest slack first
  (reduce a column by its slack or the remaining excess); if still too wide, keep the
  original widths. Then each cell: Bar cells grow by int(-to_reduce * 0.3) when the
  table is narrower than the target and are formatted with their column alignment;
  other cells are manglestring()ed to the new width.
- Output: per row, cells separated by a single space prefixed by makecolour("none");
  each cell written as makecolour(colour) + text; rows end with an empty write, the
  normal colour reset, and "\n". All output through out().

EDGE CASES & ERROR HANDLING
- Missing path arguments: stderr message, row skipped. statvfs failures use the
  zeroed DumbStatus (row then typically dropped unless -a).
- Terminal size unavailable: 80 columns. Non-terminal stdout: ioctl fails, "resize"
  fallback, still 80.
- Control/surrogate/unusual characters in device or mount names are escaped by
  sanitize_output so no raw control bytes are printed; UnicodeEncodeError on write
  degrades to ASCII.
- Division by zero (zero blocks/inodes) yields "-" percent.
- Zero-block and special filesystems hidden unless -a; bind mounts hidden with
  --no-show-binds.

NON-FUNCTIONAL
- Read-only tool: only reads mount tables and statvfs; writes nothing but stdout/
  stderr. No caching. Deterministic given mount table order (positional-args mode
  preserves argument order; default mode sorts mountpoints)."""

from __future__ import annotations
import argparse
import fcntl
from math import log
import os
from pathlib import Path
import re
import struct
import sys
import termios
from typing import Any
import unicodedata

from loguru import logger


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

COLOURS: dict[str, str] = {
    "none": "",
    "default": "\033[0m",
    "bold": "\033[1m",
    "underline": "\033[4m",
    "blink": "\033[5m",
    "reverse": "\033[7m",
    "concealed": "\033[8m",
    "black": "\033[30m",
    "red": "\033[31m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "blue": "\033[34m",
    "magenta": "\033[35m",
    "cyan": "\033[36m",
    "white": "\033[37m",
    "on_black": "\033[40m",
    "on_red": "\033[41m",
    "on_green": "\033[42m",
    "on_yellow": "\033[43m",
    "on_blue": "\033[44m",
    "on_magenta": "\033[45m",
    "on_cyan": "\033[46m",
    "on_white": "\033[47m",
    "beep": "\007",
}


class Bar:
    def __init__(self, percentage: float = 0.0, width: int = 2, header: bool = False) -> None:
        """Initialize the instance state from the supplied arguments."""
        self.percentage = percentage
        self.width = width
        self.header = header

    def __len__(self) -> int:
        """Return the number of items represented by the object."""
        return self.width

    def __str__(self) -> str:
        """Return the object's display string."""
        return self.format("l")

    def format(self, pos: str) -> str:
        if self.header:
            return " " * self.width
        size = round(self.percentage * (self.width - 2))
        return "[" + manglestring(size * BARCHAR, self.width - 2, pos, BAR_FILLCHAR) + "]"


def get_terminal_width_termios() -> int | None:
    """Return terminal width termios."""

    try:
        pass
    except ImportError:
        return None
    s = struct.pack("HHHH", 0, 0, 0, 0)
    try:
        _lines, cols, _xpixels, _ypixels = struct.unpack(
            "HHHH", fcntl.ioctl(sys.stdout.fileno(), termios.TIOCGWINSZ, s)
        )
    except (OSError, AttributeError):
        return None
    return cols


def get_terminal_width_resize() -> int | None:
    """Return terminal width resize."""

    import subprocess

    status, output = subprocess.getstatusoutput("resize")
    if status != 0:
        return None
    c = [x for x in output.split("\n") if x.startswith("COLUMNS=")]
    if c:
        val = c[0].split("=", 1)[1]
        val = val.removesuffix(";")
        try:
            return int(val)
        except ValueError:
            return None
    return None


def get_terminal_width() -> int:
    """Return terminal width."""
    for handler in [get_terminal_width_termios, get_terminal_width_resize]:
        width = handler()
        if width:
            return width
    return 80


def find_mountpoint(path: str) -> str | None:
    """Find mountpoint."""

    p = Path(path)
    if not (p.exists() or p.is_symlink()):
        sys.stderr.write(f"pydf: {path!r}: No such file or directory\n")
        return None
    while not p.is_mount():
        parent = p.parent
        if parent == p:
            break
        p = parent
    return str(p)


def sanitize_output(s: str) -> str:
    """Sanitize output."""

    r = ""
    for c in s:
        code = ord(c)
        if code < 32:
            r += f"\\x{code:02x}"
        elif 0xDC80 <= code <= 0xDCFF:
            r += f"\\x{code - 0xDC00:02x}"
        elif unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp"):
            if code <= 0xFFFF:
                r += f"\\u{code:04X}"
            else:
                r += f"\\U{code:08X}"
        else:
            r += c
    return r


def out(s: str) -> None:
    try:
        sys.stdout.write(s)
    except UnicodeEncodeError:
        sys.stdout.write(s.encode("ascii", "ignore").decode())


class DumbStatus:
    f_bsize = f_frsize = f_blocks = f_bfree = f_bavail = f_files = f_ffree = f_favail = f_flag = f_namemax = 0


def hfnum(size: int, base: int, inodes: bool) -> str:

    if size == 0:
        return "0"
    if size < 0:
        return "?"
    units = [""] if inodes else ["B"]
    units += ["k", "M", "G", "T", "P", "Z", "Y"]
    power = int(log(size) / log(base)) if size > 0 else 0
    power = max(0, min(power, len(units) - 1))
    nsize = round(1.0 * size / (base**power))
    if nsize < 10 and power >= 1:
        power -= 1
        nsize = round(1.0 * size / (base**power))
    return str(nsize) + units[power]


def myformat(number: int, sizeformat: str, fs_blocksize: int, blocksize: int, inodes: bool) -> str:
    size = int(number) * fs_blocksize
    if blocksize:
        sn = round(1.0 * size / blocksize)
        return str(int(sn))
    if sizeformat == "-k":
        return str(round(size / 1024.0))
    elif sizeformat == "-m":
        return str(round(size / (1024.0 * 1024)))
    elif sizeformat == "-g":
        return str(round(size / (1024.0 * 1024 * 1024)))
    elif sizeformat == "-h":
        return hfnum(size, 1024, inodes)
    elif sizeformat == "-H":
        return hfnum(size, 1000, inodes)
    elif sizeformat == "--blocks":
        return str(number)
    else:
        msg = f"Impossible error, sizeformat={sizeformat!r}"
        raise ValueError(msg)


def manglestring(s: str, l: int, pos: str, fillchar: str = " ") -> str:
    if pos == "r":
        ns = s.rjust(l, fillchar)
    elif pos == "l":
        ns = s.ljust(l, fillchar)
    elif pos == "c":
        ns = s.center(l, fillchar)
    else:
        msg = "Error in manglestring"
        raise ValueError(msg)
    if len(ns) > l:
        ns = ns[: int(l / 2)] + "~" + ns[-int(l / 2) + 1 :]
    return ns


def makecolour(clist: str | list[str]) -> str:
    if isinstance(clist, str):
        lclist = [clist]
    else:
        lclist = clist
    return "".join(COLOURS[i] for i in lclist if i in COLOURS)


def get_all_mountpoints(mountfile: str | list[str]) -> dict[str, tuple[str, str, list[str]]]:
    """Return all mountpoints."""

    import subprocess

    dummy_result = {"/": ("/", "", [])}
    f = None
    if isinstance(mountfile, str):
        if Path(mountfile).exists():
            f = open(mountfile, "rb")
    else:
        for i in mountfile:
            if Path(i).exists():
                f = open(i, "rb")
                break

    if f is None:
        status, mout = subprocess.getstatusoutput("mount")
        if status != 0:
            return dummy_result
        r = {}
        for line in mout.split("\n"):
            if " on " not in line:
                continue
            device, on = line.split(" on ", 1)
            device = device.split()[0]
            onparts = on.split()
            on = onparts[0]
            opts = onparts[-1][1:-1].split(",")
            r[on] = (device, "", opts)
        return r or dummy_result

    mountlines = f.readlines()
    f.close()
    errhandler = "surrogateescape" if sys.version_info >= (3, 1) else "replace"
    mountlines = [x.decode(sys.stdin.encoding or "utf-8", errhandler) for x in mountlines]
    r = {}
    for l in mountlines:
        spl = l.split()
        if len(spl) < 4:
            continue
        device, mp, typ, opts = spl[0:4]
        r[mp] = (device, typ, opts.split(","))
    return r


def niceprint_fs(fs: str) -> str:

    match_obj = re.search(r"^\/dev\/mapper\/(.*)-(.*)", str(fs))
    if match_obj:
        return f"/dev/{match_obj.group(1)}/{match_obj.group(2)}"
    return fs


def is_remote_fs(fs: str) -> bool:
    """Return whether remote fs."""
    return fs.lower() in ["nfs", "smbfs", "cifs", "ncpfs", "afs", "coda", "ftpfs", "mfs", "sshfs", "fuse.sshfs", "nfs4"]


def is_special_fs(fs: str) -> bool:
    """Return whether special fs."""
    return fs.lower() in ["tmpfs", "devpts", "devtmpfs", "proc", "sysfs", "usbfs", "devfs", "fdescfs", "linprocfs"]


BARCHAR: str = "#"
BAR_FILLCHAR: str = "."


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="df-style filesystem usage report with colourised terminal output.", add_help=False
    )
    parser.add_argument("-e", "--help", action="help", help="show this help message and exit")
    parser.add_argument("-a", "--all", dest="all_fss", action="store_true", help="include filesystems having 0 blocks")
    parser.add_argument(
        "--human-readable", dest="human_readable", action="store_true", help="print sizes in human readable format"
    )
    parser.add_argument("-H", "--si", action="store_true", help="use powers of 1000 not 1024")
    parser.add_argument("-b", "--block-size", dest="blocksize", type=int, default=0, help="use BLOCKSIZE-byte blocks")
    parser.add_argument(
        "-l", "--local", dest="local_only", action="store_true", help="limit listing to local filesystems"
    )
    parser.add_argument("-k", "--kilobytes", action="store_true", help="like --block-size=1024")
    parser.add_argument("-m", "--megabytes", action="store_true", help="like --block-size=1048576")
    parser.add_argument("-g", "--gigabytes", action="store_true", help="like --block-size=1073741824")
    parser.add_argument("-L", "--blocks", action="store_true", help="use filesystem native block size")
    parser.add_argument("-w", "--bw", action="store_true", help="do not use colours")
    parser.add_argument("-M", "--mounts", dest="mounts_file", default=None, help="File to get mount information from")
    parser.add_argument(
        "-B",
        "--show-binds",
        dest="show_binds",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="show 'mount --bind' mounts",
    )
    parser.add_argument("-i", "--inodes", action="store_true", help="show inode instead of block usage")
    parser.add_argument("args", nargs="*", help="Filesystems or mount points to display")
    return parser


def main(argv: list[str] | None = None) -> None:
    """Run the command-line interface."""

    ns = build_parser().parse_args(argv)
    all_fss: bool = ns.all_fss
    human_readable: bool = ns.human_readable
    si: bool = ns.si
    blocksize: int = ns.blocksize
    local_only: bool = ns.local_only
    kilobytes: bool = ns.kilobytes
    megabytes: bool = ns.megabytes
    gigabytes: bool = ns.gigabytes
    blocks: bool = ns.blocks
    bw: bool = ns.bw
    mounts_file: str | None = ns.mounts_file
    show_binds: bool = ns.show_binds
    inodes: bool = ns.inodes
    args: list[str] = ns.args
    sizeformat = "-h"
    if human_readable:
        sizeformat = "-h"
    elif si:
        sizeformat = "-H"
    elif kilobytes:
        sizeformat = "-k"
    elif megabytes:
        sizeformat = "-m"
    elif gigabytes:
        sizeformat = "-g"
    elif blocks:
        sizeformat = "--blocks"

    normal_colour = "default"
    header_colour = "yellow"
    local_fs_colour = "default"
    remote_fs_colour = "green"
    special_fs_colour = "blue"
    readonly_fs_colour = "cyan"
    filled_fs_colour = "red"
    full_fs_colour = "on_red"

    if bw:
        normal_colour = header_colour = local_fs_colour = remote_fs_colour = special_fs_colour = filled_fs_colour = (
            full_fs_colour
        ) = "none"

    mountfile = mounts_file or ["/etc/mtab", "/etc/mnttab", "/proc/mounts"]
    terminal_width = get_terminal_width()
    mountpoints = get_all_mountpoints(mountfile)

    fmt_def = [
        ("fs", 10, "l"),
        ("size", 5, "r"),
        ("used", 5, "r"),
        ("avail", 5, "r"),
        ("perc", 4, "r"),
        ("bar", 0.1, "l"),
        ("on", 11, "l"),
    ]

    header_dict = {
        "fs": "Filesystem",
        "size": "Nodes" if inodes else "Size",
        "used": "Used",
        "avail": "Avail",
        "on": "Mounted on",
        "fstype": "Type",
        "perc": "Use%",
        "bar": Bar(header=True),
    }

    def get_row_mp(mp: str | None) -> list[list[Any]] | None:

        if mp:
            if mp in mountpoints:
                device, fstype, opts = mountpoints[mp]
                device = niceprint_fs(device)
            else:
                device, fstype, opts = "-", "-", "-"
            rdonly = "ro" in opts or fstype in ("iso9660", "udf")
            bind = "bind" in opts or "rbind" in opts

            try:
                status = os.statvfs(mp)
            except OSError:
                status = DumbStatus()
            fs_blocksize = status.f_bsize if status.f_bsize != 0 else status.f_frsize
            free = status.f_bfree
            size = status.f_blocks
            avail = status.f_bavail
            inodes_free = status.f_ffree
            inodes_size = status.f_files
            inodes_avail = status.f_favail

            if (size == 0 or is_special_fs(fstype)) and not all_fss:
                return None
            if bind and not show_binds:
                return None

            used = size - free
            inodes_used = inodes_size - inodes_free

            if inodes:
                size_f = myformat(inodes_size, sizeformat, 1, blocksize, inodes)
                used_f = myformat(inodes_used, sizeformat, 1, blocksize, inodes)
                avail_f = myformat(inodes_avail, sizeformat, 1, blocksize, inodes)
                try:
                    perc = round(100.0 * inodes_used / inodes_size, 1)
                    perc_f = str(perc)
                except ZeroDivisionError:
                    perc = 0
                    perc_f = "-"
            else:
                size_f = myformat(size, sizeformat, fs_blocksize, blocksize, inodes)
                used_f = myformat(used, sizeformat, fs_blocksize, blocksize, inodes)
                avail_f = myformat(avail, sizeformat, fs_blocksize, blocksize, inodes)
                try:
                    perc = round(100.0 * used / size, 1)
                    perc_f = str(perc)
                except ZeroDivisionError:
                    perc = 0
                    perc_f = "-"

            info = {
                "fs": device,
                "size": size_f,
                "used": used_f,
                "avail": avail_f,
                "on": mp,
                "fstype": fstype,
                "perc": perc_f,
                "bar": None,
            }
            current_colour = local_fs_colour
            if is_remote_fs(fstype):
                current_colour = remote_fs_colour
            elif size == 0 or is_special_fs(fstype):
                current_colour = special_fs_colour
        else:
            current_colour = header_colour

        row = []
        for j in fmt_def:
            col_name, width_val, _pos = j
            if col_name == "bar" and 0 < width_val < 1:
                width_val = int(width_val * terminal_width) - 1

            if mp:
                if col_name in ["perc", "avail", "bar"]:
                    if rdonly:
                        current_colour = readonly_fs_colour
                    elif perc > 99.0:
                        current_colour = full_fs_colour
                    elif perc > 95.0:
                        current_colour = filled_fs_colour
                if col_name == "bar":
                    info["bar"] = Bar(perc / 100.0, int(width_val))

                text = info[col_name]
                if not isinstance(text, Bar):
                    text = sanitize_output(str(text))
            else:
                text = header_dict[col_name]
                if col_name == "bar" and isinstance(text, Bar):
                    text.width = int(width_val)

            row.append([current_colour, text])
        return row

    def squeeze_table(table: list[list[list[Any]]], desired_width: int) -> None:
        cols = len(table[0])
        minrow = []
        for j in fmt_def:
            w = j[1]
            if 0 < w < 1:
                w = int(w * terminal_width) - 1
            minrow.append(int(w))

        maxrow = [0] * cols
        for row in table:
            for col in range(cols):
                maxrow[col] = max(maxrow[col], len(str(row[col][1])))

        deltarow = [maxrow[i] - minrow[i] for i in range(cols)]
        deltas = sorted(zip(deltarow, range(cols)), reverse=True)

        to_reduce = sum(maxrow) + (cols - 1) * len(" ") - desired_width
        new_maxrow = maxrow[:]
        for delta, i in deltas:
            if to_reduce < 0:
                break
            if delta >= to_reduce:
                new_maxrow[i] -= to_reduce
                to_reduce = 0
                break
            new_maxrow[i] -= delta
            to_reduce -= delta

        if to_reduce > 0:
            new_maxrow = maxrow

        for row in table:
            for col in range(cols):
                cell_content = row[col][1]
                if isinstance(cell_content, Bar):
                    cell_content.width += int(-to_reduce * 0.3) if to_reduce < 0 else 0
                    row[col][1] = cell_content.format(fmt_def[col][2])
                else:
                    row[col][1] = manglestring(str(cell_content), new_maxrow[col], fmt_def[col][2])

    def display_table(table: list[list[list[Any]]]) -> None:
        squeeze_table(table, terminal_width - 1)
        colsepcol = makecolour("none")
        for row in table:
            firstcol = True
            for colourcode, text in row:
                if firstcol:
                    firstcol = False
                else:
                    out(colsepcol)
                    out(" ")
                out(makecolour(colourcode))
                out(str(text))
            out("")
            out(makecolour(normal_colour))
            out("\n")

    if args:
        mp_to_display = [find_mountpoint(str(Path(x).resolve())) for x in args]
        mp_to_display = [x for x in mp_to_display if x is not None]
    else:
        mp_to_display = list(mountpoints.keys())
        if local_only:
            mp_to_display = [x for x in mp_to_display if not is_remote_fs(mountpoints[x][1])]
        mp_to_display.sort()

    header_row = get_row_mp(None)
    assert header_row is not None
    table: list[list[list[Any]]] = [header_row]
    for mp in mp_to_display:
        r = get_row_mp(mp)
        if r is not None:
            table.append(r)

    display_table(table)


if __name__ == "__main__":
    raise SystemExit(main())
