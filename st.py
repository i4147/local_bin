#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fnmatch
from fnmatch import translate
import io
import json
import keyword
import os
from pathlib import Path
import re
import sys
import tokenize
from typing import TYPE_CHECKING, Any
import warnings
import zlib


if TYPE_CHECKING:
    from collections.abc import Iterator


def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
    """Yield existing paths below *root* matching the glob *pattern*.

    Drop-in replacement for ``Path.glob()``/``Path.rglob()`` with the same
    pattern semantics (``*``, ``?``, ``[...]`` and whole-component ``**``
    wildcards; dotfiles are matched; ``**`` does not descend into symlinked
    directories), but the tree is walked with ``os.scandir()`` so entries
    are classified from directory data without extra stat() calls.
    ``_scandir_glob(root, pat)`` mirrors ``root.glob(pat)`` and
    ``_scandir_glob(root, pat, recursive=True)`` mirrors ``root.rglob(pat)``.
    """
    if pattern.startswith("/"):
        msg = "Non-relative patterns are unsupported"
        raise NotImplementedError(msg)
    parts = [part for part in pattern.split("/") if part and part != "."]
    if pattern and pattern.endswith("/"):
        parts.append("")
    if recursive:
        parts.insert(0, "**")
    elif not pattern:
        msg = f"Unacceptable pattern: {pattern!r}"
        raise ValueError(msg)
    for part in parts:
        if part not in ("", "**") and "**" in part:
            msg = "Invalid pattern: '**' can only be an entire path component"
            raise ValueError(msg)
    matchers = {part: re.compile(translate(part)).match for part in set(parts) if part not in ("", "**", "..")}

    def iter_dirs(directory: Path) -> Iterator[Path]:
        # Directories at and below *directory*, in the order Path.glob()
        # visits them for a '**' component: *directory* itself, then each
        # directory's children as the tree is walked depth-first.
        yield directory
        pending = [directory]
        while pending:
            current = pending.pop()
            try:
                with os.scandir(current) as entries:
                    children = []
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                children.append(entry.name)
                        except OSError:
                            pass
            except OSError:
                continue
            for name in children:
                yield current / name
            pending.extend(current / name for name in reversed(children))

    def select(directory: Path, remaining: list[str]) -> Iterator[Path]:
        if not remaining or not remaining[0]:
            yield directory
            return
        part, rest = remaining[0], remaining[1:]
        if part == "**":
            if "**" in rest:
                seen: set[Path] = set()
                for start in iter_dirs(directory):
                    for path in select(start, rest):
                        if path not in seen:
                            seen.add(path)
                            yield path
            else:
                for start in iter_dirs(directory):
                    yield from select(start, rest)
        elif part == "..":
            yield from select(directory / "..", rest)
        else:
            match = matchers[part]
            try:
                # Snapshot so the scandir handle is closed before recursing.
                with os.scandir(directory) as entries:
                    collected = list(entries)
            except OSError:
                return
            for entry in collected:
                if rest:
                    try:
                        if not entry.is_dir():
                            continue
                    except OSError:
                        continue
                if match(entry.name):
                    yield from select(directory / entry.name, rest)

    if not root.is_dir():
        return
    yield from select(root, parts)


__version__: str = "0.1.0"

__all__: list[str] = ["BuildError", "__version__", "main", "tape"]

VFS_PREFIX: str = "/st_vfs"


class BuildError(Exception):
    pass


def _pattern_variants(pattern: str) -> list[list[str]]:
    pattern = pattern.strip()
    if not pattern:
        msg = "empty pattern"
        raise BuildError(msg)
    variants: list[list[str]] = []
    if "/" in pattern:
        variants.append([s for s in pattern.split("/") if s not in ("", ".")])
    else:
        variants.append([pattern])
        dotted = [s for s in pattern.split(".") if s not in ("", ".")]
        if len(dotted) > 1:
            variants.append(dotted)
    return [v for v in variants if v]


def _full_match(pat: list[str], segs: list[str]) -> bool:
    if not pat:
        return not segs
    if pat[0] == "**":
        return any(_full_match(pat[1:], segs[i:]) for i in range(len(segs) + 1))
    if not segs:
        return False
    return fnmatch.fnmatchcase(segs[0], pat[0]) and _full_match(pat[1:], segs[1:])


