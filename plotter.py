#!/data/data/com.termux/files/usr/bin/env python
"""
Function plotter — refactored with argparse, safe AST evaluation,
discontinuity handling, and math-analysis flags.

basic usages:

# Basic plot
python plot.py 'f(x)=sin(x)'

# Custom range + resolution
python plot.py 'f(x)=x^2' --xmin -3 --xmax 3 -n 400

# Multiple curves + derivative
python plot.py 'f(x)=sin(x)' --also 'cos(x)' --also 'tan(x)' --derivative

# Analysis suite
python plot.py 'f(x)=x^3 - 3x + 1' --roots --derivative \
    --integral -2 2 --tangent 1 --points -2 -1 0 1 2

# Poles & asymptotes
python plot.py 'f(x)=1/x' --asymptotes --xmin -2 --xmax 2
python plot.py 'f(x)=tan(x)' --asymptotes

# Styled output
python plot.py 'f(x)=exp(-x^2)' --theme dark --color cyan \
    --format svg -o gaussian --title 'Gaussian' --dpi 200

# Riemann sum + data export
python plot.py 'f(x)=sin(x)' --riemann 12 --integral 0 3.14 --save-data

"""
from __future__ import annotations

import argparse
import ast
import difflib
import math
import operator
import os
import re
import shutil
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


# ---------------------------------------------------------------------------
# Function / constant namespace
# ---------------------------------------------------------------------------
CONSTANTS = {
    "pi": np.pi,
    "e": np.e,
    "tau": 2 * np.pi,
    "inf": np.inf,
    "nan": np.nan,
}


def _build_funcs():
    """Return the whitelist of allowed math functions."""
    try:
        from scipy import special as _sp
        erf, erfc = _sp.erf, _sp.erfc
        gamma, factorial = _sp.gamma, _sp.factorial
    except ImportError:
        erf = np.vectorize(math.erf, otypes=[float])
        erfc = np.vectorize(math.erfc, otypes=[float])

        def _g(v):
            try:
                return math.gamma(v)
            except (ValueError, OverflowError):
                return np.nan
        gamma = np.vectorize(_g, otypes=[float])

        def _f(v):
            try:
                return math.factorial(int(v))
            except (ValueError, OverflowError):
                return np.nan
        factorial = np.vectorize(_f, otypes=[float])

    def _log(x, base=None):
        if base is None:
            return np.log(x)
        return np.log(x) / np.log(base)

    def _heaviside(x, h0=0.5):
        return np.heaviside(x, h0)

    return {
        # trig
        "sin": np.sin, "cos": np.cos, "tan": np.tan,
        "arcsin": np.arcsin, "arccos": np.arccos, "arctan": np.arctan,
        "arctan2": np.arctan2,
        "sinh": np.sinh, "cosh": np.cosh, "tanh": np.tanh,
        "arcsinh": np.arcsinh, "arccosh": np.arccosh, "arctanh": np.arctanh,
        # exp / log
        "exp": np.exp, "sqrt": np.sqrt,
        "log": _log, "ln": np.log,
        "log10": np.log10, "log2": np.log2, "log1p": np.log1p,
        # misc
        "abs": np.abs, "floor": np.floor, "ceil": np.ceil,
        "sign": np.sign, "heaviside": _heaviside,
        "round": np.round,
        "min": np.minimum, "max": np.maximum,
        "minimum": np.minimum, "maximum": np.maximum,
        "clip": np.clip, "where": np.where,
        "sinc": np.sinc,
        # special
        "erf": erf, "erfc": erfc,
        "gamma": gamma, "factorial": factorial,
    }


# ---------------------------------------------------------------------------
# Safe expression evaluation (AST walker — no eval)
# ---------------------------------------------------------------------------
class EvalError(Exception):
    pass


_BIN_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub,
    ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.Pow: operator.pow, ast.Mod: operator.mod,
    ast.FloorDiv: operator.floordiv,
}

_CMP_OPS = {
    ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
}


