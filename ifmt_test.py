#!/data/data/com.termux/files/usr/bin/env python
"""Pytest suite for ifmt.py.

Run with:  pytest ifmt_test.py
"""

from __future__ import annotations
import ast
import io
import os
import subprocess
import sys
import textwrap

import pytest


HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ifmt  # noqa: E402
from ifmt import (  # noqa: E402
    InvalidPython,
    VerificationError,
    format_bytes,
    format_source,
    main,
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def fmt(source: str) -> str:
    """Format a dedented snippet."""
    return format_source(textwrap.dedent(source).lstrip("\n"))


def run_cli(args, capsys):
    code = main([*args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --------------------------------------------------------------------------
# flattening
# --------------------------------------------------------------------------


def test_call_flattened():
    assert (
        fmt("""
        x = f(
            a,
            b,
        )
    """)
        == "x = f(a, b)\n"
    )


def test_trailing_comma_removed_from_call():
    assert fmt("x = f(\n    a,\n)\n") == "x = f(a)\n"


def test_comment_hoisted_above_statement():
    assert (
        fmt("""
        x = f(
            a,  # first
            b,
        )
    """)
        == "# first\nx = f(a, b)\n"
    )


def test_multiple_comments_hoisted_in_order():
    assert (
        fmt("""
        x = f(
            # one
            a,
            # two
            b,
        )
    """)
        == "# one\n# two\nx = f(a, b)\n"
    )


def test_comment_indentation_matches_statement():
    assert (
        fmt("""
        def f():
            return {
                # empty
            }
    """)
        == "def f():\n    # empty\n    return {}\n"
    )


def test_comment_hoisted_above_decorator():
    assert (
        fmt("""
        @app.route(
            "/x"  # the route
        )
        def f():
            pass
    """)
        == '# the route\n@app.route("/x")\ndef f():\n    pass\n'
    )


def test_trailing_comment_after_region_is_kept():
    assert (
        fmt("""
        x = f(
            a,
        )  # trailing
    """)
        == "x = f(a)  # trailing\n"
    )


def test_comment_only_region():
    assert (
        fmt("""
        x = f(
            # nothing to pass
        )
    """)
        == "# nothing to pass\nx = f()\n"
    )


def test_list_set_dict_tuple():
    assert (
        fmt("""
        a = [
            1,
            2,
        ]
        b = {
            1,
            2,
        }
        c = {
            "k": 1,
        }
        d = (
            1,
            2,
        )
    """)
        == 'a = [1, 2]\nb = {1, 2}\nc = {"k": 1}\nd = (1, 2)\n'
    )


def test_nested_collections():
    assert (
        fmt("""
        x = {
            "a": [1, 2],
            "b": (3, 4),
        }
    """)
        == 'x = {"a": [1, 2], "b": (3, 4)}\n'
    )


def test_star_unpacking():
    assert (
        fmt("""
        x = f(
            *args,
            **kwargs,
        )
        y = {
            **a,
            **b,
        }
    """)
        == "x = f(*args, **kwargs)\ny = {**a, **b}\n"
    )


def test_subscript_and_slices():
    assert (
        fmt("""
        x = data[
            1:2,
            ::3,
        ]
    """)
        == "x = data[1:2, ::3]\n"
    )


def test_subscript_tuple_key_keeps_comma():
    assert format_source("x[\n    1,\n]\n") == "x[1,]\n"
    assert format_source("x[\n    1,\n    2,\n]\n") == "x[1, 2]\n"


def test_single_element_tuple_keeps_comma():
    assert format_source("x = (1,)\n") == "x = (1,)\n"
    assert format_source("x = (\n    1,\n)\n") == "x = (1,)\n"
    assert format_source("x = (\n    1,\n    2,\n)\n") == "x = (1, 2)\n"


def test_single_element_call_loses_comma():
    assert format_source("x = f(\n    1,\n)\n") == "x = f(1)\n"
    assert format_source("x = f(\n    1,\n)\n") == "x = f(1)\n"


def test_function_definition():
    assert (
        fmt("""
        def f(
            a,
            b: int = 1,
            *,
            c,
            **kwargs,
        ) -> int:
            pass
    """)
        == "def f(a, b: int = 1, *, c, **kwargs) -> int:\n    pass\n"
    )


def test_function_type_parameters():
    assert (
        fmt("""
        def f[
            T,
            U: int,
        ](
            x,
        ) -> T:
            pass
    """)
        == "def f[T, U: int](x) -> T:\n    pass\n"
    )


def test_class_definition():
    assert (
        fmt("""
        class A(
            Base,
            metaclass=M,
        ):
            pass
    """)
        == "class A(Base, metaclass=M):\n    pass\n"
    )


def test_class_type_parameters():
    assert (
        fmt("""
        class A[
            T,
        ]:
            pass
    """)
        == "class A[T]:\n    pass\n"
    )


def test_compound_headers():
    assert fmt("""
        if (
            x
            and y
        ):
            pass
        for item in [
            1,
            2,
        ]:
            pass
        while (
            x
        ):
            pass
        with (
            open(f) as g,
        ):
            pass
        try:
            pass
        except (
            A,
            B,
        ):
            pass
    """) == (
        "if (x and y):\n"
        "    pass\n"
        "for item in [1, 2]:\n"
        "    pass\n"
        "while (x):\n"
        "    pass\n"
        "with (open(f) as g):\n"
        "    pass\n"
        "try:\n"
        "    pass\n"
        "except (A, B):\n"
        "    pass\n"
    )


def test_match_case():
    assert (
        fmt("""
        match x:
            case {
                "a": 1,
            }:
                pass
    """)
        == 'match x:\n    case {"a": 1}:\n        pass\n'
    )


def test_lambda():
    assert (
        fmt("""
        f = lambda x: [
            y
            for y in x
            if y
        ]
    """)
        == "f = lambda x: [y for y in x if y]\n"
    )


def test_comprehensions():
    assert (
        fmt("""
        a = [
            y
            for y in z
        ]
        b = {
            k: v
            for k, v in z
        }
        c = (
            y
            for y in z
        )
    """)
        == "a = [y for y in z]\nb = {k: v for k, v in z}\nc = (y for y in z)\n"
    )


def test_walrus_and_annotations():
    assert (
        fmt("""
        x = f(
            y := 1,
        )
    """)
        == "x = f(y := 1)\n"
    )


def test_fstrings_are_copied_verbatim():
    out = fmt("""
        x = f(
            f"{a!r:>{w}}",
            f'{f"{b}"}',
        )
    """)
    assert out == 'x = f(f"{a!r:>{w}}", f\'{f"{b}"}\')\n'


def test_multiline_string_content_preserved():
    out = fmt("""
        x = f(
            '''a
            b''',
        )
    """)
    assert "'''a\n    b'''" in out


def test_adjacent_strings_keep_space():
    assert (
        fmt("""
        x = f(
            "a"
            f"b{c}",
        )
    """)
        == 'x = f("a" f"b{c}")\n'
    )


def test_backslash_continuation():
    assert format_source("x = 1 + \\\n    2\n") == "x = 1 + 2\n"


def test_backslash_continuation_inside_call():
    assert format_source("x = f(1, \\\n    2)\n") == "x = f(1, 2)\n"


def test_single_line_code_is_untouched():
    src = "x = f( a , b )\n"
    assert format_source(src) == src


def test_blank_lines_inside_region_dropped():
    assert (
        fmt("""
        x = [
            1,

            2,
        ]
    """)
        == "x = [1, 2]\n"
    )


def test_statement_sharing_line_with_previous_region():
    assert (
        fmt("""
        f(
            a
        ); g(
            b
        )
    """)
        == "f(a); g(b)\n"
    )


def test_one_line_suite():
    assert (
        fmt("""
        if f(
            a
        ): g(
            b
        )
    """)
        == "if f(a): g(b)\n"
    )


def test_async_code():
    assert (
        fmt("""
        async def f():
            return [
                await g(
                    1,
                ),
            ]
    """)
        == "async def f():\n    return [await g(1)]\n"
    )


def test_nested_function_header():
    assert (
        fmt("""
        def outer():
            def inner(
                a,
                b,
            ):
                pass
    """)
        == "def outer():\n    def inner(a, b):\n        pass\n"
    )


def test_unicode_source():
    assert (
        fmt("""
        x = f(
            "héllo wörld",
        )
    """)
        == 'x = f("héllo wörld")\n'
    )


# --------------------------------------------------------------------------
# trailing comma and safety
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source, expected",
    [
        ("x = (1,)\n", "x = (1,)\n"),
        ("x = (1, 2,)\n", "x = (1, 2,)\n"),
        ("x[1,]\n", "x[1,]\n"),
        ("x[1, 2,]\n", "x[1, 2,]\n"),
        ("f(1,)\n", "f(1,)\n"),
        ("x = [1,]\n", "x = [1,]\n"),
        ("x = {1: 2,}\n", "x = {1: 2,}\n"),
        ("x = {1,}\n", "x = {1,}\n"),
        ("from x import (a,)\n", "from x import (a,)\n"),
        ("x = (\n    1,\n    2,\n)\n", "x = (1, 2)\n"),
        ("x = [\n    1,\n    2,\n]\n", "x = [1, 2]\n"),
        ("x = {\n    1: 2,\n}\n", "x = {1: 2}\n"),
        ("x = f(\n    1,\n)\n", "x = f(1)\n"),
        ("from x import (\n    a,\n)\n", "from x import (a)\n"),
    ],
)
def test_trailing_comma_safety(source, expected):
    out = format_source(source)
    assert out == expected
    assert ast.dump(ast.parse(source)) == ast.dump(ast.parse(out))


# --------------------------------------------------------------------------
# preservation properties
# --------------------------------------------------------------------------

CORPUS = [
    "x = f(\n    a,\n    b,\n)\n",
    "x = {\n    'a': 1,\n    'b': [\n        2,\n    ],\n}\n",
    "def f(\n    a,\n    b: int = 1,\n) -> int:\n    return a + b\n",
    "class A(\n    Base,\n):\n    pass\n",
    "if (\n    a\n    and b\n):\n    pass\n",
    "for i in [\n    1,\n    2,\n]:\n    pass\n",
    "while (\n    x\n):\n    pass\n",
    "with (\n    open(f) as g,\n):\n    pass\n",
    "try:\n    pass\nexcept (\n    A,\n    B,\n):\n    pass\n",
    "match x:\n    case {\n        'a': 1,\n    }:\n        pass\n",
    "f = lambda x: (\n    y\n    for y in x\n)\n",
    "x = [\n    y\n    for y in z\n    if y\n]\n",
    "x = f(\n    f'{a}',\n    f'{b!r:>{w}}',\n)\n",
    "x = f(\n    'a'\n    'b',\n)\n",
    "x = f(\n    *args,\n    **kwargs,\n)\n",
    "x = f(\n    a,  # one\n    b,  # two\n)\n",
    "def f():\n    return {\n        # empty\n    }\n",
    "@app.route(\n    '/x',  # route\n)\ndef f():\n    pass\n",
    "x = 1 + \\\n    2\n",
    "f(\n    a\n); g(\n    b\n)\n",
    "x = a[\n    1:2,\n    ::3,\n]\n",
    "x = f(\n    y := 1,\n)\n",
    "x = f(\n    -1,\n    +2,\n    ~3,\n)\n",
    "def f[\n    T,\n](\n    x,\n):\n    pass\n",
    "async def f():\n    return [\n        await g(\n            1,\n        ),\n    ]\n",
    "x = (\n    a\n    if b\n    else c\n)\n",
    "x = f(\n    'a)b(',\n    '# not a comment',\n)\n",
    "x = {\n    (1, 2): 3,\n}\n",
    "x = f(\n    f'''{y}''',\n)\n",
]


@pytest.mark.parametrize("source", CORPUS)
def test_preserves_ast_and_is_idempotent(source):
    out = format_source(source)
    assert ast.dump(ast.parse(source)) == ast.dump(ast.parse(out))
    assert format_source(out) == out


@pytest.mark.parametrize("source", CORPUS)
def test_verification_is_on_by_default(source):
    # Verification must not raise for valid rewrites.
    assert isinstance(format_source(source), str)


# --------------------------------------------------------------------------
# encodings, line endings, empty input
# --------------------------------------------------------------------------


def test_crlf_preserved():
    assert format_source("x = f(\r\n    a,\r\n)\r\n") == "x = f(a)\r\n"


def test_crlf_comment_hoist():
    out = format_source("x = f(\r\n    a,  # note\r\n)\r\n")
    assert out == "# note\r\nx = f(a)\r\n"


def test_no_trailing_newline_preserved():
    assert format_source("x = f(\n    a\n)") == "x = f(a)"


def test_empty_source():
    assert format_source("") == ""


def test_latin1_cookie_roundtrip():
    raw = "# -*- coding: latin-1 -*-\nx = f(\n    'é',\n)\n".encode("latin-1")
    out = format_bytes(raw)
    assert out.decode("latin-1") == "# -*- coding: latin-1 -*-\nx = f('é')\n"


def test_utf8_bom_preserved():
    raw = "﻿x = f(\n    a,\n)\n".encode("utf-8")
    out = format_bytes(raw)
    assert out.startswith(b"\xef\xbb\xbf")
    assert out.decode("utf-8-sig") == "x = f(a)\n"


def test_invalid_python_raises():
    with pytest.raises(InvalidPython):
        format_source("def f(:\n")


def test_verification_error_raises(monkeypatch):
    monkeypatch.setattr(ifmt, "_code_equal", lambda a, b: False)
    monkeypatch.setattr(ifmt, "same_ast", lambda a, b: False)
    with pytest.raises(VerificationError):
        format_source("x = f(\n    a,\n)\n")


def test_same_ast_utility():
    assert ifmt.same_ast(ast.parse("x = 1"), ast.parse("x = 1"))
    assert not ifmt.same_ast(ast.parse("x = 1"), ast.parse("x = 2"))


# --------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------


def test_discover_skips_cache_dirs_and_excludes(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "b.py").write_text("x = 1\n")
    (tmp_path / "skipme.py").write_text("x = 1\n")
    (tmp_path / "notes.txt").write_text("not python\n")
    found = ifmt.discover([str(tmp_path)], exclude=["skipme.py"])
    assert [os.path.basename(t.path) for t in found] == ["a.py"]


def test_discover_includes_pyi_and_shebang(tmp_path):
    (tmp_path / "a.pyi").write_text("x: int\n")
    script = tmp_path / "script"
    script.write_text("#!/usr/bin/env python3\nx = 1\n")
    found = ifmt.discover([str(tmp_path)])
    assert [os.path.basename(t.path) for t in found] == ["a.pyi", "script"]


def test_discover_rejects_missing_path(tmp_path):
    with pytest.raises(ValueError):
        ifmt.discover([str(tmp_path / "nope")])


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------


def test_cli_writes_in_place(tmp_path, capsys):
    path = tmp_path / "a.py"
    path.write_text("x = f(\n    a,\n)\n")
    code, out, err = run_cli([str(tmp_path), "-j", "1", "--color", "never"], capsys)
    assert code == 0
    assert path.read_text() == "x = f(a)\n"
    assert "[1/1]" in err
    assert "flattened" in err
    assert "Flattened 1/1" in err


def test_cli_reports_progress_per_file(tmp_path, capsys):
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("x = f(\n    a,\n)\n")
    code, _, err = run_cli([str(tmp_path), "-j", "1", "--color", "never"], capsys)
    assert code == 0
    assert "[1/2]" in err
    assert "[2/2]" in err
    assert err.count("flattened") == 2


def test_cli_check_clean_and_dirty(tmp_path, capsys):
    path = tmp_path / "a.py"
    path.write_text("x = f(\n    a,\n)\n")
    code, _, err = run_cli([str(path), "-c", "-j", "1", "--color", "never"], capsys)
    assert code == 1
    assert path.read_text() == "x = f(\n    a,\n)\n"
    assert "would flatten" in err
    assert main([str(path), "-j", "1", "--color", "never"]) == 0
    capsys.readouterr()
    code, _, err = run_cli([str(path), "-c", "-j", "1", "--color", "never"], capsys)
    assert code == 0
    assert "Would flatten 0/1" in err


def test_cli_diff_does_not_write(tmp_path, capsys):
    path = tmp_path / "a.py"
    original = "x = f(\n    a,\n)\n"
    path.write_text(original)
    code, out, err = run_cli([str(path), "-d", "-j", "1", "--color", "never"], capsys)
    assert code == 0
    assert "-x = f(" in out
    assert "+x = f(a)" in out
    assert path.read_text() == original


def test_cli_quiet(tmp_path, capsys):
    path = tmp_path / "a.py"
    path.write_text("x = f(\n    a,\n)\n")
    code, out, err = run_cli([str(path), "-q", "-j", "1"], capsys)
    assert code == 0
    assert out == "" and err == ""
    assert path.read_text() == "x = f(a)\n"


def test_cli_syntax_error_leaves_file_alone(tmp_path, capsys):
    path = tmp_path / "bad.py"
    path.write_text("def f(:\n")
    code, _, err = run_cli([str(path), "-j", "1", "--color", "never"], capsys)
    assert code == 1
    assert path.read_text() == "def f(:\n"
    assert "Invalid input" in err


def test_cli_warn_line_length(tmp_path, capsys):
    path = tmp_path / "long.py"
    path.write_text("x = f(\n    " + "a" * 100 + ",\n)\n")
    code, _, err = run_cli(
        [str(path), "-j", "1", "--color", "never", "--warn-line-length", "--max-line-length", "50"],
        capsys,
    )
    assert code == 0
    assert "lines exceeding 50 chars" in err


def test_cli_exclude(tmp_path, capsys):
    (tmp_path / "a.py").write_text("x = f(\n    a,\n)\n")
    (tmp_path / "b.py").write_text("x = f(\n    a,\n)\n")
    code, _, err = run_cli(
        [str(tmp_path), "-c", "-j", "1", "--color", "never", "--exclude", "b.py"],
        capsys,
    )
    assert code == 1
    assert "a.py" in err
    assert "b.py" not in err


def test_cli_no_verify(tmp_path, capsys):
    path = tmp_path / "a.py"
    path.write_text("x = f(\n    a,\n)\n")
    code, _, err = run_cli([str(path), "-j", "1", "--color", "never", "--no-verify"], capsys)
    assert code == 0
    assert path.read_text() == "x = f(a)\n"


def test_cli_stdin(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO(b"x = f(\n    a,\n)\n"), encoding="utf-8"),
    )
    code = main(["--stdin", "--color", "never"])
    out = capsys.readouterr().out
    assert code == 0
    assert out == "x = f(a)\n"


def test_cli_stdin_conflicts_with_paths(capsys):
    assert main(["--stdin", "x.py"]) == 2


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert ifmt.__version__ in capsys.readouterr().out


def test_cli_missing_path_returns_one(tmp_path, capsys):
    code, _, err = run_cli([str(tmp_path / "nope"), "-j", "1"], capsys)
    assert code == 1
    assert err


def test_cli_empty_file(tmp_path, capsys):
    path = tmp_path / "empty.py"
    path.write_text("")
    code, _, err = run_cli([str(path), "-j", "1", "--color", "never"], capsys)
    assert code == 0
    assert path.read_text() == ""
    assert "unchanged" in err


def test_cli_directory_recursive(tmp_path, capsys):
    nested = tmp_path / "pkg"
    nested.mkdir()
    (nested / "a.py").write_text("x = f(\n    a,\n)\n")
    code, _, err = run_cli([str(tmp_path), "-j", "1", "--color", "never"], capsys)
    assert code == 0
    assert (nested / "a.py").read_text() == "x = f(a)\n"


@pytest.mark.filterwarnings("ignore:This process.*:DeprecationWarning")
def test_cli_parallel_workers(tmp_path, capsys):
    for index in range(5):
        (tmp_path / f"m{index}.py").write_text(f"x{index} = f(\n    {index},\n)\n")
    code, _, err = run_cli([str(tmp_path), "-j", "2", "--color", "never"], capsys)
    assert code == 0
    assert "Flattened 5/5" in err
    for index in range(5):
        assert (tmp_path / f"m{index}.py").read_text() == f"x{index} = f({index})\n"


def test_cli_stdin_via_subprocess(tmp_path):
    result = subprocess.run(
        [sys.executable, os.path.join(HERE, "ifmt.py"), "--stdin", "--color", "never"],
        input=b"x = f(\n    a,\n)\n",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(tmp_path),
    )
    assert result.returncode == 0
    assert result.stdout == b"x = f(a)\n"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