def _matches(pattern: str, segments: list[str]) -> bool:
    n = len(segments)
    for pat in _pattern_variants(pattern):
        for i in range(n):
            for j in range(i + 1, n + 1):
                if _full_match(pat, segments[i:j]):
                    return True
    return False


def _any_match(patterns: tuple[str, ...], segments: list[str]) -> bool:
    return any(_matches(p, segments) for p in patterns)


_DENIED_DIR_PATTERNS: tuple[str, ...] = (
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    "*.egg-info",
    "*.dist-info",
    "node_modules",
    ".venv",
    "venv",
)

_DENIED_FILE_PATTERNS: tuple[str, ...] = ("*.pyc", "*.pyo", "*.so", "*.pyd", "*.pth", "*.egg", ".DS_Store", "Thumbs.db")

_NATIVE_SUFFIXES: tuple[str, str] = (".so", ".pyd")


def _denied(parts: tuple[str, ...]) -> bool:
    for seg in parts:
        if seg.startswith("."):
            return True
        if any(fnmatch.fnmatchcase(seg, pat) for pat in _DENIED_DIR_PATTERNS):
            return True
    if parts:
        last = parts[-1]
        return any(fnmatch.fnmatchcase(last, pat) for pat in _DENIED_FILE_PATTERNS)
    return False


def _read_source(path: Path) -> str:
    raw = path.read_bytes()
    encoding = "utf-8"
    try:
        with io.BytesIO(raw) as bio:
            try:
                encoding, _ = tokenize.detect_encoding(bio.readline)
            except SyntaxError as exc:
                msg = f"{path}: cannot detect encoding ({exc})"
                raise BuildError(msg) from exc
        return raw.decode(encoding)
    except UnicodeDecodeError as exc:
        msg = f"{path}: cannot decode as {encoding!r} ({exc})"
        raise BuildError(msg) from exc
    except OSError as exc:
        msg = f"{path}: cannot read file ({exc})"
        raise BuildError(msg) from exc


@dataclass
class _Target:
    kind: str
    name: str
    path: Path
    namespace: bool


def _validate_top_name(name: str) -> None:
    if not name.isidentifier() or keyword.iskeyword(name):
        msg = (
            f"{name!r} is not a valid Python module name "
            f"(identifiers only; rename the package/module or point st "
            f"at a correctly named directory)"
        )
        raise BuildError(msg)


def _resolve(target: Any, search_paths: tuple[Path, ...]) -> _Target:
    raw = os.fspath(target) if isinstance(target, (str, os.PathLike)) else target
    if not isinstance(raw, str):
        msg = f"target must be a path or module name, got {type(target).__name__}"
        raise BuildError(msg)

    p = Path(raw).expanduser()

    if p.is_dir():
        _validate_top_name(p.name)
        if not any(_scandir_glob(p, "*.py", recursive=True)):
            msg = (
                f"directory {p} contains no .py files; st only builds "
                f"pure-Python packages (C extensions are not embedded)"
            )
            raise BuildError(msg)
        return _Target("package", p.name, p, namespace=not (p / "__init__.py").is_file())

    if p.is_file():
        if p.suffix != ".py":
            msg = f"{p}: only .py files can be taped (suffix {p.suffix!r})"
            raise BuildError(msg)
        if p.name == "__init__.py":
            msg = f"{p}: point st at the package directory, not its __init__.py"
            raise BuildError(msg)
        _validate_top_name(p.stem)
        return _Target("module", p.stem, p, namespace=False)

    name = raw
    if "." in name:
        msg = (
            f"dotted names are not supported: {raw!r} "
            f"(tape the top-level package; submodules resolve automatically; "
            f"if you meant a file path, check that it exists)"
        )
        raise BuildError(msg)
    if not name.isidentifier() or keyword.iskeyword(name):
        msg = f"target {raw!r} is neither an existing path nor a valid Python module name"
        raise BuildError(msg)
    bases: list[Path] = [Path(sp).expanduser() for sp in search_paths]
    bases += [Path(sp) for sp in sys.path]
    for base in bases:
        pkg_dir = base / name
        if (pkg_dir / "__init__.py").is_file():
            return _Target("package", name, pkg_dir.resolve(), namespace=False)
        mod_file = base / f"{name}.py"
        if mod_file.is_file():
            return _Target("module", name, mod_file.resolve(), namespace=False)
        if pkg_dir.is_dir() and any(_scandir_glob(pkg_dir, "*.py", recursive=True)):
            return _Target("package", name, pkg_dir.resolve(), namespace=True)
    msg = f"could not find module or package named {name!r} (searched --search-path entries and sys.path)"
    raise BuildError(msg)