def _safe_eval(node, env, funcs):
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body, env, funcs)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise EvalError(f"Unsupported constant: {node.value!r}")

    if isinstance(node, ast.Name):
        name = node.id
        if name in env:
            return env[name]
        if name in funcs:
            return funcs[name]
        candidates = list(env.keys()) + list(funcs.keys())
        suggestion = difflib.get_close_matches(name, candidates, n=1)
        hint = f" (did you mean '{suggestion[0]}'?)" if suggestion else ""
        raise EvalError(f"Unknown name '{name}'{hint}")

    if isinstance(node, ast.BinOp):
        op_cls = type(node.op)
        if op_cls not in _BIN_OPS:
            raise EvalError(f"Unsupported operator: {op_cls.__name__}")
        left = _safe_eval(node.left, env, funcs)
        right = _safe_eval(node.right, env, funcs)
        try:
            return _BIN_OPS[op_cls](left, right)
        except ZeroDivisionError:
            return np.nan
        except (OverflowError, ValueError):
            return np.nan

    if isinstance(node, ast.UnaryOp):
        operand = _safe_eval(node.operand, env, funcs)
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.Not):
            return not operand
        raise EvalError(f"Unsupported unary op: {type(node.op).__name__}")

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise EvalError("Only simple function calls are allowed")
        fname = node.func.id
        if fname not in funcs:
            suggestion = difflib.get_close_matches(
                fname, list(funcs.keys()), n=1)
            hint = f" (did you mean '{suggestion[0]}'?)" if suggestion else ""
            raise EvalError(f"Unknown function '{fname}'{hint}")
        if node.keywords:
            raise EvalError("Keyword arguments are not supported")
        args = [_safe_eval(a, env, funcs) for a in node.args]
        try:
            return funcs[fname](*args)
        except ZeroDivisionError:
            return np.nan
        except (ValueError, OverflowError):
            return np.nan

    if isinstance(node, ast.IfExp):
        with np.errstate(all="ignore"):
            test = _safe_eval(node.test, env, funcs)
            body = _safe_eval(node.body, env, funcs)
            orelse = _safe_eval(node.orelse, env, funcs)
        if isinstance(test, (bool, np.bool_)):
            return body if test else orelse
        return np.where(test, body, orelse)

    if isinstance(node, ast.Compare):
        left = _safe_eval(node.left, env, funcs)
        result = None
        for op, comp in zip(node.ops, node.comparators):
            if type(op) not in _CMP_OPS:
                raise EvalError(
                    f"Unsupported comparison: {type(op).__name__}")
            right = _safe_eval(comp, env, funcs)
            cmp = _CMP_OPS[type(op)](left, right)
            result = cmp if result is None else (result & cmp)
            left = right
        return result

    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result = _safe_eval(node.values[0], env, funcs)
            for v in node.values[1:]:
                result = result & _safe_eval(v, env, funcs)
            return result
        if isinstance(node.op, ast.Or):
            result = _safe_eval(node.values[0], env, funcs)
            for v in node.values[1:]:
                result = result | _safe_eval(v, env, funcs)
            return result

    raise EvalError(f"Unsupported expression element: {type(node).__name__}")


# ---------------------------------------------------------------------------
# Expression preprocessing
# ---------------------------------------------------------------------------
def preprocess(expr: str, func_names: set[str]) -> str:
    """Convert ^ → **, insert implicit multiplication, etc."""
    expr = expr.strip().replace("^", "**")

    # --- spaces as multiplication ---
    expr = re.sub(r"(\d)\s+([a-zA-Z_])", r"\1*\2", expr)
    expr = re.sub(r"(\d)\s+(\()", r"\1*\2", expr)
    expr = re.sub(r"(\))\s+([a-zA-Z_(\d])", r"\1*\2", expr)

    def _space_ident(m):
        ident, right = m.group(1), m.group(2)
        if ident in func_names and right == "(":
            return f"{ident} {right}"
        return f"{ident}*{right}"

    expr = re.sub(
        r"([a-zA-Z_][a-zA-Z0-9_]*)\s+([a-zA-Z_(])", _space_ident, expr)

    # --- no-space implicit multiplication ---
    expr = re.sub(r"(\d)([a-zA-Z_(])", r"\1*\2", expr)
    expr = re.sub(r"(\))([a-zA-Z_(\d])", r"\1*\2", expr)

    def _ident_paren(m):
        ident = m.group(1)
        if ident in func_names:
            return ident + "("
        return ident + "*("

    expr = re.sub(r"([a-zA-Z_][a-zA-Z0-9_]*)(\()", _ident_paren, expr)
    return expr


