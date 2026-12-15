#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import ast
import concurrent.futures
import dataclasses
import difflib
import fnmatch
import io
import json
import os
import shutil
import sys
import tempfile
import time

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

import libcst as cst
from dh import SKIP_DIRS

__version__ = "1.1.0"

DEFAULT_INDENT_WIDTH: int = 4
DEFAULT_MAX_LINE_LENGTH: int = 120
DEFAULT_EXTENSIONS: tuple[str, ...] = (".py",)


class VerificationError(RuntimeError):
    """Raised when formatted code fails syntax, AST equivalence, or CST invariant checks."""


ColorMode = Literal["auto", "always", "never"]


# ---------------------------------------------------------------------------
# Config & results
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FormatterConfig:
    indent_width: int = DEFAULT_INDENT_WIDTH
    max_line_length: int = DEFAULT_MAX_LINE_LENGTH
    write_inplace: bool = True
    check_only: bool = False
    show_diff: bool = False
    warn_line_length: bool = False
    color_mode: ColorMode = "auto"
    use_color: bool = False
    quiet: bool = False
    # --- new (all default to "safe, no behavior change") ---
    verify: bool = True
    backup: bool = False
    atomic: bool = False
    exclude: tuple[str, ...] = ()
    extensions: tuple[str, ...] = DEFAULT_EXTENSIONS
    fail_fast: bool = False
    collect_timing: bool = False


@dataclass(frozen=True, slots=True)
class FileResult:
    path: str
    changed: bool
    elapsed_ms: float = 0.0
    error: str | None = None
    diff_text: str = ""
    long_line_numbers: tuple[int, ...] = ()
    backup_path: str | None = None


# ---------------------------------------------------------------------------
# CST helpers
# ---------------------------------------------------------------------------


def _extract_comments_from_ws(ws: cst.CSTNode | cst.MaybeSentinel | None, ) -> list[cst.Comment]:
    comments: list[cst.Comment] = []
    if isinstance(ws, cst.ParenthesizedWhitespace):
        if ws.first_line.comment is not None:
            comments.append(ws.first_line.comment)
        for empty_line in ws.empty_lines:
            if empty_line.comment is not None:
                comments.append(empty_line.comment)
    return comments


def _ws_has_newline(ws: cst.CSTNode | cst.MaybeSentinel | None, ) -> bool:
    if isinstance(ws, cst.ParenthesizedWhitespace):
        return True
    if isinstance(ws, cst.SimpleWhitespace):
        return "\n" in ws.value or "\r" in ws.value
    return False


def _make_comment_empty_lines(comments: Sequence[cst.Comment], ) -> tuple[cst.EmptyLine, ...]:
    return tuple(cst.EmptyLine(indent=True, whitespace=cst.SimpleWhitespace(""), comment=comment, newline=cst.Newline()) for comment in comments)


def _single_space() -> cst.SimpleWhitespace:
    return cst.SimpleWhitespace(" ")


def _no_space() -> cst.SimpleWhitespace:
    return cst.SimpleWhitespace("")


def _comma_with_space() -> cst.Comma:
    return cst.Comma(whitespace_before=_no_space(), whitespace_after=_single_space())


def _comma_no_space() -> cst.Comma:
    return cst.Comma(whitespace_before=_no_space(), whitespace_after=_no_space())


def _is_set_or_frozenset_call(node: cst.Call, ) -> bool:
    if isinstance(node.func, cst.Name) and node.func.value in ("set", "frozenset"):
        return True
    if (isinstance(node.func, cst.Attribute) and isinstance(node.func.value, cst.Name) and node.func.value.value == "builtins" and node.func.attr.value in ("set", "frozenset")):
        return True
    return False


# ---------------------------------------------------------------------------
# ANSI color
# ---------------------------------------------------------------------------

_ANSI_RESET: str = "\033[0m"
_ANSI_BOLD: str = "\033[1m"
_ANSI_DIM: str = "\033[90m"
_ANSI_RED: str = "\033[31m"
_ANSI_GREEN: str = "\033[32m"
_ANSI_YELLOW: str = "\033[33m"
_ANSI_CYAN: str = "\033[36m"


def _supports_color(stream: object, mode: ColorMode, ) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    if os.environ.get("NO_COLOR"):
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(callable(isatty) and isatty())


def _style(text: str, ansi: str, use_color: bool, ) -> str:
    if not use_color:
        return text
    return f"{ansi}{text}{_ANSI_RESET}"


def _colorize_diff_line(line: str, use_color: bool, ) -> str:
    if not use_color:
        return line
    if line.startswith(("---", "+++")):
        return f"{_ANSI_BOLD}{line}{_ANSI_RESET}"
    if line.startswith("@@"):
        return f"{_ANSI_CYAN}{line}{_ANSI_RESET}"
    if line.startswith("-"):
        return f"{_ANSI_RED}{line}{_ANSI_RESET}"
    if line.startswith("+"):
        return f"{_ANSI_GREEN}{line}{_ANSI_RESET}"
    return line


# ---------------------------------------------------------------------------
# Single-line flattener (expression subtree → one line)
# ---------------------------------------------------------------------------


