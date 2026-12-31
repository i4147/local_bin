#!/data/data/com.termux/files/usr/bin/env python
"""
similarity_report.py - find the scripts in a directory that do nearly the same job.

The tool reads every script under a directory (recursively; VCS, cache and
dependency folders are skipped), extracts *static* features only (nothing is
executed), scores candidate pairs and writes ``similarity_report.json``
(schema 1.1).

    python similarity_report.py                       # analyse "." -> ./similarity_report.json
    python similarity_report.py ~/bin -j 8            # explicit directory / worker count
    python similarity_report.py . --threshold 40      # stricter grouping
    python similarity_report.py . --compare old.json  # what changed since the previous report
    python similarity_report.py . --exact-only        # byte-identical duplicates only (fast)
    python similarity_report.py . --list-files        # show what would be analysed, then exit

Environment: Linux, Python 3.10+ (developed on 3.14).  Progress bars and tables
use ``rich`` when it is installed (``pip install rich``); without it the tool
falls back to plain text.  Everything else is the standard library.
Nothing is written except the report file (and --pairs-csv when asked); all
progress and summary output goes to stderr, so stdout stays machine-readable.

Method (in one paragraph)
-------------------------
Every file becomes a bag of IDF-weighted features: raw token k-grams (lex),
anonymised token k-grams (anon), AST node types / function shapes (ast, Python
only), called names (call), imports (imp), CLI flags (opt), doc/comment words
(word), file-name segments (stem) and defined names (def).  From these we
compute five pair-wise components - cos_all, containment, cos_api, cos_purpose
and name_sim - which are combined into a 0-100 score.  Candidate pairs come
from three inverted indexes (cos_all / cos_api / cos_purpose thresholds), from
normalised-filename variants and from an approximate token-containment index.
Pairs at or above --threshold form a graph that is clustered by frontier
expansion from the densest file, with a cohesion test and one conservative
refinement pass.
"""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import io
import json
import keyword
import math
import os
import platform
import re
import stat
import sys
import threading
import time
import tokenize
import zlib
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from fnmatch import fnmatch
from multiprocessing import get_all_start_methods, get_context
from typing import Any, Callable, Iterable, Sequence


__version__ = "1.1.0"
SCHEMA_VERSION = "1.1"

# --------------------------------------------------------------------------- #
# Tunables
# --------------------------------------------------------------------------- #
MAX_TOKENS = 50_000           # tokens per file used for shingles (very long files are truncated)
MAX_AST_CHARS = 2_000_000     # Python files larger than this skip the AST (lexical features only)
MAX_AST_NODES = 80_000        # AST nodes visited per file (matches the token cap for huge files)
MAX_FLAGS = 400               # CLI flags kept per file
MAX_WORD_TF = 20              # tf cap for a single word
NAME_BUCKET_MAX = 120         # filename-variant buckets larger than this are too generic to expand
DEFAULT_MAX_WORKERS = 16

SIGNAL_WEIGHTS: dict[str, float] = {
    "lex": 1.0, "anon": 0.7, "ast": 0.9, "call": 2.0,
    "imp": 2.2, "opt": 3.0, "word": 1.1, "stem": 3.2, "def": 1.2,
}
API_SIGNALS = frozenset({"call", "imp", "opt"})
PURPOSE_SIGNALS = frozenset({"call", "imp", "opt", "def", "word", "stem"})
SCORE_COMPONENTS = {
    "cos_all": "IDF cosine over lexical/structural/semantic features",
    "containment": "{k}-gram token overlap / smaller file (denominator at least {minc} shingles)",
    "cos_api": "cosine over imports, called APIs and CLI flags",
    "cos_purpose": "cosine over imports, calls, CLI flags, defined names, doc/comment words "
                   "and filename words (no code shingles)",
    "name_sim": "similarity of normalised, corpus-segmented filename stems",
}
MIN_CONTAINMENT_SHINGLES = 10  # containment denominator floor: tiny files cannot be "100% contained"
NAME_VARIANT_BOOST = 4.0      # points added when name_sim >= 0.72
COPY_BOOST = 8.0              # points added when containment >= 0.85
NEAR_DUP_CONTAINMENT = 0.85
NEAR_DUP_COS_ALL = 0.92

SKIP_DIRS = frozenset("""
__pycache__ .git .hg .svn .tox .nox .mypy_cache .pytest_cache .ruff_cache .cache .parcel-cache
.next .nuxt .output .svelte-kit .venv venv env envs .env node_modules bower_components site-packages
dist-info __pypackages__ .eggs .idea .vscode build dist target coverage htmlcov .ipynb_checkpoints .uv
""".split())

STOPWORDS = frozenset("""
a about above after again against all also am an and any are as at be because been before being below
between both but by can could did do does doing down during each else etc few for from further had has
have having he her here hers herself him himself his how i if in into is it its itself just me more
most my myself no nor not now of off on once only or other our ours ourselves out over own same she
should so some such than that the their theirs them themselves then there these they this those
through to too under until up very was we were what when where which while who whom why will with
you your yours yourself yourselves
""".split())

# File-name segments that carry no meaning on their own (dropped from normalised names).
GENERIC_SEGMENTS = frozenset("""
to py python tool tools toolkit script scripts cli cmd termux file files dir dirs util utils helper
helpers app main core base common gen new old my all from into with and for by of in on v version
""".split())

# Generic agent-noun / gerund vocabulary used to split compound file names when the
# corpus itself does not contain the words as separate tokens.
BUILTIN_WORDS = frozenset("""
to py python tool tools toolkit script scripts cli cmd util utils helper helpers termux file files dir
dirs from into with and for by of in on my new old all gen generator converter convert checker check
cleaner clean fixer fix finder find remover remove rm maker make mk builder build dump dumper extractor
extract detector detect counter count lister list renamer rename merger merge splitter split parser parse
viewer view preview downloader download uploader upload installer install reinstaller uninstaller updater
update reporter report formatter format minifier minify stripper strip replacer replace fetcher fetch get
setter set server client test tests tester main app core base common config configs manager manage editor
edit writer write reader read setup exporter export importer import copier copy mover move sorter sort
filter validator validate verifier verify backup restore sync syncer printer print scanner scan searcher
search typer type
""".split())

FLAG_RE = re.compile(r"(?<![\w-])(--[A-Za-z][\w-]+|--[A-Za-z]|-[A-Za-z])(?![\w-])")
LONG_FLAG_RE = re.compile(r"(?<![\w-])(--[A-Za-z][\w-]{2,})(?![\w-])")
WORD_RE = re.compile(r"[^\W\d_]+")
CALL_RE = re.compile(r"\b([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*\(")
_CODING_RE = re.compile(rb"coding[:=]\s*([-\w.]+)")
_RAW_TOK_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[^\W_]+")
_SPLIT_ALNUM_RE = re.compile(r"[^\W\d_]+|\d+")
_CHOP_LEN = 24  # longest dictionary piece tried by the file-name segmenter


def _log(msg: str) -> None:
    print(msg, file=sys.stderr)


# --------------------------------------------------------------------------- #
# Languages
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Lang:
    """Lexical rules for a non-Python language (regex based, best effort)."""

    name: str
    comments: str
    strings: str
    keywords: frozenset[str]
    def_re: str | None = None
    imp_re: str | None = None
    call: str = "generic"           # "generic": name followed by "(" ; "shell": command position
    extra_calls: str | None = None  # additional call pattern (e.g. PowerShell Verb-Noun)
    tokenizer: re.Pattern[str] = field(init=False, repr=False, compare=False)
    blank: re.Pattern[str] = field(init=False, repr=False, compare=False)
    def_compiled: re.Pattern[str] | None = field(init=False, repr=False, compare=False, default=None)
    imp_compiled: re.Pattern[str] | None = field(init=False, repr=False, compare=False, default=None)
    extra_compiled: re.Pattern[str] | None = field(init=False, repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        tok = re.compile(
            rf"(?P<comment>{self.comments})"
            rf"|(?P<string>{self.strings})"
            r"|(?P<number>\d[\w.]*)"
            r"|(?P<name>[A-Za-z_]\w*)"
            r"|(?P<nl>\n)"
            r"|[ \t\r\f\v]+"
            r"|(?P<op>[-+*/%=<>!~^&|?:;,.(){}\[\]@\\$`#])",
            re.S,
        )
        blank = re.compile(rf"(?:{self.comments})|(?:{self.strings})", re.S)
        object.__setattr__(self, "tokenizer", tok)
        object.__setattr__(self, "blank", blank)
        if self.def_re:
            object.__setattr__(self, "def_compiled", re.compile(self.def_re, re.M))
        if self.imp_re:
            object.__setattr__(self, "imp_compiled", re.compile(self.imp_re))
        if self.extra_calls:
            object.__setattr__(self, "extra_compiled", re.compile(self.extra_calls))


_SHELL_KW = frozenset("if then else elif fi for while until do done case esac in function select time coproc return".split())
_PERL_KW = frozenset("if elsif else unless while until for foreach last next redo sub return package use require my our local do eval die warn print printf open close split join keys values each exists defined undef scalar push pop shift unshift sort grep map chomp chdir exec system".split())
_RUBY_KW = frozenset("def end if elsif else unless while until for in do then begin rescue ensure class module return yield case when break next self nil true false and or not super alias attr_accessor attr_reader attr_writer puts print p require require_relative load raise lambda proc new".split())
_LUA_KW = frozenset("local function end if then else elseif for while do repeat until return break in and or not nil true false require print pairs ipairs".split())
_JS_KW = frozenset("break case catch class const continue debugger default delete do else export extends finally for function if import in instanceof let new return static super switch this throw try typeof var void while with yield async await of get set".split())
_PHP_KW = frozenset("function class public private protected static return if else elseif while for foreach as switch case default break continue echo print include require namespace use new try catch finally throw array isset unset empty true false null and or not".split())
_PS_KW = frozenset("function param if else elseif foreach for while switch return begin process end filter class enum using in try catch finally throw".split())
_R_KW = frozenset("if else for while function return in break next repeat library require source TRUE FALSE NULL NA".split())
_AWK_KW = frozenset("if else for while do break continue next exit return function in BEGIN END".split())
_TCL_KW = frozenset("if then else elseif for while foreach break continue return proc set puts expr switch catch eval".split())

_Q = r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
LANGS: dict[str, Lang] = {
    "shell": Lang(
        "shell", r"#[^\n]*", r"\"(?:\\.|[^\"\\\n])*\"|'[^'\n]*'", _SHELL_KW,
        def_re=r"^[ \t]*(?:function[ \t]+([A-Za-z_][\w-]*)|([A-Za-z_][\w-]*)[ \t]*\(\))",
        call="shell"),
    "perl": Lang(
        "perl", r"#[^\n]*", _Q, _PERL_KW,
        def_re=r"^\s*sub[ \t]+([A-Za-z_]\w*)",
        imp_re=r"^\s*use[ \t]+(?:constant[ \t]+)?([A-Za-z_][\w:]*)"),
    "ruby": Lang(
        "ruby", r"#[^\n]*", _Q, _RUBY_KW,
        def_re=r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!]?)",
        imp_re=r"\b(?:require|require_relative|load)\s+['\"]([^'\"]+)['\"]"),
    "lua": Lang(
        "lua", r"--\[\[.*?\]\]|--[^\n]*", _Q, _LUA_KW,
        def_re=r"\bfunction\s+([A-Za-z_][\w.]*)",
        imp_re=r"\b(?:require|dofile|loadfile)\s*\(?\s*['\"]([^'\"]+)['\"]"),
    "js": Lang(
        "js", r"//[^\n]*|/\*.*?\*/", _Q + r"|`(?:\\.|[^`\\])*`", _JS_KW,
        def_re=r"\b(?:function|class)\s+([A-Za-z_$][\w$]*)"
               r"|\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
               r"(?=\s*=\s*(?:async\s*)?(?:function\b|\(|[A-Za-z_$][\w$]*\s*=>))",
        imp_re=r"\bfrom\s*['\"]([^'\"]+)['\"]|\b(?:import|require)\s*\(?\s*['\"]([^'\"]+)['\"]"),
    "php": Lang(
        "php", r"//[^\n]*|#[^\n]*|/\*.*?\*/", _Q, _PHP_KW,
        def_re=r"\bfunction\s+([A-Za-z_]\w*)",
        imp_re=r"\b(?:require|require_once|include|include_once)\b\s*\(?\s*['\"]([^'\"]+)['\"]"),
    "powershell": Lang(
        "powershell", r"#[^\n]*|<\#.*?\#>", r"\"(?:`.|[^\"`])*\"|'[^'\n]*'", _PS_KW,
        def_re=r"\bfunction\s+([A-Za-z_][\w-]*)", call="shell",
        extra_calls=r"\b[A-Z][a-z]+-[A-Z]\w+\b"),
    "r": Lang(
        "r", r"#[^\n]*", _Q, _R_KW,
        def_re=r"\b([A-Za-z_.][\w.]*)\s*<-\s*function\b"),
    "awk": Lang("awk", r"#[^\n]*", r"\"(?:\\.|[^\"\\])*\"", _AWK_KW),
    "tcl": Lang(
        "tcl", r"#[^\n]*", r"\"(?:\\.|[^\"\\])*\"", _TCL_KW,
        def_re=r"^\s*proc\s+\{?([^}\s]+)\}?", call="shell"),
    "text": Lang("text", r"#[^\n]*|//[^\n]*", _Q, frozenset()),
}
_PY_STRINGS = (
    r"(?:'''|\"\"\")(?:\\.|[^\\])*?(?:'''|\"\"\")"
    r"|'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\""
)
PY_FALLBACK = Lang("python-regex", r"#[^\n]*", _PY_STRINGS, frozenset(keyword.kwlist))

