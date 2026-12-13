#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import ast
import concurrent.futures
import difflib
import os
import sys
import time

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

import libcst as cst
from dh import SKIP_DIRS

DEFAULT_INDENT_WIDTH: int = 4
DEFAULT_MAX_LINE_LENGTH: int = 120


class VerificationError(RuntimeError):
    """Raised when formatted code fails syntax, AST equivalence, or CST invariant checks."""


ColorMode = Literal["auto", "always", "never"]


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


@dataclass(frozen=True, slots=True)
class FileResult:
    path: str
    changed: bool
    elapsed_ms: float = 0.0
    error: str | None = None
    diff_text: str = ""
    long_line_numbers: tuple[int, ...] = ()


def _extract_comments_from_ws(ws: cst.CSTNode | cst.MaybeSentinel | None) -> list[cst.Comment]:
    comments: list[cst.Comment] = []
    if isinstance(ws, cst.ParenthesizedWhitespace):
        if ws.first_line.comment is not None:
            comments.append(ws.first_line.comment)
        for empty_line in ws.empty_lines:
            if empty_line.comment is not None:
                comments.append(empty_line.comment)
    return comments


def _ws_has_newline(ws: cst.CSTNode | cst.MaybeSentinel | None) -> bool:
    if isinstance(ws, cst.ParenthesizedWhitespace):
        return True
    if isinstance(ws, cst.SimpleWhitespace):
        return "\n" in ws.value or "\r" in ws.value
    return False


def _make_comment_empty_lines(comments: Sequence[cst.Comment]) -> tuple[cst.EmptyLine, ...]:
    return tuple(
        cst.EmptyLine(
            indent=True,
            whitespace=cst.SimpleWhitespace(""),
            comment=comment,
            newline=cst.Newline(),
        )
        for comment in comments
    )


def _single_space() -> cst.SimpleWhitespace:
    return cst.SimpleWhitespace(" ")


def _no_space() -> cst.SimpleWhitespace:
    return cst.SimpleWhitespace("")


def _comma_with_space() -> cst.Comma:
    return cst.Comma(whitespace_before=_no_space(), whitespace_after=_single_space())


def _comma_no_space() -> cst.Comma:
    return cst.Comma(whitespace_before=_no_space(), whitespace_after=_no_space())


def _is_set_or_frozenset_call(node: cst.Call) -> bool:
    if isinstance(node.func, cst.Name) and node.func.value in ("set", "frozenset"):
        return True
    if (
        isinstance(node.func, cst.Attribute)
        and isinstance(node.func.value, cst.Name)
        and node.func.value.value == "builtins"
        and node.func.attr.value in ("set", "frozenset")
    ):
        return True
    return False


_ANSI_RESET: str = "\033[0m"
_ANSI_BOLD: str = "\033[1m"
_ANSI_DIM: str = "\033[90m"
_ANSI_RED: str = "\033[31m"
_ANSI_GREEN: str = "\033[32m"
_ANSI_YELLOW: str = "\033[33m"
_ANSI_CYAN: str = "\033[36m"


def _supports_color(stream: object, mode: ColorMode) -> bool:

    if mode == "always":
        return True
    if mode == "never":
        return False
    if os.environ.get("NO_COLOR"):
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(callable(isatty) and isatty())


def _style(text: str, ansi: str, use_color: bool) -> str:
    if not use_color:
        return text
    return f"{ansi}{text}{_ANSI_RESET}"


def _colorize_diff_line(line: str, use_color: bool) -> str:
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