_SYNTH_INIT: str = "# synthesized by st: namespace package without __init__.py\n"


@dataclass
class _Bundle:
    top: str
    kind: str
    root: Path
    namespace: bool
    modules: dict[str, str] = field(default_factory=dict)
    packages: set[str] = field(default_factory=set)
    data: dict[str, bytes] = field(default_factory=dict)
    synthesized: list[str] = field(default_factory=list)
    skipped_native: list[str] = field(default_factory=list)


def _check_module_name(name: str, origin: Path) -> None:
    for seg in name.split("."):
        if not seg.isidentifier() or keyword.iskeyword(seg):
            msg = (
                f"{origin.name!r} does not form a valid importable module name "
                f"({name!r}): segment {seg!r} is not a valid identifier"
            )
            raise BuildError(msg)


def _collect_package(target: _Target, include_data: tuple[str, ...] | None, exclude: tuple[str, ...]) -> _Bundle:
    root, top = target.path, target.name
    bundle = _Bundle(top=top, kind="package", root=root, namespace=target.namespace)

    dirs_with_py: set[Path] = set()

    for path in sorted(_scandir_glob(root, "*", recursive=True)):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        parts = rel.parts
        if _denied(parts):
            if path.suffix in _NATIVE_SUFFIXES:
                bundle.skipped_native.append(str(rel))
            continue

        if path.suffix == ".py":
            stem = path.stem
            pkg_parts = parts[:-1]
            name = ".".join((top, *pkg_parts, stem))
            if stem == "__init__":
                name = ".".join((top, *pkg_parts))
            _check_module_name(name, path)
            segments = name.split(".")
            if _any_match(exclude, segments):
                continue
            bundle.modules[name] = _read_source(path)
            if stem == "__init__":
                bundle.packages.add(name)
            d = path.parent
            while True:
                dirs_with_py.add(d)
                if d == root:
                    break
                d = d.parent
        elif include_data is None or _any_match(include_data, list(parts)):
            if not _any_match(exclude, list(parts)):
                bundle.data["/".join((top, *parts))] = path.read_bytes()

    for d in sorted(dirs_with_py, key=lambda x: len(x.parts)):
        rel = d.relative_to(root).parts
        name = ".".join((top, *rel)) if rel else top
        if name not in bundle.modules:
            bundle.modules[name] = _SYNTH_INIT
            bundle.synthesized.append(name)
        bundle.packages.add(name)

    if not bundle.modules:
        msg = f"no modules collected from {root} (everything excluded?)"
        raise BuildError(msg)
    return bundle


def _collect_module(target: _Target, include_data: tuple[str, ...] | None, exclude: tuple[str, ...]) -> _Bundle:
    bundle = _Bundle(top=target.name, kind="module", root=target.path.parent, namespace=False)
    if _any_match(exclude, [target.name]):
        msg = f"the only module {target.name!r} is excluded by pattern"
        raise BuildError(msg)
    bundle.modules[target.name] = _read_source(target.path)

    if include_data:
        for path in sorted(target.path.parent.iterdir()):
            if not path.is_file():
                continue
            parts = (path.name,)
            if _denied(parts):
                continue
            if path.name == target.path.name:
                continue
            if _any_match(include_data, list(parts)) and not _any_match(exclude, list(parts)):
                bundle.data[path.name] = path.read_bytes()
    return bundle


def _collect(
    target: Any, include_data: tuple[str, ...] | None, exclude: tuple[str, ...], search_paths: tuple[Path, ...]
) -> _Bundle:
    resolved = _resolve(target, search_paths)
    bundle = (
        _collect_module(resolved, include_data, exclude)
        if resolved.kind == "module"
        else _collect_package(resolved, include_data, exclude)
    )
    if resolved.namespace or bundle.synthesized:
        names = ", ".join(bundle.synthesized) or bundle.top
        warnings.warn(
            f"namespace package support: synthesized an empty __init__ for: {names} "
            f"(PEP 420 namespace packages are converted to regular packages in bundles)",
            UserWarning,
            stacklevel=3,
        )
    if bundle.skipped_native:
        names = ", ".join(bundle.skipped_native)
        warnings.warn(
            f"skipped native extension artifact(s) {names}: st builds "
            f"pure-Python bundles only (C extensions are not embedded)",
            UserWarning,
            stacklevel=3,
        )
    if bundle.top in sys.stdlib_module_names:
        warnings.warn(
            f"package name {bundle.top!r} shadows a standard-library module: inside "
            f"the generated bundle the embedded copy takes precedence over the "
            f"standard library for the whole process",
            UserWarning,
            stacklevel=3,
        )
    return bundle


