#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: double_defs.py -- a LibCST-based CLI that detects
duplicate definitions (functions, classes, variables, parameters, imports) within the
same Python scope and optionally removes the duplicates in place; single-file tool for
Linux/Termux (shebang '#!/data/data/com.termux/files/usr/bin/env python'), Python
3.11+, hard dependency on libcst (import libcst as cst; from libcst.metadata import
PositionProvider).

PURPOSE & SCOPE
- Scan files or directory trees for names redefined in the same scope; report each
  finding with file, line, name, original definition line and kind; with --fix remove
  fixable duplicates from the source, preserving formatting via CST round-trip.
- __version__ = "1.0.0" (--version prints "<prog> 1.0.0").

FUNCTIONAL REQUIREMENTS
- Exact argparse surface (build_parser, argparse.ArgumentParser with
  formatter_class=argparse.ArgumentDefaultsHelpFormatter, description "Detect and
  optionally fix duplicate definitions in Python files."):
  paths (nargs="*", default ["."], type=Path, metavar PATH, help "File(s) and/or
  director(ies) to scan (default: current directory)"); -f/--fix (store_true, "Remove
  duplicate definitions in-place"); -q/--quiet (suppress individual issue lines; print a
  one-line summary); --json (dest json_output, "Emit machine-readable JSON (implies
  --quiet)"); --stats (print a statistics block after normal output); --exclude
  (action append, default [], metavar NAME, extra directory/file name to exclude,
  repeatable); --include (default "*.py", metavar GLOB, glob for files when PATH is a
  directory); --ignore-names (default "", metavar NAMES, comma-separated extra names to
  ignore in addition to '_'); --color (choices auto|always|never, default auto);
  --exit-code (return non-zero when issues or errors found; default always 0);
  --max-issues (int, default 0, metavar N, stop after N issues, 0 = unlimited);
  --version.
- Detection semantics: a scope maps name -> (first line, kind). Kinds: "function",
  "class", "variable", "parameter", "import". Redefinition in the same scope records an
  Issue. Parameters are recorded per function scope; walrus assignments are reported
  but never removed; assignments with multiple target names are reported but only
  fixable when exactly one target name; annotated assignments with a value are fixable.
- Decorator exemption: functions decorated with @overload, @x.setter or @x.deleter
  (Name "overload" or Attribute whose attr is overload/setter/deleter) are not recorded
  and never treated as duplicates.
- Branch merging: if/elif/else and try/except/else bodies are visited as sibling
  branches -- each branch starts from a copy of the outer scope and first-seen names are
  merged back with setdefault, so mutually-exclusive redefinitions are not flagged.
  Inside branches nothing is fixable. A try's finalbody is visited in the outer
  (unconditional) scope. visit_If visits its test in the outer scope first and returns
  False after manual child traversal.
- Imports: for "import a.b as c" the recorded name is the asname if present else the
  first dotted component of evaluated_name; for "from m import x as y" the asname if
  present else evaluated_name. Duplicate aliases are dropped individually; when some
  but not all aliases are removed, rebuild names and reset the trailing comma via
  cst.MaybeSentinel.DEFAULT; when all are removed, remove the whole statement.
  ImportStar is passed through untouched.
- Fix behaviour: leave_* hooks return cst.RemoveFromParent() for fixable duplicates;
  function/class duplicates are skipped entirely (visit returns False) so their bodies
  are not scanned; a removal stack tracks duplicates per FunctionDef/ClassDef.
- Output (text): per issue "{file}:{line}: '{name}' redefined (originally defined as
  {kind} on line {orig_line})" plus " [FIXED]" when fixed. With color, the "'{name}'
  redefined" fragment is wrapped in green (\033[32m) when fixed else yellow
  (\033[33m), reset \033[0m. File errors print "{file}:0: [ERROR] {error}" (always,
  even in quiet mode). No issues and no errors prints "No duplicate definitions
  found."; quiet mode with findings prints one line built from "; ".join of
  "{n} issue(s) in {f} file(s)", "{n} fixed" (when > 0), "{n} error(s)" (when > 0),
  terminated with ".".
- --stats block: a blank line, "Statistics:", then "  Files scanned:       {n}",
  "  Files with issues:   {n}", "  Files with errors:   {n}",
  "  Total issues:        {n}", "  Total fixed:         {n}", and
  "  (Stopped early at {N} issues)" when the cap hit.
- --json output: json.dumps(payload, indent=2) with payload = {"summary": {files_
  scanned, files_with_issues, files_with_errors, total_issues, total_fixed,
  max_issues_hit}, "files": [report.to_dict(), ...]}.
- Exit codes: 0 normally regardless of findings; with --exit-code return 2 when any
  file had errors, 1 when issues found; 2 immediately when a path does not exist
  ("Error: path does not exist: {path}" on stderr).

PUBLIC INTERFACE
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  (Iterator from collections.abc under TYPE_CHECKING): os.scandir-based drop-in for
  Path.glob/Path.rglob with the same pattern semantics -- *, ?, [...] and whole-component
  ** wildcards; dotfiles are matched; ** does not descend into symlinked directories;
  patterns are matched against entry names via re.compile(fnmatch.translate(part)).
  Non-relative patterns (leading "/") raise NotImplementedError("Non-relative patterns
  are unsupported"); empty pattern with recursive=False raises ValueError
  f"Unacceptable pattern: {pattern!r}"; "**" is only valid as an entire component.
  recursive=True prepends a "**" component (rglob semantics); a trailing "/" appends an
  empty component so only directories match. OSError while listing is silently skipped.
- DEFAULT_EXCLUDES: frozenset[str] = {".venv", "venv", "pycache", "__pycache__",
  ".git", "node_modules", ".tox", ".nox", ".mypy_cache", ".pytest_cache",
  ".ruff_cache", "build", "dist", ".eggs"}.
- @dataclass Issue(file: Path, line: int, name: str, orig_line: int, kind: str,
  fixed: bool) with format_text(self, color: bool = False) -> str and to_dict(self)
  -> dict with keys file (str), line, name, original_line, original_kind, fixed.
- @dataclass FileReport(file: Path, issues: list[Issue] = field(default_factory=list),
  error: str | None = None) with format_lines(self, color: bool = False) -> list[str]
  (error line when error is set, else per-issue lines) and to_dict(self) -> dict with
  keys file, error, issues.
- class RedefinitionTransformer(cst.CSTTransformer) with METADATA_DEPENDENCIES =
  (PositionProvider,) and exact methods: __init__(self, filepath: Path, fix: bool =
  False, ignore_names: frozenset[str] = frozenset()) -> None (always adds "_" to the
  ignore set; state: scopes list of dict[str, tuple[int, str]] starting [{}], issues
  list, _in_branch flag, _removal_stack list[bool]); @property current_scope;
  _get_line(node) -> int via PositionProvider metadata start line; _record(name,
  lineno, kind, fixable) -> bool (returns True when this definition is a fixable
  duplicate to remove); _extract_target_names(target) -> list[str] recursing through
  Name plus Tuple/List of Element/StarredElement; _is_ignored_decorator(dec) -> bool;
  _extract_params(params) -> list[cst.Param] (posonly + params + kwonly + star_arg +
  star_kwarg when Param instances); visit_FunctionDef / leave_FunctionDef /
  visit_ClassDef / leave_ClassDef / leave_Assign / leave_AnnAssign / leave_NamedExpr /
  leave_Import / leave_ImportFrom / visit_If / visit_Try with the semantics above.
- process_file(filepath: Path, fix: bool = False, ignore_names: frozenset[str] =
  frozenset()) -> FileReport: read utf-8 text, cst.parse_module; any exception sets
  error "Could not parse file ({exc})"; visit via cst.MetadataWrapper; when fix and any
  issue is fixed, write new_tree.code back with write_text(encoding="utf-8"), setting
  error "Could not write file ({exc})" on OSError.
- iter_python_files(target: Path, excludes: frozenset[str], include: str) ->
  Iterable[Path]: a file target yields itself; otherwise yield
  sorted(_scandir_glob(target, include, recursive=True)) skipping paths with any part
  in excludes.
- build_parser() -> argparse.ArgumentParser as specified above.
- _use_color(choice: str) -> bool: "always" True, "never" False, auto via
  sys.stdout.isatty().
- main(argv: list[str] | None = None) -> int: full CLI orchestration described above.
- Guard "if __name__ == '__main__': sys.exit(main())".

ARCHITECTURE & ALGORITHMS
- Must use LibCST (not ast) so fixes preserve formatting; positions come from
  PositionProvider metadata.
- Scope tracking is a stack of dicts pushed on non-duplicate FunctionDef/ClassDef and
  popped on leave; conditional constructs copy-merge branch scopes as described.
- Discovery walks with _scandir_glob and filters by path parts against the exclude set;
  iteration order is sorted for deterministic output.
- max-issues stops the scan early (inner file loop then outer path loop) and sets
  max_issues_hit.
- Third-party: libcst only; everything else stdlib (argparse, dataclasses, fnmatch
  translate, json, os, pathlib, re, sys, typing).

EDGE CASES & ERROR HANDLING
- Unparseable files produce a FileReport with error, counted as files_with_errors, and
  are always reported even under --quiet/--json.
- "_" plus --ignore-names entries are never reported.
- Duplicate function/class definitions are removed wholesale including their bodies.
- Multi-target assignments (e.g. a, b = ...) are never auto-fixed.
- Walrus (NamedExpr) duplicates are reported only.
- Non-existent scan path aborts with exit 2 before any scanning.

NON-FUNCTIONAL
- Deterministic: sorted discovery, stable report ordering; output identical across runs.
- Fixes are in-place writes of the round-tripped CST code, only when at least one issue
  in that file was actually fixed.
- Default exit code 0 even with findings (opt-in --exit-code for CI use)."""

from __future__ import annotations
import argparse
from dataclasses import dataclass, field
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Iterable

import libcst as cst
from libcst.metadata import PositionProvider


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


__version__ = "1.0.0"

# Default directories/patterns to skip when walking a directory tree.
DEFAULT_EXCLUDES: frozenset[str] = frozenset({
    ".venv",
    "venv",
    "pycache",
    "__pycache__",
    ".git",
    "node_modules",
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "dist",
    ".eggs",
})


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class Issue:
    """A single duplicate-definition finding."""

    file: Path
    line: int
    name: str
    orig_line: int
    kind: str
    fixed: bool

    def format_text(self, color: bool = False) -> str:
        status = " [FIXED]" if self.fixed else ""
        if color:
            code = "\033[32m" if self.fixed else "\033[33m"
            reset = "\033[0m"
            return (
                f"{self.file}:{self.line}: {code}'{self.name}' redefined{reset}"
                f" (originally defined as {self.kind} on line {self.orig_line}){status}"
            )
        return (
            f"{self.file}:{self.line}: '{self.name}' redefined "
            f"(originally defined as {self.kind} on line {self.orig_line}){status}"
        )

    def to_dict(self) -> dict:
        return {
            "file": str(self.file),
            "line": self.line,
            "name": self.name,
            "original_line": self.orig_line,
            "original_kind": self.kind,
            "fixed": self.fixed,
        }


@dataclass
class FileReport:
    """All findings for a single file, plus any fatal error."""

    file: Path
    issues: list[Issue] = field(default_factory=list)
    error: str | None = None

    def format_lines(self, color: bool = False) -> list[str]:
        if self.error is not None:
            return [f"{self.file}:0: [ERROR] {self.error}"]
        return [issue.format_text(color) for issue in self.issues]

    def to_dict(self) -> dict:
        return {"file": str(self.file), "error": self.error, "issues": [i.to_dict() for i in self.issues]}


# ---------------------------------------------------------------------------
# CST transformer
# ---------------------------------------------------------------------------


class RedefinitionTransformer(cst.CSTTransformer):
    """Walk a module and collect duplicate definitions.

    The transformer keeps a stack of scopes. Each scope maps a name to the
    ``(line, kind)`` of its first definition. When a name is redefined in the
    same scope, an :class:`Issue` is recorded.

    When ``fix`` is True (and we are not inside a conditional branch), the
    duplicate definition is removed from the returned CST.
    """

    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, filepath: Path, fix: bool = False, ignore_names: frozenset[str] = frozenset()) -> None:
        super().__init__()
        self.filepath = filepath
        self.fix = fix
        # ``_`` is always ignored to match common "throwaway" conventions.
        self._ignore_names = ignore_names | {"_"}
        self.scopes: list[dict[str, tuple[int, str]]] = [{}]
        self.issues: list[Issue] = []
        self._in_branch = False
        # One bool per active FunctionDef/ClassDef telling us whether it was
        # found to be a duplicate (and therefore removed).
        self._removal_stack: list[bool] = []

    # -- Scope helpers ------------------------------------------------------

    @property
    def current_scope(self) -> dict[str, tuple[int, str]]:
        return self.scopes[-1]

    def _get_line(self, node: cst.CSTNode) -> int:
        return self.get_metadata(PositionProvider, node).start.line

    def _record(self, name: str, lineno: int, kind: str, fixable: bool) -> bool:
        """Record a definition.

        Returns ``True`` if the definition is a *fixable* duplicate that should
        be removed by the caller.
        """
        if name in self._ignore_names:
            return False
        if name in self.current_scope:
            orig_line, orig_kind = self.current_scope[name]
            can_fix = self.fix and fixable and not self._in_branch
            self.issues.append(Issue(self.filepath, lineno, name, orig_line, orig_kind, can_fix))
            return can_fix
        self.current_scope[name] = (lineno, kind)
        return False

    # -- Node helpers -------------------------------------------------------

    def _extract_target_names(self, target: cst.BaseAssignTargetExpression) -> list[str]:
        if isinstance(target, cst.Name):
            return [target.value]
        if isinstance(target, (cst.Tuple, cst.List)):
            names: list[str] = []
            for elt in target.elements:
                if isinstance(elt, cst.Element):
                    names.extend(self._extract_target_names(elt.value))
                elif isinstance(elt, cst.StarredElement):
                    names.extend(self._extract_target_names(elt.value))
            return names
        return []

    def _is_ignored_decorator(self, dec: cst.Decorator) -> bool:
        """Return True for decorators that legitimately allow redefinition
        (``@overload``, ``@x.setter``, ``@x.deleter``)."""
        expr = dec.decorator
        if isinstance(expr, cst.Name) and expr.value == "overload":
            return True
        return bool(isinstance(expr, cst.Attribute) and expr.attr.value in {"overload", "setter", "deleter"})

    def _extract_params(self, params: cst.Parameters) -> list[cst.Param]:
        all_params = list(params.posonly_params) + list(params.params) + list(params.kwonly_params)
        if isinstance(params.star_arg, cst.Param):
            all_params.append(params.star_arg)
        if isinstance(params.star_kwarg, cst.Param):
            all_params.append(params.star_kwarg)
        return all_params

    # -- Functions & Classes -----------------------------------------------

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        lineno = self._get_line(node)
        is_dup = False
        if not any(self._is_ignored_decorator(d) for d in node.decorators):
            is_dup = self._record(node.name.value, lineno, "function", fixable=True)

        self._removal_stack.append(is_dup)
        if is_dup:
            return False

        self.scopes.append({})
        for param in self._extract_params(node.params):
            self._record(param.name.value, self._get_line(param), "parameter", fixable=False)
        return True

    def leave_FunctionDef(
        self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef
    ) -> cst.FunctionDef | cst.RemovalSentinel:
        is_dup = self._removal_stack.pop()
        if is_dup:
            return cst.RemoveFromParent()
        self.scopes.pop()
        return updated_node

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        lineno = self._get_line(node)
        is_dup = self._record(node.name.value, lineno, "class", fixable=True)
        self._removal_stack.append(is_dup)
        if is_dup:
            return False
        self.scopes.append({})
        return True

    def leave_ClassDef(
        self, original_node: cst.ClassDef, updated_node: cst.ClassDef
    ) -> cst.ClassDef | cst.RemovalSentinel:
        is_dup = self._removal_stack.pop()
        if is_dup:
            return cst.RemoveFromParent()
        self.scopes.pop()
        return updated_node

    # -- Assignments & Imports ---------------------------------------------

    def leave_Assign(self, original_node: cst.Assign, updated_node: cst.Assign) -> cst.Assign | cst.RemovalSentinel:
        lineno = self._get_line(original_node)
        target_names: list[str] = []
        for assign_target in original_node.targets:
            target_names.extend(self._extract_target_names(assign_target.target))

        if not target_names:
            return updated_node

        # Only treat multi-target assignments as fixable when there is exactly
        # one target name; e.g. ``a, b = 1, 2`` is kept if only one side is a
        # duplicate, so we don't silently drop unrelated definitions.
        fixable = len(target_names) == 1
        dup_flags = [self._record(name, lineno, "variable", fixable=fixable) for name in target_names]
        if all(dup_flags):
            return cst.RemoveFromParent()
        return updated_node

    def leave_AnnAssign(
        self, original_node: cst.AnnAssign, updated_node: cst.AnnAssign
    ) -> cst.AnnAssign | cst.RemovalSentinel:
        if original_node.value is not None:
            lineno = self._get_line(original_node)
            names = self._extract_target_names(original_node.target)
            if len(names) == 1 and self._record(names[0], lineno, "variable", fixable=True):
                return cst.RemoveFromParent()
        return updated_node

    def leave_NamedExpr(self, original_node: cst.NamedExpr, updated_node: cst.NamedExpr) -> cst.NamedExpr:
        # Walrus operators are embedded in expressions and cannot be removed
        # cleanly as standalone statements. We still report them.
        if isinstance(original_node.target, cst.Name):
            self._record(original_node.target.value, self._get_line(original_node), "variable", fixable=False)
        return updated_node

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.Import | cst.RemovalSentinel:
        lineno = self._get_line(original_node)
        kept_aliases: list[cst.ImportAlias] = []

        for orig_alias, upd_alias in zip(original_node.names, updated_node.names):
            raw_name = orig_alias.asname.name.value if orig_alias.asname else orig_alias.evaluated_name.split(".")[0]
            if not self._record(raw_name, lineno, "import", fixable=True):
                kept_aliases.append(upd_alias)

        if not kept_aliases:
            return cst.RemoveFromParent()
        if len(kept_aliases) < len(updated_node.names):
            kept_aliases[-1] = kept_aliases[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
            return updated_node.with_changes(names=kept_aliases)
        return updated_node

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.ImportFrom | cst.RemovalSentinel:
        if isinstance(original_node.names, cst.ImportStar):
            return updated_node

        lineno = self._get_line(original_node)
        kept_aliases: list[cst.ImportAlias] = []

        for orig_alias, upd_alias in zip(original_node.names, updated_node.names):
            raw_name = orig_alias.asname.name.value if orig_alias.asname else orig_alias.evaluated_name
            if not self._record(raw_name, lineno, "import", fixable=True):
                kept_aliases.append(upd_alias)

        if not kept_aliases:
            return cst.RemoveFromParent()
        if len(kept_aliases) < len(updated_node.names):
            kept_aliases[-1] = kept_aliases[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
            return updated_node.with_changes(names=kept_aliases)
        return updated_node

    # -- Control flow (branch-aware scope merging) -------------------------

    def visit_If(self, node: cst.If) -> bool:
        # Visit the test in the current (outer) scope, before flagging
        # ourselves as being inside a branch.
        node.test.visit(self)

        base_scope = self.current_scope.copy()
        merged_scope = base_scope.copy()
        prev_branch_state = self._in_branch
        self._in_branch = True

        # ``if`` body
        self.scopes.append(base_scope.copy())
        node.body.visit(self)
        for k, v in self.scopes.pop().items():
            merged_scope.setdefault(k, v)

        # ``elif`` / ``else`` chain
        orelse = node.orelse
        while orelse is not None:
            self.scopes.append(base_scope.copy())
            if isinstance(orelse, cst.If):
                orelse.test.visit(self)
                orelse.body.visit(self)
                orelse = orelse.orelse
            else:
                orelse.body.visit(self)
                orelse = None
            for k, v in self.scopes.pop().items():
                merged_scope.setdefault(k, v)

        self._in_branch = prev_branch_state
        self.scopes[-1] = merged_scope
        # Manual traversal of children above; don't re-visit them.
        return False

    def visit_Try(self, node: cst.Try) -> bool:
        base_scope = self.current_scope.copy()
        merged_scope = base_scope.copy()
        prev_branch_state = self._in_branch
        self._in_branch = True

        # ``try`` body + optional ``else``
        self.scopes.append(base_scope.copy())
        node.body.visit(self)
        if node.orelse:
            node.orelse.visit(self)
        for k, v in self.scopes.pop().items():
            merged_scope.setdefault(k, v)

        # ``except`` handlers
        for handler in node.handlers:
            self.scopes.append(base_scope.copy())
            handler.visit(self)
            for k, v in self.scopes.pop().items():
                merged_scope.setdefault(k, v)

        self._in_branch = prev_branch_state
        self.scopes[-1] = merged_scope

        # ``finally`` runs unconditionally, so visit it in the outer scope.
        if node.finalbody:
            node.finalbody.visit(self)
        return False


# ---------------------------------------------------------------------------
# File processing & discovery
# ---------------------------------------------------------------------------


def process_file(filepath: Path, fix: bool = False, ignore_names: frozenset[str] = frozenset()) -> FileReport:
    """Parse a single file and return its :class:`FileReport`."""
    report = FileReport(filepath)
    try:
        source = filepath.read_text(encoding="utf-8")
        tree = cst.parse_module(source)
    except Exception as exc:
        report.error = f"Could not parse file ({exc})"
        return report

    wrapper = cst.MetadataWrapper(tree)
    transformer = RedefinitionTransformer(filepath, fix=fix, ignore_names=ignore_names)
    new_tree = wrapper.visit(transformer)
    report.issues = transformer.issues

    if fix and any(i.fixed for i in transformer.issues):
        try:
            filepath.write_text(new_tree.code, encoding="utf-8")
        except OSError as exc:
            report.error = f"Could not write file ({exc})"

    return report


def iter_python_files(target: Path, excludes: frozenset[str], include: str) -> Iterable[Path]:
    """Yield files to scan. ``target`` may be a file or directory."""
    if target.is_file():
        yield target
        return

    for path in sorted(_scandir_glob(target, include, recursive=True)):
        if any(part in excludes for part in path.parts):
            continue
        yield path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Detect and optionally fix duplicate definitions in Python files.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        type=Path,
        metavar="PATH",
        help="File(s) and/or director(ies) to scan (default: current directory)",
    )
    parser.add_argument("-f", "--fix", action="store_true", help="Remove duplicate definitions in-place")
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="Suppress individual issue lines; print a one-line summary instead"
    )
    parser.add_argument(
        "--json", action="store_true", dest="json_output", help="Emit machine-readable JSON (implies --quiet)"
    )
    parser.add_argument("--stats", action="store_true", help="Print a statistics block after the normal output")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="NAME",
        help=("Additional directory/file name to exclude when walking directories (repeatable)"),
    )
    parser.add_argument(
        "--include", default="*.py", metavar="GLOB", help="Glob pattern for files to scan when PATH is a directory"
    )
    parser.add_argument(
        "--ignore-names",
        default="",
        metavar="NAMES",
        help=("Comma-separated extra names to ignore (in addition to '_')"),
    )
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto", help="Colorize text output")
    parser.add_argument(
        "--exit-code",
        action="store_true",
        help=(
            "Return a non-zero exit code when issues or errors are found "
            "(default: always return 0, preserving original behavior)"
        ),
    )
    parser.add_argument(
        "--max-issues", type=int, default=0, metavar="N", help="Stop after reporting N issues (0 = unlimited)"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _use_color(choice: str) -> bool:
    if choice == "always":
        return True
    if choice == "never":
        return False
    return sys.stdout.isatty()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    scan_paths = [Path(p) for p in args.paths]
    for scan_path in scan_paths:
        if not scan_path.exists():
            print(f"Error: path does not exist: {scan_path}", file=sys.stderr)
            return 2

    excludes = DEFAULT_EXCLUDES | frozenset(args.exclude)
    ignore_names = frozenset(name.strip() for name in args.ignore_names.split(",") if name.strip())
    color = _use_color(args.color)
    quiet = args.quiet or args.json_output

    reports: list[FileReport] = []
    files_scanned = 0
    files_with_issues = 0
    files_with_errors = 0
    total_issues = 0
    total_fixed = 0
    max_hit = False

    for scan_path in scan_paths:
        for filepath in iter_python_files(scan_path, excludes, args.include):
            files_scanned += 1
            report = process_file(filepath, fix=args.fix, ignore_names=ignore_names)
            reports.append(report)

            if report.error:
                files_with_errors += 1
                # Parse/write errors are always shown, even in quiet mode.
                print(report.format_lines(color)[0])
            elif report.issues:
                files_with_issues += 1
                total_issues += len(report.issues)
                total_fixed += sum(1 for i in report.issues if i.fixed)
                if not quiet:
                    for line in report.format_lines(color):
                        print(line)

            if args.max_issues and total_issues >= args.max_issues:
                max_hit = True
                break
        if max_hit:
            break

    # -- Output ------------------------------------------------------------

    if args.json_output:
        payload = {
            "summary": {
                "files_scanned": files_scanned,
                "files_with_issues": files_with_issues,
                "files_with_errors": files_with_errors,
                "total_issues": total_issues,
                "total_fixed": total_fixed,
                "max_issues_hit": max_hit,
            },
            "files": [r.to_dict() for r in reports],
        }
        print(json.dumps(payload, indent=2))
    else:
        if not quiet:
            # Preserve original behavior: only announce "none found" when there
            # is truly nothing to report.
            if total_issues == 0 and files_with_errors == 0:
                print("No duplicate definitions found.")
        # One-line summary for --quiet mode.
        elif total_issues == 0 and files_with_errors == 0:
            print("No duplicate definitions found.")
        else:
            parts: list[str] = []
            if total_issues:
                parts.append(f"{total_issues} issue(s) in {files_with_issues} file(s)")
            if total_fixed:
                parts.append(f"{total_fixed} fixed")
            if files_with_errors:
                parts.append(f"{files_with_errors} error(s)")
            print("; ".join(parts) + ".")

        if args.stats:
            print("\nStatistics:")
            print(f"  Files scanned:       {files_scanned}")
            print(f"  Files with issues:   {files_with_issues}")
            print(f"  Files with errors:   {files_with_errors}")
            print(f"  Total issues:        {total_issues}")
            print(f"  Total fixed:         {total_fixed}")
            if max_hit:
                print(f"  (Stopped early at {args.max_issues} issues)")

    # -- Exit code ---------------------------------------------------------

    if args.exit_code:
        if files_with_errors:
            return 2
        if total_issues:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