class _SingleLineFlattener(cst.CSTTransformer):
    """Flattens all line breaks inside a CST subtree onto a single line.

    Any inline or standalone comments inside collapsed ParenthesizedWhitespace nodes
    are collected into ``self.extracted_comments`` so the enclosing statement can
    preserve them immediately above the statement.
    """

    def __init__(self) -> None:
        super().__init__()
        self.extracted_comments: list[cst.Comment] = []

    def flatten_ws(
        self,
        ws: cst.BaseParenthesizableWhitespace,
        replacement: str = "",
    ) -> cst.SimpleWhitespace:
        self.extracted_comments.extend(_extract_comments_from_ws(ws))
        return cst.SimpleWhitespace(replacement)

    def leave_ParenthesizedWhitespace(
        self,
        original_node: cst.ParenthesizedWhitespace,
        updated_node: cst.ParenthesizedWhitespace,
    ) -> cst.SimpleWhitespace:
        self.extracted_comments.extend(_extract_comments_from_ws(updated_node))
        return _single_space()

    def leave_SimpleWhitespace(
        self,
        original_node: cst.SimpleWhitespace,
        updated_node: cst.SimpleWhitespace,
    ) -> cst.SimpleWhitespace:
        if "\n" in updated_node.value or "\r" in updated_node.value or "\\" in updated_node.value:
            return _single_space()
        return updated_node

    def leave_LeftParen(
        self,
        original_node: cst.LeftParen,
        updated_node: cst.LeftParen,
    ) -> cst.LeftParen:
        return updated_node.with_changes(whitespace_after=_no_space())

    def leave_RightParen(
        self,
        original_node: cst.RightParen,
        updated_node: cst.RightParen,
    ) -> cst.RightParen:
        return updated_node.with_changes(whitespace_before=_no_space())

    def leave_LeftSquareBracket(
        self,
        original_node: cst.LeftSquareBracket,
        updated_node: cst.LeftSquareBracket,
    ) -> cst.LeftSquareBracket:
        return updated_node.with_changes(whitespace_after=_no_space())

    def leave_RightSquareBracket(
        self,
        original_node: cst.RightSquareBracket,
        updated_node: cst.RightSquareBracket,
    ) -> cst.RightSquareBracket:
        return updated_node.with_changes(whitespace_before=_no_space())

    def leave_LeftCurlyBrace(
        self,
        original_node: cst.LeftCurlyBrace,
        updated_node: cst.LeftCurlyBrace,
    ) -> cst.LeftCurlyBrace:
        return updated_node.with_changes(whitespace_after=_no_space())

    def leave_RightCurlyBrace(
        self,
        original_node: cst.RightCurlyBrace,
        updated_node: cst.RightCurlyBrace,
    ) -> cst.RightCurlyBrace:
        return updated_node.with_changes(whitespace_before=_no_space())

    def leave_Dot(
        self,
        original_node: cst.Dot,
        updated_node: cst.Dot,
    ) -> cst.Dot:
        return updated_node.with_changes(whitespace_before=_no_space(), whitespace_after=_no_space())

    def leave_StarredElement(
        self,
        original_node: cst.StarredElement,
        updated_node: cst.StarredElement,
    ) -> cst.StarredElement:
        return updated_node.with_changes(whitespace_before_value=_no_space())

    def leave_StarredDictElement(
        self,
        original_node: cst.StarredDictElement,
        updated_node: cst.StarredDictElement,
    ) -> cst.StarredDictElement:
        return updated_node.with_changes(whitespace_before_value=_no_space())

    def leave_DictElement(
        self,
        original_node: cst.DictElement,
        updated_node: cst.DictElement,
    ) -> cst.DictElement:
        return updated_node.with_changes(
            whitespace_before_colon=_no_space(),
            whitespace_after_colon=_single_space(),
        )

    def leave_UnaryOperation(
        self,
        original_node: cst.UnaryOperation,
        updated_node: cst.UnaryOperation,
    ) -> cst.UnaryOperation:
        after_op = _single_space() if isinstance(updated_node.operator, cst.Not) else _no_space()
        return updated_node.with_changes(whitespace_after_operator=after_op)

    def leave_ConcatenatedString(
        self,
        original_node: cst.ConcatenatedString,
        updated_node: cst.ConcatenatedString,
    ) -> cst.ConcatenatedString:
        return updated_node.with_changes(whitespace_between=_single_space())

    def leave_Slice(
        self,
        original_node: cst.Slice,
        updated_node: cst.Slice,
    ) -> cst.Slice:
        changes: dict[str, cst.CSTNode | cst.MaybeSentinel] = {}
        for field in (
            "whitespace_before_first_colon",
            "whitespace_after_first_colon",
            "whitespace_before_second_colon",
            "whitespace_after_second_colon",
        ):
            val = getattr(updated_node, field, None)
            if val is not None and not isinstance(val, cst.MaybeSentinel):
                changes[field] = _no_space()
        return updated_node.with_changes(**changes) if changes else updated_node

    def _normalize_sequence_elements(
        self,
        elements: Sequence[cst.BaseElement],
        *,
        keep_single_trailing_comma: bool = False,
    ) -> tuple[cst.BaseElement, ...]:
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

    def leave_List(
        self,
        original_node: cst.List,
        updated_node: cst.List,
    ) -> cst.List:
        return updated_node.with_changes(
            elements=self._normalize_sequence_elements(updated_node.elements),
        )

    def leave_Set(
        self,
        original_node: cst.Set,
        updated_node: cst.Set,
    ) -> cst.Set:
        return updated_node.with_changes(
            elements=self._normalize_sequence_elements(updated_node.elements),
        )

    def leave_Tuple(
        self,
        original_node: cst.Tuple,
        updated_node: cst.Tuple,
    ) -> cst.Tuple:
        return updated_node.with_changes(
            elements=self._normalize_sequence_elements(
                updated_node.elements,
                keep_single_trailing_comma=True,
            ),
        )

    def leave_Dict(
        self,
        original_node: cst.Dict,
        updated_node: cst.Dict,
    ) -> cst.Dict:
        elements = updated_node.elements
        total = len(elements)
        normalized: list[cst.BaseDictElement] = []
        for idx, elem in enumerate(elements):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            normalized.append(elem.with_changes(comma=comma))
        return updated_node.with_changes(elements=tuple(normalized))

    def leave_Call(
        self,
        original_node: cst.Call,
        updated_node: cst.Call,
    ) -> cst.Call:
        total = len(updated_node.args)
        normalized_args: list[cst.Arg] = []
        for idx, arg in enumerate(updated_node.args):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            equal = (
                cst.AssignEqual(whitespace_before=_no_space(), whitespace_after=_no_space())
                if arg.keyword is not None
                else arg.equal
            )
            normalized_args.append(
                arg.with_changes(
                    whitespace_after_star=_no_space(),
                    whitespace_after_arg=_no_space(),
                    equal=equal,
                    comma=comma,
                )
            )
        return updated_node.with_changes(
            whitespace_after_func=_no_space(),
            whitespace_before_args=_no_space(),
            args=tuple(normalized_args),
        )

    def leave_Subscript(
        self,
        original_node: cst.Subscript,
        updated_node: cst.Subscript,
    ) -> cst.Subscript:
        total = len(updated_node.slice)
        normalized_slice: list[cst.SubscriptElement] = []
        for idx, item in enumerate(updated_node.slice):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            normalized_slice.append(item.with_changes(comma=comma))
        return updated_node.with_changes(
            whitespace_after_value=_no_space(),
            slice=tuple(normalized_slice),
        )

    def leave_TypeParameters(
        self,
        original_node: cst.TypeParameters,
        updated_node: cst.TypeParameters,
    ) -> cst.TypeParameters:
        total = len(updated_node.params)
        normalized: list[cst.TypeParam] = []
        for idx, tparam in enumerate(updated_node.params):
            comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if idx < total - 1 else cst.MaybeSentinel.DEFAULT
            normalized.append(tparam.with_changes(comma=comma))
        return updated_node.with_changes(params=tuple(normalized))

    def leave_Lambda(
        self,
        original_node: cst.Lambda,
        updated_node: cst.Lambda,
    ) -> cst.Lambda:
        params = updated_node.params
        has_params = bool(
            params.posonly_params
            or not isinstance(params.posonly_ind, cst.MaybeSentinel)
            or params.params
            or not isinstance(params.star_arg, cst.MaybeSentinel)
            or params.kwonly_params
            or not isinstance(params.star_kwarg, cst.MaybeSentinel)
        )
        changes: dict[str, object] = {
            "colon": updated_node.colon.with_changes(
                whitespace_before=_no_space(),
                whitespace_after=_single_space(),
            )
        }
        if hasattr(updated_node, "whitespace_after_lambda"):
            changes["whitespace_after_lambda"] = _single_space() if has_params else _no_space()
        return updated_node.with_changes(**changes)

    def _normalize_param(self, param: cst.Param, has_next: bool) -> cst.Param:
        annotation = param.annotation
        if annotation is not None:
            annotation = annotation.with_changes(
                whitespace_before_indicator=_no_space(),
                whitespace_after_indicator=_single_space(),
            )

        equal = param.equal
        if param.default is not None:
            if annotation is not None:
                equal = cst.AssignEqual(
                    whitespace_before=_single_space(),
                    whitespace_after=_single_space(),
                )
            else:
                equal = cst.AssignEqual(
                    whitespace_before=_no_space(),
                    whitespace_after=_no_space(),
                )

        comma: cst.Comma | cst.MaybeSentinel = _comma_with_space() if has_next else cst.MaybeSentinel.DEFAULT
        return param.with_changes(
            whitespace_after_star=_no_space(),
            annotation=annotation,
            equal=equal,
            whitespace_after_param=_no_space(),
            comma=comma,
        )

    def leave_Parameters(
        self,
        original_node: cst.Parameters,
        updated_node: cst.Parameters,
    ) -> cst.Parameters:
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
            posonly_ind = posonly_ind.with_changes(
                whitespace_after=_no_space(),
                comma=_comma_with_space() if after_posonly else cst.MaybeSentinel.DEFAULT,
            )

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

        return updated_node.with_changes(
            posonly_params=posonly_params,
            posonly_ind=posonly_ind,
            params=tuple(params_list),
            star_arg=star_arg,
            kwonly_params=tuple(kwonly_list),
            star_kwarg=star_kwarg,
        )