LANG_BY_EXT: dict[str, str] = {
    ".py": "python", ".pyw": "python", ".pyi": "python",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".ksh": "shell", ".fish": "shell",
    ".pl": "perl", ".pm": "perl",
    ".rb": "ruby",
    ".js": "js", ".mjs": "js", ".cjs": "js", ".ts": "js", ".tsx": "js", ".jsx": "js",
    ".lua": "lua", ".r": "r", ".php": "php", ".awk": "awk",
    ".ps1": "powershell", ".psm1": "powershell", ".tcl": "tcl",
}

_SHEBANG_RULES: list[tuple[str, str]] = [
    ("python", "python"), ("perl", "perl"), ("ruby", "ruby"), ("lua", "lua"),
    ("node", "js"), ("nodejs", "js"), ("bun", "js"), ("deno", "js"), ("php", "php"),
    ("awk", "awk"), ("pwsh", "powershell"), ("tclsh", "tcl"), ("wish", "tcl"),
    ("bash", "shell"), ("zsh", "shell"), ("ksh", "shell"), ("fish", "shell"),
    ("dash", "shell"), ("ash", "shell"), ("sh", "shell"),
]


def shebang_lang(head: bytes) -> str | None:
    """Guess the language from a '#!' line (first bytes of the file)."""
    if not head.startswith(b"#!"):
        return None
    line = head.split(b"\n", 1)[0][:200].decode("utf-8", "replace").lower()
    words = re.findall(r"[a-z0-9_.+-]+", line)
    names = [w.rsplit("/", 1)[-1] for w in words[1:]]  # words after "#!"
    if names and re.fullmatch(r"python[\d.]*", names[0]):
        return "python"
    for token in names:
        for key, lang in _SHEBANG_RULES:
            if token == key or token.startswith(key):
                return lang
    return None


# --------------------------------------------------------------------------- #
# Tokenisers and feature extraction
# --------------------------------------------------------------------------- #
def tokenize_python(text: str) -> tuple[list[str], list[str], list[str]]:
    """Return (lexical tokens, anonymised tokens, comments).

    Falls back to a regex tokeniser when ``tokenize`` cannot handle the file.
    """
    lex: list[str] = []
    anon: list[str] = []
    comments: list[str] = []
    fstring_middle = getattr(tokenize, "FSTRING_MIDDLE", None)
    iskw = keyword.iskeyword
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            t = tok.type
            s = tok.string
            if t == tokenize.NAME:
                lex.append(s)
                anon.append(s if iskw(s) else "ID")
            elif t == tokenize.OP:
                lex.append(s)
                anon.append(s)
            elif t == tokenize.NUMBER:
                lex.append(s)
                anon.append("NUM")
            elif t == tokenize.STRING or (fstring_middle is not None and t == fstring_middle):
                lex.append("STR:" + s[:32])
                anon.append("STR")
            elif t == tokenize.COMMENT:
                comments.append(s)
            elif t == tokenize.NEWLINE or t == tokenize.NL:
                lex.append("\n")
                anon.append("\n")
            # INDENT / DEDENT / ENCODING / ENDMARKER / FSTRING_START / FSTRING_END: ignored
            if len(lex) >= MAX_TOKENS:
                break
        return lex, anon, comments
    except (tokenize.TokenError, SyntaxError, ValueError):
        return tokenize_generic(text, PY_FALLBACK)


def tokenize_generic(text: str, rule: Lang) -> tuple[list[str], list[str], list[str]]:
    lex: list[str] = []
    anon: list[str] = []
    comments: list[str] = []
    kw = rule.keywords
    append = lex.append
    aappend = anon.append
    for m in rule.tokenizer.finditer(text):
        kind = m.lastgroup
        if kind is None:          # whitespace
            continue
        s = m.group()
        if kind == "name":
            append(s)
            aappend(s if s in kw else "ID")
        elif kind == "op":
            append(s)
            aappend(s)
        elif kind == "string":
            append("STR:" + s[:32])
            aappend("STR")
        elif kind == "number":
            append(s)
            aappend("NUM")
        elif kind == "nl":
            append("\n")
            aappend("\n")
        elif kind == "comment":
            comments.append(s)
        if len(lex) >= MAX_TOKENS:
            break
    return lex, anon, comments


def _dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _is_docstring_stmt(s: ast.AST) -> bool:
    return isinstance(s, ast.Expr) and isinstance(s, ast.Constant) and isinstance(s.value.value, str)


_FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)


def python_ast_features(text: str, feats: Counter, words: list[str]) -> bool:
    """Fill ``feats`` with AST / call / import / flag features.  False when the file does not parse."""
    if len(text) > MAX_AST_CHARS:
        return True                      # too large to parse cheaply: lexical features only
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    seen = 0
    for node in ast.walk(tree):
        seen += 1
        if seen > MAX_AST_NODES:
            break
        feats[("ast", type(node).__name__)] += 1
        if isinstance(node, ast.Call):
            dn = _dotted(node.func)
            if dn:
                feats[("call", dn)] += 1
                if "." in dn:
                    feats[("call", dn.rsplit(".", 1)[1])] += 1
        elif isinstance(node, _FUNC_TYPES):
            feats[("def", node.name)] += 1
            doc = ast.get_docstring(node)
            if doc:
                words.append(doc)
            shape = [type(s).__name__ for s in node.body if not _is_docstring_stmt(s)]
            if shape:
                feats[("ast", "shape:" + ",".join(shape[:16]))] += 1
            calls = sorted({d for d in (_dotted(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)) if d})
            if calls:
                feats[("ast", "fcalls:" + ",".join(calls[:12]))] += 1
        elif isinstance(node, ast.ClassDef):
            feats[("def", node.name)] += 1
            doc = ast.get_docstring(node)
            if doc:
                words.append(doc)
        elif isinstance(node, ast.Module):
            doc = ast.get_docstring(node)
            if doc:
                words.append(doc)
        elif isinstance(node, ast.Import):
            for a in node.names:
                feats[("imp", a.name)] += 1
                if "." in a.name:
                    feats[("imp", a.name.split(".", 1)[0])] += 1
        elif isinstance(node, ast.ImportFrom):
            mod = "." * node.level + (node.module or "")
            if node.module:
                feats[("imp", mod)] += 1
            for a in node.names:
                feats[("imp", mod + "." + a.name)] += 1
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = node.value
            if 0 < len(s) <= 4000:
                for f in FLAG_RE.findall(s):
                    feats[("opt", f)] += 1
                if 3 <= s.count(" ") + 1 <= 80:
                    words.append(s)
    seen = 0
    for node in ast.walk(tree):
        seen += 1
        if seen > MAX_AST_NODES:
            break
        if isinstance(node, (ast.stmt, ast.ExceptHandler)):
            for ch in ast.iter_child_nodes(node):
                feats[("ast", f"{type(node).__name__}>{type(ch).__name__}")] += 1
    return True


def _first_group(m: re.Match[str]) -> str | None:
    for g in m.groups():
        if g:
            return g
    return None


