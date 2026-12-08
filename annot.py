#!/data/data/com.termux/files/usr/bin/env python

from __future__ import annotations

import argparse
import builtins
import concurrent.futures
import difflib
import fnmatch
import hashlib
import json
import multiprocessing
import os
import re
import shutil
import signal
import sqlite3
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TYPE_CHECKING, TypedDict, cast

try:
    from typing import NotRequired, override  # Python 3.11+ / 3.12+
except ImportError:
    try:
        from typing_extensions import NotRequired, override
    except ImportError:
        from typing import Optional as NotRequired  # type: ignore[assignment]

        def override(fn: Any):  # type: ignore[no-redef]
            return fn


import libcst as cst
from libcst.codemod import CodemodContext
from libcst.codemod.visitors import AddImportsVisitor
from libcst.helpers import filter_node_fields

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

try:
    from loguru import logger as _loguru_logger

    HAVE_LOGURU = True
except ImportError:
    _loguru_logger = None
    HAVE_LOGURU = False


class _FallbackLogger:
    """Minimal loguru-compatible fallback if loguru is not installed."""

    def __init__(self) -> None:
        self._enabled = False

    def configure_fallback(self, *, enabled: bool, log_file: str = "") -> None:
        self._enabled = enabled
        self._log_file = log_file

    def _emit(self, level: str, msg: str, *args: object) -> None:
        if not self._enabled and level in ("DEBUG", "INFO"):
            return
        text = msg.format(*args) if args else msg
        line = f"[{level}] {text}\n"
        sys.stderr.write(line)
        if getattr(self, "_log_file", ""):
            try:
                with open(self._log_file, "a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                pass

    def debug(self, msg: str, *args: object) -> None:
        self._emit("DEBUG", msg, *args)

    def info(self, msg: str, *args: object) -> None:
        self._emit("INFO", msg, *args)

    def warning(self, msg: str, *args: object) -> None:
        self._emit("WARNING", msg, *args)

    def error(self, msg: str, *args: object) -> None:
        self._emit("ERROR", msg, *args)

    def success(self, msg: str, *args: object) -> None:
        self._emit("SUCCESS", msg, *args)


log: _FallbackLogger = _loguru_logger if HAVE_LOGURU else _FallbackLogger()


def is_termux_env() -> bool:
    """Detect whether the script is running inside Termux on Android."""
    if os.environ.get("TERMUX_VERSION"):
        return True
    prefix = os.environ.get("PREFIX", "")
    return "com.termux" in prefix or Path("/data/data/com.termux/files/usr").exists()


def default_cache_dir() -> Path:
    """Return ~/.cache/annot (respecting XDG_CACHE_HOME if set)."""
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "annot"


def setup_logging(*, verbose: bool, quiet: bool, log_file: str = "", color: str = "auto") -> None:
    """Configure loguru (or fallback) based on verbosity flags."""
    if HAVE_LOGURU and _loguru_logger is not None:
        _loguru_logger.remove()
        if verbose:
            use_color = color == "always" or (
                color != "never" and not os.environ.get("NO_COLOR") and sys.stderr.isatty()
            )
            fmt = "<green>{time:HH:mm:ss.SSS}</green> | <level>{level: <7}</level> | <cyan>{message}</cyan>"
            _loguru_logger.add(
                sys.stderr,
                level="DEBUG",
                format=fmt,
                colorize=use_color,
                enqueue=False,
            )
        elif not quiet:
            _loguru_logger.add(
                sys.stderr,
                level="WARNING",
                format="<level>{level}</level>: {message}",
                colorize=sys.stderr.isatty(),
            )
        if log_file:
            lp = Path(log_file).expanduser()
            lp.parent.mkdir(parents=True, exist_ok=True)
            _loguru_logger.add(
                str(lp),
                level="DEBUG",
                rotation="5 MB",
                retention=3,
                encoding="utf-8",
            )
    else:
        cast("_FallbackLogger", log).configure_fallback(enabled=verbose, log_file=log_file)
        if verbose:
            log.warning("loguru is not installed; using fallback stderr logger (pip install loguru)")


try:
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        SpinnerColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )
    from rich.progress import Progress as _RichProgress

    def _rich_progress():
        return _RichProgress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
        )

    _create_progress = _rich_progress
    HAVE_RICH = True
except ImportError:

    def _no_progress() -> None:
        return None

    _create_progress = _no_progress
    HAVE_RICH = False

CACHE_SCHEMA_VERSION: str = "2"
DEFAULT_JOBS: int = 4
DEFAULT_PASSES: int = 6
DEFAULT_MAX_FILE_KB: int = 1024
MAX_INFER_DEPTH: int = 6
MAX_TUPLE_ELEMENTS: int = 4
MIN_CTOR_STORE_RATIO: float = 0.5
MIN_DIFF_MATCH_RATIO: float = 0.4
HIGH_EVIDENCE_SCORE: int = 10
CONFLICT_EVIDENCE_SCORE: int = 6
MIN_CONFLICT_SIGNALS: int = 3
ALWAYS_RAISES_MAX_STMTS: int = 2
MIN_FACTORY_BODY_STMTS: int = 2
SHORT_NAME_MAX_LEN: int = 2
TWO_ARGS_COUNT: int = 2
FALLBACK_PRIORITY: int = 99

DEFAULT_EXCLUDES = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "node_modules",
    "build",
    "dist",
    ".tox",
    ".nox",
})
BUILTIN_TYPES = frozenset({
    "int",
    "float",
    "complex",
    "bool",
    "str",
    "bytes",
    "bytearray",
    "list",
    "dict",
    "set",
    "frozenset",
    "tuple",
    "object",
    "type",
    "range",
    "None",
})
FAST_PRIMITIVE_TYPES = BUILTIN_TYPES | {"Any"}
NUMERIC = frozenset({"int", "float", "complex"})
TYPING_NAMES = frozenset({
    "Any",
    "Optional",
    "Union",
    "Iterator",
    "Iterable",
    "Sequence",
    "Mapping",
    "MutableMapping",
    "TextIO",
    "IO",
    "Callable",
    "Generator",
    "AsyncIterator",
    "AsyncIterable",
    "NoReturn",
    "TypeVar",
    "ClassVar",
    "Final",
    "Literal",
    "TypedDict",
    "NamedTuple",
    "Protocol",
    "overload",
    "cast",
    "TYPE_CHECKING",
    "Self",
})