class CustomFormatterTransformer(cst.CSTTransformer):
    """Module-level LibCST transformer enforcing horizontal (single-line) constructs.

    Flattens every expression, statement, call, subscript, comprehension,
    collection literal, decorator, function header, and compound-statement header
    onto a single line. Block structure (indentation) is preserved.
    """

    def __init__(self, config: FormatterConfig) -> None:
        super().__init__()
        self.config = config
        self._comment_stack: list[list[cst.Comment]] = []

    def _push_comment_scope(self) -> None:
        self._comment_stack.append([])

    def _pop_and_attach_leading_lines(self, node: cst.CSTNode) -> cst.CSTNode:
        comments = self._comment_stack.pop()
        if not comments or not hasattr(node, "leading_lines"):
            return node
        new_lines = _make_comment_empty_lines(comments) + tuple(getattr(node, "leading_lines"))
        return node.with_changes(leading_lines=new_lines)

    def _record_comments(self, comments: Sequence[cst.Comment]) -> None:
        if comments and self._comment_stack:
            self._comment_stack[-1].extend(comments)

    def _flatten_subtree(self, node: cst.CSTNode) -> cst.CSTNode:
        flattener = _SingleLineFlattener()
        flattened = node.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        return flattened

    # ------------------------------------------------------------------
    # Statement scopes for hoisted comments
    # ------------------------------------------------------------------

    def visit_SimpleStatementLine(self, node: cst.SimpleStatementLine) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_SimpleStatementLine(
        self,
        original_node: cst.SimpleStatementLine,
        updated_node: cst.SimpleStatementLine,
    ) -> cst.SimpleStatementLine:
        flattened = self._flatten_subtree(updated_node)
        return self._pop_and_attach_leading_lines(flattened)  # type: ignore[return-value]

    def visit_Decorator(self, node: cst.Decorator) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Decorator(
        self,
        original_node: cst.Decorator,
        updated_node: cst.Decorator,
    ) -> cst.Decorator:
        flattened = self._flatten_subtree(updated_node)
        return self._pop_and_attach_leading_lines(flattened)  # type: ignore[return-value]

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_FunctionDef(
        self,
        original_node: cst.FunctionDef,
        updated_node: cst.FunctionDef,
    ) -> cst.FunctionDef:
        flattener = _SingleLineFlattener()

        params = updated_node.params.visit(flattener)

        returns = updated_node.returns
        if returns is not None:
            returns = returns.visit(flattener).with_changes(
                whitespace_before_indicator=_single_space(),
                whitespace_after_indicator=_single_space(),
            )

        asynchronous = updated_node.asynchronous
        if asynchronous is not None:
            asynchronous = asynchronous.with_changes(whitespace_after=_single_space())

        whitespace_before_params = flattener.flatten_ws(
            updated_node.whitespace_before_params,
            replacement="",
        )

        changes: dict[str, object] = {
            "asynchronous": asynchronous,
            "whitespace_after_def": _single_space(),
            "whitespace_after_name": _no_space(),
            "whitespace_before_params": whitespace_before_params,
            "params": params,
            "returns": returns,
        }

        if hasattr(updated_node, "type_parameters"):
            type_params = getattr(updated_node, "type_parameters")
            if type_params is not None:
                changes["type_parameters"] = type_params.visit(flattener)

        if hasattr(updated_node, "whitespace_after_type_parameters"):
            changes["whitespace_after_type_parameters"] = _no_space()

        if hasattr(updated_node, "whitespace_before_colon"):
            changes["whitespace_before_colon"] = _no_space()

        result = updated_node.with_changes(**changes)

        self._record_comments(flattener.extracted_comments)
        comments = self._comment_stack.pop()
        if comments:
            comment_lines = _make_comment_empty_lines(comments)
            if result.decorators:
                result = result.with_changes(
                    lines_after_decorators=comment_lines + tuple(result.lines_after_decorators)
                )
            else:
                result = result.with_changes(leading_lines=comment_lines + tuple(result.leading_lines))
        return result

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_ClassDef(
        self,
        original_node: cst.ClassDef,
        updated_node: cst.ClassDef,
    ) -> cst.ClassDef:
        flattener = _SingleLineFlattener()
        new_decorators = tuple(d.visit(flattener) for d in updated_node.decorators)
        new_bases = tuple(b.visit(flattener) for b in updated_node.bases)
        new_keywords = tuple(k.visit(flattener) for k in updated_node.keywords)
        type_params = getattr(updated_node, "type_parameters", None)
        new_type_params = type_params.visit(flattener) if type_params is not None else type_params
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(
            decorators=new_decorators,
            bases=new_bases,
            keywords=new_keywords,
            type_parameters=new_type_params,
        )
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_If(self, node: cst.If) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_If(
        self,
        original_node: cst.If,
        updated_node: cst.If,
    ) -> cst.If:
        flattener = _SingleLineFlattener()
        new_test = updated_node.test.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(test=new_test)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_Else(self, node: cst.Else) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Else(
        self,
        original_node: cst.Else,
        updated_node: cst.Else,
    ) -> cst.Else:
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_For(self, node: cst.For) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_For(
        self,
        original_node: cst.For,
        updated_node: cst.For,
    ) -> cst.For:
        flattener = _SingleLineFlattener()
        new_target = updated_node.target.visit(flattener)
        new_iter = updated_node.iter.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(target=new_target, iter=new_iter)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_While(self, node: cst.While) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_While(
        self,
        original_node: cst.While,
        updated_node: cst.While,
    ) -> cst.While:
        flattener = _SingleLineFlattener()
        new_test = updated_node.test.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(test=new_test)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_With(self, node: cst.With) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_With(
        self,
        original_node: cst.With,
        updated_node: cst.With,
    ) -> cst.With:
        flattener = _SingleLineFlattener()
        new_items = tuple(item.visit(flattener) for item in updated_node.items)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(items=new_items)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_Try(self, node: cst.Try) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Try(
        self,
        original_node: cst.Try,
        updated_node: cst.Try,
    ) -> cst.Try:
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_TryStar(self, node: cst.TryStar) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_TryStar(
        self,
        original_node: cst.TryStar,
        updated_node: cst.TryStar,
    ) -> cst.TryStar:
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_ExceptHandler(self, node: cst.ExceptHandler) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_ExceptHandler(
        self,
        original_node: cst.ExceptHandler,
        updated_node: cst.ExceptHandler,
    ) -> cst.ExceptHandler:
        flattener = _SingleLineFlattener()
        new_type = updated_node.type.visit(flattener) if updated_node.type is not None else None
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(type=new_type)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_ExceptStarHandler(self, node: cst.ExceptStarHandler) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_ExceptStarHandler(
        self,
        original_node: cst.ExceptStarHandler,
        updated_node: cst.ExceptStarHandler,
    ) -> cst.ExceptStarHandler:
        flattener = _SingleLineFlattener()
        new_type = updated_node.type.visit(flattener) if updated_node.type is not None else None
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(type=new_type)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_Finally(self, node: cst.Finally) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Finally(
        self,
        original_node: cst.Finally,
        updated_node: cst.Finally,
    ) -> cst.Finally:
        return self._pop_and_attach_leading_lines(updated_node)  # type: ignore[return-value]

    def visit_Match(self, node: cst.Match) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_Match(
        self,
        original_node: cst.Match,
        updated_node: cst.Match,
    ) -> cst.Match:
        flattener = _SingleLineFlattener()
        new_subject = updated_node.subject.visit(flattener)
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(subject=new_subject)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    def visit_MatchCase(self, node: cst.MatchCase) -> bool | None:
        self._push_comment_scope()
        return True

    def leave_MatchCase(
        self,
        original_node: cst.MatchCase,
        updated_node: cst.MatchCase,
    ) -> cst.MatchCase:
        flattener = _SingleLineFlattener()
        new_pattern = updated_node.pattern.visit(flattener)
        new_guard = updated_node.guard.visit(flattener) if updated_node.guard is not None else None
        self._record_comments(flattener.extracted_comments)
        result = updated_node.with_changes(pattern=new_pattern, guard=new_guard)
        return self._pop_and_attach_leading_lines(result)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Expression-level flattening (covers calls / subscripts / comprehensions
    # in positions not wrapped by a SimpleStatementLine)
    # ------------------------------------------------------------------

    def leave_Call(
        self,
        original_node: cst.Call,
        updated_node: cst.Call,
    ) -> cst.Call:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_Subscript(
        self,
        original_node: cst.Subscript,
        updated_node: cst.Subscript,
    ) -> cst.Subscript:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_ListComp(
        self,
        original_node: cst.ListComp,
        updated_node: cst.ListComp,
    ) -> cst.ListComp:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_SetComp(
        self,
        original_node: cst.SetComp,
        updated_node: cst.SetComp,
    ) -> cst.SetComp:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_DictComp(
        self,
        original_node: cst.DictComp,
        updated_node: cst.DictComp,
    ) -> cst.DictComp:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_GeneratorExp(
        self,
        original_node: cst.GeneratorExp,
        updated_node: cst.GeneratorExp,
    ) -> cst.GeneratorExp:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_Lambda(
        self,
        original_node: cst.Lambda,
        updated_node: cst.Lambda,
    ) -> cst.Lambda:
        flattened = self._flatten_subtree(updated_node)
        params = flattened.params
        has_params = bool(
            params.posonly_params
            or not isinstance(params.posonly_ind, cst.MaybeSentinel)
            or params.params
            or not isinstance(params.star_arg, cst.MaybeSentinel)
            or params.kwonly_params
            or not isinstance(params.star_kwarg, cst.MaybeSentinel)
        )
        changes: dict[str, object] = {
            "colon": flattened.colon.with_changes(
                whitespace_before=_no_space(),
                whitespace_after=_single_space(),
            )
        }
        if hasattr(flattened, "whitespace_after_lambda"):
            changes["whitespace_after_lambda"] = _single_space() if has_params else _no_space()
        return flattened.with_changes(**changes)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Collection literals (delegate to the generic flattener)
    # ------------------------------------------------------------------

    def leave_List(
        self,
        original_node: cst.List,
        updated_node: cst.List,
    ) -> cst.List:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_Dict(
        self,
        original_node: cst.Dict,
        updated_node: cst.Dict,
    ) -> cst.Dict:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_Tuple(
        self,
        original_node: cst.Tuple,
        updated_node: cst.Tuple,
    ) -> cst.Tuple:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    def leave_Set(
        self,
        original_node: cst.Set,
        updated_node: cst.Set,
    ) -> cst.Set:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # One-line compound suites (e.g. ``if x: pass``)
    # ------------------------------------------------------------------

    def leave_SimpleStatementSuite(
        self,
        original_node: cst.SimpleStatementSuite,
        updated_node: cst.SimpleStatementSuite,
    ) -> cst.SimpleStatementSuite:
        return self._flatten_subtree(updated_node)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Indentation normalization
    # ------------------------------------------------------------------

    def leave_IndentedBlock(
        self,
        original_node: cst.IndentedBlock,
        updated_node: cst.IndentedBlock,
    ) -> cst.IndentedBlock:
        return updated_node.with_changes(indent=None)

    def leave_Module(
        self,
        original_node: cst.Module,
        updated_node: cst.Module,
    ) -> cst.Module:
        return updated_node.with_changes(default_indent=" " * self.config.indent_width)


class _SingleLineRuleVerifier(cst.CSTVisitor):
    """Verifies that every flattened construct actually occupies one line.

    In addition to expression-level checks (calls, subscripts, comprehensions,
    collections) it also verifies that every ``SimpleStatementLine`` and every
    compound-statement *header* is free of newline whitespace.
    """

    def __init__(self) -> None:
        super().__init__()
        self._single_line_depth = 0
        self.violations: list[str] = []

    def _enter(self) -> None:
        self._single_line_depth += 1

    def _exit(self) -> None:
        self._single_line_depth -= 1

    def visit_ParenthesizedWhitespace(self, node: cst.ParenthesizedWhitespace) -> bool | None:
        if self._single_line_depth > 0:
            self.violations.append("Found multi-line ParenthesizedWhitespace inside single-line construct.")
        return True

    def visit_SimpleWhitespace(self, node: cst.SimpleWhitespace) -> bool | None:
        if self._single_line_depth > 0 and ("\n" in node.value or "\r" in node.value):
            self.violations.append("Found newline inside SimpleWhitespace within single-line construct.")
        return True

    # -- simple statements -------------------------------------------------

    def visit_SimpleStatementLine(self, node: cst.SimpleStatementLine) -> bool | None:
        self._enter()
        return True

    def leave_SimpleStatementLine(self, node: cst.SimpleStatementLine) -> None:
        self._exit()

    def visit_SimpleStatementSuite(self, node: cst.SimpleStatementSuite) -> bool | None:
        self._enter()
        return True

    def leave_SimpleStatementSuite(self, node: cst.SimpleStatementSuite) -> None:
        self._exit()

    # -- expressions -------------------------------------------------------

    def visit_Call(self, node: cst.Call) -> bool | None:
        self._enter()
        return True

    def leave_Call(self, node: cst.Call) -> None:
        self._exit()

    def visit_Subscript(self, node: cst.Subscript) -> bool | None:
        self._enter()
        return True

    def leave_Subscript(self, node: cst.Subscript) -> None:
        self._exit()

    def visit_List(self, node: cst.List) -> bool | None:
        self._enter()
        return True

    def leave_List(self, node: cst.List) -> None:
        self._exit()

    def visit_Dict(self, node: cst.Dict) -> bool | None:
        self._enter()
        return True

    def leave_Dict(self, node: cst.Dict) -> None:
        self._exit()

    def visit_Tuple(self, node: cst.Tuple) -> bool | None:
        self._enter()
        return True

    def leave_Tuple(self, node: cst.Tuple) -> None:
        self._exit()

    def visit_Set(self, node: cst.Set) -> bool | None:
        self._enter()
        return True

    def leave_Set(self, node: cst.Set) -> None:
        self._exit()

    def visit_ListComp(self, node: cst.ListComp) -> bool | None:
        self._enter()
        return True

    def leave_ListComp(self, node: cst.ListComp) -> None:
        self._exit()

    def visit_SetComp(self, node: cst.SetComp) -> bool | None:
        self._enter()
        return True

    def leave_SetComp(self, node: cst.SetComp) -> None:
        self._exit()

    def visit_DictComp(self, node: cst.DictComp) -> bool | None:
        self._enter()
        return True

    def leave_DictComp(self, node: cst.DictComp) -> None:
        self._exit()

    def visit_GeneratorExp(self, node: cst.GeneratorExp) -> bool | None:
        self._enter()
        return True

    def leave_GeneratorExp(self, node: cst.GeneratorExp) -> None:
        self._exit()

    def visit_Lambda(self, node: cst.Lambda) -> bool | None:
        self._enter()
        return True

    def leave_Lambda(self, node: cst.Lambda) -> None:
        self._exit()

    # -- compound-statement headers ----------------------------------------

    def _check_header_fields(self, node: cst.CSTNode, field_names: Sequence[str]) -> None:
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

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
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

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        fields: list[str] = ["decorators", "bases", "keywords"]
        if hasattr(node, "type_parameters"):
            fields.append("type_parameters")
        self._check_header_fields(node, fields)
        return True

    def visit_If(self, node: cst.If) -> bool | None:
        self._check_header_fields(node, ["test"])
        return True

    def visit_For(self, node: cst.For) -> bool | None:
        self._check_header_fields(node, ["target", "iter"])
        return True

    def visit_While(self, node: cst.While) -> bool | None:
        self._check_header_fields(node, ["test"])
        return True

    def visit_With(self, node: cst.With) -> bool | None:
        self._check_header_fields(node, ["items"])
        return True

    def visit_ExceptHandler(self, node: cst.ExceptHandler) -> bool | None:
        self._check_header_fields(node, ["type"])
        return True

    def visit_ExceptStarHandler(self, node: cst.ExceptStarHandler) -> bool | None:
        self._check_header_fields(node, ["type"])
        return True

    def visit_Match(self, node: cst.Match) -> bool | None:
        self._check_header_fields(node, ["subject"])
        return True

    def visit_MatchCase(self, node: cst.MatchCase) -> bool | None:
        self._check_header_fields(node, ["pattern", "guard"])
        return True


def verify_formatted_code(original_bytes: bytes, formatted_bytes: bytes) -> None:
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


def format_source_bytes(raw_bytes: bytes, config: FormatterConfig) -> bytes:
    """Format Python source bytes using LibCST and return verified formatted bytes."""
    module = cst.parse_module(raw_bytes)
    transformer = CustomFormatterTransformer(config)
    formatted_module = module.visit(transformer)
    formatted_bytes = formatted_module.bytes
    verify_formatted_code(raw_bytes, formatted_bytes)
    return formatted_bytes


def _find_long_lines(formatted_bytes: bytes, encoding: str, max_line_length: int) -> tuple[int, ...]:
    text = formatted_bytes.decode(encoding, errors="replace")
    return tuple(idx for idx, line in enumerate(text.splitlines(), start=1) if len(line) > max_line_length)


def _process_file_worker(args: tuple[str, FormatterConfig]) -> FileResult:

    file_path_str, config = args
    file_path = Path(file_path_str)
    print(f"processing {file_path.name}")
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
            diff_lines = difflib.unified_diff(
                orig_lines,
                new_lines,
                fromfile=f"a/{file_path_str}",
                tofile=f"b/{file_path_str}",
            )
            diff_text = "".join(_colorize_diff_line(line, config.use_color) for line in diff_lines)

        long_lines = (
            _find_long_lines(formatted_bytes, encoding, config.max_line_length) if config.warn_line_length else ()
        )

        if changed and config.write_inplace and not config.check_only and not config.show_diff:
            file_path.write_bytes(formatted_bytes)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return FileResult(
            path=file_path_str,
            changed=changed,
            elapsed_ms=elapsed_ms,
            diff_text=diff_text,
            long_line_numbers=long_lines,
        )
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return FileResult(path=file_path_str, changed=False, elapsed_ms=elapsed_ms, error=str(exc))


def discover_python_files(inputs: Sequence[str]) -> list[Path]:
    """Resolve input files/directories into a sorted, deduplicated list of Python files."""

    targets = [Path(p) for p in inputs] if inputs else [Path(".")]
    seen: set[Path] = set()
    files: list[Path] = []

    for target in targets:
        if not target.exists():
            raise FileNotFoundError(f"Input path does not exist: {target}")
        if target.is_file():
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(target)
        elif target.is_dir():
            for root, dirnames, filenames in os.walk(target):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".dist-info"))
                for filename in sorted(filenames):
                    if filename.endswith(".py"):
                        candidate = Path(root) / filename
                        resolved = candidate.resolve()
                        if resolved not in seen:
                            seen.add(resolved)
                            files.append(candidate)
    return sorted(files, key=lambda p: str(p))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="custom_formatter.py",
        description=(
            "Format Python files using LibCST with horizontal (single-line) constructs: "
            "function defs, calls, subscripts, comprehensions, collections, and all compound "
            "statement headers are collapsed onto one line. Indent width 4, max line length 120."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=[],
        help="Files or directories to format (defaults to '.' recursively).",
    )
    parser.add_argument(
        "--indent-width",
        type=int,
        default=DEFAULT_INDENT_WIDTH,
        help=f"Indentation width in spaces (default: {DEFAULT_INDENT_WIDTH}).",
    )
    parser.add_argument(
        "--max-line-length",
        type=int,
        default=DEFAULT_MAX_LINE_LENGTH,
        help=f"Maximum line length threshold (default: {DEFAULT_MAX_LINE_LENGTH}).",
    )
    parser.add_argument(
        "-w",
        "--write",
        action="store_true",
        default=True,
        help="Edit files in-place (enabled by default).",
    )
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="Check if files are formatted without modifying them.",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="Print unified diffs for files that would change without modifying them.",
    )
    parser.add_argument(
        "--color",
        nargs="?",
        choices=("auto", "always", "never"),
        const="always",
        default="auto",
        help="Colorize diff and status output: auto, always, or never (default: auto).",
    )
    parser.add_argument(
        "--no-color",
        action="store_const",
        const="never",
        dest="color",
        help="Disable colored output (equivalent to --color=never).",
    )
    parser.add_argument(
        "--warn-line-length",
        action="store_true",
        help="Warn about lines exceeding --max-line-length.",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=4,
        help="Number of parallel worker processes (default: CPU count).",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress non-error status output.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:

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

    try:
        files = discover_python_files(args.paths)
    except FileNotFoundError as exc:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} {exc}", file=sys.stderr)
        return 2

    if not files:
        if not args.quiet:
            print("No Python files found.")
        return 0

    write_inplace = args.write and not args.check and not args.diff
    config = FormatterConfig(
        indent_width=args.indent_width,
        max_line_length=args.max_line_length,
        write_inplace=write_inplace,
        check_only=args.check,
        show_diff=args.diff,
        warn_line_length=args.warn_line_length,
        color_mode=args.color,
        use_color=stdout_color,
        quiet=args.quiet,
    )

    if config.check_only and not config.quiet:
        print("Checking formatting...")

    work_items = [(str(path), config) for path in files]
    use_parallel = len(work_items) > 1 and args.jobs != 1
    if use_parallel:
        max_workers = min(args.jobs or (os.cpu_count() or 1), len(work_items))
        with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
            results = list(executor.map(_process_file_worker, work_items))
    else:
        results = [_process_file_worker(item) for item in work_items]

    changed_paths: list[str] = []
    error_count = 0

    for res in results:
        if res.error is not None:
            error_count += 1
            tag = _style("[error]", _ANSI_RED, stderr_color)
            print(f"{tag} {res.path}: {res.error}", file=sys.stderr)
            continue

        if res.long_line_numbers:
            lines_str = ", ".join(str(n) for n in res.long_line_numbers)
            tag = _style("[warn]", _ANSI_YELLOW, stderr_color)
            print(
                f"{tag} {res.path}: lines exceeding {config.max_line_length} chars: {lines_str}",
                file=sys.stderr,
            )

        if res.diff_text:
            sys.stdout.write(res.diff_text)

        if res.changed:
            changed_paths.append(res.path)

        if config.quiet or config.show_diff:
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

    if config.check_only and not config.quiet:
        if changed_paths:
            tag = _style("[warn]", _ANSI_YELLOW, stdout_color)
            noun = "file" if len(changed_paths) == 1 else "files"
            print(
                f"{tag} Code style issues found in {len(changed_paths)} {noun}. "
                f"Run custom_formatter.py with --write to fix."
            )
        elif error_count == 0:
            print("All matched files use custom_formatter code style.")

    if error_count > 0:
        return 1
    if config.check_only and changed_paths:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