def _b64_literal(data: bytes, width: int = 88) -> str:
    text = base64.b64encode(data).decode("ascii")
    if not text:
        return "''"
    chunks = [text[i : i + width] for i in range(0, len(text), width)]
    if len(chunks) == 1:
        return repr(chunks[0])
    body = "\n        ".join(repr(chunk) for chunk in chunks)
    return "(\n        %s\n    )" % body


def _emit_mapping(mapping: dict[str, bytes]) -> str:
    if not mapping:
        return "{}"
    lines = ["{"]
    for key in sorted(mapping):
        lines.append("    %r: %s," % (key, _b64_literal(mapping[key])))
    lines.append("}")
    return "\n".join(lines)


def _human(n: int) -> str:
    value = float(n)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024 or unit == "MiB":
            return ("%.1f %s" if unit != "B" else "%d %s") % (value, unit)
        value /= 1024
    return "%d B" % n


def _banner(bundle: _Bundle, entry: str | None, compress: bool, header_lines: list[str]) -> str:
    src_bytes = sum(len(s.encode("utf-8")) for s in bundle.modules.values())
    data_bytes = sum(len(v) for v in bundle.data.values())
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    if entry and ":" in entry:
        entry_txt = "%s   (python <file> [args...] calls %s)" % (entry, entry)
    elif entry:
        entry_txt = "%s   (python <file> [args...] runs %s as __main__)" % (entry, entry)
    else:
        entry_txt = "none  (import-only bundle: no __main__ was found)"
    lines = [
        "=" * 74,
        "st bundle  |  generated by st v%s" % __version__,
        "-" * 74,
        "source package : %s  (%s)" % (bundle.top, bundle.root),
        "modules        : %d embedded (%d package(s), %d synthesized)"
        % (len(bundle.modules), len(bundle.packages), len(bundle.synthesized)),
        "data files     : %d embedded (%s)" % (len(bundle.data), _human(data_bytes) if bundle.data else "none"),
        "entry point    : %s" % entry_txt,
        "source size    : %s%s" % (_human(src_bytes), "  (payload zlib-compressed)" if compress else ""),
        "generated      : %s" % generated,
        "-" * 74,
        "Self-contained: requires only the Python 3.12+ standard library.",
        "Import this file as a module to use the embedded package, or run it",
        "directly to execute the entry point.  Embedded data files are served",
        "from the virtual directory %s via importlib.resources / pkgutil." % VFS_PREFIX,
        "=" * 74,
    ]
    if header_lines:
        lines.append("")
        lines.extend(header_lines)
    return "\n".join("# " + ln for ln in lines)