PATH_ATTRS: dict[str, int] = {
    "resolve": 6,
    "read_text": 8,
    "write_text": 8,
    "read_bytes": 8,
    "write_bytes": 8,
    "is_file": 6,
    "is_dir": 6,
    "exists": 6,
    "unlink": 8,
    "mkdir": 8,
    "rglob": 8,
    "iterdir": 8,
    "relative_to": 6,
    "as_posix": 6,
    "expanduser": 6,
    "with_suffix": 6,
    "with_name": 6,
    "is_symlink": 6,
    "glob": 6,
    "is_absolute": 6,
    "touch": 6,
    "chmod": 6,
}
STR_ATTRS: dict[str, int] = {
    "strip": 4,
    "lstrip": 4,
    "rstrip": 4,
    "splitlines": 5,
    "split": 3,
    "rsplit": 3,
    "lower": 5,
    "upper": 5,
    "casefold": 5,
    "startswith": 6,
    "endswith": 6,
    "zfill": 4,
    "isdigit": 5,
    "isalpha": 5,
    "isalnum": 5,
    "isspace": 5,
    "capitalize": 4,
    "title": 4,
    "removesuffix": 4,
    "removeprefix": 4,
}
RICH_STR_ATTRS: dict[str, int] = {"replace": 3, "join": 4, "encode": 5, "format": 2, "partition": 3, "rpartition": 3}
BYTES_ATTRS: dict[str, int] = {"decode": 8}
DICT_ATTRS: dict[str, int] = {"keys": 5, "setdefault": 6, "popitem": 5, "get": 2}
RICH_DICT_ATTRS: dict[str, int] = {"items": 3, "values": 2, "update": 2}
LIST_ATTRS: dict[str, int] = {"append": 5, "extend": 4, "insert": 4, "sort": 4, "reverse": 4}
SET_ATTRS: dict[str, int] = {"discard": 5, "issubset": 5, "issuperset": 5, "symmetric_difference": 5}
FILE_ATTRS: dict[str, int] = {
    "readlines": 8,
    "readline": 6,
    "writelines": 8,
    "fileno": 8,
    "readable": 8,
    "writable": 8,
    "truncate": 8,
    "read": 4,
    "write": 3,
    "seek": 4,
    "tell": 3,
}
FILE_STR_ATTRS: dict[str, int] = {"seek": 3, "tell": 3, "read": 2, "write": 2}
MATCH_ATTRS: dict[str, int] = {"groupdict": 8, "groups": 8, "span": 6}
MATCH_RICH: dict[str, int] = {"group": 4, "expand": 3}
PROCESS_ATTRS: dict[str, int] = {"returncode": 8, "check_returncode": 8}
PROCESS_RICH: dict[str, int] = {"stdout": 3, "stderr": 3}
REQUESTS_ATTRS: dict[str, int] = {
    "json": 4,
    "raise_for_status": 8,
    "content": 6,
    "iter_content": 8,
    "text": 2,
    "status_code": 6,
}
DT_ATTRS: dict[str, int] = {"isoformat": 8, "timestamp": 8, "strftime": 6}
ATTR_EVIDENCE: tuple[tuple[dict[str, int], str, bool], ...] = (
    (PATH_ATTRS, "Path", True),
    (STR_ATTRS, "str", True),
    (RICH_STR_ATTRS, "str", True),
    (BYTES_ATTRS, "bytes", True),
    (DICT_ATTRS, "dict", True),
    (RICH_DICT_ATTRS, "dict", True),
    (LIST_ATTRS, "list", True),
    (SET_ATTRS, "set", True),
    (FILE_ATTRS, "TextIO", True),
    (FILE_STR_ATTRS, "str", False),
    (MATCH_ATTRS, "Match", True),
    (MATCH_RICH, "Match", False),
    (PROCESS_ATTRS, "CompletedProcess", True),
    (PROCESS_RICH, "CompletedProcess", False),
    (REQUESTS_ATTRS, "Response", True),
    (DT_ATTRS, "datetime", True),
)
NAME_HINTS: dict[str, str] = {
    "name": "str",
    "text": "str",
    "msg": "str",
    "message": "str",
    "content": "str",
    "pattern": "str",
    "line": "str",
    "label": "str",
    "prefix": "str",
    "suffix": "str",
    "encoding": "str",
    "mode": "str",
    "command": "str",
    "cmd": "str",
    "title": "str",
    "url": "str",
    "html": "str",
    "markdown": "str",
    "source": "str",
    "target_lang": "str",
    "lang": "str",
    "lang_code": "str",
    "revision": "str",
    "branch": "str",
    "ref": "str",
    "rev": "str",
    "sha": "str",
    "hash": "str",
    "token": "str",
    "key": "str",
    "separator": "str",
    "sep": "str",
    "delimiter": "str",
    "ext": "str",
    "extension": "str",
    "new": "str",
    "old": "str",
    "reason": "str",
    "description": "str",
    "version": "str",
    "tag": "str",
    "username": "str",
    "email": "str",
    "password": "str",
    "host": "str",
    "user": "str",
    "dir_name": "str",
    "file_name": "str",
    "basename": "str",
    "module": "str",
    "attr": "str",
    "attribute": "str",
    "method": "str",
    "column": "str",
    "comment": "str",
    "raw": "str",
    "text_data": "str",
    "body": "str",
    "html_text": "str",
    "snippet": "str",
    "query": "str",
    "prompt": "str",
    "answer": "str",
    "response": "str",
    "count": "int",
    "n": "int",
    "num": "int",
    "index": "int",
    "idx": "int",
    "size": "int",
    "limit": "int",
    "offset": "int",
    "port": "int",
    "width": "int",
    "height": "int",
    "depth": "int",
    "level": "int",
    "retries": "int",
    "max_workers": "int",
    "workers": "int",
    "line_no": "int",
    "lineno": "int",
    "line_number": "int",
    "min_size": "int",
    "max_size": "int",
    "chunk_size": "int",
    "compression_level": "int",
    "min_mb": "float",
    "max_mb": "float",
    "mb": "float",
    "kb": "float",
    "gb": "float",
    "size_bytes": "int",
    "num_bytes": "int",
    "total_bytes": "int",
    "total_size": "int",
    "total_files": "int",
    "file_count": "int",
    "saved_count": "int",
    "n_files": "int",
    "radius": "float",
    "sigma": "float",
    "alpha": "float",
    "beta": "float",
    "gamma": "float",
    "spaces": "int",
    "indent": "int",
    "indent_size": "int",
    "tab_size": "int",
    "start": "int",
    "stop": "int",
    "step": "int",
    "end": "int",
    "r": "int",
    "g": "int",
    "b": "int",
    "timeout": "float",
    "delay": "float",
    "interval": "float",
    "ratio": "float",
    "threshold": "float",
    "factor": "float",
    "scale": "float",
    "ratio_threshold": "float",
    "verbose": "bool",
    "debug": "bool",
    "force": "bool",
    "enabled": "bool",
    "flag": "bool",
    "dry_run": "bool",
    "recursive": "bool",
    "quiet": "bool",
    "check": "bool",
    "capture": "bool",
    "overwrite": "bool",
    "include_hidden": "bool",
    "follow_links": "bool",
    "as_bytes": "bool",
    "append": "bool",
    "create": "bool",
    "strict": "bool",
    "absolute": "bool",
    "verify": "bool",
    "show": "bool",
    "write": "bool",
    "read": "bool",
    "clean": "bool",
    "sync": "bool",
    "trim": "bool",
    "use_cache": "bool",
}
PATH_LIKE_NAMES = frozenset({
    "path",
    "src",
    "dst",
    "dest",
    "target",
    "dest_path",
    "src_path",
    "base",
    "base_dir",
    "root",
    "directory",
    "dir",
    "folder",
    "folder_path",
    "file",
    "file_name",
    "filename",
    "file_path",
    "filepath",
    "out",
    "output",
    "output_path",
    "output_dir",
    "input",
    "input_path",
    "source_path",
    "dest_dir",
    "target_dir",
    "workdir",
    "repo",
    "repo_path",
    "archive_path",
    "patch_file",
    "meta_file",
    "cwd",
    "parent",
    "archive",
    "src_dir",
    "tmpdir",
    "tmp_dir",
    "tempdir",
    "repos_dir",
    "clone_dir",
    "wheel_path",
    "script_path",
    "out_dir",
    "base_path",
    "trash_dir",
    "cache_dir",
    "temp_path",
})
EXPR_NAME_HINTS: dict[str, str] = {
    "node": "ast.AST",
    "expr": "ast.expr",
    "stmt": "ast.stmt",
    "tree": "ast.AST",
    "module_node": "ast.Module",
    "call_node": "ast.Call",
    "func_node": "ast.FunctionDef",
    "assign": "ast.Assign",
    "body": "ast.Module",
    "arguments": "ast.arguments",
    "arg_node": "ast.arg",
    "exc_node": "ast.ExceptHandler",
}
CONTAINER_NAMES: dict[str, str] = {
    "items": "list",
    "values": "list",
    "entries": "list",
    "files": "list",
    "paths": "list",
    "lines": "list",
    "rows": "list",
    "results": "list",
    "found": "list",
    "matches": "list",
    "ids": "list",
    "names": "list",
    "suffixes": "list",
    "parts": "list",
    "tokens": "list",
    "words": "list",
    "sents": "list",
    "sentences": "list",
    "records": "list",
    "args": "list",
    "argv": "list",
    "elts": "list",
    "elements": "list",
    "members": "list",
    "exts": "list",
    "keys": "list",
    "errors": "list",
    "warnings": "list",
    "targets": "list",
    "kwargs": "dict",
    "options": "dict",
    "config": "dict",
    "configs": "dict",
    "params": "dict",
    "settings": "dict",
    "env": "dict",
    "metadata": "dict",
    "mapping": "dict",
}
CALLABLE_HINTS = frozenset({
    "callback",
    "func",
    "handler",
    "hook",
    "keyfunc",
    "predicate",
    "action",
    "convert",
    "transform",
    "factory",
    "visitor",
})
BUILTIN_CALL_RETURNS: dict[str, str] = {
    "len": "int",
    "int": "int",
    "float": "float",
    "str": "str",
    "bool": "bool",
    "bytes": "bytes",
    "bytearray": "bytearray",
    "repr": "str",
    "sorted": "list[Any]",
    "reversed": "list[Any]",
    "range": "range",
    "enumerate": "enumerate[Any]",
    "zip": "zip[Any]",
    "iter": "Iterator[Any]",
    "open": "TextIO",
    "input": "str",
    "isinstance": "bool",
    "issubclass": "bool",
    "hasattr": "bool",
    "callable": "bool",
    "print": "None",
    "type": "type",
    "id": "int",
    "ord": "int",
    "chr": "str",
    "round": "int",
    "format": "str",
    "any": "bool",
    "all": "bool",
    "hex": "str",
    "oct": "str",
    "bin": "str",
    "hash": "int",
    "exit": "None",
    "quit": "None",
    "sum": "Any",
    "max": "Any",
    "min": "Any",
    "abs": "Any",
    "divmod": "tuple[int, int]",
    "getattr": "Any",
    "next": "Any",
    "vars": "dict[str, Any]",
    "dir": "list[str]",
    "globals": "dict[str, Any]",
    "locals": "dict[str, Any]",
    "super": "Any",
    "property": "property",
    "staticmethod": "Any",
    "classmethod": "Any",
    "eval": "Any",
    "exec": "None",
    "compile": "Any",
    "memoryview": "memoryview",
    "object": "object",
    "frozenset": "frozenset[Any]",
    "tuple": "tuple[Any, ...]",
    "list": "list[Any]",
    "dict": "dict[Any, Any]",
    "set": "set[Any]",
}
CONTAINER_CALLS: dict[str, str] = {
    "list": "list[Any]",
    "dict": "dict[str, Any]",
    "set": "set[Any]",
    "tuple": "tuple[Any, ...]",
    "frozenset": "frozenset[Any]",
    "OrderedDict": "Any",
    "defaultdict": "Any",
}
METHOD_RETURNS: dict[str, str] = {
    "strip": "str",
    "lstrip": "str",
    "rstrip": "str",
    "lower": "str",
    "upper": "str",
    "casefold": "str",
    "replace": "str",
    "join": "str",
    "encode": "bytes",
    "decode": "str",
    "format": "str",
    "title": "str",
    "capitalize": "str",
    "removeprefix": "str",
    "removesuffix": "str",
    "zfill": "str",
    "center": "str",
    "ljust": "str",
    "rjust": "str",
    "expandtabs": "str",
    "splitlines": "list[str]",
    "partition": "tuple[str, str, str]",
    "rpartition": "tuple[str, str, str]",
    "split": "list[str]",
    "rsplit": "list[str]",
    "startswith": "bool",
    "endswith": "bool",
    "isdigit": "bool",
    "isalpha": "bool",
    "isalnum": "bool",
    "isspace": "bool",
    "is_file": "bool",
    "is_dir": "bool",
    "exists": "bool",
    "is_symlink": "bool",
    "is_absolute": "bool",
    "is_relative": "bool",
    "isupper": "bool",
    "islower": "bool",
    "istitle": "bool",
    "isnumeric": "bool",
    "isdecimal": "bool",
    "isidentifier": "bool",
    "isprintable": "bool",
    "find": "int",
    "rfind": "int",
    "count": "int",
    "index": "int",
    "getsize": "int",
    "hexdigest": "str",
    "digest": "bytes",
    "resolve": "Path",
    "absolute": "Path",
    "expanduser": "Path",
    "joinpath": "Path",
    "with_suffix": "Path",
    "with_name": "Path",
    "relative_to": "Path",
    "read_text": "str",
    "read_bytes": "bytes",
    "write_text": "int",
    "write_bytes": "int",
    "as_posix": "str",
    "as_uri": "str",
    "iterdir": "Iterator[Path]",
    "rglob": "Iterator[Path]",
    "glob": "Iterator[Path]",
    "stat": "Any",
    "open": "TextIO",
    "readlines": "list[str]",
    "readline": "str",
    "read": "str",
    "keys": "Any",
    "values": "Any",
    "items": "Any",
    "get": "Any",
    "pop": "Any",
    "setdefault": "Any",
    "copy": "Any",
    "append": "None",
    "extend": "None",
    "insert": "None",
    "sort": "None",
    "reverse": "None",
    "update": "None",
    "add": "None",
    "discard": "None",
    "remove": "None",
    "clear": "None",
    "close": "None",
    "flush": "None",
    "seek": "int",
    "tell": "int",
    "write": "int",
    "writelines": "None",
    "match": "Any",
    "search": "Any",
    "fullmatch": "Any",
    "findall": "Any",
    "finditer": "Any",
    "sub": "str",
    "compile": "Any",
    "dumps": "str",
    "dump": "None",
    "loads": "Any",
    "load": "Any",
    "run": "Any",
    "check_output": "bytes",
}
MODULE_CALL_RETURNS: dict[tuple[Any, ...], str] = {
    ("subprocess", "run"): "subprocess.CompletedProcess[str]",
    ("subprocess", "check_output"): "bytes",
    ("subprocess", "check_call"): "int",
    ("os", "getcwd"): "str",
    ("os", "listdir"): "list[str]",
    ("os", "makedirs"): "None",
    ("os", "remove"): "None",
    ("os", "unlink"): "None",
    ("os", "rename"): "None",
    ("os", "chdir"): "None",
    ("os", "path", "join"): "str",
    ("os", "path", "exists"): "bool",
    ("os", "path", "isfile"): "bool",
    ("os", "path", "isdir"): "bool",
    ("os", "path", "basename"): "str",
    ("os", "path", "dirname"): "str",
    ("os", "path", "abspath"): "str",
    ("json", "dumps"): "str",
    ("json", "dump"): "None",
    ("json", "loads"): "Any",
    ("json", "load"): "Any",
    ("re", "sub"): "str",
    ("re", "match"): "re.Match[str] | None",
    ("re", "search"): "re.Match[str] | None",
    ("re", "fullmatch"): "re.Match[str] | None",
    ("re", "compile"): "re.Pattern[str]",
    ("re", "findall"): "list[Any]",
    ("re", "finditer"): "Iterator[re.Match[str]]",
    ("re", "escape"): "str",
    ("ast", "iter_child_nodes"): "Iterator[ast.AST]",
    ("ast", "walk"): "Iterator[ast.AST]",
    ("shutil", "which"): "str | None",
    ("shutil", "rmtree"): "None",
    ("shutil", "copy"): "str",
    ("shutil", "copy2"): "str",
    ("shutil", "copyfile"): "str",
    ("shutil", "move"): "str",
    ("tempfile", "mkdtemp"): "str",
    ("tempfile", "mkstemp"): "tuple[int, str]",
    ("time", "time"): "float",
    ("time", "strftime"): "str",
    ("pathlib", "Path"): "Path",
}
MODULE_ATTR_RETURNS: dict[tuple[Any, ...], str] = {
    ("os.path", "join"): "str",
    ("os.path", "basename"): "str",
    ("os.path", "dirname"): "str",
    ("os.path", "abspath"): "str",
    ("os.path", "realpath"): "str",
    ("os.path", "expanduser"): "str",
    ("os.path", "relpath"): "str",
    ("os.path", "normpath"): "str",
    ("os.path", "splitext"): "tuple[str, str]",
    ("os.path", "exists"): "bool",
    ("os.path", "isfile"): "bool",
    ("os.path", "isdir"): "bool",
    ("os.path", "islink"): "bool",
    ("os.path", "getsize"): "int",
    ("os", "getcwd"): "str",
    ("os", "listdir"): "list[str]",
}
DUNDER_RETURNS: dict[str, str] = {
    "__init__": "None",
    "__post_init__": "None",
    "__str__": "str",
    "__repr__": "str",
    "__format__": "str",
    "__eq__": "bool",
    "__ne__": "bool",
    "__lt__": "bool",
    "__le__": "bool",
    "__gt__": "bool",
    "__ge__": "bool",
    "__contains__": "bool",
    "__bool__": "bool",
    "__hash__": "int",
    "__len__": "int",
    "__index__": "int",
    "__next__": "Any",
}
BASE_METHOD_RETURNS: dict[tuple[Any, ...], str] = {
    ("ast.NodeVisitor", "generic_visit"): "None",
    ("ast.NodeTransformer", "generic_visit"): "ast.AST | None",
    ("cst.CSTVisitor", "generic_visit"): "bool | None",
    ("cst.CSTTransformer", "generic_visit"): "cst.CSTNode",
    ("HTMLParser", "getpos"): "tuple[int, int]",
    ("HTMLParser", "feed"): "None",
    ("HTMLParser", "close"): "None",
    ("HTMLParser", "handle_starttag"): "None",
    ("HTMLParser", "handle_endtag"): "None",
    ("HTMLParser", "handle_data"): "None",
    ("HTMLParser", "handle_comment"): "None",
    ("HTMLParser", "handle_decl"): "None",
    ("HTMLParser", "handle_pi"): "None",
    ("HTMLParser", "handle_entityref"): "None",
    ("HTMLParser", "handle_charref"): "None",
    ("HTMLParser", "handle_startendtag"): "None",
}
TS_ATTRS = frozenset({
    "type",
    "children",
    "start_byte",
    "end_byte",
    "start_point",
    "end_point",
    "text",
    "child_by_field_name",
    "is_named",
    "named_children",
    "grammar_name",
    "has_error",
    "child_count",
    "field_name_for_child",
    "prev_named_sibling",
    "next_named_sibling",
})
AST_ATTRS = frozenset({
    "body",
    "targets",
    "id",
    "lineno",
    "col_offset",
    "annotation",
    "returns",
    "decorator_list",
    "elts",
    "name",
    "func",
    "args",
    "value",
    "op",
    "attr",
    "ctx",
    "orelse",
    "handlers",
    "test",
    "iter",
    "generators",
    "keys",
    "values",
    "slice",
    "level",
    "module",
    "names",
})
PRIORITIES: list[str] = [
    "Response",
    "CompletedProcess",
    "datetime",
    "Match",
    "Path",
    "TextIO",
    "FileLike",
    "bytes",
    "set",
    "list",
    "dict",
    "Mapping",
    "Sequence",
    "Iterable",
    "Callable",
    "float",
    "int",
    "bool",
    "str",
]
PRIORITY_RANK: dict[Any, Any] = {name: idx for idx, name in enumerate(PRIORITIES)}
ANY_ONLY = frozenset({
    "Any",
    "tuple[Any, ...]",
    "dict[Any, Any]",
    "list[tuple[Any, ...]]",
    "Iterator[Any]",
    "list",
    "dict",
    "set",
    "tuple",
    "list[Any]",
    "set[Any]",
    "dict[str, Any]",
})
EVIDENCE_TYPES: dict[str, str] = {
    "Path": "Path",
    "Command": "str",
    "TextIO": "TextIO",
    "FileLike": "TextIO",
    "Match": "re.Match[str]",
    "Response": "Any",
    "CompletedProcess": "subprocess.CompletedProcess[str]",
    "datetime": "Any",
    "dict": "dict[str, Any]",
    "Mapping": "dict[str, Any]",
    "list": "list[Any]",
    "set": "set[Any]",
    "Sequence": "Sequence[Any]",
    "Iterable": "Iterable[Any]",
    "Callable": "Callable[..., Any]",
}
ANY_OBJECT_NAMES: tuple[str, ...] = (
    "event",
    "lock",
    "detector",
    "translator",
    "client",
    "session",
    "backend",
    "engine",
    "browser",
    "page",
    "driver",
    "log",
    "console",
    "progress",
    "bar",
    "task",
    "instance",
    "inst",
    "worker",
    "pool",
    "executor",
    "manager",
    "app",
    "frame",
    "img",
    "image",
    "tiles",
    "arr",
    "array",
)
ITERABLE_NAMES: tuple[str, ...] = (
    "it",
    "iterable",
    "iterator",
    "seq",
    "sequence",
    "gen",
    "generator",
    "stream",
    "rows",
)
BYTES_SUFFIXES: tuple[str, ...] = ("_bytes", "_blob", "_buf", "_buffer", "_raw")
BYTES_NAMES: tuple[str, ...] = ("data_bytes", "byte_content", "src_bytes", "raw_bytes", "blob", "buf", "buffer")
STR_SUFFIXES: tuple[str, ...] = (
    "_name",
    "_text",
    "_str",
    "_msg",
    "_message",
    "_url",
    "_key",
    "_pattern",
    "_label",
    "_title",
    "_lang",
    "_mode",
    "_prefix",
    "_suffix",
    "_ext",
    "_encoding",
    "_sep",
    "_tag",
    "_comment",
    "_reason",
    "_revision",
    "_branch",
    "_ref",
    "_sha",
    "_hash",
    "_token",
    "_user",
    "_username",
    "_email",
    "_host",
    "_version",
    "_format",
)
INT_SUFFIXES: tuple[str, ...] = (
    "_count",
    "_num",
    "_size",
    "_len",
    "_idx",
    "_index",
    "_level",
    "_depth",
    "_limit",
    "_port",
    "_number",
    "_width",
    "_height",
    "_offset",
    "_n",
)
BOOL_SUFFIXES: tuple[str, str, str] = ("_flag", "_enabled", "_allowed")
BOOL_PREFIXES: tuple[str, ...] = ("is_", "has_", "should_", "use_", "allow_", "can_", "enable_")
CALL_EVIDENCE: dict[str, tuple[Any, ...]] = {
    "Path": ("Path", 12, True),
    "open": ("Path", 6, True),
    "str": ("str", 8, False),
    "int": ("int", 8, True),
    "float": ("float", 8, True),
    "bool": ("bool", 8, True),
    "bytes": ("bytes", 8, True),
    "print": ("str", 2, False),
    "repr": ("str", 2, False),
    "range": ("int", 4, False),
}
SEQUENCE_CALLS = frozenset({"len", "sorted", "list", "tuple", "set", "enumerate", "iter", "reversed", "any", "all"})
ITER_CALLS = frozenset({"iter", "list", "sorted", "set", "tuple", "enumerate", "reversed", "any", "all"})
STR_PASS_CALLS = frozenset({
    "os.path.join",
    "os.path.basename",
    "os.path.dirname",
    "os.path.abspath",
    "os.path.normpath",
})
FILE_PASS_CALLS = frozenset({"json.dump", "json.load", "pickle.dump", "pickle.load"})
PATH_PASS_CALLS = frozenset({"shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.move"})
COMMAND_PASS_CALLS = frozenset({
    "subprocess.run",
    "subprocess.check_output",
    "subprocess.Popen",
    "subprocess.call",
    "subprocess.check_call",
})
PATH_CALL_ATTRS = frozenset({"exists", "is_file", "is_dir", "mkdir", "unlink"})
RISKY_BASES: tuple[str, ...] = (
    "NamedTuple",
    "TypedDict",
    "Enum",
    "Protocol",
    "App",
    "Widget",
    "ModalScreen",
    "Static",
    "Structure",
    "BaseTransformer",
    "urwid",
    "StreamResponse",
    "ScrollableContainer",
    "str",
)
DUNDER_CONST_OK = frozenset({"__version__", "__all__"})
ERROR_STATUSES = frozenset({
    "rejected",
    "compile-error",
    "undefined-name",
    "encoding-error",
    "infer-error",
    "parse-error",
    "io-error",
})
VARARG: str = "__VARARG__"
KWARG: str = "__KWARG__"
PEP604_RE = re.compile(r"\|\s*None\b")
_GENERIC_RE = re.compile(r"(\w+)\[(.+)\]")
_ITERABLE_RE = re.compile(r"(?:\w+\.)?(?:Iterator|Iterable|Sequence|list|set|tuple|Generator|AsyncIterator)\[(.+)\]")
_NAME_LEAF_RE = re.compile(r"[A-Za-z_][\w.]*")
_YIELD_FROM_CONTAINER_RE = re.compile(r"(?:list|set|tuple)\[(.+)\]")
_RE_USAGE_RE = re.compile(r"(?<![\w.])re\.")
_TYPING_PATTERNS: dict[Any, re.Pattern[str]] = {
    name: re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w.])") for name in (*TYPING_NAMES, "Path")
}
_ATOM_CACHE: dict[str, re.Pattern[str]] = dict(_TYPING_PATTERNS)
ANSI_RESET: str = "\x1b[0m"
ANSI_BOLD: str = "\x1b[1m"
DIFF_STYLES: dict[str, str] = {
    "file": "\x1b[1;37m",
    "hunk": "\x1b[36m",
    "add": "\x1b[32m",
    "del": "\x1b[31m",
    "meta": "\x1b[33m",
    "ctx": "\x1b[90m",
}


def fast_hash(data: bytes) -> str:
    """Fast 128-bit cryptographic digest optimized for ARM64/Termux."""
    return hashlib.blake2b(data, digest_size=16).hexdigest()


def compute_job_id(files: Sequence[Path], options_sig: str) -> str:
    """Deterministic job identifier from resolved target paths and options."""
    h = hashlib.blake2b(digest_size=12)
    h.update(options_sig.encode("utf-8"))
    for f in sorted(str(p.resolve()) for p in files):
        h.update(b"\0")
        h.update(f.encode("utf-8", errors="surrogateescape"))
    return h.hexdigest()


class AnnotCache:
    """SQLite-backed inference cache stored in ~/.cache/annot (Termux-friendly, low inode usage)."""

    def __init__(self, cache_dir: Path, *, enabled: bool = True) -> None:
        self.cache_dir = cache_dir
        self.enabled = enabled
        self.db_path = cache_dir / "cache.sqlite3"
        self._conn: sqlite3.Connection | None = None
        self.hits = 0
        self.misses = 0
        if self.enabled:
            self._init_db()

    def _init_db(self) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS infer_cache (
                cache_key TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                edits_json TEXT NOT NULL,
                imports_json TEXT NOT NULL,
                error TEXT NOT NULL,
                new_text BLOB,
                encoding TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stat_cache (
                stat_key TEXT PRIMARY KEY,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                cache_key TEXT NOT NULL
            )
            """
        )
        self._conn = conn

    def clear(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.db_path) + suffix)
            if p.exists():
                p.unlink()
        if self.enabled:
            self._init_db()

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None

    @staticmethod
    def make_options_sig(passes: int, style: str, add_future: bool) -> str:
        return f"v{CACHE_SCHEMA_VERSION}:p{passes}:s{style}:f{int(add_future)}"

    @staticmethod
    def make_cache_key(content_hash: str, options_sig: str) -> str:
        return f"{content_hash}:{options_sig}"

    def lookup_stat(self, abs_path: str, size: int, mtime_ns: int, options_sig: str) -> tuple[str, dict] | None:
        if not self.enabled or self._conn is None:
            return None
        stat_key = f"{abs_path}|{options_sig}"
        try:
            row = self._conn.execute(
                "SELECT size, mtime_ns, content_hash, cache_key FROM stat_cache WHERE stat_key = ?",
                (stat_key,),
            ).fetchone()
            if not row or row[0] != size or row[1] != mtime_ns:
                return None
            cached = self.get(row[3])
            if cached is not None:
                return row[2], cached
        except sqlite3.Error:
            return None
        return None

    def get(self, cache_key: str) -> dict | None:
        if not self.enabled or self._conn is None:
            return None
        try:
            row = self._conn.execute(
                "SELECT status, edits_json, imports_json, error, new_text, encoding "
                "FROM infer_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        except sqlite3.Error:
            return None
        if not row:
            return None
        new_text_blob = row[4]
        encoding = row[5] or "utf-8"
        new_text = (
            new_text_blob.decode(encoding, errors="surrogateescape")
            if isinstance(new_text_blob, bytes)
            else new_text_blob
        )
        return {
            "status": row[0],
            "edits": json.loads(row[1]),
            "imports": json.loads(row[2]),
            "error": row[3],
            "new_text": new_text,
            "encoding": encoding,
        }

    def put(
        self,
        *,
        abs_path: str,
        size: int,
        mtime_ns: int,
        content_hash: str,
        options_sig: str,
        status: str,
        edits: list[str],
        imports: list[str],
        error: str,
        new_text: str | None,
        encoding: str,
    ) -> None:
        if not self.enabled or self._conn is None:
            return
        cache_key = self.make_cache_key(content_hash, options_sig)
        stat_key = f"{abs_path}|{options_sig}"
        encoded_new = new_text.encode(encoding, errors="surrogateescape") if new_text is not None else None
        now = time.time()
        try:
            self._conn.execute("BEGIN")
            self._conn.execute(
                """
                INSERT OR REPLACE INTO infer_cache
                (cache_key, status, edits_json, imports_json, error, new_text, encoding, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    status,
                    json.dumps(edits),
                    json.dumps(imports),
                    error,
                    encoded_new,
                    encoding,
                    now,
                ),
            )
            self._conn.execute(
                """
                INSERT OR REPLACE INTO stat_cache
                (stat_key, size, mtime_ns, content_hash, cache_key)
                VALUES (?, ?, ?, ?, ?)
                """,
                (stat_key, size, mtime_ns, content_hash, cache_key),
            )
            self._conn.execute("COMMIT")
        except sqlite3.Error:
            try:
                self._conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass


class JobProgressStore:
    """Persists per-job progress inside ~/.cache/annot/jobs for Ctrl+C recovery and --resume."""

    def __init__(self, cache_dir: Path, job_id: str) -> None:
        self.jobs_dir = cache_dir / "jobs"
        self.job_id = job_id
        self.state_file = self.jobs_dir / f"{job_id}.json"
        self.last_file = self.jobs_dir / "latest.json"

    def exists(self) -> bool:
        return self.state_file.is_file()

    def load(self) -> dict | None:
        target = self.state_file if self.state_file.is_file() else None
        if target is None:
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    @classmethod
    def load_latest(cls, cache_dir: Path) -> dict | None:
        latest = cache_dir / "jobs" / "latest.json"
        if not latest.is_file():
            return None
        try:
            meta = json.loads(latest.read_text(encoding="utf-8"))
            job_id = meta.get("job_id", "")
            if not job_id:
                return None
            sf = cache_dir / "jobs" / f"{job_id}.json"
            if sf.is_file():
                return json.loads(sf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return None

    def save(
        self,
        *,
        results: list[FileResult],
        total_files: int,
        pending_files: list[str],
        options: dict[str, object],
        interrupted: bool,
    ) -> None:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "job_id": self.job_id,
            "updated_at": time.time(),
            "interrupted": interrupted,
            "total_files": total_files,
            "completed_files": [r["file"] for r in results],
            "pending_files": pending_files,
            "options": options,
            "results": results,
        }
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_file)
        latest_tmp = self.last_file.with_suffix(".json.tmp")
        latest_tmp.write_text(
            json.dumps({"job_id": self.job_id, "updated_at": payload["updated_at"]}),
            encoding="utf-8",
        )
        os.replace(latest_tmp, self.last_file)

    def clear(self) -> None:
        for p in (self.state_file, self.state_file.with_suffix(".json.tmp")):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        if self.last_file.is_file():
            try:
                meta = json.loads(self.last_file.read_text(encoding="utf-8"))
                if meta.get("job_id") == self.job_id:
                    self.last_file.unlink()
            except (OSError, json.JSONDecodeError):
                pass


def atom_re(name: str) -> re.Pattern[str]:
    pat = _ATOM_CACHE.get(name)
    if pat is None:
        pat = re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w.])")
        _ATOM_CACHE[name] = pat
    return pat


def is_param(node: object, name: str) -> bool:
    return isinstance(node, cst.Name) and node.value == name


def node_code(tree: cst.Module, node: cst.CSTNode) -> str:
    return tree.code_for_node(node).strip()


def suite_stmts(suite: cst.BaseSuite) -> Sequence[cst.BaseStatement | cst.BaseSmallStatement]:
    if isinstance(suite, cst.IndentedBlock):
        return suite.body
    if isinstance(suite, cst.SimpleStatementSuite):
        return suite.body
    return ()


def dotted_name(node: cst.BaseExpression | cst.CSTNode) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, cst.Attribute):
        parts.append(cur.attr.value)
        cur = cur.value
    if isinstance(cur, cst.Name):
        parts.append(cur.value)
        return ".".join(reversed(parts))
    return ""


def literal_type(node: cst.CSTNode | None) -> str:
    if node is None:
        return ""
    if isinstance(node, cst.Integer):
        return "int"
    if isinstance(node, cst.Float):
        return "float"
    if isinstance(node, cst.Imaginary):
        return "complex"
    if isinstance(node, cst.FormattedString):
        return "str"
    if isinstance(node, (cst.SimpleString, cst.ConcatenatedString)):
        val = node.evaluated_value
        return "bytes" if isinstance(val, bytes) else "str"
    if isinstance(node, cst.Name):
        if node.value in ("True", "False"):
            return "bool"
        if node.value == "None":
            return "None"
    return ""


def _collect_target_names(node: cst.CSTNode) -> set[str]:
    if isinstance(node, cst.Name):
        return {node.value}
    if isinstance(node, (cst.Tuple, cst.List)):
        names: set[str] = set()
        for elem in node.elements:
            names.update(_collect_target_names(elem.value))
        return names
    if isinstance(node, cst.StarredElement):
        return _collect_target_names(node.value)
    if isinstance(node, cst.Attribute):
        return _collect_target_names(node.value)
    if isinstance(node, cst.Subscript):
        names = _collect_target_names(node.value)
        for sub in node.slice:
            if isinstance(sub.slice, cst.Index):
                names.update(_collect_target_names(sub.slice.value))
        return names
    return set()


def iter_params(params: cst.Parameters) -> list[tuple[cst.Param, str]]:
    ordered = [
        *((p, "pos") for p in params.posonly_params),
        *((p, "pos") for p in params.params),
    ]
    if isinstance(params.star_arg, cst.Param):
        ordered.append((params.star_arg, "vararg"))
    ordered.extend((p, "kwonly") for p in params.kwonly_params)
    if params.star_kwarg is not None:
        ordered.append((params.star_kwarg, "kwarg"))
    return ordered


def _has_future_annotations(tree: cst.Module) -> bool:
    for stmt in tree.body:
        if not isinstance(stmt, cst.SimpleStatementLine):
            continue
        for small in stmt.body:
            if not isinstance(small, cst.ImportFrom):
                continue
            if small.module is None or dotted_name(small.module) != "__future__":
                continue
            if isinstance(small.names, cst.ImportStar):
                continue
            if any(a.evaluated_name == "annotations" for a in small.names):
                return True
    return False


@dataclass(slots=True)
class FileCtx:
    path: Path
    text: str
    encoding: str
    tree: cst.Module
    future_annotations: bool
    style: str
    defined_names: set[str] = field(default_factory=set[str])
    needed: set[str] = field(default_factory=set[str])
    need_re: bool = False
    need_path: bool = False
    module_consts: dict[str, str] = field(default_factory=dict[str, str])
    class_bases: list[str] = field(default_factory=list[str])
    class_attr_types: dict[str, str] = field(default_factory=dict[str, str])
    class_method_returns: dict[str, str] = field(default_factory=dict[str, str])
    class_method_returns_all: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    module_classes: dict[str, set[str]] = field(default_factory=dict[str, set[str]])
    method_returns: dict[str, str] = field(default_factory=dict[str, str])
    local_returns: dict[str, str] = field(default_factory=dict[str, str])
    local_types: dict[str, str] = field(default_factory=dict[str, str])
    func: cst.FunctionDef | None = None
    param_types: dict[str, str] = field(default_factory=dict[str, str])

    def has_name(self, name: str) -> bool:
        return name in self.defined_names or name in BUILTIN_TYPES

    def can_use(self, name: str) -> bool:
        if name in BUILTIN_TYPES:
            return True
        if name.startswith(("cst.", "re.", "subprocess.")):
            return True
        return name in self.defined_names

    def request(self, typ: str) -> str:
        # Fast path for plain built-in primitives (avoids 27 regex checks)
        if typ in BUILTIN_TYPES:
            return typ
        if typ == "Any":
            self.needed.add("Any")
            return typ
        if typ == "Path":
            if not self.has_name("Path"):
                self.need_path = True
            return typ
        for name in TYPING_NAMES:
            if name not in self.needed and name in typ and _TYPING_PATTERNS[name].search(typ):
                self.needed.add(name)
        if not self.need_path and "Path" in typ and not self.has_name("Path") and _TYPING_PATTERNS["Path"].search(typ):
            self.need_path = True
        if not self.need_re and "re." in typ:
            self.need_re = True
        return typ


@dataclass(frozen=True, slots=True)
class Edit:
    kind: str
    detail: str


class FileResult(TypedDict):
    file: str
    status: str
    edits: list[str]
    imports: list[str]
    error: str
    cached: NotRequired[bool]
    elapsed_ms: NotRequired[float]
    diff: NotRequired[list[str]]
    added: NotRequired[int]
    removed: NotRequired[int]
    backup: NotRequired[str]


class _ModuleNameCollector(cst.CSTVisitor):
    def __init__(self, *, include_builtins: bool = False) -> None:
        self.defined = set(dir(builtins)) if include_builtins else set()

    @override
    def visit_Import(self, node: cst.Import) -> bool:
        for alias in node.names:
            bound = (alias.evaluated_alias or alias.evaluated_name).split(".")[0]
            if bound:
                self.defined.add(bound)
        return False

    @override
    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        if isinstance(node.names, cst.ImportStar):
            return False
        for alias in node.names:
            bound = alias.evaluated_alias or alias.evaluated_name
            if bound:
                self.defined.add(bound)
        return False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        self.defined.add(node.name.value)
        return True

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        self.defined.add(node.name.value)
        return True

    @override
    def visit_TypeAlias(self, node: cst.TypeAlias) -> bool:
        self.defined.add(node.name.value)
        return True

    @override
    def visit_Assign(self, node: cst.Assign) -> bool:
        for target in node.targets:
            self.defined.update(_collect_target_names(target.target))
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool:
        if isinstance(node.target, cst.Name):
            self.defined.add(node.target.value)
        return True

    @override
    def visit_For(self, node: cst.For) -> bool:
        self.defined.update(_collect_target_names(node.target))
        return True

    @override
    def visit_With(self, node: cst.With) -> bool:
        for item in node.items:
            if item.asname is not None:
                self.defined.update(_collect_target_names(item.asname.name))
        return True

    @override
    def visit_ExceptHandler(self, node: cst.ExceptHandler) -> bool:
        if node.name is not None and isinstance(node.name.name, cst.Name):
            self.defined.add(node.name.name.value)
        return True

    @override
    def visit_Param(self, node: cst.Param) -> bool:
        self.defined.add(node.name.value)
        return True


def collect_names(ctx: FileCtx) -> None:
    collector = _ModuleNameCollector()
    ctx.tree.visit(collector)
    ctx.defined_names.update(collector.defined)


def names_defined_in(tree: cst.Module) -> set[str]:
    collector = _ModuleNameCollector(include_builtins=True)
    tree.visit(collector)
    return collector.defined


def collect_module_consts(ctx: FileCtx) -> None:
    consts = ctx.module_consts
    for stmt in ctx.tree.body:
        if not isinstance(stmt, cst.SimpleStatementLine):
            continue
        for small in stmt.body:
            if isinstance(small, cst.Assign):
                typ = infer_expr(ctx, small.value)
                if not typ:
                    continue
                for tgt in small.targets:
                    if isinstance(tgt.target, cst.Name):
                        consts[tgt.target.value] = typ
            elif isinstance(small, cst.AnnAssign) and isinstance(small.target, cst.Name):
                consts[small.target.value] = node_code(ctx.tree, small.annotation.annotation)


def build_ctx(
    path: Path,
    text: str,
    encoding: str,
    *,
    style_override: str = "auto",
    tree: cst.Module | None = None,
) -> FileCtx:
    parsed = cst.parse_module(text) if tree is None else tree
    future = _has_future_annotations(parsed)
    if style_override in ("pep604", "optional"):
        style = style_override
    else:
        n_opt = text.count("Optional[") + text.count("Union[")
        n_604 = len(PEP604_RE.findall(text))
        style = "pep604" if future or n_604 >= n_opt else "optional"
    ctx = FileCtx(
        path=path,
        text=text,
        encoding=encoding,
        tree=parsed,
        future_annotations=future,
        style=style,
    )
    collect_names(ctx)
    collect_module_consts(ctx)
    return ctx


def load_ctx(path: Path, *, style_override: str = "auto", raw: bytes | None = None) -> FileCtx:
    data = path.read_bytes() if raw is None else raw
    parsed = cst.parse_module(data)
    return build_ctx(
        path,
        parsed.code,
        parsed.encoding,
        style_override=style_override,
        tree=parsed,
    )


def split_top_level(typ: str) -> list[str]:
    if "|" not in typ:
        s = typ.strip()
        return [s] if s else []
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(typ):
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == "|" and depth == 0:
            seg = typ[start:idx].strip()
            if seg:
                parts.append(seg)
            start = idx + 1
    seg = typ[start:].strip()
    if seg:
        parts.append(seg)
    return parts


def _split_args(inner: str) -> list[str]:
    if "," not in inner:
        return [inner] if inner else []
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(inner):
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(inner[start:idx])
            start = idx + 1
    tail = inner[start:]
    if tail:
        parts.append(tail)
    return parts


def merge_generics(a: str, b: str) -> str | None:
    if a == b:
        return a
    ma, mb = _GENERIC_RE.fullmatch(a), _GENERIC_RE.fullmatch(b)
    if ma and mb and ma.group(1) == mb.group(1):
        base = ma.group(1)
        ea = [p.strip() for p in _split_args(ma.group(2))]
        eb = [p.strip() for p in _split_args(mb.group(2))]
        if len(ea) == len(eb):
            merged: list[str] = []
            for x, y in zip(ea, eb, strict=True):
                if x == y:
                    merged.append(x)
                elif "Any" in (x, y):
                    merged.append(y if x == "Any" else x)
                elif x in NUMERIC and y in NUMERIC:
                    merged.append("float")
                else:
                    return None
            return f"{base}[{', '.join(merged)}]"
    if a in NUMERIC and b in NUMERIC:
        return "float" if "float" in (a, b) else "int"
    if "Any" in (a, b):
        return b if a == "Any" else a
    return None


def _union_none(ctx: FileCtx, typ: str) -> str:
    if typ == "Any" or typ.endswith("| None") or typ.startswith("Optional["):
        return typ
    if ctx.style == "pep604":
        return f"{typ} | None"
    ctx.needed.add("Optional")
    if "|" in typ:
        ctx.needed.add("Union")
        return f"Optional[Union[{typ}]]"
    return f"Optional[{typ}]"


def join_types(ctx: FileCtx, types: Sequence[str]) -> str:
    flat: list[str] = []
    for t in types:
        if t:
            flat.extend(split_top_level(t))
    if len(flat) > 1 and any(t.startswith("tuple[") for t in flat):
        flat = [t for t in flat if not t.startswith("tuple[")] or ["tuple[Any, ...]"]
    seen: list[str] = []
    for t in flat:
        if t not in seen:
            seen.append(t)
    if not seen:
        return ""
    has_none = "None" in seen
    rest = [t for t in seen if t != "None"]
    if not rest:
        return "None"
    if len(rest) > 1 and all(t in NUMERIC for t in rest):
        rest = ["float" if "float" in rest else "int"]
    if len(rest) > TWO_ARGS_COUNT:
        rest = ["Any"]
    elif len(rest) == TWO_ARGS_COUNT:
        merged = merge_generics(rest[0], rest[1])
        rest = [merged] if merged is not None else ["Any"]
    inner = rest[0]
    if not has_none:
        return inner
    return _union_none(ctx, inner)


def _infer_name_expr(ctx: FileCtx, node: cst.Name) -> str:
    name = node.value
    if name in ("True", "False"):
        return "bool"
    if name == "None":
        return "None"
    t = ctx.param_types.get(name, "") or ctx.module_consts.get(name, "") or ctx.local_returns.get(name, "")
    if not t and ctx.func is not None:
        for param, _ in iter_params(ctx.func.params):
            if param.name.value == name and param.annotation is not None:
                t = node_code(ctx.tree, param.annotation.annotation)
                ctx.param_types[name] = t
                break
    if t:
        return t
    if name in ("__file__", "__name__"):
        return "str"
    return ""


def _infer_sequence_expr(ctx: FileCtx, node: cst.List | cst.Tuple | cst.Set, depth: int) -> str:
    elts = [
        e
        for e in (infer_expr(ctx, el.value if isinstance(el, cst.Element) else el, depth + 1) for el in node.elements)
        if e
    ]
    if isinstance(node, cst.Tuple):
        if not elts:
            return "tuple[Any, ...]"
        if len(elts) == 1:
            return "tuple[Any, ...]" if "|" in elts[0] else f"tuple[{elts[0]},]"
        if len(elts) <= MAX_TUPLE_ELEMENTS and all("|" not in e for e in elts):
            return f"tuple[{', '.join(elts)}]"
        if len(set(elts)) == 1 and "|" not in elts[0]:
            return f"tuple[{elts[0]}, ...]"
        return "tuple[Any, ...]"
    base = "list" if isinstance(node, cst.List) else "set"
    inner = join_types(ctx, elts)
    if not elts or not inner or "|" in inner:
        return f"{base}[Any]"
    return f"{base}[{inner}]"


def _infer_dict_expr(ctx: FileCtx, node: cst.Dict, depth: int) -> str:
    if not node.elements:
        return "dict[str, Any]"
    ks = [
        k for k in (infer_expr(ctx, el.key, depth + 1) for el in node.elements if isinstance(el, cst.DictElement)) if k
    ]
    vs = [v for v in (infer_expr(ctx, el.value, depth + 1) for el in node.elements) if v]
    kt = join_types(ctx, ks) or "Any"
    vt = join_types(ctx, vs) or "Any"
    if "|" in kt:
        kt = "Any"
    if "|" in vt:
        vt = "Any"
    return f"dict[{kt}, {vt}]"


def _infer_comp_expr(
    ctx: FileCtx,
    node: cst.ListComp | cst.SetComp | cst.DictComp | cst.GeneratorExp,
    depth: int,
) -> str:
    if isinstance(node, cst.DictComp):
        k = infer_expr(ctx, node.key, depth + 1) or "Any"
        v = infer_expr(ctx, node.value, depth + 1) or "Any"
        k_str = k if "|" not in k else "Any"
        v_str = v if "|" not in v else "Any"
        return f"dict[{k_str}, {v_str}]"
    inner = infer_expr(ctx, node.elt, depth + 1)
    if isinstance(node, cst.ListComp):
        return f"list[{inner}]" if inner else "list[Any]"
    if isinstance(node, cst.SetComp):
        return f"set[{inner}]" if inner else "set[Any]"
    return f"Iterator[{inner}]" if inner else "Iterator[Any]"


def _infer_op_expr(
    ctx: FileCtx,
    node: cst.BinaryOperation | cst.UnaryOperation | cst.BooleanOperation,
    depth: int,
) -> str:
    if isinstance(node, cst.BinaryOperation):
        left = infer_expr(ctx, node.left, depth + 1)
        right = infer_expr(ctx, node.right, depth + 1)
        if (left == "str" or right == "str") and isinstance(node.operator, (cst.Add, cst.Modulo)):
            return "str"
        if not left and isinstance(node.left, cst.Subscript) and right in NUMERIC:
            return right
        if left in NUMERIC and right in NUMERIC:
            if isinstance(node.operator, cst.Divide) or "float" in (left, right):
                return "float"
            return left or right
        return ""
    if isinstance(node, cst.UnaryOperation):
        if isinstance(node.operator, cst.Not):
            return "bool"
        inner = infer_expr(ctx, node.expression, depth + 1)
        return inner if inner in NUMERIC else ""
    parts = [
        p
        for p in (
            infer_expr(ctx, node.left, depth + 1),
            infer_expr(ctx, node.right, depth + 1),
        )
        if p
    ]
    if parts and all(p == "bool" for p in parts):
        return "bool"
    return join_types(ctx, parts)


