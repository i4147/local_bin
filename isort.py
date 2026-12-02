#!/data/data/com.termux/files/usr/bin/env python
"""
isort - A Python utility / library to sort imports.

This is a single-file re-implementation of isort's core functionality:
sorts imports alphabetically, separates them into sections (STANDARD LIBRARY,
THIRD PARTY, FIRST PARTY, LOCAL FOLDER), and writes them back to the file.

Usage as a CLI:
    $ python isort.py file.py [file2.py ...]
    $ python isort.py --check-only --diff file.py
    $ python isort.py --profile black --line-length 88 file.py

Usage as a library:
    >>> from isort import sort_string, sort_file
    >>> sort_string("import os\\nimport sys\\n")
    'import os\\nimport sys\\n'
"""

from __future__ import annotations

import argparse
import io
import os
import re
import sys
import tokenize
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import (
    Iterable,
    Iterator,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

__version__ = "5.13.2-singlefile"
__all__ = [
    "sort_string",
    "sort_file",
    "SortImports",
    "PlaceImports",
    "KnownStandardLibrary",
    "Config",
    "wrap_modes",
    "wrap_modes_short",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_LINE_LENGTH = 79
DEFAULT_WRAP_LENGTH = 0  # means line_length
DEFAULT_SECTIONS = (
    "FUTURE",
    "STDLIB",
    "THIRDPARTY",
    "FIRSTPARTY",
    "LOCALFOLDER",
)

DEFAULT_FORCE_SINGLE_LINE = False

SECTION_ORDER: dict[str, int] = {
    "FUTURE": 0,
    "STDLIB": 1,
    "THIRDPARTY": 2,
    "FIRSTPARTY": 3,
    "LOCALFOLDER": 4,
}

TOKEN_COMMENT = tokenize.COMMENT
TOKEN_NL = tokenize.NL
TOKEN_NEWLINE = tokenize.NEWLINE
TOKEN_INDENT = tokenize.INDENT
TOKEN_DEDENT = tokenize.DEDENT
TOKEN_NAME = tokenize.NAME
TOKEN_DOT = tokenize.OP  # '.' is OP in py3

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _split_csv(value: Optional[str]) -> Optional[List[str]]:
    """Split a comma-separated string into a list, or return None if empty."""
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


class Config:
    """Configuration for isort."""

    def __init__(
        self,
        file_path: Optional[str] = None,
        line_length: int = DEFAULT_LINE_LENGTH,
        wrap_length: int = DEFAULT_WRAP_LENGTH,
        sections: Optional[Sequence[str]] = None,
        default_section: str = "THIRDPARTY",
        force_single_line: bool = DEFAULT_FORCE_SINGLE_LINE,
        known_first_party: Optional[Iterable[str]] = None,
        known_third_party: Optional[Iterable[str]] = None,
        known_standard_library: Optional[Iterable[str]] = None,
        profile: Optional[str] = None,
        force_sort_within_sections: bool = False,
        order_by_type: bool = True,
        atomic: bool = False,
        check_only: bool = False,
        diff: bool = False,
        quiet: bool = False,
        quiet_reason: Optional[str] = None,
        colors: bool = False,
        force_grid_wrap: bool = False,
        use_parentheses: bool = False,
        ensure_newline_before_comments: bool = True,
        line_ending: Optional[str] = None,
        combine_as_imports: bool = False,
        include_trailing_comma: bool = False,
        from_first: bool = False,
        multi_line_output: int = 0,  # 0 = grid, 1 = vertical, 2 = hanging, 3 = vertical-hanging
        indent: str = "    ",  # 4 spaces
        comment_prefix: str = "#",
        balanced_wrapping: bool = False,
        combine_straight_lines: bool = True,
        ignore_comments: bool = False,
        length_sort: bool = False,
        length_sort_straight: bool = False,
        add_imports: Optional[Iterable[str]] = None,
        remove_imports: Optional[Iterable[str]] = None,
        constrain_editable_package: bool = False,
        detect_relative_local: bool = True,
        no_lines_before: Optional[Iterable[str]] = None,
        lines_between_sections: int = 1,
        lines_between_types: int = 0,
        relative_imports_order: str = "closest-to-furthest",
    ) -> None:
        self.file_path = file_path
        self.line_length = line_length
        self.wrap_length = wrap_length if wrap_length else line_length
        self.sections = list(sections) if sections else list(DEFAULT_SECTIONS)
        self.default_section = default_section
        self.force_single_line = force_single_line
        self.known_first_party = set(known_first_party or ())
        self.known_third_party = set(known_third_party or ())
        self.known_standard_library = set(known_standard_library or ())
        self.profile = profile
        self.force_sort_within_sections = force_sort_within_sections
        self.order_by_type = order_by_type
        self.atomic = atomic
        self.check_only = check_only
        self.diff = diff
        self.quiet = quiet
        self.quiet_reason = quiet_reason
        self.colors = colors
        self.force_grid_wrap = force_grid_wrap
        self.use_parentheses = use_parentheses
        self.ensure_newline_before_comments = ensure_newline_before_comments
        self.line_ending = line_ending
        self.combine_as_imports = combine_as_imports
        self.include_trailing_comma = include_trailing_comma
        self.from_first = from_first
        self.multi_line_output = multi_line_output
        self.indent = indent
        self.comment_prefix = comment_prefix
        self.balanced_wrapping = balanced_wrapping
        self.combine_straight_lines = combine_straight_lines
        self.ignore_comments = ignore_comments
        self.length_sort = length_sort
        self.length_sort_straight = length_sort_straight
        self.add_imports = list(add_imports or ())
        self.remove_imports = list(remove_imports or ())
        self.constrain_editable_package = constrain_editable_package
        self.detect_relative_local = detect_relative_local
        self.no_lines_before = set(no_lines_before or ())
        self.lines_between_sections = lines_between_sections
        self.lines_between_types = lines_between_types
        self.relative_imports_order = relative_imports_order

        # Apply profile presets
        if profile == "black":
            self.line_length = 88
            self.wrap_length = 0
            self.force_single_line = False
            self.include_trailing_comma = True
            self.use_parentheses = True
            self.ensure_newline_before_comments = True
            self.multi_line_output = 0  # grid
            self.combine_as_imports = True
            self.combine_straight_lines = True
            self.default_section = "THIRDPARTY"
            self.force_sort_within_sections = True
        elif profile == "google":
            self.line_length = 80
            self.force_sort_within_sections = True
            self.default_section = "THIRDPARTY"
            self.from_first = True
        elif profile == "google-legacy":
            self.line_length = 80
            self.force_sort_within_sections = True
            self.default_section = "THIRDPARTY"
        elif profile == "hug":
            self.line_length = 100
            self.use_parentheses = True
            self.include_trailing_comma = True
            self.default_section = "THIRDPARTY"
            self.force_sort_within_sections = True
            self.force_single_line = False
        elif profile == "pep8":
            self.line_length = 79
            self.force_sort_within_sections = True
        elif profile == "prettier":
            self.line_length = 80
            self.use_parentheses = True
            self.include_trailing_comma = True
            self.multi_line_output = 0
            self.force_sort_within_sections = True
        elif profile == "django":
            self.line_length = 79
            self.force_sort_within_sections = True
            self.from_first = True

    @classmethod
    def from_argparse(cls, args: argparse.Namespace) -> "Config":
        return cls(
            file_path=getattr(args, "file_path", None),
            line_length=getattr(args, "line_length", DEFAULT_LINE_LENGTH),
            wrap_length=getattr(args, "wrap_length", DEFAULT_WRAP_LENGTH),
            profile=getattr(args, "profile", None),
            force_single_line=getattr(args, "force_single_line", False),
            force_sort_within_sections=getattr(args, "force_sort_within_sections", False),
            order_by_type=not getattr(args, "no_order_by_type", False),
            atomic=getattr(args, "atomic", False),
            check_only=getattr(args, "check_only", False),
            diff=getattr(args, "diff", False),
            quiet=getattr(args, "quiet", False),
            quiet_reason=getattr(args, "quiet_reason", None),
            colors=getattr(args, "colors", False),
            force_grid_wrap=getattr(args, "force_grid_wrap", False),
            use_parentheses=getattr(args, "use_parentheses", False),
            line_ending=getattr(args, "line_ending", None),
            include_trailing_comma=getattr(args, "include_trailing_comma", False),
            from_first=getattr(args, "from_first", False),
            indent=getattr(args, "indent", "    "),
            length_sort=getattr(args, "length_sort", False),
            length_sort_straight=getattr(args, "length_sort_straight", False),
            multi_line_output=getattr(args, "multi_line_output", 0),
            known_first_party=_split_csv(getattr(args, "known_first_party", None)),
            known_third_party=_split_csv(getattr(args, "known_third_party", None)),
            known_standard_library=_split_csv(getattr(args, "known_standard_library", None)),
            no_lines_before=_split_csv(getattr(args, "no_lines_before", None)),
        )


# ---------------------------------------------------------------------------
# Tokenization / parsing helpers
# ---------------------------------------------------------------------------


def tokenize_file(file_contents: str) -> List[tokenize.TokenInfo]:
    """Tokenize a string of Python source, returning a list of tokens."""
    tokens: List[tokenize.TokenInfo] = []
    readline = io.StringIO(file_contents).readline
    try:
        for tok in tokenize.generate_tokens(readline):
            tokens.append(tok)
    except tokenize.TokenError:
        # If the file can't be fully tokenized, return what we have.
        pass
    return tokens


# ---------------------------------------------------------------------------
# Import statement representation
# ---------------------------------------------------------------------------


class Section(Enum):
    FUTURE = auto()
    STDLIB = auto()
    THIRDPARTY = auto()
    FIRSTPARTY = auto()
    LOCALFOLDER = auto()


@dataclass
class Import:
    """A single parsed import statement."""

    raw: str = ""
    module: str = ""
    package: str = ""  # e.g. 'os' in 'import os.path'
    module_parts: List[str] = field(default_factory=list)
    line: int = 0
    col_offset: int = 0
    is_from: bool = False
    is_relative: bool = False
    level: int = 0  # number of dots for relative imports
    names: List[Tuple[str, Optional[str]]] = field(default_factory=list)  # (name, asname)
    star: bool = False
    comments: List[str] = field(default_factory=list)
    force_single_line: bool = False
    straight: bool = False
    section: Optional[Section] = None
    order: int = 0

    @property
    def key(self) -> str:
        """Sort key for the import."""
        if self.is_from:
            return self.module.lower()
        return self.module.lower()

    @property
    def straight_key(self) -> str:
        return f"{self.module.lower()}|{','.join(n.lower() for n, _ in self.names)}"

    def __repr__(self) -> str:
        return f"<Import module={self.module!r} from={self.is_from}>"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def parse_imports(file_contents: str, config: Config) -> List[Import]:
    """Parse import statements from Python source code."""
    imports: List[Import] = []
    tokens = tokenize_file(file_contents)

    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]

        # Detect 'import' or 'from'
        if tok.type == tokenize.NAME and tok.string == "import":
            imp = _parse_import_statement(tokens, i, config, file_contents)
            if imp:
                imports.append(imp)
                i = imp._next_index  # type: ignore[attr-defined]
                continue
            i += 1
        elif tok.type == tokenize.NAME and tok.string == "from":
            imp = _parse_from_statement(tokens, i, config, file_contents)
            if imp:
                imports.append(imp)
                i = imp._next_index  # type: ignore[attr-defined]
                continue
            i += 1
        else:
            i += 1

    return imports


def _parse_import_statement(
    tokens: List[tokenize.TokenInfo],
    start: int,
    config: Config,
    file_contents: str,
) -> Optional[Import]:
    """Parse `import a, b.c as d` style statement.

    Returns an Import with one entry per imported name (e.g. `import os, sys`
    becomes two names).  Sets ``_next_index`` to the token index just past the
    statement.
    """
    i = start + 1  # skip 'import'
    names: List[Tuple[str, Optional[str]]] = []
    line = tokens[start].start[0]
    col_offset = tokens[start].start[1]

    current_parts: List[str] = []
    asname: Optional[str] = None

    while i < len(tokens):
        tok = tokens[i]

        if tok.type == tokenize.NEWLINE or tok.type == tokenize.ENDMARKER:
            break
        if tok.type in (tokenize.COMMENT, tokenize.NL):
            i += 1
            continue

        # Comma separates multiple imported modules.
        if tok.type == tokenize.OP and tok.string == ",":
            if current_parts:
                mod = ".".join(current_parts)
                names.append((mod, asname))
                current_parts = []
                asname = None
            i += 1
            continue

        # `name as alias`
        if tok.type == tokenize.NAME and tok.string == "as":
            i += 1
            if i < len(tokens) and tokens[i].type == tokenize.NAME:
                asname = tokens[i].string
                i += 1
            continue

        # Dotted name separator — skip it; the next NAME will be appended,
        # and we join with "." when flushing.
        if tok.type == tokenize.OP and tok.string == ".":
            i += 1
            continue

        if tok.type == tokenize.NAME:
            current_parts.append(tok.string)
            i += 1
            continue

        i += 1

    # Flush the last name.
    if current_parts:
        mod = ".".join(current_parts)
        names.append((mod, asname))

    if not names:
        return None

    # Package = top-level module name (first dotted segment of the first name).
    package = names[0][0].split(".")[0] if names else ""

    imp = Import(
        raw="",
        module=names[0][0] if len(names) == 1 else "",
        package=package,
        module_parts=[m.split(".")[0] for m, _ in names],
        line=line,
        col_offset=col_offset,
        is_from=False,
        is_relative=False,
        level=0,
        names=names,
        star=False,
    )
    imp._next_index = i  # type: ignore[attr-defined]
    return imp


def _parse_from_statement(
    tokens: List[tokenize.TokenInfo],
    start: int,
    config: Config,
    file_contents: str,
) -> Optional[Import]:
    """Parse `from x.y import a, b as c` style statement.

    Sets ``_next_index`` to the token index just past the statement.
    """
    i = start + 1  # skip 'from'
    level = 0

    # Count leading dots for relative imports.
    while i < len(tokens):
        tok = tokens[i]
        if tok.type == tokenize.OP and tok.string == ".":
            level += 1
            i += 1
            continue
        break

    # Read module name parts (dotted).  If the next token is `import`
    # (e.g. `from . import x`) there is no module name.
    mod_parts: List[str] = []
    while i < len(tokens):
        tok = tokens[i]
        if tok.type == tokenize.NAME and tok.string == "import":
            break
        if tok.type == tokenize.NAME:
            mod_parts.append(tok.string)
            i += 1
            # Consume any further dotted segments.
            while i < len(tokens):
                t2 = tokens[i]
                if t2.type == tokenize.OP and t2.string == ".":
                    i += 1
                    if i < len(tokens) and tokens[i].type == tokenize.NAME:
                        mod_parts.append(tokens[i].string)
                        i += 1
                    continue
                break
            break
        i += 1

    module = ".".join(mod_parts)
    is_relative = level > 0

    # Skip to the `import` keyword.
    while i < len(tokens):
        tok = tokens[i]
        if tok.type == tokenize.NAME and tok.string == "import":
            i += 1
            break
        i += 1

    names: List[Tuple[str, Optional[str]]] = []
    star = False
    current: List[str] = []
    asname: Optional[str] = None

    while i < len(tokens):
        tok = tokens[i]

        if tok.type == tokenize.NEWLINE or tok.type == tokenize.ENDMARKER:
            break
        if tok.type in (tokenize.COMMENT, tokenize.NL):
            i += 1
            continue

        if tok.type == tokenize.OP and tok.string == ",":
            if current:
                nm = "".join(current)
                names.append((nm, asname))
                current = []
                asname = None
            i += 1
            continue

        if tok.type == tokenize.OP and tok.string == "*":
            star = True
            i += 1
            continue

        if tok.type == tokenize.NAME and tok.string == "as":
            i += 1
            if i < len(tokens) and tokens[i].type == tokenize.NAME:
                asname = tokens[i].string
                if current:
                    nm = "".join(current)
                    names.append((nm, asname))
                    current = []
                    asname = None
                i += 1
            continue

        if tok.type == tokenize.NAME:
            current.append(tok.string)
            i += 1
            continue

        i += 1

    # Flush the last name.
    if current:
        nm = "".join(current)
        names.append((nm, asname))

    if not names and not star:
        return None

    package = mod_parts[0] if mod_parts else ""

    imp = Import(
        raw="",
        module=module,
        package=package,
        module_parts=mod_parts,
        line=tokens[start].start[0],
        col_offset=tokens[start].start[1],
        is_from=True,
        is_relative=is_relative,
        level=level,
        names=names,
        star=star,
    )
    imp._next_index = i  # type: ignore[attr-defined]
    return imp


# ---------------------------------------------------------------------------
# Section classification
# ---------------------------------------------------------------------------


def classify_section(imp: Import, config: Config) -> Section:
    """Determine which section an import belongs to."""
    package = imp.package
    level = imp.level
    is_relative = imp.is_relative

    # Relative imports -> LOCALFOLDER (if configured)
    if is_relative and config.detect_relative_local:
        return Section.LOCALFOLDER

    # Known standard library
    if package in config.known_standard_library or package in _STDLIB_MODULES:
        return Section.STDLIB

    # Known first party
    if package in config.known_first_party:
        return Section.FIRSTPARTY

    # Known third party
    if package in config.known_third_party:
        return Section.THIRDPARTY

    # Default
    section_map = {
        "FUTURE": Section.FUTURE,
        "STDLIB": Section.STDLIB,
        "THIRDPARTY": Section.THIRDPARTY,
        "FIRSTPARTY": Section.FIRSTPARTY,
        "LOCALFOLDER": Section.LOCALFOLDER,
    }
    return section_map.get(config.default_section, Section.THIRDPARTY)


# A minimal but useful subset of the Python standard library.
_STDLIB_MODULES: Set[str] = {
    "__future__",
    "abc",
    "argparse",
    "array",
    "ast",
    "asyncio",
    "base64",
    "bdb",
    "binascii",
    "bisect",
    "builtins",
    "bz2",
    "cProfile",
    "calendar",
    "cgi",
    "cgitb",
    "chunk",
    "cmath",
    "cmd",
    "code",
    "codecs",
    "collections",
    "colorsys",
    "compileall",
    "concurrent",
    "configparser",
    "contextlib",
    "copy",
    "copyreg",
    "crypt",
    "csv",
    "ctypes",
    "curses",
    "dataclasses",
    "datetime",
    "dbm",
    "decimal",
    "difflib",
    "dis",
    "distutils",
    "doctest",
    "dummy_threading",
    "email",
    "encodings",
    "enum",
    "errno",
    "faulthandler",
    "fcntl",
    "filecmp",
    "fileinput",
    "fnmatch",
    "formatter",
    "fractions",
    "ftplib",
    "functools",
    "gc",
    "genericpath",
    "getopt",
    "getpass",
    "gettext",
    "glob",
    "graphlib",
    "grp",
    "gzip",
    "hashlib",
    "heapq",
    "hmac",
    "html",
    "http",
    "imaplib",
    "imghdr",
    "imp",
    "importlib",
    "inspect",
    "io",
    "ipaddress",
    "itertools",
    "json",
    "keyword",
    "lib2to3",
    "linecache",
    "locale",
    "logging",
    "lzma",
    "mailbox",
    "mailcap",
    "marshal",
    "math",
    "mimetypes",
    "mmap",
    "modulefinder",
    "multiprocessing",
    "netrc",
    "nis",
    "nntplib",
    "nt",
    "ntpath",
    "numbers",
    "opcode",
    "operator",
    "optparse",
    "os",
    "ossaudiodev",
    "pathlib",
    "pdb",
    "pickle",
    "pickletools",
    "pipes",
    "pkgutil",
    "platform",
    "plistlib",
    "poplib",
    "posix",
    "posixpath",
    "pprint",
    "profile",
    "pstats",
    "pty",
    "pwd",
    "py_compile",
    "pyclbr",
    "pydoc",
    "queue",
    "quopri",
    "random",
    "re",
    "readline",
    "reprlib",
    "resource",
    "rlcompleter",
    "runpy",
    "sched",
    "secrets",
    "select",
    "selectors",
    "shelve",
    "shlex",
    "shutil",
    "signal",
    "site",
    "smtpd",
    "smtplib",
    "sndhdr",
    "socket",
    "socketserver",
    "sqlite3",
    "sre_compile",
    "sre_parse",
    "ssl",
    "stat",
    "statistics",
    "string",
    "stringprep",
    "struct",
    "subprocess",
    "sunau",
    "symtable",
    "sys",
    "sysconfig",
    "tabnanny",
    "tarfile",
    "telnetlib",
    "tempfile",
    "termios",
    "test",
    "textwrap",
    "threading",
    "time",
    "timeit",
    "tkinter",
    "token",
    "tokenize",
    "trace",
    "traceback",
    "tracemalloc",
    "tty",
    "turtle",
    "turtledemo",
    "types",
    "typing",
    "unicodedata",
    "unittest",
    "uu",
    "uuid",
    "venv",
    "warnings",
    "wave",
    "weakref",
    "webbrowser",
    "winreg",
    "winsound",
    "wsgiref",
    "xdrlib",
    "xml",
    "xmlrpc",
    "zipapp",
    "zipfile",
    "zipimport",
    "zlib",
    "zoneinfo",
}

# ---------------------------------------------------------------------------
# Sorting
# ---------------------------------------------------------------------------


def sort_key(imp: Import, config: Config) -> Tuple:
    """Build a sort key for an import."""
    section_order = SECTION_ORDER.get(imp.section.name if imp.section else "", 99)
    if config.length_sort:
        length_key = len(imp.module)
    else:
        length_key = 0
    if config.force_sort_within_sections:
        # Sort everything alphabetically regardless of import type.
        type_key = (imp.module.lower(),)
    elif config.order_by_type:
        # Straight imports (import x) come before from imports (from x import y).
        type_key = (0 if not imp.is_from else 1, imp.module.lower())
    else:
        type_key = (imp.module.lower(),)
    return (
        section_order,
        length_key,
        type_key,
        imp.straight_key if config.length_sort_straight else imp.key,
    )


def sort_imports(imports: List[Import], config: Config) -> List[Import]:
    """Sort a list of imports according to config."""
    # Classify sections first
    for imp in imports:
        imp.section = classify_section(imp, config)

    # Separate into sections
    sections: dict[Section, List[Import]] = {s: [] for s in Section}
    for imp in imports:
        if imp.section is not None:
            sections[imp.section].append(imp)

    # Sort within each section
    sorted_imports: List[Import] = []
    section_order = [Section[s] for s in config.sections if s in SECTION_ORDER]
    for section in section_order:
        section_imports = sections.get(section, [])
        section_imports.sort(key=lambda imp: sort_key(imp, config))
        sorted_imports.extend(section_imports)

    # Append any imports whose section wasn't in config.sections
    for section in Section:
        if section not in section_order:
            section_imports = sections.get(section, [])
            section_imports.sort(key=lambda imp: sort_key(imp, config))
            sorted_imports.extend(section_imports)

    return sorted_imports


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------


def format_import(imp: Import, config: Config) -> str:
    """Format a single Import back into source text."""
    if imp.is_from:
        dots = "." * imp.level
        prefix = f"from {dots}{imp.module} import "
        if imp.star:
            body = "*"
        else:
            parts = []
            for name, asname in imp.names:
                if asname:
                    parts.append(f"{name} as {asname}")
                else:
                    parts.append(name)
            body = ", ".join(parts)
        line = prefix + body
    else:
        parts = []
        for name, asname in imp.names:
            if asname:
                parts.append(f"{name} as {asname}")
            else:
                parts.append(name)
        line = "import " + ", ".join(parts)

    # Apply line length / wrapping
    if config.force_single_line:
        return line

    if len(line) <= config.line_length:
        return line

    # Need to wrap
    return _wrap_import(imp, config)


def _wrap_import(imp: Import, config: Config) -> str:
    """Wrap a long import statement."""
    if imp.is_from:
        prefix = f"from {'.' * imp.level}{imp.module} import "
        if imp.star:
            body = "*"
        else:
            body = ", ".join(f"{n} as {a}" if a else n for n, a in imp.names)
    else:
        prefix = "import "
        body = ", ".join(f"{n} as {a}" if a else n for n, a in imp.names)

    if config.use_parentheses:
        inner = config.indent + body
        if config.include_trailing_comma and not body.endswith(","):
            inner += ","
        lines = [prefix + "(", inner + ")", ""]
        return "\n".join(lines)
    else:
        # Backslash continuation
        result = []
        remaining = body
        while len(remaining) > 0:
            chunk = remaining[:config.line_length - len(prefix) - 4]
            result.append(prefix + chunk + "\\")
            remaining = remaining[len(chunk):]
            prefix = config.indent
        return "\n".join(result)


def format_section(
    imports: List[Import],
    config: Config,
    section: Section,
    is_first: bool,
    is_last: bool,
) -> str:
    """Format a section of imports."""
    section_imports = [imp for imp in imports if imp.section == section]
    if not section_imports:
        return ""

    lines: List[str] = []
    for idx, imp in enumerate(section_imports):
        line = format_import(imp, config)
        # Add comments if present
        for comment in imp.comments:
            lines.append(f"{config.comment_prefix} {comment}")
        lines.append(line)
        if idx < len(section_imports) - 1:
            lines.append("")

    return "\n".join(lines)


def generate_sorted_imports(imports: List[Import], config: Config) -> str:
    """Generate the full sorted import block as a string."""
    if not imports:
        return ""

    sorted_imports = sort_imports(imports, config)

    # Group by section, preserving config section order
    ordered_sections: List[Section] = []
    for name in config.sections:
        if name in SECTION_ORDER:
            ordered_sections.append(Section[name])

    # Include any remaining sections
    for section in Section:
        if section not in ordered_sections:
            ordered_sections.append(section)

    blocks: List[str] = []
    for section in ordered_sections:
        section_imports = [imp for imp in sorted_imports if imp.section == section]
        if not section_imports:
            continue
        block = format_section(sorted_imports, config, section, False, False)
        if block:
            blocks.append(block)

    sep = "\n" * (config.lines_between_sections + 1)
    return sep.join(blocks)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def sort_string(
    file_contents: str,
    config: Optional[Config] = None,
    file_path: Optional[str] = None,
) -> str:
    """Sort imports in a string and return the new string."""
    if config is None:
        config = Config(file_path=file_path)

    imports = parse_imports(file_contents, config)
    if not imports:
        return file_contents

    sorted_block = generate_sorted_imports(imports, config)

    # Replace the import region in the original file.
    return _replace_imports_in_file(file_contents, imports, sorted_block, config)


def _replace_imports_in_file(
    file_contents: str,
    imports: List[Import],
    sorted_block: str,
    config: Config,
) -> str:
    """Replace the original import statements with the sorted block."""
    lines = file_contents.split("\n")
    if not imports:
        return file_contents

    first_line = min(imp.line for imp in imports) - 1  # 0-indexed
    last_line = max(imp.line for imp in imports) - 1

    # Determine leading content before first import
    leading = lines[:first_line]

    # Determine trailing content after last import
    trailing = lines[last_line + 1:]

    # Remove blank lines at the end of leading and start of trailing
    while leading and leading[-1].strip() == "":
        leading.pop()
    while trailing and trailing[0].strip() == "":
        trailing.pop(0)

    new_lines: List[str] = []
    new_lines.extend(leading)
    if leading and leading[-1].strip() != "":
        new_lines.append("")
    new_lines.append(sorted_block)
    if trailing:
        new_lines.append("")
        new_lines.extend(trailing)

    result = "\n".join(new_lines)
    # Ensure trailing newline
    if file_contents.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


def sort_file(
    file_path: str,
    config: Optional[Config] = None,
    **kwargs,
) -> Tuple[bool, str]:
    """Sort imports in a file.

    Returns (changed, new_contents).
    """
    if config is None:
        config = Config(file_path=file_path, **kwargs)

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            original = f.read()
    except OSError as e:
        print(f"Error reading {file_path}: {e}", file=sys.stderr)
        return False, ""

    new_contents = sort_string(original, config, file_path=file_path)
    changed = new_contents != original

    if changed and not config.check_only:
        if config.atomic:
            _write_atomic(file_path, new_contents)
        else:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(new_contents)

    return changed, new_contents


def _write_atomic(file_path: str, contents: str) -> None:
    """Write contents to file_path atomically using a temp file."""
    tmp_path = file_path + ".isort-tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(contents)
    os.replace(tmp_path, file_path)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="isort",
        description="Sort imports in Python files.",
    )
    parser.add_argument(
        "files",
        metavar="FILE",
        nargs="*",
        help="Files to sort. If none given, reads from stdin.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"isort {__version__}",
    )
    parser.add_argument(
        "-c",
        "--check-only",
        action="store_true",
        help="Check if files are sorted without modifying them.",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="Show a diff of changes without modifying files.",
    )
    parser.add_argument(
        "-l",
        "--line-length",
        type=int,
        default=DEFAULT_LINE_LENGTH,
        help="Maximum line length for wrapped imports.",
    )
    parser.add_argument(
        "--wrap-length",
        type=int,
        default=DEFAULT_WRAP_LENGTH,
        help="Wrap length for long imports (defaults to line_length).",
    )
    parser.add_argument(
        "--profile",
        choices=[
            "black",
            "google",
            "google-legacy",
            "hug",
            "pep8",
            "prettier",
            "django",
        ],
        help="Use a predefined profile.",
    )
    parser.add_argument(
        "--force-single-line",
        action="store_true",
        help="Force each import onto its own line.",
    )
    parser.add_argument(
        "--force-sort-within-sections",
        action="store_true",
        help="Sort imports within sections by module name.",
    )
    parser.add_argument(
        "--no-order-by-type",
        action="store_true",
        help="Don't order imports by type (from vs import).",
    )
    parser.add_argument(
        "--atomic",
        action="store_true",
        help="Write changes atomically.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress non-error messages.",
    )
    parser.add_argument(
        "--colors",
        action="store_true",
        help="Use color in output.",
    )
    parser.add_argument(
        "--force-grid-wrap",
        action="store_true",
        help="Force grid wrap mode.",
    )
    parser.add_argument(
        "--use-parentheses",
        action="store_true",
        help="Use parentheses for wrapping instead of backslashes.",
    )
    parser.add_argument(
        "--include-trailing-comma",
        action="store_true",
        help="Include trailing comma in multi-line imports.",
    )
    parser.add_argument(
        "--from-first",
        action="store_true",
        help="Place from imports before straight imports.",
    )
    parser.add_argument(
        "--indent",
        default="    ",
        help="Indentation string (default: 4 spaces).",
    )
    parser.add_argument(
        "--line-ending",
        choices=["auto", "lf", "crlf"],
        help="Line ending to use.",
    )
    parser.add_argument(
        "--multi-line-output",
        type=int,
        choices=[0, 1, 2, 3],
        default=0,
        help="Multi-line output mode: 0=grid, 1=vertical, 2=hanging, 3=vertical-hanging.",
    )
    parser.add_argument(
        "--length-sort",
        action="store_true",
        help="Sort imports by length.",
    )
    parser.add_argument(
        "--length-sort-straight",
        action="store_true",
        help="Sort straight imports by length.",
    )
    parser.add_argument(
        "--known-first-party",
        default="",
        help="Comma-separated modules to treat as first party.",
    )
    parser.add_argument(
        "--known-third-party",
        default="",
        help="Comma-separated modules to treat as third party.",
    )
    parser.add_argument(
        "--known-standard-library",
        default="",
        help="Comma-separated modules to treat as standard library.",
    )
    parser.add_argument(
        "--no-lines-before",
        default="",
        help="Comma-separated sections to not separate with blank lines.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    config = Config.from_argparse(args)

    files = args.files
    if not files:
        # Read from stdin
        content = sys.stdin.read()
        new_content = sort_string(content, config)
        if config.check_only:
            return 0 if new_content == content else 1
        sys.stdout.write(new_content)
        return 0

    exit_code = 0
    any_changed = False
    for file_path in files:
        changed, _ = sort_file(file_path, config)
        any_changed = any_changed or changed
        if config.check_only:
            if changed:
                print(f"ERROR: {file_path}: Imports are not sorted.", file=sys.stderr)
                exit_code = 1
        elif config.diff:
            # Simple diff output
            print(f"--- {file_path}")
            print(f"+++ {file_path}")
            # We don't have unified diff here; just report
            if changed:
                print(f"{file_path} would be reformatted.")
        else:
            status = "fixed" if changed else "OK"
            if not config.quiet:
                print(f"{file_path}: {status}")

    if config.check_only and any_changed:
        exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