_RUNTIME_TEMPLATE: str = r'''# ---------------------------------------------------------------------------
# st runtime shim (standard library only, zero dependencies)
# ---------------------------------------------------------------------------
import base64 as _st_b64
import importlib as _st_importlib
import importlib.abc as _st_abc
import importlib.machinery as _st_mach
import importlib.resources.abc as _st_res_abc
import io as _st_io
import sys as _st_sys
import warnings as _st_warnings

_ST_VERSION = "@@VERSION@@"
_ST_GENERATED = "@@GENERATED@@"
_ST_VFS = "@@VFS@@"
_ST_ENTRY = @@ENTRY@@

_ST_MODULES = @@MODULES@@
_ST_PACKAGES = frozenset(@@PACKAGES@@)
_ST_DATA = @@DATA@@
_ST_TOPS = frozenset(@@TOPS@@)
_ST_BLOB = @@BLOB@@

if _ST_BLOB is not None:
    import json as _st_json
    import zlib as _st_zlib
    _payload = _st_json.loads(_st_zlib.decompress(_st_b64.b64decode(_ST_BLOB)))
    _ST_MODULES = _payload["m"]
    _ST_PACKAGES = frozenset(_payload["p"])
    _ST_DATA = _payload["d"]
    del _payload

_st_source_cache = {}
_st_tree_root = None


def _st_decode(text):
    """Decode a base64 string into text (UTF-8)."""
    return _st_b64.b64decode(text).decode("utf-8")


def _st_source(name):
    """Return the embedded source of module *name*."""
    src = _st_source_cache.get(name)
    if src is None:
        try:
            src = _st_decode(_ST_MODULES[name])
        except KeyError:
            raise ImportError(
                "module %r is not embedded in this bundle" % (name,), name=name
            ) from None
        _st_source_cache[name] = src
    return src


def _st_is_package(name):
    return name in _ST_PACKAGES


def _st_vpath(name):
    """Virtual filesystem path for embedded module *name*."""
    if _st_is_package(name):
        return _ST_VFS + "/" + name.replace(".", "/") + "/__init__.py"
    parent, _, leaf = name.rpartition(".")
    prefix = parent.replace(".", "/") + "/" if parent else ""
    return _ST_VFS + "/" + prefix + leaf + ".py"


def _st_dpath(name):
    """Virtual filesystem directory for embedded package *name*."""
    return _ST_VFS + "/" + name.replace(".", "/")


def _st_lookup_data(path):
    """Return embedded data bytes for a virtual path (loader.get_data)."""
    key = str(path)
    prefix = _ST_VFS + "/"
    if key.startswith(prefix):
        key = key[len(prefix):]
    if key in _ST_DATA:
        return _st_b64.b64decode(_ST_DATA[key])
    raise FileNotFoundError("no embedded data file for virtual path %r" % str(path))


# --- virtual filesystem served to importlib.resources ----------------------

class _StMissing(_st_res_abc.Traversable):
    """Placeholder for a path that does not exist in the virtual fs."""

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = str(name)

    def is_dir(self):
        return False

    def is_file(self):
        return False

    def iterdir(self):
        return iter(())

    def read_bytes(self):
        raise FileNotFoundError("no embedded data file %r" % self.name)

    def read_text(self, encoding="utf-8", errors="strict"):
        raise FileNotFoundError("no embedded data file %r" % self.name)

    def open(self, mode="r", *args, **kwargs):
        raise FileNotFoundError("no embedded data file %r" % self.name)

    def __truediv__(self, child):
        return _StMissing(child)

    def joinpath(self, *parts):
        node = self
        for part in parts:
            node = node / part
        return node


class _StFile(_st_res_abc.Traversable):
    """A regular file in the virtual filesystem."""

    __slots__ = ("name", "_raw")

    def __init__(self, name, raw):
        self.name = str(name)
        self._raw = raw

    def is_dir(self):
        return False

    def is_file(self):
        return True

    def iterdir(self):
        return iter(())

    def read_bytes(self):
        return self._raw

    def read_text(self, encoding="utf-8", errors="strict"):
        return self._raw.decode(encoding, errors)

    def open(self, mode="r", *args, **kwargs):
        if mode in ("r", "rt", "tr"):
            encoding = kwargs.pop("encoding", None) or (args[0] if args else None) or "utf-8"
            errors = kwargs.pop("errors", "strict")
            return _st_io.StringIO(self.read_text(encoding, errors))
        if mode == "rb":
            return _st_io.BytesIO(self._raw)
        raise OSError("embedded data files are read-only (mode %r not supported)" % mode)

    def __truediv__(self, child):
        raise NotADirectoryError("%r is a file, not a directory" % self.name)

    def joinpath(self, *parts):
        if not parts:
            return self
        raise NotADirectoryError("%r is a file, not a directory" % self.name)


class _StDir(_st_res_abc.Traversable):
    """A directory in the virtual filesystem."""

    __slots__ = ("name", "_children")

    def __init__(self, name, children=None):
        self.name = str(name)
        self._children = {} if children is None else children

    def is_dir(self):
        return True

    def is_file(self):
        return False

    def iterdir(self):
        return iter(list(self._children.values()))

    def read_bytes(self):
        raise IsADirectoryError("%r is a directory" % self.name)

    def read_text(self, encoding="utf-8", errors="strict"):
        raise IsADirectoryError("%r is a directory" % self.name)

    def open(self, mode="r", *args, **kwargs):
        raise IsADirectoryError("%r is a directory" % self.name)

    def __truediv__(self, child):
        node = self
        for part in str(child).split("/"):
            if part in ("", "."):
                continue
            if not isinstance(node, _StDir):
                return _StMissing(child)
            node = node._children.get(part)
            if node is None:
                return _StMissing(part)
        return node

    def joinpath(self, *parts):
        node = self
        for part in parts:
            node = node / part
        return node


def _st_tree():
    """Build (once) the virtual filesystem tree from _ST_DATA."""
    global _st_tree_root
    if _st_tree_root is None:
        root = _StDir("")
        for key in sorted(_ST_DATA):
            raw = _st_b64.b64decode(_ST_DATA[key])
            segments = key.split("/")
            node = root
            for segment in segments[:-1]:
                nxt = node._children.get(segment)
                if not isinstance(nxt, _StDir):
                    nxt = _StDir(segment)
                    node._children[segment] = nxt
                node = nxt
            leaf = segments[-1]
            if not isinstance(node._children.get(leaf), _StDir):
                node._children[leaf] = _StFile(leaf, raw)
        _st_tree_root = root
    return _st_tree_root


def _st_node_at(segments):
    node = _st_tree()
    for segment in segments:
        if not isinstance(node, _StDir):
            return None
        node = node._children.get(segment)
        if node is None:
            return None
    return node


class _StResources(_st_res_abc.TraversableResources):
    """Resource reader backed by the embedded data files."""

    def __init__(self, name):
        self._name = name

    def files(self):
        # Resources "next to" a module live in its parent package directory.
        if self._name in _ST_PACKAGES:
            base = self._name
        elif "." in self._name:
            base = self._name.rpartition(".")[0]
        else:
            base = ""
        node = _st_node_at(base.split(".")) if base else _st_tree()
        if not isinstance(node, _StDir):
            node = _StDir(base)
        return node


class _StLoader(_st_abc.Loader):
    """Source loader serving embedded modules."""

    def create_module(self, spec):
        return None  # use default module creation

    def exec_module(self, module):
        exec(self.get_code(module.__name__), module.__dict__)

    def is_package(self, fullname):
        return _st_is_package(fullname)

    def get_filename(self, fullname):
        if fullname not in _ST_MODULES:
            raise ImportError(
                "module %r is not embedded in this bundle" % (fullname,), name=fullname
            )
        return _st_vpath(fullname)

    def get_source(self, fullname):
        return _st_source(fullname)

    def get_code(self, fullname):
        return compile(
            self.get_source(fullname),
            self.get_filename(fullname),
            "exec",
            dont_inherit=True,
        )

    def get_data(self, path):
        return _st_lookup_data(path)

    def get_resource_reader(self, spec_or_name):
        name = getattr(spec_or_name, "name", spec_or_name)
        if name in _ST_MODULES:
            return _StResources(name)
        return None


class _StFinder(_st_abc.MetaPathFinder):
    """Meta path finder that resolves embedded module names."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in _ST_MODULES:
            return None
        spec = _st_mach.ModuleSpec(
            fullname,
            _st_loader,
            origin=_st_vpath(fullname),
            is_package=_st_is_package(fullname),
        )
        spec.has_location = True
        if spec.submodule_search_locations is not None:
            spec.submodule_search_locations = [_st_dpath(fullname)]
        return spec

    def invalidate_caches(self):
        pass


_st_loader = _StLoader()
_st_self_module = _st_sys.modules.get(__name__)


def _st_install():
    """Install the import hook (idempotent) and drop stale real modules."""
    for finder in _st_sys.meta_path:
        if isinstance(finder, _StFinder):
            return
    _st_sys.meta_path.insert(0, _StFinder())
    stale = [
        name
        for name, module in list(_st_sys.modules.items())
        if name.split(".")[0] in _ST_TOPS and module is not _st_self_module
    ]
    if stale:
        for name in stale:
            _st_sys.modules.pop(name, None)
        preview = ", ".join(sorted(stale)[:6]) + (" ..." if len(stale) > 6 else "")
        _st_warnings.warn(
            "st: replaced %d previously imported module(s) (%s) "
            "with the embedded copies from this bundle"
            % (len(stale), preview),
            RuntimeWarning,
            stacklevel=2,
        )


# --- bundle-level helpers ---------------------------------------------------

def data_bytes(key):
    """Raw bytes of an embedded data file (key like ``pkg/data/file.json``)."""
    if key in _ST_DATA:
        return _st_b64.b64decode(_ST_DATA[key])
    raise KeyError(
        "no embedded data file %r (%d file(s) embedded)" % (key, len(_ST_DATA))
    )


def data_text(key, encoding="utf-8"):
    """Text of an embedded data file."""
    return data_bytes(key).decode(encoding)


def extract_data(target_dir=None):
    """Extract all embedded data files to *target_dir* (default: temp dir)."""
    import pathlib
    import tempfile

    if target_dir is None:
        target_dir = tempfile.mkdtemp(prefix="st_data_")
    root = pathlib.Path(target_dir)
    root.mkdir(parents=True, exist_ok=True)
    for key in sorted(_ST_DATA):
        out = root.joinpath(*key.split("/"))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data_bytes(key))
    return root


def embedded_modules():
    """Names of all embedded modules."""
    return tuple(sorted(_ST_MODULES))


def embedded_data_files():
    """Keys of all embedded data files."""
    return tuple(sorted(_ST_DATA))


def _st_run_entry():
    """Execute the entry point with ``python -m``-like semantics."""
    entry = _ST_ENTRY
    if not entry:
        _st_sys.stderr.write(
            "st: this bundle has no entry point "
            "(the source package has no __main__.py); import it from Python instead\n"
        )
        raise SystemExit(2)
    if ":" in entry:
        module_name, _, attribute = entry.partition(":")
        module = _st_importlib.import_module(module_name)
        _st_sys.argv[0] = _st_vpath(module_name)
        func = getattr(module, attribute, None)
        if not callable(func):
            _st_sys.stderr.write(
                "st: entry point %r is not a callable attribute of %r\n"
                % (entry, module_name)
            )
            raise SystemExit(1)
        result = func()
        if result is not None:
            raise SystemExit(result)
        return
    import runpy

    runpy.run_module(entry, run_name="__main__", alter_sys=True)


_st_install()

if __name__ == "__main__":
    _st_run_entry()
'''