def _infer_subscript_expr(ctx: FileCtx, node: cst.Subscript, depth: int) -> str:
    base = infer_expr(ctx, node.value, depth + 1)
    if base.startswith("dict["):
        parts = _split_args(base[len("dict[") : -1])
        return parts[-1].strip() if len(parts) == TWO_ARGS_COUNT else "Any"
    m = _GENERIC_RE.fullmatch(base)
    if m is None:
        return ""
    name, inner = str(m[1]), str(m[2])
    if name == "dict":
        return _split_args(inner)[-1].strip() if "," in inner else "Any"
    if name in ("list", "set"):
        return inner if "|" not in inner else "Any"
    if name == "tuple":
        return _split_args(inner)[0].strip()
    if name in ("str", "bytes"):
        return "str"
    return ""


def infer_expr(ctx: FileCtx, node: cst.CSTNode | None, depth: int = 0) -> str:
    if node is None or depth > MAX_INFER_DEPTH:
        return ""
    if ctx.func is not None and isinstance(node, cst.Name):
        local = ctx.local_types.get(node.value, "")
        if local and node.value not in ctx.param_types:
            return local
    lit = literal_type(node)
    if lit:
        return lit
    if isinstance(node, cst.Ellipsis):
        return ""
    if isinstance(node, cst.FormattedStringExpression):
        return infer_expr(ctx, node.expression, depth + 1)
    if isinstance(node, cst.Name):
        return _infer_name_expr(ctx, node)
    if isinstance(node, (cst.List, cst.Tuple, cst.Set)):
        return _infer_sequence_expr(ctx, node, depth)
    if isinstance(node, cst.Dict):
        return _infer_dict_expr(ctx, node, depth)
    if isinstance(node, (cst.ListComp, cst.SetComp, cst.DictComp, cst.GeneratorExp)):
        return _infer_comp_expr(ctx, node, depth)
    if isinstance(node, (cst.BinaryOperation, cst.UnaryOperation, cst.BooleanOperation)):
        return _infer_op_expr(ctx, node, depth)
    if isinstance(node, cst.Comparison):
        return "bool"
    if isinstance(node, cst.IfExp):
        return join_types(
            ctx,
            [
                infer_expr(ctx, node.body, depth + 1),
                infer_expr(ctx, node.orelse, depth + 1),
            ],
        )
    if isinstance(node, cst.NamedExpr):
        return infer_expr(ctx, node.value, depth + 1)
    if isinstance(node, cst.Await):
        return infer_expr(ctx, node.expression, depth + 1)
    if isinstance(node, cst.Subscript):
        return _infer_subscript_expr(ctx, node, depth)
    if isinstance(node, cst.Attribute) and dotted_name(node) in ("sys.stderr", "sys.stdout", "sys.stdin"):
        return "TextIO"
    if isinstance(node, cst.Call):
        has_pos = any(a.keyword is None for a in node.args)
        has_df = any(a.keyword is not None and a.keyword.value == "default_factory" for a in node.args)
        if isinstance(node.func, cst.Name) and not has_pos and node.func.value in CONTAINER_CALLS and not has_df:
            return CONTAINER_CALLS[node.func.value]
        return infer_call(ctx, node, depth)
    if isinstance(node, cst.Attribute):
        return infer_attr(ctx, node, depth)
    if isinstance(node, cst.StarredElement):
        return infer_element(ctx, node)
    return ""


def _infer_dict_get_call(ctx: FileCtx, node: cst.Call) -> str:
    for arg in node.args:
        if arg.keyword is not None and arg.keyword.value == "default":
            default_t = infer_expr(ctx, arg.value)
            if default_t and "|" not in default_t:
                return default_t
    pos_args = [a for a in node.args if a.keyword is None]
    if len(pos_args) >= TWO_ARGS_COUNT:
        default_t = infer_expr(ctx, pos_args[1].value)
        if default_t and "|" not in default_t:
            return default_t
    return "Any"


def _infer_match_method(attr: str) -> str:
    if attr in ("group", "expand"):
        return "str"
    if attr == "groupdict":
        return "Any"
    if attr == "groups":
        return "tuple[Any, ...]"
    if attr == "span":
        return "tuple[int, int]"
    if attr in ("start", "end"):
        return "int"
    return ""


def _infer_receiver_method(
    ctx: FileCtx,
    node: cst.Call,
    func: cst.Attribute,
    recv: str,
    attr: str,
) -> str:
    if recv == "Path" and attr in METHOD_RETURNS:
        return METHOD_RETURNS[attr]
    if recv.startswith("str") and attr in METHOD_RETURNS:
        return METHOD_RETURNS[attr]
    if recv == "bytes" and attr in ("decode", "hex"):
        return "str"
    if recv.startswith("re.Match") or recv == "Any":
        match_ret = _infer_match_method(attr)
        if match_ret:
            return match_ret
    if recv.startswith("dict") and attr == "get":
        return _infer_dict_get_call(ctx, node)
    if isinstance(func.value, cst.Name) and func.value.value in ("self", "cls") and attr in ctx.class_method_returns:
        return ctx.class_method_returns[attr]
    if isinstance(func.value, cst.Name) and func.value.value in ctx.module_classes:
        cls_returns = ctx.class_method_returns_all.get(func.value.value, {})
        if attr in cls_returns:
            return cls_returns[attr]
    if (
        isinstance(func.value, cst.Attribute)
        and isinstance(func.value.value, cst.Name)
        and func.value.value.value == "self"
        and attr in ctx.method_returns
    ):
        return ctx.method_returns[attr]
    if attr in METHOD_RETURNS:
        return METHOD_RETURNS[attr]
    return ctx.class_method_returns_all.get(recv, {}).get(attr, "")


def infer_call(ctx: FileCtx, node: cst.Call, depth: int) -> str:
    func = node.func
    if isinstance(func, cst.Name):
        name = func.value
        if name == "Path":
            ctx.need_path = True
            return "Path"
        if name in BUILTIN_CALL_RETURNS:
            return BUILTIN_CALL_RETURNS[name]
        if name in ctx.module_classes:
            return name
        if name in ctx.param_types and "Callable" in ctx.param_types[name]:
            return "Any"
        return ""
    if not isinstance(func, cst.Attribute):
        return ""
    dotted = dotted_name(func)
    if dotted and dotted in ctx.module_consts:
        return ctx.module_consts[dotted]
    parts = dotted.split(".") if dotted else []
    for i in range(len(parts), 0, -1):
        key = tuple(parts[:i])
        if key in MODULE_CALL_RETURNS:
            return MODULE_CALL_RETURNS[key]
    attr = func.attr.value
    if "." in dotted:
        mod, attr_name = dotted.rsplit(".", 1)
        if (mod, attr_name) in MODULE_ATTR_RETURNS:
            return MODULE_ATTR_RETURNS[(mod, attr_name)]
        if mod in ("str", "Path") and attr_name in METHOD_RETURNS:
            return METHOD_RETURNS[attr_name]
    recv = infer_expr(ctx, func.value, depth + 1)
    return _infer_receiver_method(ctx, node, func, recv, attr)


def infer_attr(ctx: FileCtx, node: cst.Attribute, depth: int) -> str:
    dotted = dotted_name(node)
    if dotted in ctx.module_consts:
        return ctx.module_consts[dotted]
    if dotted in ("os.sep", "os.linesep", "os.pathsep", "sys.platform", "sys.executable", "sys.version"):
        return "str"
    if dotted == "sys.argv":
        return "list[str]"
    recv = infer_expr(ctx, node.value, depth + 1)
    attr = node.attr.value
    if recv == "Path":
        if attr == "parent":
            return "Path"
        if attr in ("name", "stem", "suffix", "anchor", "drive"):
            return "str"
        if attr == "suffixes":
            return "list[str]"
        if attr == "parts":
            return "tuple[str, ...]"
    if recv == "subprocess.CompletedProcess[str]":
        if attr == "returncode":
            return "int"
        if attr in ("stdout", "stderr"):
            return "str"
    if isinstance(node.value, cst.Name) and node.value.value in ("self", "cls"):
        return ctx.class_attr_types.get(attr, "")
    return ""


def iterable_element(typ: str) -> str:
    m = _ITERABLE_RE.fullmatch(typ)
    if m is None:
        return ""
    inner = str(m[1])
    if inner.startswith(("tuple[", "dict[")):
        return ""
    first = inner.split(",", maxsplit=1)[0].strip()
    if not first or first == "Any" or "|" in first:
        return ""
    return first


def infer_element(ctx: FileCtx, node: cst.CSTNode | None) -> str:
    if node is None:
        return ""
    if isinstance(node, cst.StarredElement):
        return iterable_element(infer_expr(ctx, node.value)) or infer_expr(ctx, node.value)
    typ = infer_expr(ctx, node)
    return iterable_element(typ) or typ


class Evidence:
    __slots__ = ("counts", "hard")

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.hard: dict[str, int] = {}

    def add(self, typ: str, weight: int = 1, *, hard: bool = False) -> None:
        if not typ:
            return
        self.counts[typ] = self.counts.get(typ, 0) + weight
        if hard:
            self.hard[typ] = self.hard.get(typ, 0) + weight

    def score(self, typ: str) -> int:
        return self.counts.get(typ, 0)

    def signals(self) -> set[str]:
        return {k for k, v in self.counts.items() if v > 0 and k != "Any"}


def collect_call_evidence(ev: Evidence, node: cst.Call, param: str) -> None:
    func = node.func
    positional = any(arg.keyword is None and is_param(arg.value, param) for arg in node.args)
    keywords = {arg.keyword.value for arg in node.args if arg.keyword is not None and is_param(arg.value, param)}
    if not positional and not keywords:
        return
    if isinstance(func, cst.Name):
        fn = func.value
        if fn == param:
            ev.add("Callable", HIGH_EVIDENCE_SCORE, hard=True)
            return
        if not positional:
            return
        hit = CALL_EVIDENCE.get(fn)
        if hit is not None:
            typ, weight, hard = hit
            ev.add(typ, weight, hard=hard)
        elif fn in SEQUENCE_CALLS:
            ev.add("Sequence", 3)
        return
    if not isinstance(func, cst.Attribute):
        return
    dotted = dotted_name(func)
    if dotted in COMMAND_PASS_CALLS:
        pos_args = [a for a in node.args if a.keyword is None]
        first = pos_args[0].value if pos_args else None
        if is_param(first, param) or "args" in keywords:
            ev.add("Command", 8, hard=True)
        return
    if dotted in STR_PASS_CALLS:
        ev.add("str", CONFLICT_EVIDENCE_SCORE, hard=True)
        return
    if dotted in FILE_PASS_CALLS:
        ev.add("FileLike", 8, hard=True)
        return
    if dotted in PATH_PASS_CALLS:
        ev.add("Path", 5, hard=True)
        ev.add("str", 2)
        return
    attr = func.attr.value
    if attr == "decode" and is_param(func.value, param):
        ev.add("bytes", HIGH_EVIDENCE_SCORE, hard=True)
    elif attr == "encode" and is_param(func.value, param):
        ev.add("str", HIGH_EVIDENCE_SCORE, hard=True)
    elif attr in PATH_CALL_ATTRS and not node.args and is_param(func.value, param):
        ev.add("Path", HIGH_EVIDENCE_SCORE, hard=True)
    elif positional and attr in ("open", "Path"):
        ev.add("Path", CONFLICT_EVIDENCE_SCORE, hard=True)


class _LoopAttrScanner(cst.CSTVisitor):
    def __init__(self, target_names: set[str], ev: Evidence) -> None:
        self._target_names = target_names
        self._ev = ev

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool:
        if isinstance(node.value, cst.Name) and node.value.value in self._target_names:
            attr = node.attr.value
            if attr in PATH_ATTRS:
                self._ev.add("PathElem", 3)
            elif attr in STR_ATTRS:
                self._ev.add("StrElem", 3)
        return True


class _ParamEvidenceVisitor(cst.CSTVisitor):
    def __init__(self, param: str, ev: Evidence) -> None:
        self._param = param
        self._ev = ev

    @override
    def visit_Lambda(self, node: cst.Lambda) -> bool:
        del node
        return False

    @override
    def visit_Annotation(self, node: cst.Annotation) -> bool:
        del node
        return False

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool:
        if is_param(node.value, self._param):
            attr = node.attr.value
            for table, typ, hard in ATTR_EVIDENCE:
                weight = table.get(attr)
                if weight is not None and weight > self._ev.hard.get(typ, 0):
                    self._ev.add(typ, weight, hard=hard)
        return True

    @override
    def visit_Call(self, node: cst.Call) -> bool:
        collect_call_evidence(self._ev, node, self._param)
        if (
            isinstance(node.func, cst.Name)
            and node.func.value in ITER_CALLS
            and node.args
            and node.args[0].keyword is None
            and is_param(node.args[0].value, self._param)
        ):
            self._ev.add("Iterable", 5, hard=True)
        return True

    @override
    def visit_Comparison(self, node: cst.Comparison) -> bool:
        operands = [node.left, *(c.comparator for c in node.comparisons)]
        for i, operand in enumerate(operands):
            if not is_param(operand, self._param):
                continue
            for j, other in enumerate(operands):
                if j == i:
                    continue
                t = literal_type(other)
                if t and t != "bool":
                    self._ev.add(t, 3)
        return True

    @override
    def visit_BinaryOperation(self, node: cst.BinaryOperation) -> bool:
        for side, other in ((node.left, node.right), (node.right, node.left)):
            if is_param(side, self._param):
                t = literal_type(other)
                if t in ("int", "str", "float"):
                    self._ev.add(t, 4)
        return True

    @override
    def visit_For(self, node: cst.For) -> bool:
        if is_param(node.iter, self._param):
            self._ev.add("Iterable", 4, hard=True)
            target_names = _collect_target_names(node.target)
            node.body.visit(_LoopAttrScanner(target_names, self._ev))
        return True

    @override
    def visit_CompFor(self, node: cst.CompFor) -> bool:
        if is_param(node.iter, self._param):
            self._ev.add("Iterable", 4, hard=True)
        return True

    @override
    def visit_Subscript(self, node: cst.Subscript) -> bool:
        if not is_param(node.value, self._param) or len(node.slice) != 1:
            return True
        elem = node.slice[0].slice
        if isinstance(elem, cst.Index):
            lit = literal_type(elem.value)
            if lit == "str":
                self._ev.add("Mapping", 5, hard=True)
                self._ev.add("dict", 5, hard=True)
            elif lit:
                self._ev.add("Sequence", 4)
        else:
            self._ev.add("Sequence", 4)
        return True

    @override
    def visit_FormattedStringExpression(self, node: cst.FormattedStringExpression) -> bool:
        if is_param(node.expression, self._param):
            self._ev.add("str", 3)
        return True

    @override
    def visit_Assign(self, node: cst.Assign) -> bool:
        for tgt in node.targets:
            if is_param(tgt.target, self._param):
                self._ev.add("Any", CONFLICT_EVIDENCE_SCORE)
        return True


def collect_param_evidence(func: cst.FunctionDef, param: str) -> Evidence:
    ev = Evidence()
    func.body.visit(_ParamEvidenceVisitor(param, ev))
    return ev


def evidence_to_type(ev: Evidence, ctx: FileCtx) -> str:
    counts = {k: v for k, v in ev.counts.items() if k != "Any"}
    hard = {k: v for k, v in ev.hard.items() if k != "Any"}
    pool = hard or counts
    if not pool:
        return ""
    best = min(
        pool.items(),
        key=lambda kv: (-kv[1], PRIORITY_RANK.get(kv[0], FALLBACK_PRIORITY)),
    )[0]
    typ = EVIDENCE_TYPES.get(best, best)
    if typ == "Path" and not ctx.has_name("Path"):
        return "str"
    if typ == "Iterable[Any]" and ev.score("PathElem"):
        return "Sequence[Path]" if ctx.has_name("Path") else "Sequence[str]"
    return typ


def _name_path_hint(ctx: FileCtx, lname: str) -> str:
    if lname in ("paths", "dirs", "files", "folders", "repos", "archives", "sources", "destinations"):
        return "list[Path]" if ctx.has_name("Path") else "list[str]"
    if lname in (
        "filename",
        "file_name",
        "fname",
        "basename",
        "dirname",
        "path_str",
        "str_path",
        "root_dir",
        "trash_dir",
        "dest_str",
        "src_str",
        "target_str",
    ):
        return "Path" if lname.endswith("_dir") and ctx.has_name("Path") else "str"
    if lname in PATH_LIKE_NAMES or lname.endswith(("_path", "_file", "_folder", "_dir")):
        return "Path" if ctx.has_name("Path") else "str"
    return ""


def name_based_type(ctx: FileCtx, name: str) -> str:
    lname = name.lower()
    if lname in EXPR_NAME_HINTS and ctx.has_name("ast"):
        return EXPR_NAME_HINTS[lname]
    if lname in ("node", "original_node", "updated_node") and ctx.has_name("cst"):
        return "cst.CSTNode"
    if lname == "tree" and ctx.has_name("cst"):
        return "cst.Module"
    if lname in ANY_OBJECT_NAMES:
        return "Any"
    if lname in ITERABLE_NAMES:
        return "Iterable[Any]"
    if lname.endswith(BYTES_SUFFIXES) or lname in BYTES_NAMES:
        return "bytes"
    path_guess = _name_path_hint(ctx, lname)
    if path_guess:
        return path_guess
    if lname in CONTAINER_NAMES:
        base = CONTAINER_NAMES[lname]
        if base == "list":
            return "list[str]" if lname == "argv" else "list[Any]"
        if base == "set":
            return "set[str]"
        return "dict[str, Any]"
    if lname in ("args", "argv", "arguments", "cli_args", "extra_args"):
        return "list[str]" if lname == "argv" else "list[Any]"
    if lname in NAME_HINTS:
        return NAME_HINTS[lname]
    if lname in ("pypi_index", "index", "cache", "lookup", "table", "registry", "packages", "imports", "deps"):
        return "dict[str, Any]"
    if lname.endswith(STR_SUFFIXES):
        return "str"
    if lname.endswith(INT_SUFFIXES):
        return "int"
    if lname.endswith(BOOL_SUFFIXES) or lname.startswith(BOOL_PREFIXES):
        return "bool"
    if lname in ("signum", "sig", "_signum", "signal_num", "signo"):
        return "int"
    if lname in ("cls", "klass", "kls"):
        return "Any"
    if lname in CALLABLE_HINTS:
        return "Callable[..., Any]"
    if lname.startswith(("list_", "all_")):
        return "list[Any]"
    if lname.startswith(("dict_", "map_")):
        return "dict[str, Any]"
    return ""


class _PercentFormatChecker(cst.CSTVisitor):
    def __init__(self, name: str) -> None:
        self._name = name
        self.found = False

    @override
    def visit_BinaryOperation(self, node: cst.BinaryOperation) -> bool:
        if self.found:
            return False
        if (
            isinstance(node.operator, cst.Modulo)
            and is_param(node.left, self._name)
            and isinstance(node.right, (cst.Tuple, cst.Dict, cst.List, cst.Name))
        ):
            self.found = True
            return False
        return True