def _blank_out(m: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", m.group())


def generic_calls(text: str, keywords: frozenset[str]) -> list[str]:
    out: list[str] = []
    for m in CALL_RE.finditer(text):
        name = m.group(1)
        if name in keywords:
            continue
        out.append(name)
        if "." in name:
            out.append(name.rsplit(".", 1)[1])
    return out


_ASSIGN_RE = re.compile(r"^[A-Za-z_]\w*=")
_REDIR_RE = re.compile(r"\d*(?:<>?|>&|<&)\d*|&>")
_CMD_NAME_RE = re.compile(r"[A-Za-z_][\w.+-]*")
_CHUNK_SPLIT_RE = re.compile(r"\|\||&&|[|;&`]|\$\(|\(\(")
_SKIP_CHUNK = frozenset({"for", "select", "case", "[", "[[", "]", "]]", "}", ")", ";;", "esac", "fi",
                         "done", "&", "{"})
_SKIP_WORD = frozenset({
    "if", "while", "until", "then", "do", "else", "elif", "!", "time", "exec", "command", "builtin",
    "nocorrect", "function", "(", "in", "nohup", "sudo", "nice", "env", "xargs",
})


def shell_commands(text: str) -> list[str]:
    """Names invoked in command position (first word of each simple command)."""
    out: list[str] = []
    text = text.replace("\\\n", " ")
    for line in text.split("\n"):
        for chunk in _CHUNK_SPLIT_RE.split(line):
            words = chunk.replace("{", " { ").replace("}", " } ").split()
            i, n = 0, len(words)
            while i < n:
                w = words[i]
                if w in _SKIP_CHUNK:
                    break
                if w in _SKIP_WORD or _ASSIGN_RE.match(w):
                    i += 1
                    continue
                if _REDIR_RE.fullmatch(w):
                    i += 2
                    continue
                if w[0] in "$-<>=#%^~+*?!\"":
                    break
                name = w.rsplit("/", 1)[-1].strip("()")
                if _CMD_NAME_RE.fullmatch(name):
                    out.append(name)
                break
    return out


def generic_features(text: str, rule: Lang, feats: Counter, comments: list[str]) -> None:
    stripped = rule.blank.sub(_blank_out, text)
    if rule.def_compiled is not None:
        for m in rule.def_compiled.finditer(stripped):
            name = _first_group(m)
            if name:
                feats[("def", name)] += 1
    if rule.imp_compiled is not None:
        for m in rule.imp_compiled.finditer(text):
            name = _first_group(m)
            if name:
                feats[("imp", name)] += 1
    calls = shell_commands(stripped) if rule.call == "shell" else generic_calls(stripped, rule.keywords)
    if rule.extra_compiled is not None:
        calls += rule.extra_compiled.findall(stripped)
    for c in calls:
        feats[("call", c)] += 1
    flags = set(FLAG_RE.findall(stripped))
    for c in comments:
        flags.update(LONG_FLAG_RE.findall(c))
    for f in sorted(flags)[:MAX_FLAGS]:
        feats[("opt", f)] += 1


def add_words(feats: Counter, texts: Iterable[str]) -> None:
    counts: Counter[str] = Counter()
    for t in texts:
        for w in WORD_RE.findall(t):
            if len(w) >= 3:
                w = w.lower()
                if w not in STOPWORDS:
                    counts[w] += 1
    for w, n in counts.items():
        feats[("word", w)] += n if n < MAX_WORD_TF else MAX_WORD_TF


def decode_bytes(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    m = _CODING_RE.search(data[:400])
    if m:
        try:
            return data.decode(m.group(1).decode("ascii", "replace"), "replace")
        except (LookupError, ValueError):
            pass
    return data.decode("latin-1")


def count_lines(text: str) -> int:
    return text.count("\n") + (0 if not text or text.endswith("\n") else 1)


def shingle_hashes(tokens: list[str], k: int, salt: bytes = b"") -> set[int]:
    """k-gram hashes of a token sequence (rolling 64-bit polynomial hash, stable across processes)."""
    n = len(tokens)
    if n < k:
        return set()
    cache: dict[str, int] = {}
    ids: list[int] = []
    for t in tokens:
        v = cache.get(t)
        if v is None:
            b = salt + t.encode("utf-8", "surrogatepass")
            v = (zlib.crc32(b) << 32) | zlib.adler32(b)
            cache[t] = v
        ids.append(v)
    base = 0x100000001B3
    mask = (1 << 64) - 1
    top = pow(base, k - 1, 1 << 64)
    out: set[int] = set()
    add = out.add
    h = 0
    for i in range(n):
        if i >= k:
            h = (h - ids[i - k] * top) & mask
        h = (h * base + ids[i]) & mask
        if i >= k - 1:
            add(h)
    return out


# --------------------------------------------------------------------------- #
# File model and extraction
# --------------------------------------------------------------------------- #
@dataclass
class FileInfo:
    idx: int
    path: str
    rel: str
    lang: str
    size: int = 0
    lines: int = 0
    sha: str = ""
    parsed: bool | None = None          # Python only: did ast.parse() succeed?
    error: str = ""
    tokens: int = 0
    feats: Counter = field(default_factory=Counter)   # non-shingle features: (signal, value) -> tf
    shingles: set[int] = field(default_factory=set)   # raw token k-grams
    ashingles: set[int] | None = None                  # anonymised token k-grams (freed after IDF)
    hi: frozenset[int] = frozenset()                   # ids of raw shingles shared by more files than the IDF cap
    # derived after extraction
    stem: str = ""
    segs: tuple[str, ...] = ()
    norm: str = ""
    prefixes: frozenset[str] = frozenset()
    # unit vectors (and the norm ratios needed to derive the api / purpose cosines from one pass)
    vall: dict[int, float] = field(default_factory=dict)
    vapi: dict[int, float] = field(default_factory=dict)
    vpur: dict[int, float] = field(default_factory=dict)
    r_api: float = 0.0
    r_pur: float = 0.0


def _extract_one(job: tuple[str, str, str, int, int, bool]) -> FileInfo:
    path, rel, lang, idx, k, exact_only = job
    info = FileInfo(idx=idx, path=path, rel=rel, lang=lang)
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        info.error = f"unreadable: {e}"
        return info
    info.size = len(data)
    info.sha = hashlib.sha256(data).hexdigest()
    text = decode_bytes(data)
    info.lines = count_lines(text)
    if exact_only:
        return info
    try:
        words: list[str] = []
        feats = info.feats
        if lang == "python":
            lex, anon, comments = tokenize_python(text)
            info.parsed = python_ast_features(text, feats, words)
        else:
            rule = LANGS[lang]
            lex, anon, comments = tokenize_generic(text, rule)
            generic_features(text, rule, feats, comments)
        words.extend(comments)
        add_words(feats, words)
        del lex[MAX_TOKENS:]
        del anon[MAX_TOKENS:]
        info.tokens = len(lex)
        info.shingles = shingle_hashes(lex, k)
        info.ashingles = shingle_hashes(anon, k, salt=b"\x00anon")
    except Exception as e:  # one broken file must not abort the run
        info.error = f"feature extraction failed: {e!r}"
    return info


# --------------------------------------------------------------------------- #
# File name segmentation (corpus driven)
# --------------------------------------------------------------------------- #
def raw_tokens(stem: str) -> list[str]:
    """Split a file-name stem into lowercase pieces (snake, kebab, camel and digit boundaries)."""
    out: list[str] = []
    for part in _RAW_TOK_RE.findall(stem):
        out.extend(_SPLIT_ALNUM_RE.findall(part.lower()))
    return out


class Segmenter:
    """Splits compound pieces into corpus words with a small dynamic program."""

    def __init__(self, vocab_df: dict[str, int]):
        self.df = vocab_df
        self._cache: dict[str, tuple[str, ...]] = {}

    def _score(self, s: str) -> float:
        d = self.df.get(s, 0)
        if d or s in BUILTIN_WORDS:
            return len(s) + min(d, 10) / 5.0
        return -(len(s) + 1)

    def split(self, token: str) -> tuple[str, ...]:
        n = len(token)
        if n <= 3:
            return (token,)
        cached = self._cache.get(token)
        if cached is not None:
            return cached
        best = [0.0] + [-1e18] * n
        back = [0] * (n + 1)
        for i in range(1, n + 1):
            for j in range(max(0, i - _CHOP_LEN), i):
                cand = best[j] + self._score(token[j:i])
                if cand > best[i]:
                    best[i] = cand
                    back[i] = j
        parts: list[str] = []
        i = n
        while i > 0:
            j = back[i]
            parts.append(token[j:i])
            i = j
        parts.reverse()
        result = tuple(parts)
        self._cache[token] = result
        return result

    def segments(self, stem: str) -> tuple[str, ...]:
        out: list[str] = []
        for t in raw_tokens(stem):
            if t.isdigit() or t in GENERIC_SEGMENTS:
                continue
            out.extend(self.split(t) if len(t) > 3 else (t,))
        return tuple(t for t in out if t not in GENERIC_SEGMENTS and not t.isdigit())


def build_segmenter(infos: Sequence[FileInfo]) -> Segmenter:
    vocab: dict[str, int] = {}
    for info in infos:
        stem = os.path.splitext(os.path.basename(info.rel))[0]
        info.stem = stem
        for t in set(raw_tokens(stem)):
            vocab[t] = vocab.get(t, 0) + 1
    # words that occur in several defined names also count as corpus vocabulary
    def_df: Counter[str] = Counter()
    for info in infos:
        seen: set[str] = set()
        for key in info.feats:
            if key[0] == "def":
                seen.update(raw_tokens(str(key[1])))
        def_df.update(seen)
    for t, d in def_df.items():
        if d >= 2 and len(t) >= 3:
            vocab[t] = max(vocab.get(t, 0), d)
    return Segmenter(vocab)


def segment_names(infos: Sequence[FileInfo], seg: Segmenter, task: Task | None = None) -> None:
    """Fill stem/segs/norm/prefixes and add the ``stem`` features."""
    for info in infos:
        if task is not None:
            task.advance()
        segs = seg.segments(info.stem)
        info.segs = segs
        info.norm = "".join(segs)
        for s in segs:
            info.feats[("stem", s)] += 1
    prefix_vocab = {w for w, d in seg.df.items() if d >= 2 and len(w) >= 3 and w not in GENERIC_SEGMENTS}
    for info in infos:
        pres: set[str] = set()
        if info.segs and len(info.segs[0]) >= 3:
            pres.add(info.segs[0])
        norm = info.norm
        if norm:
            pres.update(w for w in prefix_vocab if norm.startswith(w))
        info.prefixes = frozenset(pres)


# --------------------------------------------------------------------------- #
# Vectors, IDF, inverted indexes
# --------------------------------------------------------------------------- #
def unit(v: dict[int, float], extra_sq: float = 0.0) -> dict[int, float]:
    norm = math.sqrt(sum(w * w for w in v.values()) + extra_sq)
    if norm == 0.0:
        return {}
    return {f: w / norm for f, w in v.items()}


def build_vectors(infos: Sequence[FileInfo], max_df: int, max_ratio: float, task: Task | None = None) -> dict[str, Any]:
    """IDF-weight, L2-normalise all features.  Returns corpus statistics.

    Non-shingle features get ids from a dictionary.  Shingles are counted through one sorted
    array (no per-shingle dictionary entries); only shingles shared by 2..limit files receive
    ids, unique ones just contribute to the vector norm.
    """
    n = len(infos)
    key2id: dict[tuple, int] = {}
    sig: list[str] = []
    df: list[int] = []
    for info in infos:
        for key in info.feats:
            fid = key2id.get(key)
            if fid is None:
                fid = key2id[key] = len(sig)
                sig.append(key[0])
                df.append(0)
            df[fid] += 1
    offset = len(sig)
    limit = min(max_df, max_ratio * n)

    # Shingle document frequencies via one sorted array per shingle kind (no per-shingle
    # dictionary entries); only shingles shared by 2..limit files receive ids.
    kept_sh: dict[int, int] = {}          # hash -> shingle id
    sh_idf: list[float] = []
    is_lex = bytearray()
    hi_sh: dict[int, int] = {}            # raw shingles above the IDF cap: dropped from vectors, kept for containment
    unique_shingles = 0
    for kind in (0, 1):
        buf = array("Q")
        for info in infos:
            if kind == 0:
                buf.extend(info.shingles)
                unique_shingles += len(info.shingles)
            elif info.ashingles:
                buf.extend(info.ashingles)
                unique_shingles += len(info.ashingles)
        ordered = sorted(buf)
        del buf
        m = len(ordered)
        i = 0
        while i < m:
            h = ordered[i]
            j = i + 1
            while j < m and ordered[j] == h:
                j += 1
            c = j - i
            if kind == 0 and c > limit:
                hi_sh[h] = len(hi_sh)
            elif 2 <= c <= limit:
                kept_sh[h] = len(sh_idf)
                sh_idf.append(math.log((n + 1) / (c + 1)) + 0.15)
                df.append(c)
                is_lex.append(kind == 0)
            i = j
        del ordered

    idf = [0.0] * offset
    kept = 0
    for fid in range(offset):
        if df[fid] <= limit:
            idf[fid] = math.log((n + 1) / (df[fid] + 1)) + 0.15
            kept += 1
    idf1 = math.log((n + 1) / 2) + 0.15            # idf of a feature that occurs in exactly one file
    w_lex, w_anon = SIGNAL_WEIGHTS["lex"], SIGNAL_WEIGHTS["anon"]
    uniq_sq_lex = (w_lex * idf1) ** 2
    uniq_sq_anon = (w_anon * idf1) ** 2
    log = math.log
    sw = SIGNAL_WEIGHTS
    api, purp = API_SIGNALS, PURPOSE_SIGNALS
    is_api = bytearray(offset + len(sh_idf))
    is_pur = bytearray(offset + len(sh_idf))
    for fid in range(offset):
        if sig[fid] in api:
            is_api[fid] = 1
        if sig[fid] in purp:
            is_pur[fid] = 1
    for info in infos:
        if task is not None:
            task.advance()
        v: dict[int, float] = {}
        for key, c in info.feats.items():
            fid = key2id[key]
            w = idf[fid]
            if w:
                v[fid] = sw[key[0]] * (1.0 + log(c)) * w
        extra = 0.0
        get = kept_sh.get
        if hi_sh:
            info.hi = frozenset(hi_sh[h] for h in info.shingles if h in hi_sh)
        for h in info.shingles:
            sid = get(h)
            if sid is None:
                if h not in hi_sh:
                    extra += uniq_sq_lex
            else:
                v[offset + sid] = w_lex * sh_idf[sid]
        if info.ashingles:
            for h in info.ashingles:
                sid = get(h)
                if sid is None:
                    extra += uniq_sq_anon
                else:
                    v[offset + sid] = w_anon * sh_idf[sid]
            info.ashingles = None                # free the memory
        norm_all = math.sqrt(sum(w * w for w in v.values()) + extra)
        info.vall = unit(v, extra)
        api_sq = sum(w * w for f, w in v.items() if is_api[f])
        pur_sq = sum(w * w for f, w in v.items() if is_pur[f])
        info.vapi = unit({f: w for f, w in v.items() if is_api[f]})
        info.vpur = unit({f: w for f, w in v.items() if is_pur[f]})
        # cos_api(x, y) == sum_{f in api} vall_x[f] * vall_y[f] * r_api(x) * r_api(y)
        info.r_api = norm_all / math.sqrt(api_sq) if api_sq > 0.0 and norm_all > 0.0 else 0.0
        info.r_pur = norm_all / math.sqrt(pur_sq) if pur_sq > 0.0 and norm_all > 0.0 else 0.0
        info.feats = Counter()                   # no longer needed
    return {"df": df, "features": offset + len(sh_idf), "kept": kept + len(sh_idf),
            "unique_shingles": unique_shingles, "limit": limit, "is_lex": is_lex, "offset": offset,
            "is_api": bytes(is_api), "is_pur": bytes(is_pur), "boilerplate_shingles": len(hi_sh)}


class Index:
    """Inverted index over one unit-vector family (feature -> (file ids, weights))."""

    __slots__ = ("post", "ordered")

    def __init__(self, vecs: Sequence[dict[int, float]], df: Sequence[int]):
        post: dict[int, list[int]] = defaultdict(list)
        pw: dict[int, list[float]] = defaultdict(list)
        for i, v in enumerate(vecs):
            for fid, w in v.items():
                if df[fid] >= 2:                    # features unique to one file can never match
                    post[fid].append(i)
                    pw[fid].append(w)
        self.post = {fid: (array("I", post[fid]), array("d", pw[fid])) for fid in post}
        # each file's features, rarest first (cheap postings first, common tail last)
        self.ordered = [sorted(((fid, w) for fid, w in v.items() if fid in post), key=lambda t: df[t[0]])
                        for v in vecs]


class Shared:
    """Read-only data inherited by worker processes (fork) or pickled to them (spawn)."""

    __slots__ = ("indexes", "cont_threshold", "offset", "is_lex", "lex_count", "vall", "is_api", "is_pur",
                 "r_api", "r_pur", "sh_count", "hi", "norms", "segs")

    def __init__(self, indexes: list[Index], cont_threshold: float, offset: int, is_lex: bytearray,
                 infos: Sequence[FileInfo], is_api: bytes = b"", is_pur: bytes = b""):
        self.indexes = indexes
        self.cont_threshold = cont_threshold
        self.offset = offset                      # feature ids >= offset are shingles
        self.is_lex = is_lex                      # which shingle ids are raw-token (not anonymised) shingles
        self.is_api = is_api                      # feature ids belonging to the api vector
        self.is_pur = is_pur                      # feature ids belonging to the purpose vector
        self.r_api = [i.r_api for i in infos]
        self.r_pur = [i.r_pur for i in infos]
        # number of a file's raw-token shingles that are shared with at least one other file
        self.lex_count = [sum(1 for f in i.vall if f >= offset and is_lex[f - offset]) for i in infos]
        self.vall = [i.vall for i in infos]
        self.sh_count = [len(i.shingles) for i in infos]   # raw shingles per file (unique ones can never be shared)
        self.hi = [i.hi for i in infos]                    # boilerplate shingles (above the IDF cap), for containment
        self.norms = [i.norm for i in infos]
        self.segs = [frozenset(i.segs) for i in infos]


_S: Shared | None = None


def _init_shared(s: Shared) -> None:
    global _S
    _S = s


def _cand_query(q: int) -> list[tuple]:
    """Pair components for every file that shares an indexed feature with ``q``.

    Returns ``(q, c, cos_all, cos_api, cos_purpose, shared_shingles)`` per partner.  Every posting
    of ``q``'s features is visited, so the values are exact; a file that shares nothing with ``q``
    is simply absent (all components are 0 then).  ``shared_shingles`` counts raw token shingles
    with df >= 2 (unique ones can never be shared), so it is the true intersection size as well.
    """
    S = _S
    assert S is not None
    comp: dict[int, list] = {}
    offset, is_lex = S.offset, S.is_lex
    lexacc: dict[int, int] = {}
    for n_idx, idx in enumerate(S.indexes):
        items = idx.ordered[q]
        if not items:
            continue
        acc: dict[int, float] = {}
        get = acc.get
        lget = lexacc.get
        post = idx.post
        counting = n_idx == 0                      # shared raw-token shingles are counted in the cos_all pass
        for fid, wq in items:                      # rare features first
            ids, ws = post[fid]
            if counting and fid >= offset and is_lex[fid - offset]:
                for c, wc in zip(ids, ws, strict=True):   # parallel arrays built together
                    acc[c] = get(c, 0.0) + wq * wc
                    lexacc[c] = lget(c, 0) + 1
            else:
                for c, wc in zip(ids, ws, strict=True):
                    acc[c] = get(c, 0.0) + wq * wc
        for c, d in acc.items():
            if c == q:
                continue
            e = comp.get(c)
            if e is None:
                comp[c] = [d, 0.0, 0.0, 0]
            elif d > e[n_idx]:
                e[n_idx] = d
        if counting:
            for c, shared in lexacc.items():
                if c != q and shared > comp[c][3]:
                    comp[c][3] = shared
    return [(q, c, e[0], e[1], e[2], e[3]) for c, e in comp.items()]


def _dot(x: dict[int, float], y: dict[int, float]) -> float:
    if not x or not y:
        return 0.0
    if len(x) > len(y):
        x, y = y, x
    get = y.get
    return sum(w * get(k, 0.0) for k, w in x.items())


def name_similarity(norm_a: str, segs_a: frozenset[str], norm_b: str, segs_b: frozenset[str]) -> float:
    if norm_a and norm_a == norm_b:
        return 1.0
    char = SequenceMatcher(None, norm_a, norm_b, autojunk=False).ratio() if norm_a and norm_b else 0.0
    if segs_a and segs_b:
        seg = 2.0 * len(segs_a & segs_b) / (len(segs_a) + len(segs_b))
    else:
        seg = 0.0
    return 0.55 * char + 0.45 * seg


def pair_score(cos_all: float, containment: float, cos_api: float, cos_purpose: float, nsim: float) -> float:
    impl = 0.55 * cos_all + 0.30 * containment + 0.15 * cos_api
    purpose = 0.50 * cos_purpose + 0.25 * cos_api + 0.25 * nsim
    score = 100.0 * (0.52 * impl + 0.48 * purpose)
    if nsim >= 0.72:
        score += NAME_VARIANT_BOOST
    if containment >= NEAR_DUP_CONTAINMENT:
        score += COPY_BOOST
    return min(score, 100.0)


def _exact_components(S: Shared, i: int, j: int) -> tuple[float, float, float, int]:
    """Recompute (cos_all, cos_api, cos_purpose, shared raw shingles) with one pass over the vectors."""
    x, y = S.vall[i], S.vall[j]
    if not x or not y:
        return 0.0, 0.0, 0.0, 0
    if len(x) > len(y):
        x, y = y, x
    is_api, is_pur, is_lex, offset = S.is_api, S.is_pur, S.is_lex, S.offset
    get = y.get
    ta = tpi = tpp = 0.0
    shared = 0
    for k, w in x.items():
        v = get(k)
        if v is not None:
            p = w * v
            ta += p
            if is_api[k]:
                tpi += p
            if is_pur[k]:
                tpp += p
            if k >= offset and is_lex[k - offset]:
                shared += 1
    return ta, tpi * S.r_api[i] * S.r_api[j], tpp * S.r_pur[i] * S.r_pur[j], shared


def _score_batch(batch: list[tuple]) -> list[tuple[int, int, float, float, float, float, float, float]]:
    """batch items: (i, j, cos_all, cos_api, cos_purpose, shared_shingles) - exact, from the candidate stage."""
    S = _S
    assert S is not None
    counts, hi = S.sh_count, S.hi
    out = []
    for i, j, ca, capi, cp, shared in batch:
        if hi[i] and hi[j]:
            shared += len(hi[i] & hi[j])           # boilerplate above the IDF cap still counts for containment
        m = counts[i] if counts[i] < counts[j] else counts[j]
        if m < MIN_CONTAINMENT_SHINGLES:
            m = MIN_CONTAINMENT_SHINGLES           # a one-line file is not "contained" in everything
        cont = shared / m if shared else 0.0
        ns = name_similarity(S.norms[i], S.segs[i], S.norms[j], S.segs[j])
        out.append((i, j, pair_score(ca, cont, capi, cp, ns), ca, cont, capi, cp, ns))
    return out


# --------------------------------------------------------------------------- #
# Clustering
# --------------------------------------------------------------------------- #
def build_groups(n: int, scores: dict[tuple[int, int], float], threshold: float,
                 cohesion_ratio: float) -> list[list[int]]:
    adj: list[dict[int, float]] = [dict() for _ in range(n)]
    for (i, j), s in scores.items():
        if s >= threshold:
            adj[i][j] = s
            adj[j][i] = s
    if not any(adj):
        return []
    coh = threshold * cohesion_ratio
    density = [sum(a.values()) for a in adj]
    order = sorted(range(n), key=lambda i: (-density[i], i))
    assigned = [False] * n
    groups: list[list[int]] = []

    # frontier expansion from the densest file; a group may grow through any of its members
    for seed in order:
        if assigned[seed] or not adj[seed]:
            continue
        assigned[seed] = True
        members = [seed]
        while True:
            cand: dict[int, float] = {}
            for m in members:
                for x, s in adj[m].items():
                    if not assigned[x]:
                        cand[x] = cand.get(x, 0.0) + s
            best, best_avg = None, -1.0
            for x, ssum in cand.items():
                avg = ssum / len(members)          # members without a link count as 0
                if avg >= coh and avg > best_avg:
                    best, best_avg = x, avg
            if best is None:
                break
            assigned[best] = True
            members.append(best)
        groups.append(members)

    def sim(x: int, y: int) -> float:
        return adj[x].get(y, 0.0)

    # refinement pass 1: drop members that are only loosely attached to the rest of their group
    refined: list[list[int]] = []
    for g in groups:
        g = list(g)
        while len(g) >= 3:
            worst, worst_avg = None, None
            for x in g:
                avg = sum(sim(x, y) for y in g if y != x) / (len(g) - 1)
                if worst is None or avg < worst_avg:
                    worst, worst_avg = x, avg
            if worst_avg >= coh:
                break
            g.remove(worst)
        refined.append(g)
    # refinement pass 2: merge groups whose members are similar across the board (conservative)
    merged = True
    while merged:
        merged = False
        for a in range(len(refined)):
            for b in range(a + 1, len(refined)):
                A, B = refined[a], refined[b]
                if not A or not B:
                    continue
                cross = sum(sim(x, y) for x in A for y in B) / (len(A) * len(B))
                if cross < threshold:
                    continue
                U = A + B
                ok = True
                for x in U:
                    if sum(sim(x, y) for y in U if y != x) / (len(U) - 1) < coh * 0.8:
                        ok = False
                        break
                if ok:
                    refined[a] = U
                    refined[b] = []
                    merged = True
    groups = [sorted(g) for g in refined if len(g) >= 2]
    groups.sort(key=lambda g: (-len(g), g[0]))
    return groups


# --------------------------------------------------------------------------- #
# Console / progress (rich when available)
# --------------------------------------------------------------------------- #
try:  # rich is optional
    from rich import box
    from rich.console import Console as _Console
    from rich.panel import Panel
    from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
    from rich.table import Table
    from rich.text import Text

    HAVE_RICH = True
except ImportError:  # pragma: no cover - depends on the environment
    HAVE_RICH = False


class Task:
    __slots__ = ("ui", "tid", "desc", "total", "done", "started")

    def __init__(self, ui: UI, desc: str, total: float | None):
        self.ui = ui
        self.desc = desc
        self.total = total
        self.done = 0.0
        self.started = time.monotonic()
        self.tid = ui._add_task(desc, total)

    def advance(self, n: float = 1) -> None:
        self.done += n
        self.ui._advance(self, n)

    def finish(self, note: str | None = None) -> float:
        elapsed = time.monotonic() - self.started
        self.ui._finish(self, note, elapsed)
        return elapsed


class UI:
    """Progress display and summary.

    rich's auto-refresh is disabled on purpose: no background thread is running when worker
    processes are forked (fork + threads is unsafe, and Python warns about it since 3.12).
    """

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.quiet = args.quiet
        self.verbose = args.verbose
        self.tty = sys.stderr.isatty()
        self.mode = args.progress
        if self.quiet:
            self.mode = "none"
        elif self.mode == "auto":
            if self.tty:
                self.mode = "rich" if HAVE_RICH else "plain"
            else:
                self.mode = "none"
        if self.mode == "rich" and not HAVE_RICH:
            _log("note: rich is not installed - using plain progress (pip install rich)")
            self.mode = "plain"
        self.console = None
        self.progress = None
        self._last_refresh = 0.0
        self._partial = False
        if self.mode == "rich":
            self.console = _Console(stderr=True, no_color=args.no_color, highlight=False, markup=False)
            self.progress = Progress(
                TextColumn("  "),
                SpinnerColumn(style="cyan", finished_text="[green]✔[/green]"),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(bar_width=None, style="grey50", complete_style="green"),
                MofNCompleteColumn(),
                TimeElapsedColumn(),
                TextColumn("[dim]{task.fields[note]}[/dim]"),
                console=self.console,
                auto_refresh=False,
            )
            self.progress.start()

    # -- progress backend ---------------------------------------------------- #
    def _refresh(self, force: bool = False) -> None:
        if self.progress is None:
            return
        now = time.monotonic()
        if force or now - self._last_refresh >= 0.1:
            self._last_refresh = now
            self.progress.refresh()

    def _add_task(self, desc: str, total: float | None) -> Any:
        if self.progress is not None:
            return self.progress.add_task(desc, total=total, note="")
        return None

    def _advance(self, task: Task, n: float) -> None:
        if self.progress is not None:
            self.progress.advance(task.tid, n)
            self._refresh()
        elif self.mode == "plain" and self.tty:
            now = time.monotonic()
            if now - self._last_refresh >= 0.2:
                self._last_refresh = now
                line = f"  {task.desc}: {int(task.done)}" + (f"/{int(task.total)}" if task.total else "")
                sys.stderr.write("\r\033[K" + line)
                sys.stderr.flush()
                self._partial = True

    def _finish(self, task: Task, note: str | None, elapsed: float) -> None:
        if self.progress is not None:
            total = task.total if task.total is not None else max(task.done, 1.0)   # 1 => marks the task finished
            self.progress.update(task.tid, total=total, completed=max(task.done, total), note=note or "",
                                 refresh=True)
        elif self.mode == "plain" or self.verbose:
            shown = f"{int(task.done)}" if task.total is None else f"{int(task.done)}/{int(task.total)}"
            self._print_line(f"[{elapsed:6.1f}s] {task.desc}: {shown}" + (f"  ({note})" if note else ""))

    # -- text output ---------------------------------------------------------- #
    def _print_line(self, msg: str) -> None:
        if self.console is not None:
            self.console.print(msg, markup=False, highlight=False)
        else:
            if self._partial:
                sys.stderr.write("\r\033[K")
                self._partial = False
            sys.stderr.write(msg + "\n")
            sys.stderr.flush()

    def task(self, desc: str, total: float | None = None) -> Task:
        return Task(self, desc, total)

    def note(self, msg: str) -> None:
        if not self.quiet:
            self._print_line(msg)

    def error(self, msg: str) -> None:
        """Always printed (even with --quiet): the report could not be produced."""
        self._print_line(msg)

    def verbose_note(self, msg: str) -> None:
        if self.verbose:
            self._print_line(msg)

    def close(self) -> None:
        if self.progress is not None:
            self.progress.stop()
            self.progress = None

    # -- final summary -------------------------------------------------------- #
    def show_report(self, report: dict[str, Any], output: str, total_time: float) -> None:
        if self.quiet:
            return
        s = report["summary"]
        one_line = (f"{output}: {s['files_analyzed']} files analysed, {s['groups']} groups "
                    f"({s['files_in_groups']} files), {s['near_duplicate_pairs']} near-duplicate pairs, "
                    f"{s['exact_duplicate_sets']} exact duplicate sets, {s['scored_pairs']} pairs scored "
                    f"in {total_time:.1f}s")
        if self.console is None:
            self._print_line(one_line)
            if self.mode == "plain":
                for g in report["groups"][:20]:
                    self._print_line(f"  #{g['id']} ({g['size']}) {g['keyword']}: {_truncate_list(g['members'], 4)}")
                if len(report["groups"]) > 20:
                    self._print_line(f"  ... {len(report['groups']) - 20} more groups")
            return
        c = self.console
        grid = Table.grid(padding=(0, 2))
        grid.add_column(justify="right", style="bold cyan")
        grid.add_column(style="dim")
        for label, val in (
            ("files analysed", s["files_analyzed"]), ("groups", s["groups"]),
            ("files in groups", s["files_in_groups"]), ("largest group", s["largest_group"]),
            ("near-duplicate pairs", s["near_duplicate_pairs"]), ("exact duplicate sets", s["exact_duplicate_sets"]),
            ("pairs scored", s["scored_pairs"]), ("pairs at/above threshold", s["pairs_at_or_above_threshold"]),
            ("parse failures", s["parse_failures"]), ("total lines", s["total_lines"]),
        ):
            grid.add_row(f"{val:,}", label)
        c.print(Panel(grid, title=Text.assemble("similarity_report  ", Text(report["root"], style="bold")),
                      subtitle=Text(f"{report['generated_at']}  ·  {total_time:.1f}s  ·  "
                                    f"{report['method'].get('workers', 1)} workers"),
                      expand=False, border_style="cyan"))
        groups = report["groups"]
        if groups:
            limit = 25
            gt = Table(title=f"Groups ({len(groups)}) - files that do nearly the same job", box=box.SIMPLE_HEAVY,
                       header_style="bold", title_style="bold cyan")
            gt.add_column("#", justify="right", style="dim")
            gt.add_column("size", justify="right")
            gt.add_column("keyword", style="bold")
            gt.add_column("avg", justify="right")
            gt.add_column("members", overflow="fold", no_wrap=False)
            for g in groups[:limit]:
                gt.add_row(str(g["id"]), str(g["size"]), Text(g["keyword"]), f"{g['avg_score']:.1f}",
                           Text(_truncate_list(g["members"], 4)))
            c.print(gt)
            if len(groups) > limit:
                c.print(f"... {len(groups) - limit} more groups are listed in {output}")
        pairs = report["top_pairs"]
        if pairs:
            pt = Table(title="Top pairs", box=box.SIMPLE_HEAVY, header_style="bold", title_style="bold cyan")
            pt.add_column("score", justify="right", style="bold green")
            pt.add_column("a")
            pt.add_column("b")
            pt.add_column("contain", justify="right")
            pt.add_column("name", justify="right")
            pt.add_column("group", justify="center")
            for p in pairs[:12]:
                pt.add_row(f"{p['score']:.1f}", Text(p["a"]), Text(p["b"]), f"{p['containment']:.2f}",
                           f"{p['name_sim']:.2f}", "✔" if p["same_group"] else "")
            c.print(pt)
        fams = report["functional_families"]
        if fams:
            c.print("Families  " + "  ".join(f"{f['keyword']} ({f['scripts']})" for f in fams[:14])
                    + ("  ..." if len(fams) > 14 else ""))
        if report["unparseable_files"]:
            c.print(f"{len(report['unparseable_files'])} Python file(s) did not parse (lexical features only)")
        if "changes" in report:
            ch = report["changes"]
            c.print(Panel(_describe_changes(ch), title="Changes since baseline",
                          subtitle=os.path.basename(ch["baseline"]), border_style="magenta", expand=False))
        if report.get("repository"):
            c.print(f"repository: {report['repository']}")

    def changes_warning(self, report: dict[str, Any]) -> None:
        ch = report.get("changes")
        if ch and ch.get("warning") and not self.quiet:
            self.note(f"warning: {ch['warning']}")


def _truncate_list(items: Sequence[str], keep: int) -> str:
    if len(items) <= keep:
        return ", ".join(items)
    return ", ".join(items[:keep]) + f" … (+{len(items) - keep})"


def _describe_changes(ch: dict[str, Any]) -> str:
    lines = [f"{k}: {d['before']} → {d['after']}" for k, d in ch["summary_delta"].items()]
    if ch["new_groups"]:
        lines.append("new groups: " + "; ".join(f"#{g['id']} {g['keyword']} ({g['size']})" for g in ch["new_groups"][:6]))
    if ch["resolved_groups"]:
        lines.append("resolved groups: " + "; ".join(f"{g['keyword']} ({g['size']})" for g in ch["resolved_groups"][:6]))
    grown = [m for m in ch["group_matches"] if m["added"] or m["removed"]]
    if grown:
        lines.append(f"changed membership: {len(grown)} group(s)")
    return "\n".join(lines) if lines else "no changes"


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #
@dataclass
class FileRef:
    path: str
    rel: str
    lang: str
    size: int


def _match_any(rel: str, name: str, patterns: Sequence[str]) -> bool:
    for p in patterns:
        if fnmatch(name, p) or fnmatch(rel, p) or fnmatch(rel, p.rstrip("/") + "/*"):
            return True
    return False


def _looks_binary(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return b"\x00" in fh.read(8192)
    except OSError:
        return True


def scan(root: str, args: argparse.Namespace, ui: UI) -> list[FileRef]:
    """Find script files under ``root``.  Progress counts files found; skipped files are tallied."""
    all_exts = False
    allowed: dict[str, str] | None = None       # explicit --ext list: extension -> language
    if args.ext:
        parts = [p.strip().lower() for p in re.split(r"[,\s]+", args.ext) if p.strip()]
        all_exts = "all" in parts or "*" in parts
        if not all_exts:
            allowed = {(p_ if p_.startswith(".") else "." + p_): LANG_BY_EXT.get(
                p_ if p_.startswith(".") else "." + p_, "text") for p_ in parts}
    excludes = list(args.exclude)
    if args.exclude_from:
        with open(args.exclude_from, encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#", 1)[0].strip()
                if line:
                    excludes.append(line)
    args.excludes_effective = excludes          # reported in method.file_selection
    max_bytes = int(args.max_size_mb * 1024 * 1024)
    include_hidden = args.include_hidden

    if not args.no_recursive:
        walker: Iterable[tuple[str, list[str], list[str]]] = os.walk(root, followlinks=False)
    else:
        walker = [(root, [], sorted(e for e in os.listdir(root)))]

    found: list[FileRef] = []
    skipped: Counter[str] = Counter()
    task = ui.task("Scan")
    for dirpath, dirnames, filenames in walker:
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        kept_dirs = []
        for d in sorted(dirnames):
            if not include_hidden and d.startswith("."):
                continue
            if d in SKIP_DIRS and not args.include_skip_dirs:
                skipped["dir"] += 1
                continue
            if excludes and _match_any(rel_dir + d, d, excludes):
                skipped["dir"] += 1
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fn in sorted(filenames):
            if not include_hidden and fn.startswith("."):
                skipped["hidden"] += 1
                continue
            full = os.path.join(dirpath, fn)
            rel = rel_dir + fn
            if os.path.islink(full):
                skipped["symlink"] += 1
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext:
                if allowed is not None:
                    lang = allowed.get(ext)
                    if lang is None and not all_exts:
                        continue
                else:
                    lang = LANG_BY_EXT.get(ext)
                    if lang is None and not all_exts:
                        continue
            else:
                if args.no_shebang:
                    continue
                lang = None
            if excludes and _match_any(rel, fn, excludes):
                skipped["excluded"] += 1
                continue
            try:
                st = os.stat(full)
            except OSError:
                skipped["stat"] += 1
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_size > max_bytes:
                skipped["size"] += 1
                continue
            if _looks_binary(full):
                skipped["binary"] += 1
                continue
            if lang is None:                     # unknown extension or none: look at the shebang
                try:
                    with open(full, "rb") as fh:
                        head = fh.read(256)
                except OSError:
                    skipped["stat"] += 1
                    continue
                lang = shebang_lang(head) or ("text" if (all_exts and ext) else None)
                if lang is None:
                    skipped["type"] += 1
                    continue
            found.append(FileRef(full, rel, lang, st.st_size))
            task.advance()
    note = f"{len(found)} files"
    if ui.verbose and skipped:
        note += f", {sum(skipped.values())} skipped (" + ", ".join(f"{k}={v}" for k, v in sorted(skipped.items())) + ")"
    task.finish(note=note)
    return found


# --------------------------------------------------------------------------- #
# Worker pools
# --------------------------------------------------------------------------- #
def default_workers() -> int:
    try:
        n = os.process_cpu_count() if hasattr(os, "process_cpu_count") else os.cpu_count()
    except Exception:  # pragma: no cover
        n = os.cpu_count()
    return max(1, min(DEFAULT_MAX_WORKERS, n or 1))


def open_pool(workers: int, ui: UI, initializer: Callable | None = None, initargs: tuple = ()) -> Any:
    """Create a worker pool, or None to run in-process.

    Linux: explicit ``fork`` context - Python 3.14 defaults to forkserver there, and forked
    workers inherit the in-memory index for free.  Other platforms: the default start method
    with an initializer that receives the shared data.
    """
    if workers <= 1:
        return None
    try:
        methods = get_all_start_methods()
        if sys.platform.startswith("linux") and "fork" in methods:
            if threading.active_count() > 1:
                ui.verbose_note("note: threads are active in this process; forking workers anyway")
            return get_context("fork").Pool(workers)
        ctx = get_context("spawn")                # never rely on the platform default (3.14: forkserver)
        if initializer is None:
            return ctx.Pool(workers)
        return ctx.Pool(workers, initializer=initializer, initargs=initargs)
    except Exception as e:  # pragma: no cover - platform dependent (e.g. no /dev/shm)
        ui.note(f"warning: could not start {workers} worker processes ({e!r}); running in-process")
        return None


def pool_size(pool: Any) -> int:
    return pool._processes if pool is not None else 1  # type: ignore[attr-defined]


def run_parallel(pool: Any, fn: Callable, items: Sequence[Any], consume: Callable[[Any], None],
                 chunksize: int) -> None:
    if pool is None:
        for it in items:
            consume(fn(it))
    else:
        for res in pool.imap_unordered(fn, items, chunksize=max(1, chunksize)):
            consume(res)


# --------------------------------------------------------------------------- #
# Pipeline stages
# --------------------------------------------------------------------------- #
def extract_all(refs: Sequence[FileRef], args: argparse.Namespace, ui: UI, pool: Any) -> tuple[list[FileInfo], int]:
    task = ui.task("Extract features", len(refs))
    jobs = [(r.path, r.rel, r.lang, i, args.shingle_k, bool(args.exact_only)) for i, r in enumerate(refs)]
    infos: list[FileInfo] = []

    def consume(info: FileInfo) -> None:
        infos.append(info)
        task.advance()

    run_parallel(pool, _extract_one, jobs, consume, chunksize=max(1, len(jobs) // (pool_size(pool) * 6)))
    infos.sort(key=lambda i: i.idx)
    kept: list[FileInfo] = []
    dropped = 0
    too_short = 0
    for info in infos:
        if info.error:
            dropped += 1
            ui.verbose_note(f"skipped {info.rel}: {info.error}")
        elif info.lines < args.min_lines:
            dropped += 1
            too_short += 1
        else:
            kept.append(info)
    for i, info in enumerate(kept):
        info.idx = i
    note = f"{len(kept)} files" + (f"  ({dropped} dropped)" if dropped else "")
    task.finish(note=note)
    return kept, too_short


def generate_candidates(infos: Sequence[FileInfo], pool: Any, ui: UI, cand_all: float, cand_api: float,
                        cand_purpose: float, cand_containment: float,
                        name_bucket_max: int) -> list[tuple]:
    """Candidate pairs with their exact pair components: (i, j, cos_all, cos_api, cos_purpose, shared).

    Candidates are pairs with cos_all / cos_api / cos_purpose above their thresholds, with
    approximate token containment above its threshold, or with normalised filename variants.
    """
    n = len(infos)
    task = ui.task("Candidates", n)
    comps: dict[tuple[int, int], list] = {}     # (i, j) -> [cos_all, cos_api, cos_purpose, shared]
    lex_count = _S.lex_count if _S is not None else [0] * n

    def consume(rows: list[tuple]) -> None:
        for q, c, ca, capi, cp, shared in rows:
            key = (q, c) if q < c else (c, q)
            e = comps.get(key)
            if e is None:
                comps[key] = [ca, capi, cp, shared]
            else:                                # both sides computed the same quantities: keep the larger
                if ca > e[0]:
                    e[0] = ca
                if capi > e[1]:
                    e[1] = capi
                if cp > e[2]:
                    e[2] = cp
                if shared > e[3]:
                    e[3] = shared
        task.advance()

    run_parallel(pool, _cand_query, list(range(n)), consume, chunksize=max(1, n // (pool_size(pool) * 8)))
    # normalised filename variants: identical normalised stems and shared prefix words
    stem_buckets: dict[str, list[int]] = defaultdict(list)
    prefix_buckets: dict[str, list[int]] = defaultdict(list)
    for info in infos:
        if info.norm:
            stem_buckets[info.norm].append(info.idx)
        for p in info.prefixes:
            prefix_buckets[p].append(info.idx)
    for buckets in (stem_buckets, prefix_buckets):
        for ids in buckets.values():
            if 2 <= len(ids) <= name_bucket_max:
                for a in range(len(ids)):
                    for b in range(a + 1, len(ids)):
                        comps.setdefault((ids[a], ids[b]), [0.0, 0.0, 0.0, 0])

    result = []
    for (i, j), e in comps.items():
        if (e[0] >= cand_all or e[1] >= cand_api or e[2] >= cand_purpose
                or (e[3] and e[3] >= cand_containment * min(lex_count[i], lex_count[j]))):
            result.append((i, j, e[0], e[1], e[2], e[3]))
    result.sort()
    task.finish(note=f"{len(result)} pairs")
    return result


def score_pairs(pairs: Sequence[tuple[int, int]], pool: Any, ui: UI, batch: int = 512) -> dict[tuple[int, int], tuple]:
    task = ui.task("Score pairs", len(pairs))
    results: dict[tuple[int, int], tuple] = {}
    batches = [pairs[i:i + batch] for i in range(0, len(pairs), batch)]

    def consume(rows: list[tuple]) -> None:
        for row in rows:
            results[(row[0], row[1])] = tuple(row[2:])
        task.advance(len(rows))

    run_parallel(pool, _score_batch, batches, consume, chunksize=1)
    task.finish(note=f"{len(results)} scored")
    return results


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def detect_repository(root: str) -> str | None:
    """'owner/name' from the nearest git remote (walking up from root), if any."""
    d = root
    while True:
        cfg = None
        git_path = os.path.join(d, ".git")
        if os.path.isdir(git_path):
            cfg = os.path.join(git_path, "config")
        elif os.path.isfile(git_path):  # worktree / submodule
            try:
                with open(git_path, encoding="utf-8", errors="replace") as fh:
                    m = re.search(r"^gitdir:\s*(.+)$", fh.read(), re.M)
                if m:
                    gd = os.path.normpath(os.path.join(d, m.group(1).strip()))
                    cfg = os.path.join(gd, "config")
                    common = os.path.join(gd, "commondir")
                    if not os.path.isfile(cfg) and os.path.isfile(common):
                        with open(common, encoding="utf-8") as fh:
                            cfg = os.path.join(gd, fh.read().strip(), "config")
            except OSError:
                cfg = None
        if cfg and os.path.isfile(cfg):
            try:
                with open(cfg, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                text = ""
            m = re.search(r"\[remote\s+\"?(\w+)\"?\](.*?)(?=\n\[|\Z)", text, re.S)
            if m:
                u = re.search(r"^\s*url\s*=\s*(\S+)", m.group(2), re.M)
                if u:
                    url = re.sub(r"^[a-z]+://", "", u.group(1))
                    url = re.sub(r"^[^@/]+@", "", url).rstrip("/")
                    url = url[:-4] if url.endswith(".git") else url
                    parts = [p for p in url.split("/") if p]
                    if len(parts) >= 2:
                        return "/".join(parts[-2:])
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def exact_duplicate_sets(infos: Sequence[FileInfo]) -> list[dict[str, Any]]:
    by_hash: dict[str, list[FileInfo]] = defaultdict(list)
    for info in infos:
        by_hash[info.sha].append(info)
    sets = [{"hash": h, "size": len(lst), "bytes": lst[0].size, "files": [i.rel for i in lst]}
            for h, lst in by_hash.items() if len(lst) >= 2]
    sets.sort(key=lambda s: (-s["size"], s["files"][0]))
    return sets


def functional_families(infos: Sequence[FileInfo], group_of: dict[int, int], min_count: int,
                        max_families: int, examples: int) -> list[dict[str, Any]]:
    by_kw: dict[str, list[int]] = defaultdict(list)
    for info in infos:
        for s in set(info.segs):
            if len(s) >= 3:
                by_kw[s].append(info.idx)
    fams = []
    for kw, ids in by_kw.items():
        if len(ids) < min_count:
            continue
        ids.sort(key=lambda i: infos[i].rel)
        fams.append({
            "keyword": kw,
            "scripts": len(ids),
            "in_groups": sum(1 for i in ids if i in group_of),
            "examples": [infos[i].rel for i in ids[:examples]],
        })
    fams.sort(key=lambda f: (-f["scripts"], f["keyword"]))
    return fams[:max_families]


def group_records(groups: Sequence[Sequence[int]], infos: Sequence[FileInfo],
                  results: dict[tuple[int, int], tuple], threshold: float) -> list[dict[str, Any]]:
    records = []
    for gid, members in enumerate(groups, 1):
        edges = []
        for a in range(len(members)):
            for b in range(a + 1, len(members)):
                r = results.get((members[a], members[b]))
                if r and r[0] >= threshold:
                    edges.append((r[0], members[a], members[b]))
        seg_counts: Counter[str] = Counter()
        for m in members:
            seg_counts.update(infos[m].segs)
        keyword = "misc"
        if seg_counts:
            best = max(seg_counts.values())
            keyword = sorted(k for k, c in seg_counts.items() if c == best)[0]
        member_avg = []
        n = len(members)
        for x in members:
            member_avg.append(sum((results.get((x, y)) or (0.0,))[0] for y in members if y != x) / (n - 1))
        records.append({
            "id": gid,
            "size": n,
            "keyword": keyword,
            "members": [infos[m].rel for m in members],
            "avg_score": round(sum(e[0] for e in edges) / len(edges), 2) if edges else 0.0,
            "min_score": round(min(e[0] for e in edges), 2) if edges else 0.0,
            "min_member_avg": round(min(member_avg), 2),
            "density": round(len(edges) / (n * (n - 1) / 2), 3),
            "top_pairs": [{"a": infos[a].rel, "b": infos[b].rel, "score": round(s, 2)}
                          for s, a, b in sorted(edges, reverse=True)[:5]],
        })
    return records


def compare_reports(report: dict[str, Any], baseline_path: str) -> dict[str, Any]:
    with open(baseline_path, encoding="utf-8") as fh:
        old = json.load(fh)
    old_summary = old.get("summary", {})
    delta = {k: {"before": old_summary.get(k), "after": v} for k, v in report["summary"].items()
             if old_summary.get(k) != v}
    old_groups = [set(g.get("members", [])) for g in old.get("groups", [])]
    new_groups = [set(g["members"]) for g in report["groups"]]

    def best_match(members: set[str], pool: list[set[str]]) -> tuple[int, float]:
        best_i, best_j = -1, 0.0
        for i, other in enumerate(pool):
            union = len(members | other)
            j = len(members & other) / union if union else 0.0
            if j > best_j:
                best_i, best_j = i, j
        return best_i, best_j

    new_only: list[dict[str, Any]] = []
    matches: list[dict[str, Any]] = []
    for gi, members in enumerate(new_groups):
        oi, jac = best_match(members, old_groups)
        if jac >= 0.5:
            matches.append({
                "new_id": report["groups"][gi]["id"], "old_id": old["groups"][oi].get("id", oi + 1),
                "jaccard": round(jac, 3),
                "added": sorted(members - old_groups[oi]), "removed": sorted(old_groups[oi] - members),
            })
        else:
            g = report["groups"][gi]
            new_only.append({"id": g["id"], "size": g["size"], "keyword": g["keyword"], "members": g["members"]})
    resolved = []
    for oi, members in enumerate(old_groups):
        _, jac = best_match(members, new_groups)
        if jac < 0.5:
            g = old["groups"][oi]
            resolved.append({"id": g.get("id", oi + 1), "size": len(members),
                             "keyword": g.get("keyword", ""), "members": sorted(members)})
    old_root = old.get("root")
    warning = None
    if old_root and os.path.normpath(old_root) != os.path.normpath(report["root"]):
        warning = f"baseline root {old_root} differs from {report['root']}"
    return {
        "baseline": os.path.abspath(baseline_path),
        "baseline_generated_at": old.get("generated_at"),
        "summary_delta": delta,
        "group_matches": matches,
        "new_groups": new_only,
        "resolved_groups": resolved,
        "warning": warning,
    }


def write_pairs_csv(path: str, rows: Sequence[tuple], infos: Sequence[FileInfo], group_of: dict[int, int]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["a", "b", "score", "cos_all", "containment", "cos_api", "cos_purpose", "name_sim",
                    "same_group", "near_duplicate"])
        for i, j, score, ca, cont, capi, cp, ns in rows:
            same = i in group_of and group_of.get(i) == group_of.get(j)
            w.writerow([infos[i].rel, infos[j].rel, f"{score:.2f}", f"{ca:.4f}", f"{cont:.4f}", f"{capi:.4f}",
                        f"{cp:.4f}", f"{ns:.4f}", int(same),
                        int(cont >= NEAR_DUP_CONTAINMENT or ca >= NEAR_DUP_COS_ALL)])


def write_text_file(path: str, text: str) -> None:
    """Write via a temp file + rename (atomic); special files such as /dev/null are written directly."""
    if os.path.exists(path) and not os.path.isfile(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp_path, path)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="similarity_report.py",
        description="Group the scripts in a directory that do nearly the same job (static analysis only).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
method:
  features per file (IDF weighted): lex (token 5-grams), anon (anonymised 5-grams), ast (Python only),
  call, imp, opt (CLI flags), word (doc/comment words), stem (file-name segments), def.
  score = 100*(0.52*(0.55*cos_all + 0.30*containment + 0.15*cos_api)
                  + 0.48*(0.50*cos_purpose + 0.25*cos_api + 0.25*name_sim))
          + 4 when name_sim >= 0.72   + 8 when containment >= 0.85   (capped at 100)
  pairs with score >= --threshold are clustered by frontier expansion from the densest file.

tips:
  * very small directories (< ~10 scripts): add --idf-max-ratio 1 - the 45% rule otherwise drops
    every feature two files share;
  * large repositories: --preset fast (or raise --cand-*) keeps the number of scored pairs down;
  * CI: --fail-above N exits 1 when more than N groups are found; --summary-json prints the summary;
  * --compare old.json lists new / resolved groups since the previous report.

exit status:
  0 ok · 1 more groups than --fail-above · 2 bad arguments / directory · 3 unexpected error
""",
    )
    p.add_argument("dir", nargs="?", default=".", help="directory to analyse (default: .)")
    p.add_argument("-o", "--output", default="similarity_report.json",
                   help="report path, '-' for stdout (default: ./similarity_report.json)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sel = p.add_argument_group("file selection")
    sel.add_argument("--ext", default="", metavar="LIST",
                     help="comma separated script extensions (replaces the built-in list; 'all' = every text file)")
    sel.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                     help="skip files/directories matching GLOB, e.g. --exclude 'test_*.py' (repeatable)")
    sel.add_argument("--exclude-from", metavar="FILE", help="read exclude globs from FILE (one per line, # comments)")
    sel.add_argument("--include-hidden", action="store_true", help="also analyse dotfiles and dot-directories")
    sel.add_argument("--include-skip-dirs", action="store_true",
                     help="do not prune VCS/cache/dependency directories such as .git, node_modules, venv")
    sel.add_argument("--no-recursive", action="store_true", help="do not descend into sub-directories")
    sel.add_argument("--no-shebang", action="store_true", help="ignore extension-less files that start with #!")
    sel.add_argument("--max-size-mb", type=float, default=2.0, help="skip files larger than this (default: 2.0)")
    sel.add_argument("--min-lines", type=int, default=0, help="skip files with fewer lines (default: 0)")

    sc = p.add_argument_group("scoring / clustering")
    sc.add_argument("-t", "--threshold", type=float, default=30.0,
                    help="group threshold on the 0-100 score (default: 30)")
    sc.add_argument("--cohesion", type=float, default=0.5,
                    help="cohesion test as a fraction of --threshold (default: 0.5)")
    sc.add_argument("--shingle-k", type=int, default=5, help="token n-gram size for lexical shingles (default: 5)")
    sc.add_argument("--idf-max-df", type=int, default=300,
                    help="drop features found in more files than this (default: 300)")
    sc.add_argument("--idf-max-ratio", type=float, default=0.45,
                    help="... or in more than this fraction of files (default: 0.45)")
    sc.add_argument("--cand-all", type=float, default=0.05, help="candidate threshold on cos_all (default: 0.05)")
    sc.add_argument("--cand-api", type=float, default=0.12, help="candidate threshold on cos_api (default: 0.12)")
    sc.add_argument("--cand-purpose", type=float, default=0.12,
                    help="candidate threshold on cos_purpose (default: 0.12)")
    sc.add_argument("--cand-containment", type=float, default=0.30,
                    help="candidate threshold on approximate token containment (default: 0.30)")
    sc.add_argument("--preset", choices=["fast", "balanced", "thorough"], default="balanced",
                    help="candidate-generation presets: fast = fewer candidates (all .08 / api .20 / purpose "
                         ".20 / containment .40), balanced = the defaults, thorough = more candidates "
                         "(.03 / .08 / .08 / .20); explicit --cand-* flags win")
    sc.add_argument("--name-bucket-max", type=int, default=NAME_BUCKET_MAX,
                    help="largest filename-variant family expanded into candidate pairs (default: %(default)s)")

    rp = p.add_argument_group("report")
    rp.add_argument("--top-pairs", type=int, default=200, help="number of top pairs listed (default: 200)")
    rp.add_argument("--min-family", type=int, default=5,
                    help="minimum scripts for a functional family keyword (default: 5)")
    rp.add_argument("--max-families", type=int, default=40, help="maximum number of families listed (default: 40)")
    rp.add_argument("--examples", type=int, default=8, help="example file names per family (default: 8)")
    rp.add_argument("--pairs-csv", metavar="FILE", help="also write every scored pair to FILE (CSV)")
    rp.add_argument("--compare", metavar="PREV.json",
                    help="compare with a previous report (adds a 'changes' section)")
    rp.add_argument("--repo", metavar="OWNER/NAME", help="override the 'repository' field (auto-detected from git)")
    rp.add_argument("--absolute-paths", action="store_true",
                    help="store absolute paths instead of paths relative to DIR")

    md = p.add_argument_group("modes")
    md.add_argument("--exact-only", action="store_true", help="only report byte-identical duplicates (fast)")
    md.add_argument("--list-files", action="store_true", help="print the files that would be analysed, then exit")
    md.add_argument("--fail-above", type=int, default=None, metavar="N",
                    help="exit with status 1 when more than N groups are found (CI gate)")
    md.add_argument("--summary-json", action="store_true", help="print the report summary as JSON on stdout")

    ux = p.add_argument_group("output / performance")
    ux.add_argument("-j", "--workers", type=int, default=0,
                    help=f"worker processes (default: all CPUs, capped at {DEFAULT_MAX_WORKERS}; 1 = in-process)")
    ux.add_argument("--serial", action="store_true", help="shorthand for --workers 1")
    ux.add_argument("--progress", choices=["auto", "rich", "plain", "none"], default="auto",
                    help="progress display (default: rich on a terminal, plain without rich, none when piped)")
    ux.add_argument("--no-color", action="store_true", help="disable colours")
    ux.add_argument("-q", "--quiet", action="store_true", help="no progress, no summary (only the report file)")
    ux.add_argument("-v", "--verbose", action="store_true", help="stage timings, skip counts and index statistics")
    args = p.parse_args(argv)
    if args.serial:
        args.workers = 1
    elif args.workers <= 0:
        args.workers = default_workers()
    presets = {
        "fast": {"cand_all": 0.08, "cand_api": 0.20, "cand_purpose": 0.20, "cand_containment": 0.40},
        "thorough": {"cand_all": 0.03, "cand_api": 0.08, "cand_purpose": 0.08, "cand_containment": 0.20},
    }
    if args.preset in presets:
        for key, value in presets[args.preset].items():
            if getattr(args, key) == p.get_default(key):      # only where the user did not choose explicitly
                setattr(args, key, value)
    if not 0 <= args.threshold <= 100:
        p.error("--threshold must be between 0 and 100")
    if args.shingle_k < 2:
        p.error("--shingle-k must be >= 2")
    if args.min_lines < 0:
        p.error("--min-lines must be >= 0")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    global _S
    args = parse_args(argv)
    ui = UI(args)
    t_start = time.monotonic()
    timings: dict[str, float] = {}
    pool_a: Any = None
    pool_b: Any = None
    _S = None
    try:
        root = os.path.abspath(os.path.expanduser(args.dir))
        if not os.path.isdir(root):
            ui.error(f"error: not a directory: {args.dir}")
            return 2
        if args.output != "-" and os.path.isdir(args.output):
            ui.error(f"error: --output is a directory: {args.output}")
            return 2

        # 1. scan ------------------------------------------------------------------
        t = time.monotonic()
        refs = scan(root, args, ui)
        timings["scan"] = round(time.monotonic() - t, 3)
        if args.list_files:
            for r in refs:
                print(r.rel)
            return 0

        # 2. extract ---------------------------------------------------------------
        t = time.monotonic()
        pool_a = open_pool(args.workers, ui)
        workers_used = args.workers if pool_a is not None else 1
        infos, too_short = extract_all(refs, args, ui, pool_a)
        if pool_a is not None:
            pool_a.terminate()
            pool_a = None
        timings["extract"] = round(time.monotonic() - t, 3)
        if too_short:
            ui.verbose_note(f"{too_short} file(s) below --min-lines={args.min_lines} were skipped")

        dup_sets = exact_duplicate_sets(infos)
        pairs: list[tuple] = []
        results: dict[tuple[int, int], tuple] = {}
        groups: list[list[int]] = []
        group_of: dict[int, int] = {}
        stats: dict[str, Any] = {}
        top_rows: list[tuple] = []

        if len(infos) >= 2 and not args.exact_only:
            n = len(infos)
            # 3. file names + vectors ----------------------------------------------
            t = time.monotonic()
            task = ui.task("Vectors + IDF", 2 * n)
            seg = build_segmenter(infos)
            segment_names(infos, seg, task)
            stats = build_vectors(infos, args.idf_max_df, args.idf_max_ratio, task)
            task.finish(note=f"{stats['kept']:,}/{stats['features']:,} features kept")
            timings["vectors"] = round(time.monotonic() - t, 3)
            ui.verbose_note(f"index: {stats['features']:,} features, {stats['features'] - stats['kept']:,} dropped "
                            f"(df > {stats['limit']:.0f}); {stats['unique_shingles']:,} shingles in total, "
                            f"{stats['boilerplate_shingles']:,} boilerplate shingles above the cap")

            t = time.monotonic()
            task = ui.task("Indexes")
            indexes = [
                Index([i.vall for i in infos], stats["df"]),
                Index([i.vapi for i in infos], stats["df"]),
                Index([i.vpur for i in infos], stats["df"]),
            ]
            _S = Shared(indexes, args.cand_containment, stats["offset"], stats["is_lex"], infos,
                        stats["is_api"], stats["is_pur"])
            del indexes
            for info in infos:                        # only the per-file counts are needed from here on
                info.shingles = set()
            task.finish(note=f"{sum(1 for b in stats['is_lex'] if b):,} shared raw shingles")
            timings["index"] = round(time.monotonic() - t, 3)

            # 4. candidates ----------------------------------------------------------
            pool_b = open_pool(args.workers, ui, initializer=_init_shared, initargs=(_S,))
            workers_used = args.workers if pool_b is not None else 1
            t = time.monotonic()
            pairs = generate_candidates(infos, pool_b, ui, args.cand_all, args.cand_api, args.cand_purpose,
                                        args.cand_containment, args.name_bucket_max)
            timings["candidates"] = round(time.monotonic() - t, 3)

            # 5. scoring --------------------------------------------------------------
            t = time.monotonic()
            results = score_pairs(pairs, pool_b, ui)
            top_rows = sorted(((i, j) + r for (i, j), r in results.items()),
                              key=lambda r: (-r[2], infos[r[0]].rel, infos[r[1]].rel))
            timings["scoring"] = round(time.monotonic() - t, 3)

            # 6. clustering -----------------------------------------------------------
            t = time.monotonic()
            task = ui.task("Cluster")
            groups = build_groups(n, {k: v[0] for k, v in results.items()}, args.threshold, args.cohesion)
            group_of = {m: gi + 1 for gi, g in enumerate(groups) for m in g}
            task.finish(note=f"{len(groups)} groups, {len(group_of)} files")
            timings["clustering"] = round(time.monotonic() - t, 3)
            if pool_b is not None:
                pool_b.terminate()
                pool_b = None

        # 7. report --------------------------------------------------------------------
        t = time.monotonic()
        task = ui.task("Write report")
        n = len(infos)
        py_files = sum(1 for i in infos if i.lang == "python")
        unparseable = [i.rel for i in infos if i.lang == "python" and i.parsed is False]
        near_dups = sum(1 for r in results.values() if r[2] >= NEAR_DUP_CONTAINMENT or r[1] >= NEAR_DUP_COS_ALL)
        at_threshold = sum(1 for r in results.values() if r[0] >= args.threshold)
        summary = {
            "files_analyzed": n,
            "python_files": py_files,
            "non_python_files": n - py_files,
            "groups": len(groups),
            "files_in_groups": len(group_of),
            "singletons": n - len(group_of),
            "largest_group": max((len(g) for g in groups), default=0),
            "scored_pairs": len(results),
            "pairs_at_or_above_threshold": at_threshold,
            "near_duplicate_pairs": near_dups,
            "exact_duplicate_sets": len(dup_sets),
            "parse_failures": len(unparseable),
            "total_lines": sum(i.lines for i in infos),
        }
        method: dict[str, Any] = {
            "goal": "group files that do nearly the same job",
            "signals": dict(SIGNAL_WEIGHTS),
            "score_formula": (
                "100*(0.52*(0.55*cos_all + 0.30*containment + 0.15*cos_api) "
                "+ 0.48*(0.50*cos_purpose + 0.25*cos_api + 0.25*name_sim)); "
                f"plus a filename-variant boost (+{NAME_VARIANT_BOOST:g} when name_sim >= 0.72) and a "
                f"near-literal-copy boost (+{COPY_BOOST:g} when containment >= {NEAR_DUP_CONTAINMENT:g}); "
                "capped at 100"
            ),
            "idf": (f"log((N+1)/(df+1)) + 0.15; features with df > {args.idf_max_df} or df > "
                    f"{args.idf_max_ratio:.0%} of N are dropped"),
            "candidate_generation": [
                f"cos_all >= {args.cand_all:g}",
                f"cos_api >= {args.cand_api:g}",
                f"cos_purpose >= {args.cand_purpose:g}",
                "normalised filename variants (corpus-segmented words + prefixes)",
                f"approx. token containment >= {args.cand_containment:g}",
            ],
            "clustering": ("frontier expansion from the densest file (a group may grow through any member) "
                           "with a cohesion test and one conservative refinement pass"),
            "group_threshold": args.threshold,
            "workers": workers_used,
            "score_components": {kk: vv.format(k=args.shingle_k, minc=MIN_CONTAINMENT_SHINGLES)
                                 for kk, vv in SCORE_COMPONENTS.items()},
            "near_duplicate_rule": f"containment >= {NEAR_DUP_CONTAINMENT:g} or cos_all >= {NEAR_DUP_COS_ALL:g}",
            "file_selection": {
                "extensions": args.ext or ",".join(sorted(LANG_BY_EXT)),
                "recursive": not args.no_recursive,
                "include_hidden": args.include_hidden,
                "max_size_mb": args.max_size_mb,
                "min_lines": args.min_lines,
                "excludes": list(getattr(args, "excludes_effective", args.exclude)),
            },
            "caveats": [
                "Static analysis only: no file was executed.",
                "Non-Python files use lexical, filename, and vocabulary features only (no AST).",
                f"Python files that fail to parse on Python {platform.python_version()} use lexical features only.",
                "Similarity measures implementation/purpose overlap, not proven equivalence.",
                "Candidate pairs are generated approximately; pairs below the candidate thresholds are never scored.",
            ],
            "timing_seconds": dict(timings),
        }
        if stats:
            method["index"] = {"features": stats["features"], "features_kept": stats["kept"]}
        if args.exact_only:
            method["mode"] = "exact-only (features and pair scoring skipped)"

        paths = [i.path if args.absolute_paths else i.rel for i in infos]
        groups_out = group_records(groups, infos, results, args.threshold)
        top_pairs = []
        for i, j, score, ca, cont, capi, cp, ns in top_rows[:args.top_pairs]:
            top_pairs.append({
                "a": paths[i], "b": paths[j], "score": round(score, 2),
                "cos_all": round(ca, 4), "containment": round(cont, 4), "cos_api": round(capi, 4),
                "cos_purpose": round(cp, 4), "name_sim": round(ns, 4),
                "same_group": (i in group_of and group_of.get(i) == group_of.get(j)),
                "near_duplicate": cont >= NEAR_DUP_CONTAINMENT or ca >= NEAR_DUP_COS_ALL,
            })
        if args.absolute_paths:
            dup_sets = [{**d, "files": [os.path.join(root, f) for f in d["files"]]} for d in dup_sets]
            unparseable = [os.path.join(root, f) for f in unparseable]
            groups_out = [dict(g, members=[os.path.join(root, m) for m in g["members"]]) for g in groups_out]
            fams = [dict(f, examples=[os.path.join(root, e) for e in f["examples"]])
                    for f in functional_families(infos, group_of, args.min_family, args.max_families, args.examples)] \
                if not args.exact_only else []
        else:
            fams = functional_families(infos, group_of, args.min_family, args.max_families, args.examples) \
                if not args.exact_only else []
        report: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "repository": args.repo or detect_repository(root),
            "root": root,
            "method": method,
            "summary": summary,
            "exact_duplicate_sets": dup_sets,
            "functional_families": fams,
            "unparseable_files": unparseable,
            "groups": groups_out,
            "top_pairs": top_pairs,
        }
        if args.compare:
            try:
                report["changes"] = compare_reports(report, args.compare)
            except (OSError, ValueError, KeyError, TypeError) as e:
                ui.note(f"warning: could not compare with {args.compare}: {e!r}")
        if args.pairs_csv and results:
            write_pairs_csv(args.pairs_csv, top_rows, infos, group_of)
        text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        if args.output == "-":
            sys.stdout.write(text)
            out_shown = "stdout"
        else:
            write_text_file(args.output, text)
            out_shown = os.path.abspath(args.output)
        task.finish(note=out_shown)
        if args.summary_json and args.output != "-":
            print(json.dumps(summary))
        ui.close()
        total = time.monotonic() - t_start
        ui.show_report(report, out_shown, total)
        ui.changes_warning(report)
        if args.fail_above is not None and summary["groups"] > args.fail_above:
            ui.error(f"fail: {summary['groups']} groups found (limit {args.fail_above})")
            return 1
        return 0
    except KeyboardInterrupt:
        ui.close()
        ui.note("interrupted")
        return 130
    except Exception as e:
        ui.close()
        if args.verbose:
            raise
        ui.error(f"error: {type(e).__name__}: {e}  (run with --verbose for a traceback)")
        return 3
    finally:
        for pool in (pool_a, pool_b):
            if pool is not None:
                pool.terminate()


if __name__ == "__main__":
    sys.exit(main())