def extract_expr(s: str) -> str:
    """Pull the RHS from 'f(x)=expr' or 'y=expr'; otherwise return as-is."""
    if "=" in s:
        lhs, rhs = s.split("=", 1)
        if re.match(r"^[a-zA-Z_]\w*\s*(\([^)]*\))?$", lhs.strip()):
            return rhs.strip()
    return s.strip()


def make_function(expr: str, funcs: dict):
    tree = ast.parse(expr, mode="eval")

    def f(x):
        env = dict(CONSTANTS)
        env["x"] = x
        return _safe_eval(tree, env, funcs)

    return f


def _scalar(f, x0):
    """Evaluate f at a scalar x0 and return a Python float."""
    result = f(np.array([x0]))
    arr = np.atleast_1d(np.asarray(result, dtype=float))
    return float(arr[0])


# ---------------------------------------------------------------------------
# Discontinuity detection
# ---------------------------------------------------------------------------
def insert_discontinuities(x, y):
    """Insert NaN gaps at detected discontinuities / poles."""
    y = np.asarray(y, dtype=float).copy()
    n = len(y)
    if n < 3:
        return x, y

    finite = np.isfinite(y)
    if finite.sum() < 3:
        return x, y

    y_range = np.nanmax(y) - np.nanmin(y)
    if not np.isfinite(y_range) or y_range == 0:
        return x, y

    # 1. Sign change across a large jump (odd poles: 1/x, tan(x))
    dy = np.diff(y)
    sign_change = y[:-1] * y[1:] < 0
    jump = sign_change & (np.abs(dy) > 0.25 * y_range)
    for i in np.where(jump)[0]:
        y[i + 1] = np.nan

    # 2. Isolated spikes (even poles: 1/x^2)
    w = 5
    spikes = np.zeros(n, dtype=bool)
    for i in range(n):
        if not np.isfinite(y[i]):
            continue
        lo, hi = max(0, i - w), min(n, i + w + 1)
        chunk = np.abs(y[lo:hi])
        chunk = np.delete(chunk, i - lo)
        chunk = chunk[np.isfinite(chunk)]
        if len(chunk) < 3:
            continue
        med = np.median(chunk)
        if med > 0 and abs(y[i]) > 10 * med and abs(y[i]) > 0.25 * y_range:
            spikes[i] = True
    y[spikes] = np.nan

    return x, y