def param_message_percent(func: cst.FunctionDef, name: str) -> bool:
    checker = _PercentFormatChecker(name)
    func.body.visit(checker)
    return checker.found


def infer_default(ctx: FileCtx, default: cst.BaseExpression | None) -> str:
    if default is None:
        return ""
    lit = literal_type(default)
    if lit:
        return "" if lit == "None" else lit
    if isinstance(default, cst.UnaryOperation) and isinstance(default.operator, (cst.Minus, cst.Plus)):
        return infer_expr(ctx, default.expression)
    if isinstance(default, cst.Name):
        return ctx.module_consts.get(default.value, "")
    if isinstance(default, cst.Attribute):
        return infer_attr(ctx, default, 0)
    if isinstance(default, (cst.Tuple, cst.List, cst.Set)):
        return infer_expr(ctx, default)
    if isinstance(default, cst.Call) and isinstance(default.func, cst.Name):
        fname = default.func.value
        if not default.args:
            if fname in ("list", "set"):
                return f"{fname}[Any]"
            if fname == "dict":
                return "dict[str, Any]"
            if fname == "tuple":
                return "tuple[Any, ...]"
        if fname == "Path":
            return "Path"
    return infer_expr(ctx, default)


def is_override(func: cst.FunctionDef) -> bool:
    return any(
        (isinstance(d.decorator, cst.Name) and d.decorator.value == "override")
        or (isinstance(d.decorator, cst.Attribute) and d.decorator.attr.value == "override")
        for d in func.decorators
    )


def _visitor_kind(func: cst.FunctionDef) -> str:
    name = func.name.value
    for prefix in ("visit_", "leave_"):
        if name.startswith(prefix) and len(name) > len(prefix):
            kind = name[len(prefix) :]
            if kind[:1].isupper():
                return kind
    return ""


class _TsNodeChecker(cst.CSTVisitor):
    def __init__(self, name: str) -> None:
        self._name = name
        self.ts_score = 0
        self.ast_score = 0

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool:
        if isinstance(node.value, cst.Name) and node.value.value == self._name:
            if node.attr.value in TS_ATTRS:
                self.ts_score += 1
            elif node.attr.value in AST_ATTRS:
                self.ast_score += 1
        return True


def looks_like_ts_node(func: cst.FunctionDef, name: str) -> bool:
    checker = _TsNodeChecker(name)
    func.body.visit(checker)
    return checker.ts_score > checker.ast_score