class _SingleLineFlattener(cst.CSTTransformer):
    """Flattens all line breaks inside a CST subtree onto a single line.

    Any inline or standalone comments inside collapsed ParenthesizedWhitespace nodes
    are collected into ``self.extracted_comments`` so the enclosing statement can
    preserve them immediately above the statement.
    """

    def __init__(self, ) -> None:
        super().__init__()
        self.extracted_comments: list[cst.Comment] = []

    def flatten_ws(self, ws: cst.BaseParenthesizableWhitespace, replacement: str = "", ) -> cst.SimpleWhitespace:
        self.extracted_comments.extend(_extract_comments_from_ws(ws))
        return cst.SimpleWhitespace(replacement)

    def leave_ParenthesizedWhitespace(self, original_node: cst.ParenthesizedWhitespace, updated_node: cst.ParenthesizedWhitespace, ) -> cst.SimpleWhitespace:
        self.extracted_comments.extend(_extract_comments_from_ws(updated_node))
        return _single_space()

    def leave_SimpleWhitespace(self, original_node: cst.SimpleWhitespace, updated_node: cst.SimpleWhitespace, ) -> cst.SimpleWhitespace:
        if "\n" in updated_node.value or "\r" in updated_node.value or "\\" in updated_node.value:
            return _single_space()
        return updated_node

    def leave_LeftParen(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_after=_no_space())

    def leave_RightParen(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_before=_no_space())

    def leave_LeftSquareBracket(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_after=_no_space())

    def leave_RightSquareBracket(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_before=_no_space())

    def leave_LeftCurlyBrace(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_after=_no_space())

    def leave_RightCurlyBrace(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_before=_no_space())

    def leave_Dot(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_before=_no_space(), whitespace_after=_no_space())

    def leave_StarredElement(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_before_value=_no_space())

    def leave_StarredDictElement(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_before_value=_no_space())

    def leave_DictElement(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_before_colon=_no_space(), whitespace_after_colon=_single_space())

    def leave_UnaryOperation(self, original_node, updated_node, ):
        op = updated_node.operator
        if isinstance(op, cst.Not):
            op = op.with_changes(whitespace_after=_single_space())
        return updated_node.with_changes(operator=op)

    def leave_ConcatenatedString(self, original_node, updated_node, ):
        return updated_node.with_changes(whitespace_between=_single_space())

    def leave_Slice(self, original_node, updated_node, ):
        changes: dict[str, cst.CSTNode | cst.MaybeSentinel] = {}
        for field in ("whitespace_before_first_colon", "whitespace_after_first_colon", "whitespace_before_second_colon", "whitespace_after_second_colon"):
            val = getattr(updated_node, field, None)
            if val is not None and not isinstance(val, cst.MaybeSentinel):
                changes[field] = _no_space()
        return updated_node.with_changes(**changes) if changes else updated_node

    def _normalize_sequence_elements(self, elements: Sequence[cst.BaseElement], *, keep_single_trailing_comma: bool = False, ) -> tuple[cst.BaseElement, ...]:
        total = len(elements)
        if total == 0:
            return ()
        if total == 1 and keep_single_trailing_comma:
            return (elements[0].with_changes(comma=_comma_no_space()),)
        normalized: list[cst.BaseElement] = []
        for idx, elem in enumerate(elements):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            normalized.append(elem.with_changes(comma=comma))
        return tuple(normalized)

    def leave_List(self, original_node, updated_node, ):
        return updated_node.with_changes(elements=self._normalize_sequence_elements(updated_node.elements))

    def leave_Set(self, original_node, updated_node, ):
        return updated_node.with_changes(elements=self._normalize_sequence_elements(updated_node.elements))

    def leave_Tuple(self, original_node, updated_node, ):
        return updated_node.with_changes(elements=self._normalize_sequence_elements(updated_node.elements, keep_single_trailing_comma=True))

    def leave_Dict(self, original_node, updated_node, ):
        elements = updated_node.elements
        total = len(elements)
        normalized: list[cst.BaseDictElement] = []
        for idx, elem in enumerate(elements):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            normalized.append(elem.with_changes(comma=comma))
        return updated_node.with_changes(elements=tuple(normalized))

    def leave_Call(self, original_node, updated_node, ):
        total = len(updated_node.args)
        normalized_args: list[cst.Arg] = []
        for idx, arg in enumerate(updated_node.args):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            equal = (cst.AssignEqual(whitespace_before=_no_space(), whitespace_after=_no_space()) if arg.keyword is not None else arg.equal)
            normalized_args.append(arg.with_changes(whitespace_after_star=_no_space(), whitespace_after_arg=_no_space(), equal=equal, comma=comma))
        return updated_node.with_changes(whitespace_after_func=_no_space(), whitespace_before_args=_no_space(), args=tuple(normalized_args))

    def leave_Subscript(self, original_node, updated_node, ):
        total = len(updated_node.slice)
        normalized_slice: list[cst.SubscriptElement] = []
        for idx, item in enumerate(updated_node.slice):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            normalized_slice.append(item.with_changes(comma=comma))
        return updated_node.with_changes(whitespace_after_value=_no_space(), slice=tuple(normalized_slice))

    def leave_TypeParameters(self, original_node, updated_node, ):
        total = len(updated_node.params)
        normalized: list[cst.TypeParam] = []
        for idx, tparam in enumerate(updated_node.params):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            normalized.append(tparam.with_changes(comma=comma))
        return updated_node.with_changes(params=tuple(normalized))

    def leave_Lambda(self, original_node, updated_node, ):
        params = updated_node.params
        has_params = bool(params.posonly_params or not isinstance(params.posonly_ind, cst.MaybeSentinel) or params.params or not isinstance(params.star_arg, cst.MaybeSentinel) or params.kwonly_params or not isinstance(params.star_kwarg, cst.MaybeSentinel))
        changes: dict[str, object] = {"colon": updated_node.colon.with_changes(whitespace_before=_no_space(), whitespace_after=_single_space())}
        if hasattr(updated_node, "whitespace_after_lambda"):
            changes["whitespace_after_lambda"] = _single_space() if has_params else _no_space()
        return updated_node.with_changes(**changes)

    def _normalize_param(self, param: cst.Param, has_next: bool, ) -> cst.Param:
        annotation = param.annotation
        if annotation is not None:
            annotation = annotation.with_changes(whitespace_before_indicator=_no_space(), whitespace_after_indicator=_single_space())

        equal = param.equal
        if param.default is not None:
            if annotation is not None:
                equal = cst.AssignEqual(whitespace_before=_single_space(), whitespace_after=_single_space())
            else:
                equal = cst.AssignEqual(whitespace_before=_no_space(), whitespace_after=_no_space())

        comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if has_next else cst.MaybeSentinel.DEFAULT
        return param.with_changes(whitespace_after_star=_no_space(), annotation=annotation, equal=equal, whitespace_after_param=_no_space(), comma=comma)

    def leave_Parameters(self, original_node, updated_node, ):
        has_posonly_ind = not isinstance(updated_node.posonly_ind, cst.MaybeSentinel)
        has_params = len(updated_node.params) > 0
        has_star_arg = not isinstance(updated_node.star_arg, cst.MaybeSentinel)
        has_kwonly = len(updated_node.kwonly_params) > 0
        has_star_kwarg = not isinstance(updated_node.star_kwarg, cst.MaybeSentinel)

        after_posonly = has_params or has_star_arg or has_kwonly or has_star_kwarg
        after_star_arg = has_kwonly or has_star_kwarg

        posonly_params = tuple(self._normalize_param(p, has_next=True) for p in updated_node.posonly_params)

        posonly_ind = updated_node.posonly_ind
        if isinstance(posonly_ind, cst.ParamSlash):
            posonly_ind = posonly_ind.with_changes(whitespace_after=_no_space(), comma=(_comma_with_space() if after_posonly else cst.MaybeSentinel.DEFAULT))

        params_list: list[cst.Param] = []
        for idx, p in enumerate(updated_node.params):
            has_next = (idx < len(updated_node.params) - 1) or has_star_arg or has_kwonly or has_star_kwarg
            params_list.append(self._normalize_param(p, has_next=has_next))

        star_arg = updated_node.star_arg
        if isinstance(star_arg, cst.ParamStar):
            star_arg = star_arg.with_changes(comma=_comma_with_space())
        elif isinstance(star_arg, cst.Param):
            star_arg = self._normalize_param(star_arg, has_next=after_star_arg)

        kwonly_list: list[cst.Param] = []
        for idx, p in enumerate(updated_node.kwonly_params):
            has_next = (idx < len(updated_node.kwonly_params) - 1) or has_star_kwarg
            kwonly_list.append(self._normalize_param(p, has_next=has_next))

        star_kwarg = updated_node.star_kwarg
        if isinstance(star_kwarg, cst.Param):
            star_kwarg = self._normalize_param(star_kwarg, has_next=False)

        return updated_node.with_changes(posonly_params=posonly_params, posonly_ind=posonly_ind, params=tuple(params_list), star_arg=star_arg, kwonly_params=tuple(kwonly_list), star_kwarg=star_kwarg)