# ---------------------------------------------------------------------------
# Root finding
# ---------------------------------------------------------------------------
def find_roots(x, y, f, tol=1e-9, max_iter=100):
    roots: list[float] = []
    finite = np.isfinite(y)

    # exact zeros
    for i in np.where(finite & (y == 0))[0]:
        roots.append(float(x[i]))

    # sign changes → bisection
    for i in range(len(y) - 1):
        if not (finite[i] and finite[i + 1]):
            continue
        if y[i] * y[i + 1] < 0:
            a, b = float(x[i]), float(x[i + 1])
            fa = float(y[i])
            for _ in range(max_iter):
                mid = (a + b) / 2
                try:
                    fmid = _scalar(f, mid)
                except Exception:
                    break
                if not np.isfinite(fmid) or abs(b - a) < tol:
                    break
                if fa == 0:
                    break
                if fa * fmid < 0:
                    b = mid
                else:
                    a, fa = mid, fmid
            roots.append((a + b) / 2)

    # dedupe (tolerance 1e-6)
    roots.sort()
    out: list[float] = []
    for r in roots:
        if not out or abs(r - out[-1]) > 1e-6:
            out.append(r)
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Plot f(x) from a CLI expression.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  plot.py 'f(x)=sin(x)'\n"
            "  plot.py 'f(x)=(x+1)/(x-1)' --xmin -5 --xmax 5\n"
            "  plot.py 'f(x)=sin(x)' --also 'cos(x)' --derivative\n"
            "  plot.py 'f(x)=x^2' --integral 0 2 --roots\n"
            "  plot.py 'f(x)=1/x' --asymptotes\n"
        ),
    )
    p.add_argument("expr", help="Function to plot, e.g. 'f(x)=sin(x)' or 'sin(x)'")
    p.add_argument("--version", action="version", version="plotter 2.0")

    # Range / sampling
    p.add_argument("--xmin", type=float, default=-10.0)
    p.add_argument("--xmax", type=float, default=10.0)
    p.add_argument("-n", "--samples", type=int, default=1000)

    # Output
    p.add_argument("-o", "--output", default="plot.png")
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--format", choices=["png", "svg", "pdf"])
    p.add_argument("--figsize", type=float, nargs=2, default=[10.0, 6.0],
                   metavar=("W", "H"))
    p.add_argument("--no-save", action="store_true")
    p.add_argument("--save-data", action="store_true")

    # Axes
    p.add_argument("--logx", action="store_true")
    p.add_argument("--logy", action="store_true")

    # Styling
    p.add_argument("-c", "--color", default="tab:blue")
    p.add_argument("-lw", "--linewidth", type=float, default=2.0)
    p.add_argument("--style", default="-")
    p.add_argument("--title")
    p.add_argument("--xlabel", default="x")
    p.add_argument("--ylabel", default="f(x)")
    p.add_argument("--no-grid", action="store_true")
    p.add_argument("--theme", choices=["light", "dark"], default="light")
    p.add_argument("--latex", action="store_true")

    # Math analysis
    p.add_argument("-d", "--derivative", action="store_true")
    p.add_argument("--integral", nargs=2, type=float, metavar=("A", "B"))
    p.add_argument("--roots", action="store_true")
    p.add_argument("--tangent", type=float, metavar="X0")
    p.add_argument("--secant", nargs=2, type=float, metavar=("X1", "X2"))
    p.add_argument("--riemann", type=int, metavar="N")
    p.add_argument("--points", nargs="+", type=float, metavar="X")
    p.add_argument("--table", action="store_true")
    p.add_argument("--asymptotes", action="store_true")

    # Multi-function
    p.add_argument("--also", action="append", default=[], metavar="EXPR",
                   help="extra function to overlay (repeatable)")

    return p.parse_args(argv)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
_EXTRA_COLORS = [
    "tab:orange", "tab:green", "tab:red",
    "tab:purple", "tab:brown", "tab:pink",
]