def infer_param_type(
    ctx: FileCtx,
    func: cst.FunctionDef,
    param: cst.Param,
    default: cst.BaseExpression | None,
    default_repr: str,
    *,
    is_first: bool,
    in_class: bool,
) -> str:
    name = param.name.value
    if name in ("self", "cls", "mcs") and (in_class or is_first):
        return ""
    if in_class and name in ("original_node", "updated_node", "node") and ctx.has_name("cst"):
        kind = _visitor_kind(func)
        if kind and (name != "node" or ctx.class_bases):
            return f"cst.{kind}"
        return "cst.CSTNode"
    if in_class and name == "node" and any("NodeVisitor" in b or "NodeTransformer" in b for b in ctx.class_bases):
        kind = _visitor_kind(func) or "AST"
        return f"ast.{kind}" if ctx.has_name("ast") else ""
    if name in ("node", "root_node", "child", "parent_node") and looks_like_ts_node(func, name):
        return "Any"
    if default_repr in (VARARG, KWARG):
        if name.startswith("_"):
            return "Any"
        typ = evidence_to_type(collect_param_evidence(func, name), ctx)
        return typ if typ in ("str", "int", "float", "bool", "bytes") else "Any"
    if is_override(func):
        return ""
    if param_message_percent(func, name):
        return "Any"
    ev = collect_param_evidence(func, name)
    default_type = infer_default(ctx, default) if default is not None else ""
    ev_type = evidence_to_type(ev, ctx)
    none_default = isinstance(default, cst.Name) and default.value == "None"
    container_default = (
        default_type
        if default_type
        in ("list[Any]", "dict[str, Any]", "set[Any]", "tuple[Any, ...]", "frozenset[Any]", "dict[Any, Any]")
        else ""
    )
    if default_type.startswith("dict[") and default_type != "dict[str, Any]":
        default_type = ""
    if default_type:
        if default_type == "str" and ev.score("Path") >= HIGH_EVIDENCE_SCORE:
            return ctx.request("Path")
        if default_type in ("str", "int", "float", "bytes") and ev_type and ev_type != default_type:
            return ctx.request(_union_none(ctx, ev_type) if none_default else ev_type)
        if default_type == "bool":
            if ev.score("str") >= HIGH_EVIDENCE_SCORE and ev.score("int") >= HIGH_EVIDENCE_SCORE:
                return "Any"
            return "bool"
        if default_type != "Any":
            return ctx.request(default_type)
    named = name_based_type(ctx, name)
    if named and len(name) <= SHORT_NAME_MAX_LEN and ev.hard:
        hard_type = evidence_to_type(ev, ctx)
        if hard_type and hard_type != "Any":
            named = ""
    if named:
        if none_default and named != "Any":
            return ctx.request(_union_none(ctx, named))
        return ctx.request(named)
    if ev_type:
        if ev_type == "dict[str, Any]" and CONTAINER_NAMES.get(name) == "list":
            return "list[Any]"
        if len(ev.signals()) >= MIN_CONFLICT_SIGNALS and (
            (ev.score("Path") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
            or (ev.score("str") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
            or (ev.score("dict") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
            or (ev.score("TextIO") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
        ):
            return "Any"
        if none_default:
            return ctx.request(_union_none(ctx, ev_type))
        return ctx.request(ev_type)
    if container_default:
        return ctx.request(container_default)
    if none_default and name in ("timezone", "tz"):
        return _union_none(ctx, "str")
    if name.startswith("_"):
        return ""
    return "Any"


class ReturnCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.returns: list[cst.Return] = []
        self.yields: list[cst.Yield] = []
        self.has_yield = False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        del node
        return False

    @override
    def visit_Lambda(self, node: cst.Lambda) -> bool:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        del node
        return False

    @override
    def visit_Return(self, node: cst.Return) -> bool:
        self.returns.append(node)
        return True

    @override
    def visit_Yield(self, node: cst.Yield) -> bool:
        self.has_yield = True
        self.yields.append(node)
        return True


def _is_exit_call(node: cst.CSTNode | None) -> bool:
    if not isinstance(node, cst.Call):
        return False
    dotted = dotted_name(node.func)
    return dotted in ("sys.exit", "os._exit", "parser.error", "ap.error") or dotted.endswith((".exit", ".error"))


class _BreakFinder(cst.CSTVisitor):
    def __init__(self) -> None:
        self.found = False

    @override
    def visit_For(self, node: cst.For) -> bool:
        del node
        return False

    @override
    def visit_While(self, node: cst.While) -> bool:
        del node
        return False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        del node
        return False

    @override
    def visit_Break(self, node: cst.Break) -> bool:
        del node
        self.found = True
        return False


def _contains_break(loop: cst.While) -> bool:
    finder = _BreakFinder()
    loop.body.visit(finder)
    return finder.found


def small_stmt_falls_through(stmt: cst.BaseSmallStatement) -> bool:
    if isinstance(stmt, (cst.Return, cst.Raise)):
        return False
    return not (isinstance(stmt, cst.Expr) and _is_exit_call(stmt.value))


def stmt_falls_through(node: cst.CSTNode) -> bool:
    if isinstance(node, cst.SimpleStatementLine):
        return True if not node.body else small_stmt_falls_through(node.body[-1])
    if isinstance(node, cst.BaseSmallStatement):
        return small_stmt_falls_through(node)
    if isinstance(node, cst.If):
        if node.orelse is None:
            return True
        if isinstance(node.orelse, cst.Else):
            return suite_falls_through(node.body) or suite_falls_through(node.orelse.body)
        return suite_falls_through(node.body) or stmt_falls_through(node.orelse)
    if isinstance(node, cst.While):
        return not (isinstance(node.test, cst.Name) and node.test.value == "True" and not _contains_break(node))
    if isinstance(node, cst.With):
        return suite_falls_through(node.body)
    if isinstance(node, (cst.Try, cst.TryStar)):
        if node.finalbody is not None and not suite_falls_through(node.finalbody.body):
            return False
        ok = suite_falls_through(node.body)
        ok = (ok or any(suite_falls_through(h.body) for h in node.handlers)) if node.handlers else True
        if node.orelse is not None:
            ok = ok or suite_falls_through(node.orelse.body)
        return ok
    if isinstance(node, cst.Match):
        return any(suite_falls_through(c.body) for c in node.cases) or not node.cases
    return True


def suite_falls_through(suite: cst.BaseSuite) -> bool:
    stmts = suite_stmts(suite)
    return True if not stmts else stmt_falls_through(stmts[-1])


def _is_raise_stmt(node: cst.CSTNode) -> bool:
    if isinstance(node, cst.Raise):
        return True
    return isinstance(node, cst.SimpleStatementLine) and bool(node.body) and isinstance(node.body[-1], cst.Raise)


def always_raises(suite: cst.BaseSuite) -> bool:
    stmts = suite_stmts(suite)
    if not stmts or len(stmts) > ALWAYS_RAISES_MAX_STMTS:
        return False
    last = stmts[-1]
    if _is_raise_stmt(last):
        return True
    if isinstance(last, cst.If):
        if isinstance(last.orelse, cst.Else):
            return always_raises(last.body) and always_raises(last.orelse.body)
        if isinstance(last.orelse, cst.If):
            return always_raises(last.body) and always_raises_stmt(last.orelse)
        return False
    if isinstance(last, cst.With):
        with_stmts = suite_stmts(last.body)
        return bool(with_stmts) and _is_raise_stmt(with_stmts[-1])
    return False


def always_raises_stmt(stmt: cst.If) -> bool:
    if isinstance(stmt.orelse, cst.Else):
        return always_raises(stmt.body) and always_raises(stmt.orelse.body)
    if isinstance(stmt.orelse, cst.If):
        return always_raises(stmt.body) and always_raises_stmt(stmt.orelse)
    return False


def base_return_type(bases: Sequence[str], name: str) -> str:
    for base in bases:
        if (base, name) in BASE_METHOD_RETURNS:
            return BASE_METHOD_RETURNS[(base, name)]
        if base.endswith(("NodeTransformer", "NodeVisitor")) and name.startswith("visit_"):
            return ""
        if base.endswith("CSTTransformer") and name.startswith("leave_"):
            return "cst.CSTNode"
        if base.endswith(("CSTTransformer", "CSTVisitor")) and name.startswith("visit_"):
            return "bool | None"
        if base.endswith("FileSystemEventHandler") and name.startswith(("on_", "on_any_event")):
            return "None"
    return ""


class _NestedFuncFinder(cst.CSTVisitor):
    def __init__(self, target_name: str) -> None:
        self._target_name = target_name
        self.found = False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if node.name.value == self._target_name:
            self.found = True
            return False
        return True


def infer_factory_return(func: cst.FunctionDef) -> str:
    stmts = suite_stmts(func.body)
    if len(stmts) < MIN_FACTORY_BODY_STMTS:
        return ""
    last = stmts[-1]
    ret = None
    if isinstance(last, cst.Return):
        ret = last
    elif isinstance(last, cst.SimpleStatementLine) and last.body and isinstance(last.body[-1], cst.Return):
        ret = last.body[-1]
    if ret is None or not isinstance(ret.value, cst.Name):
        return ""
    finder = _NestedFuncFinder(ret.value.value)
    for stmt in stmts[:-1]:
        stmt.visit(finder)
        if finder.found:
            return "Callable[..., Any]"
    return ""


def _yield_inner(ctx: FileCtx, yields: Sequence[cst.Yield]) -> str:
    inner_types: list[str] = []
    for y in yields:
        if y.value is None:
            continue
        if isinstance(y.value, cst.From):
            t = infer_expr(ctx, y.value.item)
            m = _YIELD_FROM_CONTAINER_RE.fullmatch(t)
            if m is not None:
                inner_types.append(str(m[1]))
        else:
            inner_types.append(infer_element(ctx, y.value))
    return join_types(ctx, [t for t in inner_types if t])


def _shaped_tuple(ctx: FileCtx, returns: Sequence[cst.Return]) -> str:
    non_empty = [r for r in returns if r.value is not None]
    shaped = [r.value for r in non_empty if isinstance(r.value, (cst.Tuple, cst.List))]
    if not shaped or len(shaped) != len(non_empty):
        return ""
    arities = {len(seq.elements) for seq in shaped}
    if len(arities) != 1:
        return "tuple[Any, ...]" if arities else ""
    arity_n = next(iter(arities))
    if arity_n == 1:
        return "tuple[Any, ...]"
    if arity_n >= TWO_ARGS_COUNT:
        if any(isinstance(el, cst.StarredElement) for el in shaped[0].elements):
            return "tuple[Any, ...]"
        members = [infer_expr(ctx, elt.value) or "Any" for elt in shaped[0].elements if isinstance(elt, cst.Element)]
        return "tuple[" + ", ".join(members) + "]"
    return ""


def infer_return_type(ctx: FileCtx, func: cst.FunctionDef, *, in_class: bool) -> str:
    name = func.name.value
    if in_class and ctx.class_bases:
        bt = base_return_type(ctx.class_bases, name)
        if bt:
            return bt
    factory = infer_factory_return(func)
    if factory:
        return factory
    if in_class and name in DUNDER_RETURNS:
        return DUNDER_RETURNS[name]
    rc = ReturnCollector()
    func.body.visit(rc)
    if rc.has_yield:
        inner = _yield_inner(ctx, rc.yields)
        if inner == "tuple[Any]":
            inner = "tuple[Any, ...]"
        if not inner or inner == "Any" or "|" in inner:
            return ""
        return ctx.request(f"Iterator[{inner}]")
    if not rc.returns:
        return "NoReturn" if always_raises(func.body) else "None"
    inferred: list[str] = []
    unknowns = 0
    for r in rc.returns:
        if r.value is None:
            inferred.append("None")
            continue
        t = infer_expr(ctx, r.value)
        if t:
            inferred.append(t)
        else:
            unknowns += 1
    if unknowns:
        known = {t for t in inferred if t != "None"}
        if len(known) == 1 and not ({"list[Any]", "dict[str, Any]"} & known):
            return ""
        return _shaped_tuple(ctx, rc.returns)
    if "None" in inferred and len(inferred) > 1:
        non_none = [t for t in inferred if t != "None"]
        if len(set(non_none)) >= TWO_ARGS_COUNT and not join_types(ctx, non_none).startswith("tuple["):
            return ""
    typ = join_types(ctx, inferred)
    if typ == "tuple[Any]":
        typ = "tuple[Any, ...]"
    if not typ or typ in ANY_ONLY:
        return ""
    if typ == "bool" and len(rc.returns) > 1:
        flagged = [r for r in rc.returns if r.value is not None and infer_expr(ctx, r.value) == "bool"]
        if len(flagged) < len(rc.returns):
            return ""
    if suite_falls_through(func.body) and typ != "None":
        typ = join_types(ctx, [typ, "None"])
    return typ


def param_annotations(ctx: FileCtx, func: cst.FunctionDef, *, in_class: bool) -> dict[str, str]:
    types_for_params: dict[str, str] = {}
    seen: set[str] = set()
    for param, kind in iter_params(func.params):
        pname = param.name.value
        if pname in seen:
            continue
        seen.add(pname)
        if param.annotation is not None:
            continue
        is_first = len(seen) == 1 and kind == "pos"
        dflt = None if kind in ("vararg", "kwarg") else param.default
        dflt_repr = VARARG if kind == "vararg" else (KWARG if kind == "kwarg" else "")
        typ = infer_param_type(ctx, func, param, dflt, dflt_repr, is_first=is_first, in_class=in_class)
        if typ:
            prefix = "*" if kind == "vararg" else ("**" if kind == "kwarg" else "")
            types_for_params[prefix + pname] = typ
    return types_for_params


def _base_is_risky(ctx: FileCtx, base: cst.Arg) -> bool:
    name = node_code(ctx.tree, base.value)
    return any(r in name for r in RISKY_BASES)


class _SelfStoreCounter(cst.CSTVisitor):
    def __init__(self, params: set[str]) -> None:
        self._params = params
        self.stores = 0
        self.param_stores = 0

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        del node
        return False

    @override
    def visit_Assign(self, node: cst.Assign) -> bool:
        for tgt in node.targets:
            target = tgt.target
            if (
                isinstance(target, cst.Attribute)
                and isinstance(target.value, cst.Name)
                and target.value.value == "self"
            ):
                self.stores += 1
                if isinstance(node.value, cst.Name) and node.value.value in self._params:
                    self.param_stores += 1
        return True


def ctor_heavy(ctx: FileCtx, cls_node: cst.ClassDef | None) -> bool:
    if cls_node is None or any(_base_is_risky(ctx, b) for b in cls_node.bases):
        return False
    init = None
    for stmt in suite_stmts(cls_node.body):
        if isinstance(stmt, cst.FunctionDef) and stmt.name.value == "__init__":
            init = stmt
            break
    if init is None:
        return False
    params = {p.name.value for p in (*init.params.posonly_params, *init.params.params, *init.params.kwonly_params)}
    counter = _SelfStoreCounter(params)
    init.body.visit(counter)
    return counter.stores > 0 and counter.param_stores / counter.stores >= MIN_CTOR_STORE_RATIO


class _ClassAttrCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    @override
    def visit_Assign(self, node: cst.Assign) -> bool:
        for tgt in node.targets:
            target = tgt.target
            if isinstance(target, cst.Name):
                self.names.add(target.value)
            elif isinstance(target, cst.Attribute):
                self.names.add(target.attr.value)
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool:
        target = node.target
        if isinstance(target, cst.Name):
            self.names.add(target.value)
        elif isinstance(target, cst.Attribute):
            self.names.add(target.attr.value)
        return True


def class_annotated_attrs(cls_node: cst.ClassDef | None) -> set[str]:
    if cls_node is None:
        return set()
    collector = _ClassAttrCollector()
    cls_node.body.visit(collector)
    return collector.names


def attr_assign_type(ctx: FileCtx, node: cst.Assign, annotated: set[str]) -> tuple[str, str] | None:
    if len(node.targets) != 1:
        return None
    tgt = node.targets[0].target
    if not isinstance(tgt, cst.Attribute) or not isinstance(tgt.value, cst.Name) or tgt.value.value != "self":
        return None
    if tgt.lpar or tgt.rpar or "\n" in node_code(ctx.tree, tgt):
        return None
    attr = tgt.attr.value
    if attr in annotated:
        return None
    typ = infer_expr(ctx, node.value)
    if not typ or typ == "None" or "|" in typ:
        return None
    annotated.add(attr)
    return attr, ctx.request(typ)


def module_assign_type(ctx: FileCtx, node: cst.Assign) -> str:
    if len(node.targets) != 1:
        return ""
    tgt = node.targets[0].target
    if not isinstance(tgt, cst.Name) or tgt.lpar or tgt.rpar:
        return ""
    name = tgt.value
    if name.startswith("__") and name.endswith("__") and name not in DUNDER_CONST_OK:
        return ""
    typ = infer_expr(ctx, node.value)
    if not typ or typ == "None" or ("|" in typ and ctx.style != "pep604"):
        return ""
    if isinstance(node.value, cst.Call) and not (
        isinstance(node.value.func, cst.Name) and node.value.func.value == "Path" and ctx.has_name("Path")
    ):
        return ""
    return "tuple[Any, ...]" if typ == "tuple[Any]" else typ


class _LocalTypesCollector(cst.CSTVisitor):
    def __init__(self, ctx: FileCtx) -> None:
        self._ctx = ctx
        self.out: dict[str, str] = {}

    @override
    def visit_Assign(self, node: cst.Assign) -> bool:
        typ = infer_expr(self._ctx, node.value)
        if not typ or typ == "Any":
            return True
        for tgt in node.targets:
            if not isinstance(tgt.target, cst.Name):
                continue
            name = tgt.target.value
            prev = self.out.get(name)
            if prev is None:
                self.out[name] = typ
            elif prev != typ:
                merged = merge_generics(prev, typ)
                if merged is not None:
                    self.out[name] = merged
                elif prev in NUMERIC and typ in NUMERIC:
                    self.out[name] = "float"
                else:
                    self.out[name] = "Any"
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool:
        if isinstance(node.target, cst.Name):
            self.out[node.target.value] = node_code(self._ctx.tree, node.annotation.annotation)
        return True

    @override
    def visit_For(self, node: cst.For) -> bool:
        elem = iterable_element(infer_expr(self._ctx, node.iter))
        if elem:
            for name in _collect_target_names(node.target):
                self.out.setdefault(name, elem)
        return True

    @override
    def visit_With(self, node: cst.With) -> bool:
        for item in node.items:
            if item.asname is None:
                continue
            typ = infer_with_item(self._ctx, item.item)
            if typ:
                for name in _collect_target_names(item.asname.name):
                    self.out.setdefault(name, typ)
        return True


def collect_local_types(ctx: FileCtx, func: cst.FunctionDef) -> dict[str, str]:
    collector = _LocalTypesCollector(ctx)
    func.body.visit(collector)
    return collector.out


def infer_with_item(ctx: FileCtx, expr: cst.CSTNode) -> str:
    if isinstance(expr, cst.Call):
        if isinstance(expr.func, cst.Name) and expr.func.value == "open":
            return "TextIO"
        if isinstance(expr.func, cst.Attribute) and expr.func.attr.value == "open":
            return "TextIO"
    typ = infer_expr(ctx, expr)
    return "" if typ.startswith(("list", "dict", "set", "tuple")) else typ


class _LocalReturnsCollector(cst.CSTVisitor):
    def __init__(self, ctx: FileCtx) -> None:
        self._ctx = ctx
        self.out: dict[str, str] = {}

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if node.returns is None:
            rt = infer_return_type(self._ctx, node, in_class=False)
            if rt:
                self.out.setdefault(node.name.value, rt)
        return True


def infer_local_returns(ctx: FileCtx, func: cst.FunctionDef) -> dict[str, str]:
    collector = _LocalReturnsCollector(ctx)
    func.body.visit(collector)
    return collector.out


def set_class_attr_types(ctx: FileCtx, cls_node: cst.ClassDef | None) -> None:
    ctx.class_attr_types = {}
    if cls_node is None:
        return
    for stmt in suite_stmts(cls_node.body):
        if not isinstance(stmt, cst.SimpleStatementLine):
            continue
        for small in stmt.body:
            if isinstance(small, cst.AnnAssign) and isinstance(small.target, cst.Name):
                ctx.class_attr_types[small.target.value] = node_code(ctx.tree, small.annotation.annotation)


def local_method_returns(ctx: FileCtx, cls_node: cst.ClassDef) -> dict[str, str]:
    out: dict[str, str] = {}
    saved_bases, saved_attr = ctx.class_bases, ctx.class_attr_types
    ctx.class_bases = [node_code(ctx.tree, b.value) for b in cls_node.bases]
    set_class_attr_types(ctx, cls_node)
    for stmt in suite_stmts(cls_node.body):
        if isinstance(stmt, cst.FunctionDef):
            if stmt.returns is not None:
                out[stmt.name.value] = node_code(ctx.tree, stmt.returns.annotation)
            else:
                rt = infer_return_type(ctx, stmt, in_class=True)
                if rt:
                    out[stmt.name.value] = rt
    ctx.class_bases, ctx.class_attr_types = saved_bases, saved_attr
    return out


class _ModuleClassesCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.classes: dict[str, set[str]] = {}

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        methods = {stmt.name.value for stmt in suite_stmts(node.body) if isinstance(stmt, cst.FunctionDef)}
        self.classes.setdefault(node.name.value, set()).update(methods)
        return True


def collect_module_classes(ctx: FileCtx) -> dict[str, set[str]]:
    collector = _ModuleClassesCollector()
    ctx.tree.visit(collector)
    return collector.classes


class _AllClassReturnsCollector(cst.CSTVisitor):
    def __init__(self, ctx: FileCtx) -> None:
        self._ctx = ctx
        self.out: dict[str, dict[str, str]] = {}

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        self.out[node.name.value] = local_method_returns(self._ctx, node)
        return True


def collect_all_class_returns(ctx: FileCtx) -> dict[str, dict[str, str]]:
    collector = _AllClassReturnsCollector(ctx)
    ctx.tree.visit(collector)
    return collector.out


class _CommonMethodReturnsCollector(cst.CSTVisitor):
    def __init__(self, ctx: FileCtx) -> None:
        self._ctx = ctx
        self._bases_stack: list[list[str]] = []
        self.seen: dict[str, list[str]] = {}

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        self._bases_stack.append(self._ctx.class_bases)
        self._ctx.class_bases = [node_code(self._ctx.tree, b.value) for b in node.bases]
        return True

    @override
    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        del original_node
        self._ctx.class_bases = self._bases_stack.pop()

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if node.returns is None:
            rt = infer_return_type(self._ctx, node, in_class=True)
            if rt and rt not in ("None", "Any"):
                self.seen.setdefault(node.name.value, []).append(rt)
        return True


def collect_method_returns(ctx: FileCtx) -> dict[str, str]:
    collector = _CommonMethodReturnsCollector(ctx)
    ctx.tree.visit(collector)
    out: dict[str, str] = {}
    for name, types in collector.seen.items():
        counts: dict[str, int] = {}
        for t in types:
            counts[t] = counts.get(t, 0) + 1
        out[name] = max(counts.items(), key=lambda kv: kv[1])[0]
    return out


def _spaced_equal(equal: cst.AssignEqual) -> cst.AssignEqual:
    before = (
        cst.SimpleWhitespace(" ")
        if isinstance(equal.whitespace_before, cst.SimpleWhitespace) and not equal.whitespace_before.value
        else equal.whitespace_before
    )
    after = (
        cst.SimpleWhitespace(" ")
        if isinstance(equal.whitespace_after, cst.SimpleWhitespace) and not equal.whitespace_after.value
        else equal.whitespace_after
    )
    return equal.with_changes(whitespace_before=before, whitespace_after=after)


def _assign_to_annassign(ctx: FileCtx, assign: cst.Assign, typ: str) -> cst.CSTNode:
    tgt = assign.targets[0]
    before = cst.SimpleWhitespace(" ") if not tgt.whitespace_before_equal.value else tgt.whitespace_before_equal
    after = cst.SimpleWhitespace(" ") if not tgt.whitespace_after_equal.value else tgt.whitespace_after_equal
    try:
        ann_expr = cst.parse_expression(typ, config=ctx.tree.config_for_parsing)
    except cst.ParserSyntaxError:
        return assign
    return cst.AnnAssign(
        target=tgt.target,
        annotation=cst.Annotation(annotation=ann_expr),
        value=assign.value,
        equal=cst.AssignEqual(whitespace_before=before, whitespace_after=after),
        semicolon=assign.semicolon,
    )


class _InitAssignCollector(cst.CSTVisitor):
    def __init__(self, ctx: FileCtx, annotated: set[str], out: dict[int, tuple[str, str]]) -> None:
        self._ctx = ctx
        self._annotated = annotated
        self._out = out

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        del node
        return False

    @override
    def visit_Assign(self, node: cst.Assign) -> bool:
        res = attr_assign_type(self._ctx, node, self._annotated)
        if res is not None:
            self._out[id(node)] = res
        return True


@dataclass(slots=True)
class _ClassState:
    bases: list[str]
    method_returns: dict[str, str]
    attr_types: dict[str, str]
    cls_node: cst.ClassDef | None
    ctor_heavy: bool


@dataclass(slots=True)
class _FuncState:
    func: cst.FunctionDef | None
    param_types: dict[str, str]
    local_returns: dict[str, str]
    local_types: dict[str, str]
    in_class: bool
    param_annots: dict[str, str]
    return_annot: str


class _AnnotateTransformer(cst.CSTTransformer):
    def __init__(self, ctx: FileCtx) -> None:
        self.ctx = ctx
        self.edits: list[Edit] = []
        self._module_annots: dict[int, tuple[str, str]] = {}
        self._attr_annots: dict[int, tuple[str, str]] = {}
        self._class_stack: list[_ClassState] = []
        self._func_stack: list[_FuncState] = []
        self._current_cls: cst.ClassDef | None = None
        self._current_ctor_heavy = False
        self._in_class = False

    @override
    def visit_Module(self, node: cst.Module) -> bool:
        for stmt in node.body:
            if not isinstance(stmt, cst.SimpleStatementLine):
                continue
            for small in stmt.body:
                if not isinstance(small, cst.Assign):
                    continue
                typ = module_assign_type(self.ctx, small)
                if not typ:
                    continue
                tgt = small.targets[0].target
                if isinstance(tgt, cst.Name):
                    self._module_annots[id(small)] = (tgt.value, self.ctx.request(typ))
        return True

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        self._class_stack.append(
            _ClassState(
                bases=self.ctx.class_bases,
                method_returns=self.ctx.class_method_returns,
                attr_types=self.ctx.class_attr_types,
                cls_node=self._current_cls,
                ctor_heavy=self._current_ctor_heavy,
            )
        )
        self.ctx.class_bases = [node_code(self.ctx.tree, b.value) for b in node.bases]
        self.ctx.class_method_returns = local_method_returns(self.ctx, node)
        set_class_attr_types(self.ctx, node)
        self._current_cls = node
        self._current_ctor_heavy = ctor_heavy(self.ctx, node)
        self._in_class = True
        return True

    @override
    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        del original_node
        prev = self._class_stack.pop()
        self.ctx.class_bases = prev.bases
        self.ctx.class_method_returns = prev.method_returns
        self.ctx.class_attr_types = prev.attr_types
        self._current_cls = prev.cls_node
        self._current_ctor_heavy = prev.ctor_heavy
        self._in_class = bool(self._class_stack)
        return updated_node

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        self._func_stack.append(
            _FuncState(
                func=self.ctx.func,
                param_types=self.ctx.param_types,
                local_returns=self.ctx.local_returns,
                local_types=self.ctx.local_types,
                in_class=self._in_class,
                param_annots={},
                return_annot="",
            )
        )
        self.ctx.func = node
        self.ctx.param_types = {
            p.name.value: node_code(self.ctx.tree, p.annotation.annotation)
            for p, _ in iter_params(node.params)
            if p.annotation is not None
        }
        self.ctx.local_returns = infer_local_returns(self.ctx, node)
        set_class_attr_types(self.ctx, self._current_cls)
        self.ctx.local_types = collect_local_types(self.ctx, node)
        p_annots = param_annotations(self.ctx, node, in_class=self._in_class)
        r_annot = infer_return_type(self.ctx, node, in_class=self._in_class) if node.returns is None else ""
        self._func_stack[-1].param_annots = p_annots
        self._func_stack[-1].return_annot = r_annot
        if (
            self._current_cls is not None
            and len(self._func_stack) == 1
            and node.name.value == "__init__"
            and self._current_ctor_heavy
        ):
            annotated = class_annotated_attrs(self._current_cls)
            node.body.visit(_InitAssignCollector(self.ctx, annotated, self._attr_annots))
        return True

    def _annotate_param(
        self,
        param: cst.Param,
        key: str,
        func_name: str,
        p_annots: dict[str, str],
    ) -> cst.Param:
        if param.annotation is not None:
            return param
        typ = p_annots.get(key, "")
        if not typ:
            return param
        try:
            ann_expr = cst.parse_expression(self.ctx.request(typ), config=self.ctx.tree.config_for_parsing)
        except cst.ParserSyntaxError:
            return param
        self.edits.append(Edit("param", f"{func_name}({key}): {typ}"))
        equal = (
            _spaced_equal(param.equal)
            if param.default is not None and isinstance(param.equal, cst.AssignEqual)
            else param.equal
        )
        return param.with_changes(annotation=cst.Annotation(annotation=ann_expr), equal=equal)

    @override
    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        state = self._func_stack.pop()
        self.ctx.func = state.func
        self.ctx.param_types = state.param_types
        self.ctx.local_returns = state.local_returns
        self.ctx.local_types = state.local_types
        p_annots = state.param_annots
        fname = original_node.name.value
        params = updated_node.params
        new_posonly = [self._annotate_param(p, p.name.value, fname, p_annots) for p in params.posonly_params]
        new_pos = [self._annotate_param(p, p.name.value, fname, p_annots) for p in params.params]
        new_star_arg = (
            self._annotate_param(params.star_arg, f"*{params.star_arg.name.value}", fname, p_annots)
            if isinstance(params.star_arg, cst.Param)
            else params.star_arg
        )
        new_kwonly = [self._annotate_param(p, p.name.value, fname, p_annots) for p in params.kwonly_params]
        new_star_kwarg = (
            self._annotate_param(params.star_kwarg, f"**{params.star_kwarg.name.value}", fname, p_annots)
            if params.star_kwarg is not None
            else None
        )
        updated_params = params.with_changes(
            posonly_params=new_posonly,
            params=new_pos,
            star_arg=new_star_arg,
            kwonly_params=new_kwonly,
            star_kwarg=new_star_kwarg,
        )
        updated_returns = updated_node.returns
        if original_node.returns is None and state.return_annot:
            try:
                ret_expr = cst.parse_expression(
                    self.ctx.request(state.return_annot),
                    config=self.ctx.tree.config_for_parsing,
                )
            except cst.ParserSyntaxError:
                ret_expr = None
            if ret_expr is not None:
                updated_returns = cst.Annotation(annotation=ret_expr)
                self.edits.append(Edit("return", f"{fname} -> {state.return_annot}"))
        return updated_node.with_changes(params=updated_params, returns=updated_returns)

    @override
    def leave_Assign(self, original_node: cst.Assign, updated_node: cst.Assign) -> cst.CSTNode:
        key = id(original_node)
        if key in self._module_annots:
            var_name, typ = self._module_annots[key]
            res = _assign_to_annassign(self.ctx, updated_node, typ)
            if res is not updated_node:
                self.edits.append(Edit("module", f"{var_name}: {typ}"))
            return res
        if key in self._attr_annots:
            attr_name, typ = self._attr_annots[key]
            res = _assign_to_annassign(self.ctx, updated_node, typ)
            if res is not updated_node:
                self.edits.append(Edit("attr", f"self.{attr_name}: {typ}"))
            return res
        return updated_node


def _apply_needed_imports(
    tree: cst.Module,
    *,
    typing_names: Sequence[str],
    need_re: bool,
    need_path: bool,
    need_future: bool,
) -> tuple[cst.Module, list[str]]:
    defined = names_defined_in(tree)
    missing_typing = sorted(n for n in typing_names if n and n not in defined)
    add_path = need_path and "Path" not in defined
    add_re = need_re and "re" not in defined
    add_future = need_future and not _has_future_annotations(tree)
    if not (missing_typing or add_path or add_re or add_future):
        return tree, []
    codemod_ctx = CodemodContext()
    added: list[str] = []
    if add_future:
        AddImportsVisitor.add_needed_import(codemod_ctx, "__future__", "annotations")
        added.append("from __future__ import annotations")
    for name in missing_typing:
        AddImportsVisitor.add_needed_import(codemod_ctx, "typing", name)
    if missing_typing:
        added.append(f"from typing import {', '.join(missing_typing)}")
    if add_re:
        AddImportsVisitor.add_needed_import(codemod_ctx, "re")
        added.append("import re")
    if add_path:
        AddImportsVisitor.add_needed_import(codemod_ctx, "pathlib", "Path")
        added.append("from pathlib import Path")
    updated = tree.visit(AddImportsVisitor(codemod_ctx))
    return updated, added


def _string_names(text: str) -> set[str]:
    return {m.group(0).split(".")[0] for m in _NAME_LEAF_RE.finditer(text)}


class _AnnotationRefCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.used: set[str] = set()

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool:
        node.value.visit(self)
        return False

    @override
    def visit_Arg(self, node: cst.Arg) -> bool:
        node.value.visit(self)
        return False

    @override
    def visit_Name(self, node: cst.Name) -> bool:
        self.used.add(node.value)
        return False

    @override
    def visit_SimpleString(self, node: cst.SimpleString) -> bool:
        if isinstance(node.evaluated_value, str):
            self.used.update(_string_names(node.evaluated_value))
        return False

    @override
    def visit_ConcatenatedString(self, node: cst.ConcatenatedString) -> bool:
        if isinstance(node.evaluated_value, str):
            self.used.update(_string_names(node.evaluated_value))
        return False


class _ModuleAnnotationCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.used: set[str] = set()
        self._ref = _AnnotationRefCollector()

    @override
    def visit_Param(self, node: cst.Param) -> bool:
        if node.annotation is not None:
            node.annotation.annotation.visit(self._ref)
            self.used.update(self._ref.used)
            self._ref.used.clear()
        return True

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if node.returns is not None:
            node.returns.annotation.visit(self._ref)
            self.used.update(self._ref.used)
            self._ref.used.clear()
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool:
        node.annotation.annotation.visit(self._ref)
        self.used.update(self._ref.used)
        self._ref.used.clear()
        return True


def annotations_in(tree: cst.Module) -> set[str]:
    collector = _ModuleAnnotationCollector()
    tree.visit(collector)
    return collector.used


def repair_imports(text: str, *, tree: cst.Module | None = None) -> tuple[cst.Module, str, list[str]]:
    parsed = cst.parse_module(text) if tree is None else tree
    used = annotations_in(parsed)
    defined = names_defined_in(parsed)
    missing = sorted(n for n in used if n not in defined and n in TYPING_NAMES)
    need_path = "Path" in used and "Path" not in defined
    # Fixed bug: only add `import re` if `re` appears in annotations, not comments/strings!
    need_re = "re" in used and "re" not in defined
    updated, added = _apply_needed_imports(
        parsed,
        typing_names=missing,
        need_re=need_re,
        need_path=need_path,
        need_future=False,
    )
    return updated, (updated.code if added else text), added


def annotate_source(ctx: FileCtx, *, add_future: bool = True) -> tuple[cst.Module, str, list[Edit], list[str]]:
    transformer = _AnnotateTransformer(ctx)
    updated_tree = ctx.tree.visit(transformer)
    edits = transformer.edits
    if not edits:
        return ctx.tree, ctx.text, [], []
    need_future = (
        add_future and any("|" in e.detail for e in edits) and not ctx.future_annotations and ctx.style == "pep604"
    )
    final_tree, imports_added = _apply_needed_imports(
        updated_tree,
        typing_names=sorted(ctx.needed),
        need_re=ctx.need_re,
        need_path=ctx.need_path,
        need_future=need_future,
    )
    return final_tree, final_tree.code, edits, imports_added


class _AnnotationStripper(cst.CSTTransformer):
    @override
    def leave_Param(self, original_node: cst.Param, updated_node: cst.Param) -> cst.Param:
        del original_node
        return updated_node.with_changes(annotation=None)

    @override
    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        del original_node
        return updated_node.with_changes(returns=None)

    @override
    def leave_AnnAssign(
        self, original_node: cst.AnnAssign, updated_node: cst.AnnAssign
    ) -> cst.CSTNode | cst.RemovalSentinel:
        del original_node
        if updated_node.value is None:
            return cst.RemoveFromParent()
        return cst.Assign(
            targets=[cst.AssignTarget(target=updated_node.target)],
            value=updated_node.value,
        )

    @override
    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        del original_node
        kept_stmts = []
        for stmt in updated_node.body:
            if isinstance(stmt, cst.SimpleStatementLine):
                kept = [s for s in stmt.body if not isinstance(s, (cst.Import, cst.ImportFrom))]
                if kept:
                    kept_stmts.append(stmt.with_changes(body=kept))
            else:
                kept_stmts.append(stmt)
        return updated_node.with_changes(body=kept_stmts)


def _cst_structure(node: object) -> object:
    if isinstance(node, cst.CSTNode):
        fields = filter_node_fields(node, show_defaults=False, show_syntax=False, show_whitespace=False)
        return (
            type(node).__name__,
            tuple((f.name, _cst_structure(cast("object", getattr(node, f.name)))) for f in fields),
        )
    if isinstance(node, (list, tuple)):
        return tuple(_cst_structure(item) for item in node)
    return node


def _normalize_cst(tree: cst.Module) -> object:
    return _cst_structure(tree.visit(_AnnotationStripper()))


def check_equivalence(old: cst.Module, new_text: str) -> tuple[bool, str]:
    try:
        new_tree = cst.parse_module(new_text)
    except (cst.ParserSyntaxError, SyntaxError) as e:
        return False, f"syntax error after edit: {e}"
    if _normalize_cst(old) != _normalize_cst(new_tree):
        return False, "CST changed beyond annotations"
    return True, ""


class _TypeParamCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    @override
    def visit_TypeParameters(self, node: cst.TypeParameters) -> bool:
        for tp in node.params:
            self.names.add(tp.param.name.value)
        return True


def type_param_names(tree: cst.Module) -> set[str]:
    collector = _TypeParamCollector()
    tree.visit(collector)
    return collector.names


def introduced_annotation_names(old_tree: cst.Module, new_tree: cst.Module) -> set[str]:
    before = annotations_in(old_tree)
    after = annotations_in(new_tree)
    defined = names_defined_in(new_tree) | type_param_names(new_tree)
    return {name for name in after - before if name not in defined}


def encoding_problem(encoding: str, text: str) -> str:
    try:
        raw = text.encode(encoding)
    except (UnicodeEncodeError, LookupError) as e:
        return f"cannot encode as {encoding}: {e}"
    try:
        decoded = raw.decode(encoding)
    except UnicodeDecodeError as e:
        return f"cannot round-trip {encoding}: {e}"
    if decoded != text:
        return f"encoding round-trip through {encoding} altered the text"
    return ""


def validate_result(ctx: FileCtx, path: Path, new_text: str, *, new_tree: cst.Module | None = None) -> tuple[str, str]:
    try:
        tree = cst.parse_module(new_text) if new_tree is None else new_tree
    except (cst.ParserSyntaxError, SyntaxError) as e:
        return "compile-error", f"syntax error after edit: {e}"
    if _normalize_cst(ctx.tree) != _normalize_cst(tree):
        return "rejected", "CST changed beyond annotations"
    try:
        compile(new_text, str(path), "exec")
    except SyntaxError as e:
        return "compile-error", f"result does not compile: {e}"
    introduced = introduced_annotation_names(ctx.tree, tree)
    if introduced:
        names_list = ", ".join(sorted(introduced))
        return "undefined-name", f"annotation(s) use undefined name(s): {names_list}"
    problem = encoding_problem(ctx.encoding, new_text)
    if problem:
        return "encoding-error", problem
    return "changed", ""


def merge_edits(first: Sequence[Edit], second: Sequence[Edit]) -> list[Edit]:
    seen = {(e.kind, e.detail) for e in first}
    out = list(first)
    for e in second:
        if (e.kind, e.detail) not in seen:
            seen.add((e.kind, e.detail))
            out.append(e)
    return out


def load_for_run(
    path: Path,
    text: str | None = None,
    encoding: str = "",
    *,
    style: str = "auto",
    raw: bytes | None = None,
    tree: cst.Module | None = None,
) -> FileCtx:
    if tree is not None and text is not None:
        ctx = build_ctx(path, text, encoding or "utf-8", style_override=style, tree=tree)
    elif text is not None:
        ctx = build_ctx(path, text, encoding or "utf-8", style_override=style)
    else:
        ctx = load_ctx(path, style_override=style, raw=raw)
    ctx.module_classes = collect_module_classes(ctx)
    ctx.class_method_returns_all = collect_all_class_returns(ctx)
    ctx.method_returns = collect_method_returns(ctx)
    return ctx


def run_pass(
    ctx: FileCtx,
    passes: int,
    *,
    style: str = "auto",
    add_future: bool = True,
) -> tuple[cst.Module, str, list[Edit], list[str]]:
    tree, text, edits, imports = annotate_source(ctx, add_future=add_future)
    if not edits:
        return tree, text, [], []
    all_edits, all_imports = list(edits), list(imports)
    for _ in range(max(0, passes - 1)):
        following = load_for_run(ctx.path, text, ctx.encoding, style=style, tree=tree)
        next_tree, next_text, next_edits, next_imports = annotate_source(following, add_future=add_future)
        if not next_edits or next_text == text:
            break
        tree = next_tree
        text = next_text
        all_edits = merge_edits(all_edits, next_edits)
        all_imports.extend(i for i in next_imports if i not in all_imports)
    return tree, text, all_edits, all_imports


def infer_file_text(
    ctx: FileCtx,
    passes: int,
    *,
    style: str = "auto",
    add_future: bool = True,
) -> tuple[cst.Module, str, list[Edit], list[str]]:
    merged_tree, merged_text, merged_edits, merged_imports = run_pass(ctx, passes, style=style, add_future=add_future)
    if not merged_edits:
        return merged_tree, merged_text, merged_edits, merged_imports
    repaired_tree, repaired, extra = repair_imports(merged_text, tree=merged_tree)
    if extra and repaired != merged_text:
        return repaired_tree, repaired, merged_edits, merged_imports + extra
    return merged_tree, merged_text, merged_edits, merged_imports


def unified_diff(old_text: str, new_text: str, path: Path, context: int = 3) -> list[str]:
    return list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=str(path),
            tofile=f"{path} (annotated)",
            n=context,
        )
    )


def diff_stats(lines: Sequence[str]) -> tuple[int, int]:
    added = sum(1 for line in lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in lines if line.startswith("-") and not line.startswith("---"))
    return added, removed


def color_enabled(mode: str, stream: object) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    no_color = os.environ.get("NO_COLOR", "")
    if bool(no_color) or os.environ.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty()) if callable(isatty) else False


def _paint(text: str, code: str, *, enabled: bool) -> str:
    body = text.rstrip("\r\n")
    ending = text[len(body) :]
    if not enabled or not body:
        return text
    return f"{code}{body}{ANSI_RESET}{ending}"


def _split_marker(line: str) -> tuple[str, str, str]:
    body = line.rstrip("\r\n")
    return body[:1], body[1:], line[len(body) :]


def emphasize_pair(old_line: str, new_line: str, *, enabled: bool) -> tuple[str, str]:
    if not enabled:
        return old_line, new_line
    old_marker, old_body, old_end = _split_marker(old_line)
    new_marker, new_body, new_end = _split_marker(new_line)
    matcher = difflib.SequenceMatcher(None, old_body, new_body, autojunk=False)
    if matcher.ratio() < MIN_DIFF_MATCH_RATIO:
        return (
            _paint(old_line, DIFF_STYLES["del"], enabled=True),
            _paint(new_line, DIFF_STYLES["add"], enabled=True),
        )
    old_parts: list[str] = []
    new_parts: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        old_seg, new_seg = old_body[i1:i2], new_body[j1:j2]
        if tag == "equal":
            old_parts.append(old_seg)
            new_parts.append(new_seg)
            continue
        if old_seg:
            old_parts.append(f"{ANSI_BOLD}{old_seg}{ANSI_RESET}{DIFF_STYLES['del']}")
        if new_seg:
            new_parts.append(f"{ANSI_BOLD}{new_seg}{ANSI_RESET}{DIFF_STYLES['add']}")
    old_out = f"{DIFF_STYLES['del']}{old_marker}{''.join(old_parts)}{ANSI_RESET}{old_end}"
    new_out = f"{DIFF_STYLES['add']}{new_marker}{''.join(new_parts)}{ANSI_RESET}{new_end}"
    return old_out, new_out


def colorize_diff(lines: Sequence[str], *, enabled: bool) -> list[str]:
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        following = lines[index + 1] if index + 1 < len(lines) else ""
        paired = (
            line.startswith("-")
            and not line.startswith("---")
            and following.startswith("+")
            and not following.startswith("+++")
        )
        if paired:
            old_out, new_out = emphasize_pair(line, following, enabled=enabled)
            out.extend((old_out, new_out))
            index += 2
            continue
        if line.startswith(("---", "+++")):
            out.append(_paint(line, DIFF_STYLES["file"], enabled=enabled))
        elif line.startswith("@@"):
            out.append(_paint(line, DIFF_STYLES["hunk"], enabled=enabled))
        elif line.startswith("+"):
            out.append(_paint(line, DIFF_STYLES["add"], enabled=enabled))
        elif line.startswith("-"):
            out.append(_paint(line, DIFF_STYLES["del"], enabled=enabled))
        elif line.startswith("\\"):
            out.append(_paint(line, DIFF_STYLES["meta"], enabled=enabled))
        else:
            out.append(_paint(line, DIFF_STYLES["ctx"], enabled=enabled))
        index += 1
    return out


def emit_diff(result: FileResult, *, enabled: bool, stream: object = None) -> None:
    diff = result.get("diff", [])
    if not diff:
        return
    out = sys.stdout if stream is None else stream
    heading = f"{result['file']}  (+{result.get('added', 0)}/-{result.get('removed', 0)})"
    out.write(_paint(heading + "\n", f"{ANSI_BOLD}{DIFF_STYLES['file']}", enabled=enabled))  # type: ignore[attr-defined]
    for line in colorize_diff(diff, enabled=enabled):
        out.write(line if line.endswith("\n") else line + "\n")  # type: ignore[attr-defined]


def emit_diffs(results: Sequence[FileResult], color: str, *, to_stderr: bool = False) -> None:
    stream = sys.stderr if to_stderr else sys.stdout
    enabled = color_enabled(color, stream)
    for result in results:
        emit_diff(result, enabled=enabled, stream=stream)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.annot.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def finalize_report(
    info: FileResult,
    path: Path,
    ctx: FileCtx,
    new_text: str,
    edits: list[Edit],
    imports: list[str],
    write: bool,
    want_diff: bool = False,
    *,
    backup: bool = False,
    diff_context: int = 3,
    new_tree: cst.Module | None = None,
) -> FileResult:
    if not edits:
        info["status"] = "no-change"
        return info
    status, reason = validate_result(ctx, path, new_text, new_tree=new_tree)
    if status != "changed":
        info["status"] = status
        info["error"] = reason + " (file left untouched)"
        info["edits"] = [f"{e.kind}:{e.detail}" for e in edits]
        return info
    info["status"] = "changed"
    info["edits"] = [f"{e.kind}:{e.detail}" for e in edits]
    info["imports"] = imports
    if want_diff:
        diff = unified_diff(ctx.text, new_text, path, context=diff_context)
        added, removed = diff_stats(diff)
        info["diff"] = diff
        info["added"] = added
        info["removed"] = removed
    if write:
        try:
            if backup:
                backup_path = path.with_name(f"{path.name}.bak")
                shutil.copy2(path, backup_path)
                info["backup"] = str(backup_path)
            _atomic_write_bytes(path, new_text.encode(ctx.encoding))
        except OSError as e:
            info["status"] = "io-error"
            info["error"] = f"failed writing file: {e}"
    return info


def process_file(
    path: Path,
    write: bool,
    passes: int = DEFAULT_PASSES,
    want_diff: bool = False,
    *,
    backup: bool = False,
    style: str = "auto",
    add_future: bool = True,
    diff_context: int = 3,
    raw_bytes: bytes | None = None,
) -> tuple[FileResult, dict[str, object] | None]:
    t0 = time.perf_counter()
    info: FileResult = {
        "file": str(path),
        "status": "",
        "edits": [],
        "imports": [],
        "error": "",
    }
    try:
        raw = path.read_bytes() if raw_bytes is None else raw_bytes
        st = path.stat()
        ctx = load_for_run(path, style=style, raw=raw)
    except OSError as e:
        info["status"] = "io-error"
        info["error"] = str(e)
        info["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return info, None
    except (cst.ParserSyntaxError, SyntaxError, ValueError, UnicodeDecodeError) as e:
        info["status"] = "parse-error"
        info["error"] = str(e)
        info["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return info, None
    try:
        new_tree, new_text, edits, imports = infer_file_text(ctx, passes, style=style, add_future=add_future)
    except (cst.ParserSyntaxError, SyntaxError, ValueError, RecursionError) as e:
        info["status"] = "infer-error"
        info["error"] = f"{type(e).__name__}: {e}"
        info["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return info, None

    res = finalize_report(
        info,
        path,
        ctx,
        new_text,
        edits,
        imports,
        write,
        want_diff,
        backup=backup,
        diff_context=diff_context,
        new_tree=new_tree,
    )
    res["cached"] = False
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    cache_meta: dict[str, object] = {
        "abs_path": str(path.resolve()),
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "content_hash": fast_hash(raw),
        "encoding": ctx.encoding,
        "new_text": new_text if res["status"] == "changed" else None,
        "post_write_hash": fast_hash(new_text.encode(ctx.encoding)) if (write and res["status"] == "changed") else None,
    }
    return res, cache_meta


def _worker_init() -> None:
    # Let main process handle Ctrl+C cleanly without noisy worker tracebacks
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _worker_task(
    args: tuple[str, bool, int, bool, bool, str, bool, int],
) -> tuple[FileResult, dict[str, object] | None]:
    path, write, passes, want_diff, backup, style, add_future, diff_context = args
    return process_file(
        Path(path),
        write,
        passes,
        want_diff,
        backup=backup,
        style=style,
        add_future=add_future,
        diff_context=diff_context,
    )


def probe_process_pool() -> bool:
    """Test whether ProcessPoolExecutor semaphores work (Termux/Android can block /dev/shm)."""
    try:
        ctx = multiprocessing.get_context("spawn" if sys.platform == "win32" else "fork")
        lock = ctx.Lock()
        lock.acquire()
        lock.release()
        return True
    except (OSError, PermissionError, NotImplementedError):
        return False


def resolve_backend(backend: str, jobs: int, file_count: int) -> str:
    if jobs <= 1 or file_count <= 1:
        return "serial"
    if backend == "auto":
        return "process" if probe_process_pool() else "thread"
    return backend


def _try_cache_hit(
    path: Path,
    cache: AnnotCache,
    options_sig: str,
    *,
    write: bool,
    want_diff: bool,
    backup: bool,
    diff_context: int,
) -> FileResult | None:
    if not cache.enabled:
        return None
    t0 = time.perf_counter()
    try:
        st = path.stat()
    except OSError:
        return None
    abs_path = str(path.resolve())
    hit = cache.lookup_stat(abs_path, st.st_size, st.st_mtime_ns, options_sig)
    raw: bytes | None = None
    content_hash = ""
    if hit is not None:
        content_hash, entry = hit
    else:
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        content_hash = fast_hash(raw)
        entry = cache.get(cache.make_cache_key(content_hash, options_sig))
        if entry is None:
            return None

    status = entry["status"]
    res: FileResult = {
        "file": str(path),
        "status": status,
        "edits": list(entry["edits"]),
        "imports": list(entry["imports"]),
        "error": entry["error"],
        "cached": True,
    }
    if status == "changed" and entry["new_text"] is not None:
        new_text = str(entry["new_text"])
        encoding = str(entry["encoding"] or "utf-8")
        if want_diff:
            try:
                old_bytes = path.read_bytes() if raw is None else raw
                old_parsed = cst.parse_module(old_bytes)
                diff = unified_diff(old_parsed.code, new_text, path, context=diff_context)
                added, removed = diff_stats(diff)
                res["diff"] = diff
                res["added"] = added
                res["removed"] = removed
            except (OSError, cst.ParserSyntaxError, UnicodeDecodeError):
                pass
        if write:
            try:
                if backup:
                    backup_path = path.with_name(f"{path.name}.bak")
                    shutil.copy2(path, backup_path)
                    res["backup"] = str(backup_path)
                new_bytes = new_text.encode(encoding)
                _atomic_write_bytes(path, new_bytes)
                new_st = path.stat()
                cache.put(
                    abs_path=abs_path,
                    size=new_st.st_size,
                    mtime_ns=new_st.st_mtime_ns,
                    content_hash=fast_hash(new_bytes),
                    options_sig=options_sig,
                    status="no-change",
                    edits=[],
                    imports=[],
                    error="",
                    new_text=None,
                    encoding=encoding,
                )
            except OSError as e:
                res["status"] = "io-error"
                res["error"] = f"failed writing cached output: {e}"
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return res


def _record_cache_entry(
    path: Path,
    res: FileResult,
    cache_meta: dict[str, object] | None,
    cache: AnnotCache,
    options_sig: str,
    *,
    write: bool,
) -> None:
    if not cache.enabled or cache_meta is None:
        return
    if res["status"] not in ("changed", "no-change"):
        return
    encoding = str(cache_meta.get("encoding") or "utf-8")
    new_text = cast("str | None", cache_meta.get("new_text"))
    cache.put(
        abs_path=str(cache_meta["abs_path"]),
        size=int(cast("int", cache_meta["size"])),
        mtime_ns=int(cast("int", cache_meta["mtime_ns"])),
        content_hash=str(cache_meta["content_hash"]),
        options_sig=options_sig,
        status=res["status"],
        edits=res["edits"],
        imports=res["imports"],
        error=res["error"],
        new_text=new_text,
        encoding=encoding,
    )
    if write and res["status"] == "changed" and cache_meta.get("post_write_hash"):
        try:
            new_st = path.stat()
            cache.put(
                abs_path=str(cache_meta["abs_path"]),
                size=new_st.st_size,
                mtime_ns=new_st.st_mtime_ns,
                content_hash=str(cache_meta["post_write_hash"]),
                options_sig=options_sig,
                status="no-change",
                edits=[],
                imports=[],
                error="",
                new_text=None,
                encoding=encoding,
            )
        except OSError:
            pass


def report_failure(result: FileResult) -> None:
    if result["status"] in ERROR_STATUSES:
        name = Path(result["file"]).name
        sys.stderr.write(f"!! {name}: {result['status']}: {result['error']}\n")


def summarize(results: Sequence[FileResult]) -> tuple[int, int, int]:
    changed = sum(1 for r in results if r["status"] == "changed")
    edits = sum(len(r["edits"]) for r in results)
    failed = sum(1 for r in results if r["status"] in ERROR_STATUSES)
    return changed, edits, failed


def _is_excluded(path: Path, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    posix = path.as_posix()
    name = path.name
    parts = path.parts
    return any(
        fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(posix, pat) or any(fnmatch.fnmatch(part, pat) for part in parts)
        for pat in patterns
    )


def _matches_includes(path: Path, includes: Sequence[str]) -> bool:
    if not includes:
        return True
    posix = path.as_posix()
    name = path.name
    return any(fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(posix, pat) for pat in includes)


def _walk_python_files(
    root: Path,
    excludes: Sequence[str],
    includes: Sequence[str],
    *,
    use_default_excludes: bool,
    max_file_bytes: int,
) -> list[Path]:
    """Fast recursive os.scandir traversal optimized for Termux/Android storage."""
    collected: list[Path] = []
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as e:
            log.warning("Skipping unreadable directory {}: {}", current, e)
            continue
        subdirs: list[Path] = []
        for entry in entries:
            name = entry.name
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if use_default_excludes and name in DEFAULT_EXCLUDES:
                    continue
                sub = current / name
                if not _is_excluded(sub, excludes):
                    subdirs.append(sub)
                continue
            if not name.endswith(".py"):
                continue
            candidate = current / name
            if _is_excluded(candidate, excludes) or not _matches_includes(candidate, includes):
                continue
            if max_file_bytes > 0:
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                    if size > max_file_bytes:
                        log.debug("Skipping {} ({} KB > max-file-size)", candidate, size // 1024)
                        continue
                except OSError:
                    continue
            collected.append(candidate)
        for sub in reversed(subdirs):
            stack.append(sub)
    return collected


def expand_paths(
    paths: Sequence[str],
    limit: int = 0,
    excludes: Sequence[str] = (),
    includes: Sequence[str] = (),
    *,
    use_default_excludes: bool = True,
    max_file_kb: int = DEFAULT_MAX_FILE_KB,
) -> list[Path]:
    targets = paths or ["."]
    files: list[Path] = []
    seen: set[Path] = set()
    max_file_bytes = max(0, max_file_kb) * 1024
    for raw in targets:
        path = Path(raw)
        if path.is_dir():
            candidates = _walk_python_files(
                path,
                excludes,
                includes,
                use_default_excludes=use_default_excludes,
                max_file_bytes=max_file_bytes,
            )
        elif path.is_file():
            if _is_excluded(path, excludes) or not _matches_includes(path, includes):
                candidates = []
            elif max_file_bytes > 0 and path.stat().st_size > max_file_bytes:
                log.debug("Skipping {} (> max-file-size)", path)
                candidates = []
            else:
                candidates = [path]
        else:
            log.warning("Target path not found or skipped: {}", raw)
            candidates = []
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(candidate)
    if limit > 0:
        files = files[:limit]
    return files


def resolve_workers(jobs: int, file_count: int) -> int:
    if jobs <= 0:
        cpu = os.cpu_count() or 1
        jobs = min(DEFAULT_JOBS, cpu)
    return max(1, min(jobs, file_count or 1))


def _log_file_result(idx: int, total: int, res: FileResult) -> None:
    status = res["status"]
    src = "cache" if res.get("cached") else f"{res.get('elapsed_ms', 0.0):.1f}ms"
    if status == "changed":
        edits_cnt = len(res["edits"])
        imps = f" | imports: {', '.join(res['imports'])}" if res["imports"] else ""
        log.success("[{}/{}] CHANGED {} ({} edits, {}){}", idx, total, res["file"], edits_cnt, src, imps)
        for ed in res["edits"]:
            log.debug("  edit -> {}", ed)
    elif status == "no-change":
        log.debug("[{}/{}] OK {} (no changes, {})", idx, total, res["file"], src)
    else:
        log.error("[{}/{}] {} {}: {}", idx, total, status.upper(), res["file"], res["error"])


def run_batch(
    files: Sequence[Path],
    *,
    write: bool,
    jobs: int,
    passes: int,
    want_diff: bool,
    backup: bool,
    style: str,
    add_future: bool,
    fail_fast: bool,
    use_progress: bool,
    verbose: bool,
    backend: str,
    diff_context: int,
    cache: AnnotCache,
    options_sig: str,
    progress_store: JobProgressStore,
    prior_results: list[FileResult],
    total_job_files: int,
    job_options: dict[str, object],
) -> tuple[list[FileResult], bool]:
    """Execute annotation with cache lookup, live verbose logging, and Ctrl+C progress saving."""
    results: list[FileResult] = list(prior_results)
    completed_set = {r["file"] for r in results}
    pending = [f for f in files if str(f) not in completed_set]

    interrupted = False
    progress = _create_progress() if (use_progress and HAVE_RICH) else None
    task_id = None
    if progress is not None:
        progress.start()
        task_id = progress.add_task("annotating", total=total_job_files, completed=len(results))

    def _checkpoint(is_interrupted: bool) -> None:
        done_names = {r["file"] for r in results}
        rem = [str(f) for f in files if str(f) not in done_names]
        progress_store.save(
            results=results,
            total_files=total_job_files,
            pending_files=rem,
            options=job_options,
            interrupted=is_interrupted,
        )

    def _on_result(file_path: Path, res: FileResult, cache_meta: dict[str, object] | None) -> bool:
        if not res.get("cached"):
            _record_cache_entry(file_path, res, cache_meta, cache, options_sig, write=write)
        results.append(res)
        if verbose:
            _log_file_result(len(results), total_job_files, res)
        report_failure(res)
        if progress is not None and task_id is not None:
            progress.update(task_id, advance=1, description=f"annotating {file_path.name}")
        if len(results) % 25 == 0:
            _checkpoint(False)
        return bool(fail_fast and res["status"] in ERROR_STATUSES)

    try:
        miss_files: list[Path] = []
        for idx, file_path in enumerate(pending, start=len(results) + 1):
            if verbose:
                log.info("[{}/{}] Processing: {}", idx, total_job_files, file_path)
            cached_res = _try_cache_hit(
                file_path,
                cache,
                options_sig,
                write=write,
                want_diff=want_diff,
                backup=backup,
                diff_context=diff_context,
            )
            if cached_res is not None:
                cache.hits += 1
                if _on_result(file_path, cached_res, None):
                    return results, False
            else:
                cache.misses += 1
                miss_files.append(file_path)

        effective_backend = resolve_backend(backend, jobs, len(miss_files))
        if verbose and miss_files:
            log.debug(
                "Dispatching {} uncached file(s) using '{}' backend (workers={})",
                len(miss_files),
                effective_backend,
                1 if effective_backend == "serial" else jobs,
            )

        if effective_backend == "serial":
            for file_path in miss_files:
                if verbose:
                    log.debug("Parsing & inferring: {}", file_path)
                res, meta = process_file(
                    file_path,
                    write,
                    passes,
                    want_diff,
                    backup=backup,
                    style=style,
                    add_future=add_future,
                    diff_context=diff_context,
                )
                if _on_result(file_path, res, meta):
                    break
        else:
            pool_cls = ProcessPoolExecutor if effective_backend == "process" else ThreadPoolExecutor
            pool_kwargs: dict[str, object] = {"max_workers": jobs}
            if pool_cls is ProcessPoolExecutor:
                pool_kwargs["initializer"] = _worker_init
            pool = pool_cls(**pool_kwargs)  # type: ignore[arg-type]
            futures: dict[concurrent.futures.Future, Path] = {}
            try:
                for f in miss_files:
                    if verbose:
                        log.debug("Queued worker task: {}", f)
                    fut = pool.submit(
                        _worker_task,
                        (str(f), write, passes, want_diff, backup, style, add_future, diff_context),
                    )
                    futures[fut] = f
                for fut in as_completed(futures):
                    fpath = futures[fut]
                    res, meta = fut.result()
                    if _on_result(fpath, res, meta):
                        for pending_fut in futures:
                            pending_fut.cancel()
                        break
            except KeyboardInterrupt:
                interrupted = True
                for pending_fut in futures:
                    pending_fut.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            else:
                pool.shutdown(wait=True)
    except KeyboardInterrupt:
        interrupted = True
        _checkpoint(True)
        done = len(results)
        rem = max(0, total_job_files - done)
        msg = (
            f"\nInterrupted (Ctrl+C). Saved progress: {done}/{total_job_files} completed, "
            f"{rem} remaining -> {progress_store.state_file}\n"
            f"Run again with --resume to continue."
        )
        if verbose:
            log.warning(msg.strip())
        else:
            sys.stderr.write(msg + "\n")
    finally:
        if progress is not None:
            progress.stop()
        if not interrupted:
            progress_store.clear()

    return results, interrupted


def build_parser() -> argparse.ArgumentParser:
    desc = __doc__.splitlines()[0] if __doc__ else "annotate python files using LibCST"
    ap = argparse.ArgumentParser(description=desc)
    ap.add_argument(
        "files",
        nargs="*",
        help=".py files or directories to annotate (default: recurse '.' in place)",
    )
    ap.add_argument(
        "-w",
        "--write",
        action="store_true",
        help="write changes in place (default unless --dry-run or --check is set)",
    )
    ap.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="run inference without writing any files to disk",
    )
    ap.add_argument(
        "--check",
        action="store_true",
        help="check if files would change without writing; exit 1 if needed",
    )
    ap.add_argument(
        "--backup",
        action="store_true",
        help="write a .bak backup copy before overwriting a modified file",
    )
    ap.add_argument(
        "--diff",
        action="store_true",
        help="print a colored unified diff of annotation changes",
    )
    ap.add_argument(
        "--diff-context",
        type=int,
        default=3,
        help="number of context lines in unified diff (default: 3)",
    )
    ap.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="colorize --diff and log output (default: auto)",
    )
    ap.add_argument(
        "--style",
        choices=("auto", "pep604", "optional"),
        default="auto",
        help="override union-with-None style (default: auto-detect per file)",
    )
    ap.add_argument(
        "--no-future",
        action="store_true",
        help="do not insert 'from __future__ import annotations' for PEP 604 unions",
    )
    ap.add_argument(
        "--include",
        action="append",
        default=[],
        help="only process files matching glob pattern (repeatable)",
    )
    ap.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="glob pattern or directory name to exclude (repeatable)",
    )
    ap.add_argument(
        "--no-default-excludes",
        action="store_true",
        help="do not skip standard ignored directories (.git, .venv, __pycache__, ...)",
    )
    ap.add_argument(
        "--max-file-size",
        type=int,
        default=DEFAULT_MAX_FILE_KB,
        help=f"skip files larger than N KB (0 disables, default: {DEFAULT_MAX_FILE_KB})",
    )
    ap.add_argument(
        "--json",
        default="",
        help="write JSON report to path (or '-' for stdout)",
    )
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="process only the first N discovered files",
    )
    ap.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=DEFAULT_JOBS,
        help="parallel workers (0 for auto, default: 4)",
    )
    ap.add_argument(
        "--backend",
        choices=("auto", "process", "thread", "serial"),
        default="auto",
        help="parallel execution backend (auto handles Termux /dev/shm safely)",
    )
    ap.add_argument(
        "-p",
        "--progress",
        action="store_true",
        help="show a rich progress bar",
    )
    ap.add_argument(
        "--passes",
        type=int,
        default=DEFAULT_PASSES,
        help="max inference passes per file (default: 6)",
    )
    ap.add_argument(
        "--fail-fast",
        action="store_true",
        help="stop processing on the first file error",
    )
    ap.add_argument(
        "--cache-dir",
        type=Path,
        default=default_cache_dir(),
        help="cache & job state directory (default: ~/.cache/annot)",
    )
    ap.add_argument(
        "--no-cache",
        action="store_true",
        help="disable reading from and writing to the inference cache",
    )
    ap.add_argument(
        "--clear-cache",
        action="store_true",
        help="clear stored cache before running",
    )
    ap.add_argument(
        "--resume",
        "--continue",
        dest="resume",
        action="store_true",
        help="resume an interrupted job saved in the cache directory",
    )
    ap.add_argument(
        "--fresh",
        action="store_true",
        help="discard any previous incomplete job state and start fresh",
    )
    ap.add_argument(
        "--log-file",
        default="",
        help="write loguru debug logs to a file",
    )
    ap.add_argument(
        "--stats",
        action="store_true",
        help="print timing and cache performance summary",
    )
    ap.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="enable detailed loguru logging for files being processed and internal steps",
    )
    ap.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="suppress non-error summary output",
    )
    return ap