def _render(bundle: _Bundle, entry: str | None, *, compress: bool, shebang: bool, header: str | None) -> str:
    modules_b64 = {name: src.encode("utf-8") for name, src in bundle.modules.items()}
    data_b64 = dict(bundle.data)

    if compress:
        payload = json.dumps(
            {
                "m": {k: base64.b64encode(v).decode("ascii") for k, v in modules_b64.items()},
                "p": sorted(bundle.packages),
                "d": {k: base64.b64encode(v).decode("ascii") for k, v in data_b64.items()},
            },
            sort_keys=True,
        ).encode("utf-8")
        blob = _b64_literal(zlib.compress(payload, 9))
        modules_lit = data_lit = "None"
        packs_lit = "[]"
    else:
        blob = "None"
        modules_lit = _emit_mapping(modules_b64)
        packs_lit = repr(sorted(bundle.packages))
        data_lit = _emit_mapping(data_b64)

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    header_lines = ["# " + ln for ln in (header or "").splitlines() if ln.strip()]

    subs = {
        "@@VERSION@@": __version__,
        "@@GENERATED@@": generated,
        "@@VFS@@": VFS_PREFIX,
        "@@ENTRY@@": repr(entry),
        "@@MODULES@@": modules_lit,
        "@@PACKAGES@@": packs_lit,
        "@@DATA@@": data_lit,
        "@@TOPS@@": repr(sorted({n.split(".")[0] for n in bundle.modules})),
        "@@BLOB@@": blob,
    }
    body = re.sub(r"@@[A-Z0-9_]+@@", lambda m: subs[m.group(0)], _RUNTIME_TEMPLATE)

    parts = []
    if shebang:
        parts.append("#!/usr/bin/env python3")
    parts.append(_banner(bundle, entry, compress, header_lines))
    parts.append(body)
    return "\n".join(parts) + "\n"