# ---------------------------------------------------------------------------
# Module-level transformer
# ---------------------------------------------------------------------------


class CustomFormatterTransformer(cst.CSTTransformer):
    """Module-level LibCST transformer enforcing horizontal (single-line) constructs.

    Flattens every expression, statement, call, subscript, comprehension,
    collection literal, decorator, function header, and compound-statement header
    onto a single line. Block structure (indentation) is preserved.

    Note on performance: expression-level flattening is intentionally NOT done in
    ``leave_Call``/``leave_List``/etc. — every expression is reachable from a
    statement (``SimpleStatementLine``/``SimpleStatementSuite``) or a compound
    statement *header* (decorator, def params/returns, class bases, if/for/while/
    with/match/except test), all of which are flattened here. Doing it again at
    expression level would be O(n²) over nested constructs.
    """

    def __init__(self, config: FormatterConfig, ) -> None:
        super().__init__()
        self.config = config
        self._comment_stack: list[list[cst.Comment]] = []

        # Hoisted version probes (avoid per-node hasattr lookups).
        def _has_field(cls: type, name: str, ) -> bool:
            return name in getattr(cls, "__dataclass_fields__", {})

        self._fn_has_type_params = _has_field(cst.FunctionDef, "type_parameters")
        self._fn_has_ws_after_type_params = _has_field(cst.FunctionDef, "whitespace_after_type_parameters")
        self._fn_has_ws_before_colon = _has_field(cst.FunctionDef, "whitespace_before_colon")
        self._class_has_type_params = _has_field(cst.ClassDef, "type_parameters")
        self._lambda_has_ws_after_lambda = _has_field(cst.Lambda, "whitespace_after_lambda")

    # --- comment scopes ---------------------------------------------------

    def _push_comment_scope(self, ) -> None:
        self._comment_stack.append([])

    def _pop_and_attach_leading_lines(self, node: cst.CSTNode, ) -> cst.CSTNode:
        comments = self._comment_stack.pop()
        if not comments or not hasattr(node, "leading_lines"):
            return node
        new_lines = _make_comment_empty_lines(comments) + tuple(getattr(node, "leading_lines"))
        return node.with_changes(leading_lines=new_lines)

    def _record_comments(self, comments: Sequence[cst.Comment], ) -> None:
        if comments and self._comment_stack:
            self._comment_stack[-1].extend(comments)

    def _flatten_subtree(self, node: cst.CSTNode, ) -> cst.CSTNode:
        flattener = _SingleLineFlattener()
        flattened = node.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        return flattened

    # --- statements -------------------------------------------------------

    def visit_SimpleStatementLine(self, node: cst.SimpleStatementLine, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_SimpleStatementLine(self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine, ) -> cst.SimpleStatementLine:
        flattened = self._flatten_subtree(updated_node)
        return self._pop_and_attach_leading_lines(flattened)  # type: ignore[return-value]

    def visit_SimpleStatementSuite(self, node: cst.SimpleStatementSuite, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_SimpleStatementSuite(self, original_node: cst.SimpleStatementSuite, updated_node: cst.SimpleStatementSuite, ) -> cst.SimpleStatementSuite:
        flattened = self._flatten_subtree(updated_node)
        return self._pop_and_attach_leading_lines(flattened)  # type: ignore[return-value]

    def visit_Decorator(self, node: cst.Decorator, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Decorator(self, original_node: cst.Decorator, updated_node: cst.Decorator, ) -> cst.Decorator:
        flattened = self._flatten_subtree(updated_node)
        return self._pop_and_attach_leading_lines(flattened)  # type: ignore[return-value]

    def visit_FunctionDef(self, node: cst.FunctionDef, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef, ) -> cst.FunctionDef:
        flattener = _SingleLineFlattener()

        params = updated_node.params.visit(flattener)

        returns = updated_node.returns
        if returns is not None:
            returns = returns.visit(flattener).with_changes(whitespace_before_indicator=_single_space(), whitespace_after_indicator=_single_space())

        asynchronous = updated_node.asynchronous
        if asynchronous is not None:
            asynchronous = asynchronous.with_changes(whitespace_after=_single_space())

        whitespace_before_params = flattener.flatten_ws(updated_node.whitespace_before_params, replacement="")

        changes: dict[str, object] = {"asynchronous": asynchronous, "whitespace_after_def": _single_space(), "whitespace_after_name": _no_space(), "whitespace_before_params": whitespace_before_params, "params": params, "returns": returns}

        if self._fn_has_type_params:
            type_params = getattr(updated_node, "type_parameters", None)
            if type_params is not None:
                changes["type_parameters"] = type_params.visit(flattener)

        if self._fn_has_ws_after_type_params:
            changes["whitespace_after_type_parameters"] = _no_space()

        if self._fn_has_ws_before_colon:
            changes["whitespace_before_colon"] = _no_space()

        result = updated_node.with_changes(**changes)

        self._record_comments(flattener.extracted_comments)
        comments = self._comment_stack.pop()
        if comments:
            comment_lines = _make_comment_empty_lines(comments)
            if result.decorators:
                result = result.with_changes(lines_after_decorators=comment_lines + tuple(result.lines_after_decorators))
            else:
                result = result.with_changes(leading_lines=comment_lines + tuple(result.leading_lines))
        return result

    def visit_ClassDef(self, node: cst.ClassDef, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef, ) -> cst.ClassDef:
        flattener = _SingleLineFlattener()
        new_decorators = tuple(d.visit(flattener) for d in updated_node.decorators)
        new_bases = tuple(b.visit(flattener) for b in updated_node.bases)
        new_keywords = tuple(k.visit(flattener) for k in updated_node.keywords)
        if self._class_has_type_params:
            type_params = getattr(updated_node, "type_parameters", None)
            new_type_params = type_params.visit(flattener) if type_params is not None else type_params
            self._record_comments(flattener.extracted_comments)
            result = updated_node.with_changes(decorators=new_decorators, bases=new_bases, keywords=new_keywords, type_parameters=new_type_params)
        else:
            self._record_comments(flattener.extracted_comments)
            result = updated_node.with_changes(decorators=new_decorators, bases=new_bases, keywords=new_keywords)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_If(self, node: cst.If, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_If(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_test = updated_node.test.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(test=new_test)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_Else(self, node: cst.Else, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Else(self, original_node, updated_node, ):
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_For(self, node: cst.For, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_For(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_target = updated_node.target.visit(flattener)
        new_iter = updated_node.iter.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(target=new_target, iter=new_iter)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_While(self, node: cst.While, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_While(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_test = updated_node.test.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(test=new_test)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_With(self, node: cst.With, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_With(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_items = tuple(item.visit(flattener) for item in updated_node.items)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(items=new_items)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_Try(self, node: cst.Try, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Try(self, original_node, updated_node, ):
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_TryStar(self, node: cst.TryStar, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_TryStar(self, original_node, updated_node, ):
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_ExceptHandler(self, node: cst.ExceptHandler, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_ExceptHandler(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_type = updated_node.type.visit(flattener) if updated_node.type is not None else None
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(type=new_type)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_ExceptStarHandler(self, node: cst.ExceptStarHandler, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_ExceptStarHandler(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_type = updated_node.type.visit(flattener) if updated_node.type is not None else None
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(type=new_type)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_Finally(self, node: cst.Finally, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Finally(self, original_node, updated_node, ):
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_Match(self, node: cst.Match, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Match(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_subject = updated_node.subject.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(subject=new_subject)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_MatchCase(self, node: cst.MatchCase, ) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_MatchCase(self, original_node, updated_node, ):
        flattener = _SingleLineFlattener()
        new_pattern = updated_node.pattern.visit(flattener)
        new_guard = updated_node.guard.visit(flattener) if updated_node.guard is not None else None
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(pattern=new_pattern, guard=new_guard)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    # --- lambda normalization (expression-level; cheap, no full subtree) --

    def leave_Lambda(self, original_node, updated_node, ):
        flattened = self._flatten_subtree(updated_node)
        params = flattened.params
        has_params = bool(params.posonly_params or not isinstance(params.posonly_ind, cst.MaybeSentinel) or params.params or not isinstance(params.star_arg, cst.MaybeSentinel) or params.kwonly_params or not isinstance(params.star_kwarg, cst.MaybeSentinel))
        changes: dict[str, object] = {"colon": flattened.colon.with_changes(whitespace_before=_no_space(), whitespace_after=_single_space())}
        if self._lambda_has_ws_after_lambda:
            changes["whitespace_after_lambda"] = _single_space() if has_params else _no_space()
        return flattened.with_changes(**changes)  # type: ignore[return-value]

    # --- indentation ------------------------------------------------------

    def leave_IndentedBlock(self, original_node, updated_node, ):
        return updated_node.with_changes(indent=None)

    def leave_Module(self, original_node, updated_node, ):
        return updated_node.with_changes(default_indent=" " * self.config.indent_width)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


class _SingleLineRuleVerifier(cst.CSTVisitor):
    """Verifies that every flattened construct actually occupies one line."""

    def __init__(self, ) -> None:
        super().__init__()
        self._single_line_depth = 0
        self.violations: list[str] = []

    def _enter(self, ) -> None:
        self._single_line_depth += 1

    def _exit(self, ) -> None:
        self._single_line_depth -= 1

    def visit_ParenthesizedWhitespace(self, node: cst.ParenthesizedWhitespace, ) -> bool | None:
        if self._single_line_depth > 0:
            self.violations.append("Found multi-line ParenthesizedWhitespace inside single-line construct.")
        return True

    def visit_SimpleWhitespace(self, node: cst.SimpleWhitespace, ) -> bool | None:
        if self._single_line_depth > 0 and ("\n" in node.value or "\r" in node.value):
            self.violations.append("Found newline inside SimpleWhitespace within single-line construct.")
        return True

    def visit_SimpleStatementLine(self, node, ):
        self._enter()
        return True

    def leave_SimpleStatementLine(self, node, ):
        self._exit()

    def visit_SimpleStatementSuite(self, node, ):
        self._enter()
        return True

    def leave_SimpleStatementSuite(self, node, ):
        self._exit()

    def visit_Call(self, node, ):
        self._enter()
        return True

    def leave_Call(self, node, ):
        self._exit()

    def visit_Subscript(self, node, ):
        self._enter()
        return True

    def leave_Subscript(self, node, ):
        self._exit()

    def visit_List(self, node, ):
        self._enter()
        return True

    def leave_List(self, node, ):
        self._exit()

    def visit_Dict(self, node, ):
        self._enter()
        return True

    def leave_Dict(self, node, ):
        self._exit()

    def visit_Tuple(self, node, ):
        self._enter()
        return True

    def leave_Tuple(self, node, ):
        self._exit()

    def visit_Set(self, node, ):
        self._enter()
        return True

    def leave_Set(self, node, ):
        self._exit()

    def visit_ListComp(self, node, ):
        self._enter()
        return True

    def leave_ListComp(self, node, ):
        self._exit()

    def visit_SetComp(self, node, ):
        self._enter()
        return True

    def leave_SetComp(self, node, ):
        self._exit()

    def visit_DictComp(self, node, ):
        self._enter()
        return True

    def leave_DictComp(self, node, ):
        self._exit()

    def visit_GeneratorExp(self, node, ):
        self._enter()
        return True

    def leave_GeneratorExp(self, node, ):
        self._exit()

    def visit_Lambda(self, node, ):
        self._enter()
        return True

    def leave_Lambda(self, node, ):
        self._exit()

    def _check_header_fields(self, node: cst.CSTNode, field_names: Sequence[str], ) -> None:
        sub = _SingleLineRuleVerifier()
        sub._single_line_depth = 1
        for name in field_names:
            val = getattr(node, name, None)
            if val is None or isinstance(val, cst.MaybeSentinel):
                continue
            if isinstance(val, cst.CSTNode):
                val.visit(sub)
            elif isinstance(val, (list, tuple)):
                for item in val:
                    if isinstance(item, cst.CSTNode):
                        item.visit(sub)
        self.violations.extend(sub.violations)

    def visit_FunctionDef(self, node: cst.FunctionDef, ) -> bool | None:
        header_verifier = _SingleLineRuleVerifier()
        header_verifier._single_line_depth = 1
        if _ws_has_newline(node.whitespace_after_def) or _ws_has_newline(node.whitespace_after_name):
            self.violations.append(f"FunctionDef {node.name.value!r} header whitespace contains newline.")
        if _ws_has_newline(node.whitespace_before_params):
            self.violations.append(f"FunctionDef {node.name.value!r} whitespace_before_params contains newline.")
        if hasattr(node, "whitespace_before_colon") and _ws_has_newline(getattr(node, "whitespace_before_colon")):
            self.violations.append(f"FunctionDef {node.name.value!r} whitespace_before_colon contains newline.")
        if node.asynchronous is not None:
            node.asynchronous.visit(header_verifier)
        if hasattr(node, "type_parameters") and getattr(node, "type_parameters") is not None:
            getattr(node, "type_parameters").visit(header_verifier)
        node.params.visit(header_verifier)
        if node.returns is not None:
            node.returns.visit(header_verifier)
        self.violations.extend(header_verifier.violations)
        return True

    def visit_ClassDef(self, node: cst.ClassDef, ) -> bool | None:
        fields: list[str] = ["decorators", "bases", "keywords"]
        if hasattr(node, "type_parameters"):
            fields.append("type_parameters")
        self._check_header_fields(node, fields)
        return True

    def visit_If(self, node, ):
        self._check_header_fields(node, ["test"])
        return True

    def visit_For(self, node, ):
        self._check_header_fields(node, ["target", "iter"])
        return True

    def visit_While(self, node, ):
        self._check_header_fields(node, ["test"])
        return True

    def visit_With(self, node, ):
        self._check_header_fields(node, ["items"])
        return True

    def visit_ExceptHandler(self, node, ):
        self._check_header_fields(node, ["type"])
        return True

    def visit_ExceptStarHandler(self, node, ):
        self._check_header_fields(node, ["type"])
        return True

    def visit_Match(self, node, ):
        self._check_header_fields(node, ["subject"])
        return True

    def visit_MatchCase(self, node, ):
        self._check_header_fields(node, ["pattern", "guard"])
        return True


def verify_formatted_code(original_bytes: bytes, formatted_bytes: bytes, ) -> None:
    """Verify syntax, AST semantic equivalence, and formatting rules before writing."""

    try:
        formatted_ast = ast.parse(formatted_bytes)
    except SyntaxError as exc:
        raise VerificationError(f"Formatted code failed Python AST parsing: {exc}") from exc

    try:
        original_ast = ast.parse(original_bytes)
    except SyntaxError as exc:
        raise VerificationError(f"Original code failed Python AST parsing: {exc}") from exc

    if ast.dump(original_ast) != ast.dump(formatted_ast):
        raise VerificationError("AST mismatch detected between original and formatted code.")

    try:
        verified_module = cst.parse_module(formatted_bytes)
    except cst.ParserSyntaxError as exc:
        raise VerificationError(f"Formatted code failed LibCST round-trip parsing: {exc}") from exc

    verifier = _SingleLineRuleVerifier()
    verified_module.visit(verifier)
    if verifier.violations:
        raise VerificationError("; ".join(verifier.violations))


def format_source_bytes(raw_bytes: bytes, config: FormatterConfig, ) -> bytes:
    """Format Python source bytes using LibCST and return verified formatted bytes."""
    module = cst.parse_module(raw_bytes)
    transformer = CustomFormatterTransformer(config)
    formatted_module = module.visit(transformer)
    formatted_bytes = formatted_module.bytes
    if config.verify:
        verify_formatted_code(raw_bytes, formatted_bytes)
    return formatted_bytes


# ---------------------------------------------------------------------------
# File I/O + worker
# ---------------------------------------------------------------------------


def _find_long_lines(formatted_bytes: bytes, encoding: str, max_line_length: int, ) -> tuple[int, ...]:
    text = formatted_bytes.decode(encoding, errors="replace")
    return tuple(idx for idx, line in enumerate(text.splitlines(), start=1) if len(line) > max_line_length)


def _atomic_write(path: Path, data: bytes, ) -> None:
    """Write atomically: temp file in same dir, fsync, replace."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_output(path: Path, data: bytes, config: FormatterConfig, ) -> str | None:
    """Write the formatted bytes; return backup path if one was created."""
    backup_path: str | None = None
    if config.backup:
        bak = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, bak)
        backup_path = str(bak)
    if config.atomic:
        _atomic_write(path, data)
    else:
        path.write_bytes(data)
    return backup_path


def _process_file_worker(args: tuple[str, FormatterConfig], ) -> FileResult:
    file_path_str, config = args
    file_path = Path(file_path_str)
    started = time.perf_counter()
    try:
        raw_bytes = file_path.read_bytes()
        parsed = cst.parse_module(raw_bytes)
        encoding = parsed.encoding or "utf-8"

        formatted_bytes = format_source_bytes(raw_bytes, config)
        changed = formatted_bytes != raw_bytes

        diff_text = ""
        if changed and config.show_diff:
            orig_lines = raw_bytes.decode(encoding, errors="replace").splitlines(keepends=True)
            new_lines = formatted_bytes.decode(encoding, errors="replace").splitlines(keepends=True)
            diff_lines = difflib.unified_diff(orig_lines, new_lines, fromfile=f"a/{file_path_str}", tofile=f"b/{file_path_str}")
            diff_text = "".join(_colorize_diff_line(line, config.use_color) for line in diff_lines)

        long_lines = (_find_long_lines(formatted_bytes, encoding, config.max_line_length) if config.warn_line_length else ())

        backup_path: str | None = None
        if changed and config.write_inplace and not config.check_only and not config.show_diff:
            backup_path = _write_output(file_path, formatted_bytes, config)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return FileResult(path=file_path_str, changed=changed, elapsed_ms=elapsed_ms, diff_text=diff_text, long_line_numbers=long_lines, backup_path=backup_path)
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return FileResult(path=file_path_str, changed=False, elapsed_ms=elapsed_ms, error=str(exc))


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _is_excluded(path: Path, patterns: Sequence[str], ) -> bool:
    if not patterns:
        return False
    text = str(path)
    name = path.name
    for pat in patterns:
        if fnmatch.fnmatch(text, pat) or fnmatch.fnmatch(name, pat):
            return True
    return False


def discover_python_files(inputs: Sequence[str], *, extensions: Sequence[str] = DEFAULT_EXTENSIONS, exclude: Sequence[str] = (), ) -> list[Path]:
    """Resolve input files/directories into a sorted, deduplicated list of Python files."""

    exts = tuple(e if e.startswith(".") else f".{e}" for e in extensions)
    targets = [Path(p) for p in inputs] if inputs else [Path(".")]
    seen: set[Path] = set()
    files: list[Path] = []

    for target in targets:
        if not target.exists():
            raise FileNotFoundError(f"Input path does not exist: {target}")
        if target.is_file():
            if _is_excluded(target, exclude):
                continue
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(target)
        elif target.is_dir():
            for root, dirnames, filenames in os.walk(target):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".dist-info") and not _is_excluded(Path(root) / d, exclude))
                for filename in sorted(filenames):
                    if not filename.endswith(exts):
                        continue
                    candidate = Path(root) / filename
                    if _is_excluded(candidate, exclude):
                        continue
                    resolved = candidate.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        files.append(candidate)
    return sorted(files, key=lambda p, : str(p))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ifmt", description=("Format Python files using LibCST with horizontal (single-line) constructs: " "function defs, calls, subscripts, comprehensions, collections, and all compound " "statement headers are collapsed onto one line. Indent width 4, max line length 120."))
    parser.add_argument("paths", nargs="*", default=[], help="Files or directories to format (defaults to '.' recursively).")
    parser.add_argument("--indent-width", type=int, default=DEFAULT_INDENT_WIDTH, help=f"Indentation width in spaces (default: {DEFAULT_INDENT_WIDTH}).")
    parser.add_argument("--max-line-length", type=int, default=DEFAULT_MAX_LINE_LENGTH, help=f"Maximum line length threshold (default: {DEFAULT_MAX_LINE_LENGTH}).")
    parser.add_argument("-w", "--write", action="store_true", default=True, help="Edit files in-place (enabled by default).")
    parser.add_argument("-c", "--check", action="store_true", help="Check if files are formatted without modifying them.")
    parser.add_argument("--diff", action="store_true", help="Print unified diffs for files that would change without modifying them.")
    parser.add_argument("--color", nargs="?", choices=("auto", "always", "never"), const="always", default="auto", help="Colorize diff and status output: auto, always, or never (default: auto).")
    parser.add_argument("--no-color", action="store_const", const="never", dest="color", help="Disable colored output (equivalent to --color=never).")
    parser.add_argument("--warn-line-length", action="store_true", help="Warn about lines exceeding --max-line-length.")
    parser.add_argument("-j", "--jobs", "--max-workers", dest="jobs", type=int, default=0, help="Number of parallel worker processes (default: CPU count).")
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress non-error status output.")
    # --- new flags ---
    parser.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="Skip files/dirs matching this glob (repeatable).")
    parser.add_argument("--extensions", default=",".join(DEFAULT_EXTENSIONS), help="Comma-separated file extensions to consider (default: .py).")
    parser.add_argument("--stdin", action="store_true", help="Read source from stdin and write formatted result to stdout.")
    parser.add_argument("--backup", action="store_true", help="Write <file>.bak before overwriting in place.")
    parser.add_argument("--atomic", action="store_true", help="Write in-place atomically (temp file + rename).")
    parser.add_argument("--fail-fast", action="store_true", help="Stop on the first verification error.")
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable JSON summary on stdout.")
    parser.add_argument("--no-verify", action="store_true", help="Skip AST/CST verification (faster, less safe).")
    parser.add_argument("--time", dest="collect_timing", action="store_true", help="Report per-file timings in the summary.")
    parser.add_argument("--list-files", action="store_true", help="Print the resolved file list and exit.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _run_stdin_mode(config: FormatterConfig, stdout_color: bool, stderr_color: bool, ) -> int:
    raw = sys.stdin.buffer.read()
    try:
        formatted = format_source_bytes(raw, config)
    except Exception as exc:  # noqa: BLE001
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} stdin: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(formatted)
    sys.stdout.buffer.flush()
    return 0


def main(argv: Sequence[str] | None = None, ) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    stdout_color = _supports_color(sys.stdout, args.color)
    stderr_color = _supports_color(sys.stderr, args.color)

    if args.indent_width < 1:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} --indent-width must be >= 1", file=sys.stderr)
        return 2
    if args.max_line_length < 1:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} --max-line-length must be >= 1", file=sys.stderr)
        return 2

    extensions = tuple(e.strip() for e in args.extensions.split(",") if e.strip()) or DEFAULT_EXTENSIONS

    # stdin mode is exclusive with filesystem discovery.
    if args.stdin:
        if args.paths:
            tag = _style("[error]", _ANSI_RED, stderr_color)
            print(f"{tag} --stdin cannot be combined with positional paths", file=sys.stderr)
            return 2
        stdin_config = FormatterConfig(indent_width=args.indent_width, max_line_length=args.max_line_length, write_inplace=False, check_only=False, show_diff=False, warn_line_length=False, color_mode=args.color, use_color=False, quiet=True, verify=not args.no_verify, backup=False, atomic=False, exclude=tuple(args.exclude), extensions=extensions)
        return _run_stdin_mode(stdin_config, stdout_color, stderr_color)

    try:
        files = discover_python_files(args.paths, extensions=extensions, exclude=tuple(args.exclude))
    except FileNotFoundError as exc:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} {exc}", file=sys.stderr)
        return 2

    if args.list_files:
        for p in files:
            print(p)
        return 0

    if not files:
        if not args.quiet and not args.json:
            print("No Python files found.")
        return 0

    write_inplace = args.write and not args.check and not args.diff
    config = FormatterConfig(indent_width=args.indent_width, max_line_length=args.max_line_length, write_inplace=write_inplace, check_only=args.check, show_diff=args.diff, warn_line_length=args.warn_line_length, color_mode=args.color, use_color=stdout_color, quiet=args.quiet or args.json, verify=not args.no_verify, backup=args.backup, atomic=args.atomic, exclude=tuple(args.exclude), extensions=extensions, fail_fast=args.fail_fast, collect_timing=args.collect_timing)

    if config.check_only and not config.quiet:
        print("Checking formatting...")

    work_items = [(str(path), config) for path in files]
    use_parallel = len(work_items) > 1 and args.jobs != 1
    results: list[FileResult] = []

    if use_parallel:
        max_workers = min(args.jobs if args.jobs > 0 else (os.cpu_count() or 1), len(work_items))
        with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_process_file_worker, item) for item in work_items]
            for fut in concurrent.futures.as_completed(futures):
                res = fut.result()
                results.append(res)
                if config.fail_fast and res.error is not None:
                    for pending in futures:
                        pending.cancel()
                    break
    else:
        for item in work_items:
            res = _process_file_worker(item)
            results.append(res)
            if config.fail_fast and res.error is not None:
                break

    # Stable output ordering by path.
    results.sort(key=lambda r, : r.path)

    changed_paths: list[str] = []
    error_count = 0
    total_ms = 0.0

    for res in results:
        total_ms += res.elapsed_ms
        if res.error is not None:
            error_count += 1
            if not args.json:
                tag = _style("[error]", _ANSI_RED, stderr_color)
                print(f"{tag} {res.path}: {res.error}", file=sys.stderr)
            continue

        if not args.json and res.long_line_numbers:
            lines_str = ", ".join(str(n) for n in res.long_line_numbers)
            tag = _style("[warn]", _ANSI_YELLOW, stderr_color)
            print(f"{tag} {res.path}: lines exceeding {config.max_line_length} chars: {lines_str}", file=sys.stderr)

        if not args.json and res.diff_text:
            sys.stdout.write(res.diff_text)

        if res.changed:
            changed_paths.append(res.path)

        if args.json or config.quiet or config.show_diff:
            continue

        if config.check_only:
            if res.changed:
                tag = _style("[warn]", _ANSI_YELLOW, stdout_color)
                print(f"{tag} {res.path}")
        else:
            ms_str = f"{round(res.elapsed_ms)}ms"
            if res.changed:
                print(f"{res.path} {ms_str}")
            else:
                unchanged_line = _style(f"{res.path} {ms_str} (unchanged)", _ANSI_DIM, stdout_color)
                print(unchanged_line)

    if config.check_only and not config.quiet and not args.json:
        if changed_paths:
            tag = _style("[warn]", _ANSI_YELLOW, stdout_color)
            noun = "file" if len(changed_paths) == 1 else "files"
            print(f"{tag} Code style issues found in {len(changed_paths)} {noun}. Run ifmt with --write to fix.")
        elif error_count == 0:
            print("All matched files use ifmt code style.")

    if args.json:
        summary = {"version": __version__, "files": [{"path": r.path, "changed": r.changed, "error": r.error, "elapsed_ms": round(r.elapsed_ms, 3), "long_lines": list(r.long_line_numbers), "backup_path": r.backup_path} for r in results], "changed_count": len(changed_paths), "error_count": error_count, "total_ms": round(total_ms, 3)}
        print(json.dumps(summary, indent=2))
    elif args.collect_timing and not config.quiet:
        print(f"Total: {round(total_ms)}ms across {len(results)} file(s).")

    if error_count > 0:
        return 1
    if config.check_only and changed_paths:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