def _emit_verbose_summary(results: Sequence[FileResult]) -> None:
    for res in results:
        status = res["status"]
        file_str = res["file"]
        tag = " [cached]" if res.get("cached") else ""
        if status == "changed":
            count = len(res["edits"])
            extra = f" (+imports: {', '.join(res['imports'])})" if res["imports"] else ""
            log.info("summary changed: {} ({} edits){}{}", file_str, count, extra, tag)
        elif status == "no-change":
            log.debug("summary ok: {}{}", file_str, tag)


def main(argv: Sequence[str] | None = None) -> int:
    t_start = time.perf_counter()
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.write and (args.dry_run or args.check):
        ap.error("--write cannot be combined with --dry-run or --check")
    if args.resume and args.fresh:
        ap.error("--resume cannot be combined with --fresh")

    setup_logging(verbose=args.verbose, quiet=args.quiet, log_file=args.log_file, color=args.color)

    write = not args.dry_run and not args.check
    backup = bool(args.backup and write)
    add_future = not args.no_future
    cache_dir = args.cache_dir.expanduser()
    passes = max(1, args.passes)
    want_diff = bool(args.diff)

    if args.verbose:
        log.info(
            "Starting annot | termux={} | cache_dir={} | style={} | passes={}",
            is_termux_env(),
            cache_dir,
            args.style,
            passes,
        )

    cache = AnnotCache(cache_dir, enabled=not args.no_cache)
    if args.clear_cache:
        if args.verbose:
            log.info("Clearing cache at {}", cache_dir)
        cache.clear()

    files = expand_paths(
        args.files,
        args.limit,
        args.exclude,
        args.include,
        use_default_excludes=not args.no_default_excludes,
        max_file_kb=args.max_file_size,
    )
    options_sig = AnnotCache.make_options_sig(passes, args.style, add_future)
    job_id = compute_job_id(files, f"{options_sig}:w{int(write)}:d{int(want_diff)}")
    progress_store = JobProgressStore(cache_dir, job_id)

    prior_results: list[FileResult] = []
    if args.fresh:
        progress_store.clear()
    elif args.resume:
        saved = progress_store.load()
        if saved is None and not args.files:
            saved = JobProgressStore.load_latest(cache_dir)
            if saved is not None:
                job_id = saved.get("job_id", job_id)
                progress_store = JobProgressStore(cache_dir, job_id)
                files = [Path(p) for p in saved.get("completed_files", []) + saved.get("pending_files", [])]
        if saved is not None:
            prior_results = cast("list[FileResult]", saved.get("results", []))
            if args.verbose:
                log.info(
                    "Resuming job {} ({} already completed, {} remaining)",
                    job_id,
                    len(prior_results),
                    len(saved.get("pending_files", [])),
                )
        elif args.verbose:
            log.info("No saved progress found for job {}; starting fresh", job_id)

    jobs = 1 if args.fail_fast else resolve_workers(args.jobs, len(files))
    if args.verbose:
        log.info("Discovered {} Python file(s); worker limit={}", len(files), jobs)

    job_options: dict[str, object] = {
        "style": args.style,
        "passes": passes,
        "write": write,
        "add_future": add_future,
    }

    try:
        results, interrupted = run_batch(
            files,
            write=write,
            jobs=jobs,
            passes=passes,
            want_diff=want_diff,
            backup=backup,
            style=args.style,
            add_future=add_future,
            fail_fast=args.fail_fast,
            use_progress=args.progress,
            verbose=args.verbose,
            backend=args.backend,
            diff_context=max(0, args.diff_context),
            cache=cache,
            options_sig=options_sig,
            progress_store=progress_store,
            prior_results=prior_results,
            total_job_files=len(files),
            job_options=job_options,
        )
    finally:
        cache.close()

    results.sort(key=lambda r: r["file"])
    if want_diff:
        emit_diffs(results, args.color, to_stderr=(args.json == "-"))
    if args.verbose and not args.quiet and args.json != "-":
        _emit_verbose_summary(results)
    if args.json == "-":
        sys.stdout.write(json.dumps(results, indent=1) + "\n")
    elif args.json:
        Path(args.json).write_text(json.dumps(results, indent=1), encoding="utf-8")

    changed, edits, failed = summarize(results)
    elapsed = time.perf_counter() - t_start
    if not args.quiet and args.json != "-":
        added = sum(r.get("added", 0) for r in results)
        removed = sum(r.get("removed", 0) for r in results)
        tally = f", +{added}/-{removed}" if want_diff else ""
        mode = " [check]" if args.check else (" [dry-run]" if args.dry_run else "")
        cache_info = f", cache {cache.hits}h/{cache.misses}m" if cache.enabled else ""
        print(
            f"processed {len(results)} files, changed {changed}, edits {edits}, "
            f"failed {failed}{tally}{cache_info}{mode}"
        )
        if args.stats or args.verbose:
            rate = len(results) / elapsed if elapsed > 0 else 0.0
            print(f"elapsed {elapsed:.2f}s ({rate:.1f} files/s)")
    if interrupted:
        return 130
    if failed or (args.check and changed > 0):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