def _resolve_entry(bundle: _Bundle, entry: str | None) -> str | None:
    if entry is None:
        if bundle.kind == "module":
            return bundle.top
        if f"{bundle.top}.__main__" in bundle.modules:
            return bundle.top
        return None
    mod, _, attr = entry.partition(":")
    if mod not in bundle.modules:
        msg = (
            f"entry module {mod!r} is not embedded (bundle has {len(bundle.modules)} "
            f"module(s) rooted at {bundle.top!r})"
        )
        raise BuildError(msg)
    if attr and not attr.isidentifier():
        msg = f"entry point attribute {attr!r} is not a valid identifier"
        raise BuildError(msg)
    return entry


def _validate_modules(bundle: _Bundle) -> None:
    for name, src in sorted(bundle.modules.items()):
        try:
            compile(src, VFS_PREFIX + "/" + name.replace(".", "/") + ".py", "exec", dont_inherit=True)
        except SyntaxError as exc:
            msg = f"module {name!r} does not compile: {exc}"
            raise BuildError(msg) from exc


def tape(
    target: str | os.PathLike[str],
    output: str | os.PathLike[str] | None = None,
    *,
    entry: str | None = None,
    include_data: list[str] | tuple[str, ...] | None = None,
    exclude: list[str] | tuple[str, ...] = (),
    search_paths: list[str] | tuple[str, ...] = (),
    shebang: bool = True,
    compress: bool = False,
    validate: bool = True,
    header: str | None = None,
) -> Path | None:
    bundle = _collect(
        target,
        include_data=tuple(include_data) if include_data is not None else None,
        exclude=tuple(exclude),
        search_paths=tuple(Path(sp) for sp in search_paths),
    )
    entry = _resolve_entry(bundle, entry)
    if validate:
        _validate_modules(bundle)

    text = _render(bundle, entry, compress=compress, shebang=shebang, header=header)
    if validate:
        try:
            compile(text, "<st bundle>", "exec", dont_inherit=True)
        except SyntaxError as exc:
            msg = f"generated bundle does not compile: {exc}"
            raise BuildError(msg) from exc

    if isinstance(output, (str, os.PathLike)) and str(output) == "-":
        sys.stdout.write(text)
        return None

    out_path = Path(output) if output is not None else Path(f"{bundle.top}_bundle.py")
    if out_path.stem == bundle.top:
        warnings.warn(
            f"output file {out_path.name!r} has the same name as the embedded "
            f"package {bundle.top!r}: importing the bundle under this name will "
            f"shadow the embedded package -- pick a different file name",
            UserWarning,
            stacklevel=2,
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    if shebang:
        out_path.chmod(out_path.stat().st_mode | 0o755)
    return out_path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="st",
        description="Tape a pure-Python package (and its data files) into a single self-contained .py bundle.",
    )
    parser.add_argument(
        "sources",
        nargs="*",
        default=["."],
        metavar="SOURCE",
        help="package director(y/ies), .py file(s), or importable names (default: .)",
    )
    parser.add_argument(
        "-o", "--output", metavar="FILE", help="output file (default: <name>_bundle.py; '-' for stdout)"
    )
    parser.add_argument(
        "--entry",
        metavar="MOD|MOD:FUNC",
        help="entry point, e.g. 'mypkg' (runs mypkg.__main__) or 'mypkg.cli:main' (calls the function)",
    )
    parser.add_argument(
        "--data",
        nargs="+",
        metavar="PATTERN",
        default=None,
        help="embed only data files matching these patterns (default: all non-code files)",
    )
    parser.add_argument("--no-data", action="store_true", help="do not embed any data files")
    parser.add_argument(
        "--exclude",
        nargs="+",
        metavar="PATTERN",
        default=[],
        help="exclude modules and data files matching these patterns",
    )
    parser.add_argument(
        "--search-path",
        action="append",
        default=[],
        metavar="DIR",
        dest="search_paths",
        help="extra directory to search for the package (repeatable)",
    )
    parser.add_argument("--compress", action="store_true", help="store the payload as a zlib-compressed blob")
    parser.add_argument("--no-shebang", action="store_true", help="do not prepend a shebang / mark executable")
    parser.add_argument("--no-validate", action="store_true", help="skip build-time compile checks")
    parser.add_argument("--header", metavar="TEXT", default=None, help="extra comment header line(s)")
    parser.add_argument("--version", action="version", version=f"st {__version__}")
    return parser


def main(argv: list[str] | tuple[str, ...] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.no_data and args.data:
        parser.error("--no-data and --data are mutually exclusive")
    include_data: tuple[str, ...] | None
    if args.no_data:
        include_data = ()
    elif args.data:
        include_data = tuple(args.data)
    else:
        include_data = None

    if len(args.sources) > 1 and args.output:
        parser.error("--output cannot be used with multiple sources")
    for source in args.sources:
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                out = tape(
                    source,
                    args.output,
                    entry=args.entry,
                    include_data=include_data,
                    exclude=tuple(args.exclude),
                    search_paths=tuple(args.search_paths),
                    shebang=not args.no_shebang,
                    compress=args.compress,
                    validate=not args.no_validate,
                    header=args.header,
                )
            for warning in caught:
                print(f"[st] warning: {warning.message}", file=sys.stderr)
        except BuildError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

        if out is None:
            return 0
        size = _human(out.stat().st_size)
        print(f"[st] wrote {out} ({size}); run it with: python {out.name} ...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