def main(argv=None):
    args = parse_args(argv)

    if args.samples < 2:
        print("Error: --samples must be >= 2")
        sys.exit(1)
    if args.logx and args.xmin <= 0:
        print("Error: --logx requires --xmin > 0")
        sys.exit(1)

    if args.theme == "dark":
        plt.style.use("dark_background")
    if args.latex:
        if shutil.which("latex"):
            plt.rcParams["text.usetex"] = True
        else:
            print("Warning: LaTeX not found; --latex ignored")

    funcs = _build_funcs()
    func_names = set(funcs.keys())

    # ---- parse main expression ----
    expr = extract_expr(args.expr)
    try:
        processed = preprocess(expr, func_names)
        f_main = make_function(processed, funcs)
    except SyntaxError as e:
        print(f"Syntax error in '{expr}': {e}")
        sys.exit(1)
    except EvalError as e:
        print(f"Error in '{expr}': {e}")
        sys.exit(1)

    # ---- parse --also expressions ----
    f_also: list[tuple[str, object]] = []
    for extra in args.also:
        e_expr = extract_expr(extra)
        try:
            e_proc = preprocess(e_expr, func_names)
            e_func = make_function(e_proc, funcs)
            f_also.append((e_expr, e_func))
        except (SyntaxError, EvalError) as e:
            print(f"Error in --also '{extra}': {e}")
            sys.exit(1)

    # ---- sample & evaluate ----
    x = np.linspace(args.xmin, args.xmax, args.samples)
    try:
        with np.errstate(all="ignore"):
            y = np.asarray(f_main(x), dtype=float)
    except EvalError as e:
        print(f"Error evaluating function: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"Error evaluating function: {e}")
        sys.exit(1)

    if y.ndim == 0:
        y = np.full_like(x, float(y))

    x, y = insert_discontinuities(x, y)

    y_clean = y[np.isfinite(y)]
    if len(y_clean) == 0:
        print("Error: function has no finite values in the given x-range")
        sys.exit(1)

    # ---- y-limits ----
    if args.logy:
        positive = y_clean[y_clean > 0]
        if len(positive) < 2:
            print("Warning: --logy requires positive values; disabling logy")
            args.logy = False
            y_min, y_max = np.percentile(y_clean, [1, 99])
        else:
            y_min, y_max = np.percentile(positive, [1, 99])
            y_min = max(y_min, 1e-12)
    else:
        y_min, y_max = np.percentile(y_clean, [1, 99])

    y_range = y_max - y_min if y_max != y_min else 10.0
    y_min -= y_range * 0.1
    y_max += y_range * 0.1

    # ---- figure ----
    plt.figure(figsize=tuple(args.figsize), dpi=args.dpi)

    # ---- main curve ----
    plt.plot(x, y, args.style, color=args.color,
             linewidth=args.linewidth, label=f"f(x) = {expr}")

    # ---- extra curves ----
    extra_colors = [c for c in _EXTRA_COLORS if c != args.color] or _EXTRA_COLORS
    for idx, (e_expr, e_func) in enumerate(f_also):
        try:
            with np.errstate(all="ignore"):
                y_e = np.asarray(e_func(x), dtype=float)
            if y_e.ndim == 0:
                y_e = np.full_like(x, float(y_e))
            _, y_e = insert_discontinuities(x, y_e)
            color = extra_colors[idx % len(extra_colors)]
            plt.plot(x, y_e, "--", color=color, linewidth=1.5,
                     label=f"g(x) = {e_expr}")
        except Exception as e:
            print(f"Warning: could not plot '{e_expr}': {e}")

    # ---- derivative ----
    if args.derivative:
        try:
            h = max((args.xmax - args.xmin) / args.samples * 1e-3, 1e-9)
            with np.errstate(all="ignore"):
                y_p = np.asarray(f_main(x + h), dtype=float)
                y_m = np.asarray(f_main(x - h), dtype=float)
            if y_p.ndim == 0:
                y_p = np.full_like(x, float(y_p))
            if y_m.ndim == 0:
                y_m = np.full_like(x, float(y_m))
            dy = (y_p - y_m) / (2 * h)
            _, dy = insert_discontinuities(x, dy)
            plt.plot(x, dy, "--", color="tab:red", linewidth=1.5,
                     label="f'(x)")
        except Exception as e:
            print(f"Warning: could not compute derivative: {e}")

    # ---- tangent line ----
    if args.tangent is not None:
        x0 = args.tangent
        try:
            h = 1e-6
            y0 = _scalar(f_main, x0)
            dy0 = (_scalar(f_main, x0 + h) - _scalar(f_main, x0 - h)) / (2 * h)
            xs = np.array([x0 - 2, x0 + 2])
            ys = y0 + dy0 * (xs - x0)
            plt.plot(xs, ys, ":", color="tab:green", linewidth=1.5,
                     label=f"tangent at x = {x0:g}")
            plt.scatter([x0], [y0], color="tab:green", zorder=5, s=40)
        except Exception as e:
            print(f"Warning: could not compute tangent: {e}")

    # ---- secant line ----
    if args.secant is not None:
        x1, x2 = args.secant
        try:
            y1 = _scalar(f_main, x1)
            y2 = _scalar(f_main, x2)
            if x2 != x1:
                slope = (y2 - y1) / (x2 - x1)
                xs = np.array([args.xmin, args.xmax])
                ys = y1 + slope * (xs - x1)
                plt.plot(xs, ys, ":", color="tab:purple", linewidth=1.5,
                         label=f"secant ({x1:g} → {x2:g})")
            plt.scatter([x1, x2], [y1, y2], color="tab:purple",
                        zorder=5, s=40)
        except Exception as e:
            print(f"Warning: could not compute secant: {e}")

    # ---- roots ----
    if args.roots:
        try:
            roots = find_roots(x, y, f_main)
            if roots:
                plt.scatter(roots, [0.0] * len(roots),
                            color="red", zorder=5, s=50,
                            label=f"roots ({len(roots)})")
                print(f"Roots: {roots}")
        except Exception as e:
            print(f"Warning: could not find roots: {e}")

    # ---- integral ----
    if args.integral is not None:
        a, b = args.integral
        try:
            mask = (x >= a) & (x <= b) & np.isfinite(y)
            xa, ya = x[mask], y[mask]
            if len(xa) >= 2:
                trap = getattr(np, "trapezoid", None) or np.trapz
                area = trap(ya, xa)
                plt.fill_between(xa, ya, 0, color=args.color, alpha=0.2,
                                 label=f"∫[{a:g},{b:g}] ≈ {area:.4f}")
                print(f"∫ from {a:g} to {b:g} ≈ {area:.6f}")
            else:
                print("Warning: not enough points in integral range")
        except Exception as e:
            print(f"Warning: could not compute integral: {e}")

    # ---- Riemann sum ----
    if args.riemann:
        try:
            n = args.riemann
            if n <= 0:
                raise ValueError("N must be positive")
            xs = np.linspace(args.xmin, args.xmax, n + 1)
            mids = 0.5 * (xs[:-1] + xs[1:])
            with np.errstate(all="ignore"):
                ys_mid = np.asarray(f_main(mids), dtype=float)
            if ys_mid.ndim == 0:
                ys_mid = np.full_like(mids, float(ys_mid))
            ys_mid = np.where(np.isfinite(ys_mid), ys_mid, 0.0)
            dx = xs[1] - xs[0]
            plt.bar(xs[:-1], ys_mid, width=dx, align="edge",
                    alpha=0.15, color="tab:cyan",
                    label=f"Riemann (n={n})")
        except Exception as e:
            print(f"Warning: could not draw Riemann sum: {e}")

    # ---- explicit points ----
    if args.points:
        try:
            pts = list(args.points)
            ys_pts = [_scalar(f_main, p) for p in pts]
            valid = [(p, yp) for p, yp in zip(pts, ys_pts) if np.isfinite(yp)]
            if valid:
                plt.scatter([v[0] for v in valid], [v[1] for v in valid],
                            color="black", zorder=6, s=50)
                for p, yp in valid:
                    plt.annotate(f"({p:g}, {yp:.4g})", (p, yp),
                                 textcoords="offset points", xytext=(5, 5),
                                 fontsize=8)
        except Exception as e:
            print(f"Warning: could not plot points: {e}")

    # ---- axes / labels / grid / scales ----
    plt.axhline(0, color="gray", linewidth=0.5)
    plt.axvline(0, color="gray", linewidth=0.5)
    plt.xlabel(args.xlabel)
    plt.ylabel(args.ylabel)
    plt.title(args.title or f"f(x) = {expr}")

    if not args.no_grid:
        plt.grid(True, alpha=0.3)

    if args.logx:
        plt.xscale("log")
    if args.logy:
        plt.yscale("log")

    plt.xlim(args.xmin, args.xmax)
    if args.logy:
        plt.ylim(max(y_min, 1e-12), y_max)
    else:
        plt.ylim(y_min, y_max)

    plt.legend(loc="best")

    # ---- save ----
    if not args.no_save:
        out = args.output
        if args.format:
            out = os.path.splitext(out)[0] + "." + args.format
        plt.savefig(out, dpi=args.dpi, bbox_inches="tight")
        print(f"✅ Plot saved as '{out}'")

    # ---- CSV ----
    if args.save_data:
        csv_path = os.path.splitext(args.output)[0] + ".csv"
        np.savetxt(csv_path, np.column_stack([x, y]),
                   delimiter=",", header="x,f(x)", comments="")
        print(f"✅ Data saved as '{csv_path}'")

    # ---- table ----
    if args.table:
        print(f"{'x':>12} {'f(x)':>18}")
        print("-" * 32)
        for xi, yi in zip(x, y):
            if np.isfinite(yi):
                print(f"{xi:>12.4f} {yi:>18.6g}")

    # ---- asymptotes summary ----
    if args.asymptotes:
        gaps = np.where(~np.isfinite(y))[0]
        if len(gaps):
            print("Detected discontinuities at x ≈ "
                  + ", ".join(f"{x[i]:.4g}" for i in gaps))
        else:
            print("No discontinuities detected")

    return 0


if __name__ == "__main__":
    sys.exit(main())
