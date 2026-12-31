#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: secret-scan.py -- "secret-scan", a dependency-free offline
secret scanner that generates credential candidates (regex + AST flow), scores them with an
explainable weighted logistic model, and reports JSON/SARIF/text with fingerprints instead of
secret values, plus baselining and per-finding explain.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (shebang "#!/data/data/com.termux/files/usr/bin/env python").
  Stdlib only except a sibling module dh providing SKIP_DIRS (frozenset of directory names to
  prune from walks, e.g. .git, __pycache__, node_modules, .venv and similar).
- Privacy invariant: candidate secret VALUES live only in memory (Candidate.value); every
  report path (JSON, SARIF, text, explain) prints only fingerprints, lengths, and features.
- Exit codes: 0 clean, 1 fail-on threshold tripped (or explain found no candidate), 2 usage /
  unreadable input errors.

PUBLIC INTERFACE (exact)
- Constants: MAX_FILE_BYTES: int = 1_000_000; SECRET_NAME = re.compile(r"(?i)(key|secret|token|
  pass(?:word)?|cred(?:ential)?|sig|hmac|auth)"); PLACEHOLDER = re.compile(r"(?i)(?:xxx+|
  <[^>]*>|\$\{[^}]*\}|changeme|change-me|example|placeholder|your[_ -]?(?:key|token|secret)|
  dummy|not-a-secret)"); ASSIGNMENT_RE = verbose+icase regex matching NAME[:=]"QUOTED VALUE"
  where the name is [A-Za-z_]\w*, the quote is ' or ", and the value is 12+ chars of
  [^'"\r\n] closed by the same quote (backreference); KNOWN_TOKEN_RE = verbose regex
  alternating AKIA[0-9A-Z]{16}, gh[pousr]_[A-Za-z0-9_]{20,}, github_pat_[A-Za-z0-9_]{20,},
  xox[baprs]-[A-Za-z0-9-]{10,}, sk_(?:live|test)_[A-Za-z0-9]{12,} (all word-bounded);
  URL_USERINFO_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@");
  AUTH_CONTEXT_RE = re.compile(r"(?i)(authorization|x-api-key|x-auth|bearer|headers?|
  sign(?:ature)?|hmac|credential|password|token)"); HEX_RE = re.compile(r"(?i)^[0-9a-f]{24,}$").
- @dataclass Candidate(path: str, line: int, value: str, kind: str, name: str = "",
  context: str = "", source: str = "text", flow: bool = False).
- @dataclass Finding(path: str, line: int, fingerprint: str, length: int, entropy: float,
  kind: str, score: float, disposition: str, reasons: list[str], features: dict[str, Any]).
- fingerprint(value: str) -> str: sha256 of value.encode("utf-8", "surrogatepass"), first 8
  hex chars.
- shannon_entropy(value: str) -> float: 0.0 for empty; -sum((c/n) * log2(c/n)) over char
  counts.
- file_role(path: str) -> str: normalize backslashes to "/", lowercase; "test" when any path
  part is test/tests/fixture/fixtures/mocks or the basename starts with "test_" or is
  conftest.py/fixtures.py; "docs" for docs/doc/examples/example parts; "vendored" for
  vendor/vendored/third_party; "generated" for .min.js/.min.css/.lock basenames; else
  "source".
- is_text(data: bytes) -> bool: no b"\x00" in the first 8192 bytes.
- _line_context(lines, line, radius=2) -> str: join lines[max(0, line-3):min(len, line+2)]
  with "\n" (scoring context only, never output).
- _add(candidates, path, line, value, kind, *, name="", context="", source="text",
  flow=False) -> None: strip value; drop when len < 8 or blank; dedupe key (line,
  fingerprint(value)); on collision OR the flow flag into the existing candidate, fill an
  empty name, and let kind "known-token" override.
- generate_candidates(path: str, text: str) -> list[Candidate]: three regex passes --
  KNOWN_TOKEN_RE matches -> kind "known-token"; URL_USERINFO_RE matches (value rstripped of
  the chars space , ) ; " ') -> kind "url-userinfo"; ASSIGNMENT_RE matches -> kind
  "sensitive-assignment" when SECRET_NAME matches the assigned name, else kind "entropy" when
  the value is >= 20 chars with shannon entropy >= 3.4 (both with 2-line context); line
  numbers via text.count("\n", 0, start) + 1 (assignment uses the value group start). Then an
  AST pass (ast.parse; SyntaxError/ValueError -> skip): collect sensitive_names from every
  ast.Call whose ast.unparse(node.func).lower() contains sign/hmac/auth/header (all Name ids
  inside) and every Store-context ast.Subscript whose unquoted lowercase slice contains
  authorization/api-key/token; then for every ast.Assign/AnnAssign/keyword with a str Constant
  value of >= 8 chars: name = ", ".join(unparsed targets) / unparsed target / keyword arg,
  flow = any identifier in name is in sensitive_names, sensitive = SECRET_NAME matches name,
  auth_context = AUTH_CONTEXT_RE matches the source line; when sensitive or flow or
  auth_context, add with kind "ast-flow" when flow else "ast-context", source "ast", context.
- extract_features(candidate, role: str, tracked: bool) -> dict[str, Any]: keys exactly
  length, entropy (round 3), charset_classes (count of [a-z], [A-Z], \d, [^A-Za-z0-9] regex
  hits), sensitive_identifier (SECRET_NAME on the candidate name), auth_context
  (AUTH_CONTEXT_RE on the context), one_hop_flow (candidate.flow), file_role, nearby_comment
  (r"#|//|/\*|<!--" in context), tracked_by_git, placeholder (PLACEHOLDER on value),
  looks_like_hash (HEX_RE.fullmatch), provider_hint (kind in {known-token, url-userinfo}).
- WEIGHTS: dict[str, float] = {"bias": -2.0, "sensitive_identifier": 1.5, "auth_context":
  1.2, "one_hop_flow": 1.7, "length_16_plus": 0.35, "length_24_plus": 0.55, "entropy_3_plus":
  0.45, "entropy_4_plus": 0.65, "provider_hint": 2.8, "tracked_by_git": 0.2, "role_test":
  -1.5, "role_docs": -1.0, "role_vendored": -2.0, "role_generated": -1.0, "placeholder": -3.0,
  "looks_like_hash": -1.3} -- inspectable, deterministic, NOT a probability model.
- rank_candidate(candidate, features) -> tuple[float, list[str]]: start at bias; add weight
  for each truthy boolean feature (sensitive_identifier, auth_context, one_hop_flow,
  provider_hint, tracked_by_git, placeholder, looks_like_hash) appending the underscore-to-
  space reason for all but tracked_by_git; +0.35/+0.55 for length >= 16/24 (reason "length at
  least 16" for the first); +0.45/+0.65 for entropy >= 3.0/4.0 (reason "higher character
  diversity" for the second); + role_{file_role} weight with reason "{role} file role" when
  present; confidence = logistic of the score clamped to [-30, 30]; kind known-token floors
  confidence at 0.98 with reason "recognized provider-shaped token"; url-userinfo floors at
  0.90 with reason "URL contains userinfo"; placeholder appends "placeholder-like value";
  return round(confidence, 3) and the reasons.
- git_tracked_files(root: Path) -> set[str]: subprocess git -C root ls-files (capture, text,
  timeout 10); any OSError/SubprocessError -> empty set; backslashes normalized to "/".
- iter_files(root: Path) -> Iterable[Path]: os.walk pruning dirs in SKIP_DIRS (in-place
  sorted), sorted filenames, skip files larger than MAX_FILE_BYTES (OSError-tolerant).
- scan(root: Path, files: "list[Path] | None" = None) -> list[Finding]: resolve root; walk
  (or use the given files); skip unreadable, binary (is_text), and non-UTF-8 files; relpath =
  posix path relative to root; role + git-tracked flag; per candidate build features, rank,
  and set disposition: "likely-not" when placeholder else "confirmed" for score >= 0.70,
  "likely" for >= 0.30, "likely-not" below; build Finding (fingerprint of the value, features
  dict included); sort by (-score, path, line, fingerprint).
- load_baseline(path) -> set[tuple[str, str]]: missing -> empty; unreadable/bad JSON ->
  stderr "Warning: could not read baseline {path}" and empty; keep entries whose "expires"
  (ISO) >= today; returns (path, fingerprint) pairs.
- apply_baseline(findings, suppressed) -> list[Finding]: drop findings whose (path,
  fingerprint) is suppressed.
- write_baseline(path, findings, reason: str, expires: str) -> None: date.fromisoformat or
  SystemExit("--expires must be YYYY-MM-DD"); past/equal dates SystemExit("--expires must be
  a future date"); write {"version": 1, "entries": [{"path", "fingerprint", "reason",
  "expires"} ...]} as indent=2 JSON plus trailing newline, UTF-8.
- as_json(findings) -> str: json.dumps([asdict(f) for f in findings], indent=2).
- as_sarif(findings) -> str: SARIF 2.1.0 (schema json.schemastore.org/sarif-2.1.0.json) with
  one run, driver "semantic-secret-scan" (informationUri "https://github.com/"), one rule
  "semantic-secret-scan" / "PotentialSecret" (warning level, helpUri "https://github.com/");
  per finding: level "error" when score >= 0.85 else "warning", message text
  "{disposition}: {kind}; fingerprint {fp}; {length} chars; score {score:.3f}", artifact uri +
  startLine, partialFingerprints {"secretFingerprint": fp}.
- print_report(findings, total, json_output, sarif) -> None: dispatch to as_json/as_sarif;
  text mode prints "CANDIDATES {total} " + chr(8594) + " CONFIRMED {n} " + chr(183) + "
  LIKELY {n} " + chr(183) + " LIKELY-NOT {n}", then per non-"likely-not" finding: level HIGH
  (score >= 0.85) else MEDIUM in a 6-wide field, "{path}:{line}", "{kind} " + chr(183) + "
  {length} chars " + chr(183) + " entropy {entropy:.2f} " + chr(183) + " fingerprint {fp} " +
  chr(183) + " score {score:.2f}", then "       signals: {reasons joined ', '}" when present;
  then a blank line, "Rotation checklist:" and four fixed checklist lines, ending with
  "Secret values are never printed. This scanner does not verify credentials.".
- explain(root: Path, target: str) -> int: split on the LAST ":" into PATH:LINE (int);
  malformed -> stderr "Use: secret-scan explain PATH:LINE", return 2; the file must resolve
  beneath the root and decode as UTF-8 text else stderr "Could not read a text file beneath
  the scan root." and 2; no candidate at that line -> "No candidate found at {path}:{line}"
  and 1; else per candidate print "{path}:{line} " + chr(8212) + " {kind}", "fingerprint:
  {fp}", "score: {conf:.3f}", "features:" with one "  {key}: {value}" per feature, and
  "signals: {...|none}"; return 0.
- main(argv: list[str] | None = None) -> int; __main__ guard: raise SystemExit(main()).

CLI SURFACE (argparse; prog "secret-scan"; description "Offline, explainable source scanner;
candidate values are never output.")
- paths: nargs "*", default ["."], help "files or directories to scan (default: current
  directory, recursive)".
- --json (print JSON report); --sarif (print SARIF 2.1.0); --report (print the
  human-readable report (the default)); --fail-on {high, medium, low} default None ("exit
  non-zero when a finding meets this confidence threshold").
- --baseline default ".secret-scan-baseline.json"; --no-baseline; --explain metavar
  "PATH:LINE"; --baseline-update; --reason ("required justification for baseline update");
  --expires ("baseline expiry date (YYYY-MM-DD)").
- Flow: resolve and dedupe roots; nonexistent root -> stderr "Scan path not found: {r}",
  exit 2; scan root = first directory root else the file's parent. --explain delegates to
  explain(). Directories scan via scan(r); files via scan(r.parent, files=[r]).
  baseline_path = root / args.baseline. --baseline-update requires --reason and --expires
  (parser.error otherwise): write_baseline then print "Baseline updated with {n}
  fingerprints. Entries expire on the specified date." and return 0. Apply the baseline
  unless --no-baseline. Report with total = len(all_findings) BEFORE baseline filtering.
  --fail-on maps high/medium/low -> 0.85/0.70/0.30 and returns 1 when any surviving finding's
  score >= the threshold; otherwise 0.

EDGE CASES & ERROR HANDLING
- Oversized (> 1 MB), binary, undecodable, or unreadable files are silently skipped.
- Syntax-broken Python still gets the regex passes (AST pass skipped).
- Placeholder-looking values are force-dispositioned "likely-not" regardless of score.
- Expired or unreadable baseline entries never suppress findings; --no-baseline disables
  suppression entirely.
- git absence or failure degrades to "not tracked" (no weight), never an error.

NON-FUNCTIONAL
- Deterministic: fixed weights, stable sort keys, sorted directory traversal.
- Values never reach any output or the baseline file; only 8-hex fingerprints.
- File-size cap and NUL-sniff keep the scan cheap; no concurrency required."""

from __future__ import annotations
import argparse
import ast
from dataclasses import asdict, dataclass
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterable

from dh import SKIP_DIRS


MAX_FILE_BYTES: int = 1_000_000
SECRET_NAME = re.compile(r"(?i)(key|secret|token|pass(?:word)?|cred(?:ential)?|sig|hmac|auth)")
PLACEHOLDER = re.compile(
    r"(?i)(?:xxx+|<[^>]*>|\$\{[^}]*\}|changeme|change-me|"
    r"example|placeholder|your[_ -]?(?:key|token|secret)|"
    r"dummy|not-a-secret)"
)
ASSIGNMENT_RE = re.compile(r"""(?ix)
    \b(?P<name>[A-Za-z_]\w*)\b\s*[:=]\s*
    (?P<quote>['"])(?P<value>[^'"\r\n]{12,})(?P=quote)
    """)
KNOWN_TOKEN_RE = re.compile(r"""(?x)
    \b(?:AKIA[0-9A-Z]{16}|
       gh[pousr]_[A-Za-z0-9_]{20,}|
       github_pat_[A-Za-z0-9_]{20,}|
       xox[baprs]-[A-Za-z0-9-]{10,}|
       sk_(?:live|test)_[A-Za-z0-9]{12,})
    """)
URL_USERINFO_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")
AUTH_CONTEXT_RE = re.compile(
    r"(?i)(authorization|x-api-key|x-auth|bearer|headers?|" r"sign(?:ature)?|hmac|credential|password|token)"
)
HEX_RE = re.compile(r"(?i)^[0-9a-f]{24,}$")


@dataclass
class Candidate:
    path: str
    line: int
    value: str  # Kept in memory only; never serialized or printed.
    kind: str
    name: str = ""
    context: str = ""
    source: str = "text"
    flow: bool = False


@dataclass
class Finding:
    path: str
    line: int
    fingerprint: str
    length: int
    entropy: float
    kind: str
    score: float
    disposition: str
    reasons: list[str]
    features: dict[str, Any]


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for char in value:
        counts[char] = counts.get(char, 0) + 1
    n = len(value)
    return -sum((count / n) * math.log2(count / n) for count in counts.values())


def file_role(path: str) -> str:
    normalized = path.replace("\\", "/").lower()
    parts = normalized.split("/")
    name = parts[-1]
    if (
        any(part in {"test", "tests", "fixture", "fixtures", "mocks"} for part in parts)
        or name.startswith("test_")
        or name in {"conftest.py", "fixtures.py"}
    ):
        return "test"
    if any(part in {"docs", "doc", "examples", "example"} for part in parts):
        return "docs"
    if any(part in {"vendor", "vendored", "third_party"} for part in parts):
        return "vendored"
    if name.endswith((".min.js", ".min.css", ".lock")):
        return "generated"
    return "source"


def is_text(data: bytes) -> bool:
    return b"\x00" not in data[:8192]


def _line_context(lines: list[str], line: int, radius: int = 2) -> str:
    start = max(0, line - 1 - radius)
    end = min(len(lines), line + radius)
    # Internal scoring context only; it is never included in output.
    return "\n".join(lines[start:end])


def _add(
    candidates: dict[tuple[int, str], Candidate],
    path: str,
    line: int,
    value: str,
    kind: str,
    *,
    name: str = "",
    context: str = "",
    source: str = "text",
    flow: bool = False,
) -> None:
    value = value.strip()
    if len(value) < 8 or not value.strip():
        return
    key = (line, fingerprint(value))
    existing = candidates.get(key)
    if existing is None:
        candidates[key] = Candidate(path, line, value, kind, name=name, context=context, source=source, flow=flow)
    else:
        existing.flow |= flow
        if name and not existing.name:
            existing.name = name
        if kind == "known-token":
            existing.kind = kind


def generate_candidates(path: str, text: str) -> list[Candidate]:
    lines = text.splitlines()
    candidates: dict[tuple[int, str], Candidate] = {}

    for match in KNOWN_TOKEN_RE.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        _add(candidates, path, line, match.group(), "known-token")

    for match in URL_USERINFO_RE.finditer(text):
        # Record the full userinfo portion only in memory; report a safe fingerprint.
        value = match.group().rstrip(" ,);\"'")
        line = text.count("\n", 0, match.start()) + 1
        _add(candidates, path, line, value, "url-userinfo")

    for match in ASSIGNMENT_RE.finditer(text):
        value = match.group("value")
        name = match.group("name")
        line = text.count("\n", 0, match.start("value")) + 1
        if SECRET_NAME.search(name):
            _add(candidates, path, line, value, "sensitive-assignment", name=name, context=_line_context(lines, line))
        elif len(value) >= 20 and shannon_entropy(value) >= 3.4:
            _add(candidates, path, line, value, "entropy", name=name, context=_line_context(lines, line))

    # AST-based context candidates and deliberately shallow one-hop flow:
    # local assignments are considered sensitive when their identifier is later
    # used in a signing/auth call or assigned into a header-like subscript.
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError):
        tree = None

    if tree is not None:
        sensitive_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                call_name = ast.unparse(node.func).lower()
                if any(term in call_name for term in ("sign", "hmac", "auth", "header")):
                    for child in ast.walk(node):
                        if isinstance(child, ast.Name):
                            sensitive_names.add(child.id)

            if isinstance(node, ast.Subscript):
                subscript_text = ast.unparse(node.slice).strip("'\"").lower()
                if any(term in subscript_text for term in ("authorization", "api-key", "token")):
                    if isinstance(node.ctx, ast.Store):
                        for child in ast.walk(node):
                            if isinstance(child, ast.Name):
                                sensitive_names.add(child.id)

        for node in ast.walk(tree):
            value_node: ast.expr | None = None
            name = ""
            if isinstance(node, ast.Assign):
                value_node = node.value
                name = ", ".join(ast.unparse(target) for target in node.targets)
            elif isinstance(node, ast.AnnAssign):
                value_node = node.value
                name = ast.unparse(node.target)
            elif isinstance(node, ast.keyword):
                value_node = node.value
                name = node.arg or ""

            if not isinstance(value_node, ast.Constant) or not isinstance(value_node.value, str):
                continue

            value = value_node.value
            if len(value) < 8:
                continue
            line = getattr(value_node, "lineno", getattr(node, "lineno", 1))
            source_line = lines[line - 1] if 0 < line <= len(lines) else ""
            flow = bool(set(re.findall(r"[A-Za-z_]\w*", name)) & sensitive_names)
            sensitive = bool(SECRET_NAME.search(name))
            auth_context = bool(AUTH_CONTEXT_RE.search(source_line))

            if sensitive or flow or auth_context:
                _add(
                    candidates,
                    path,
                    line,
                    value,
                    "ast-flow" if flow else "ast-context",
                    name=name,
                    context=_line_context(lines, line),
                    source="ast",
                    flow=flow,
                )

    return list(candidates.values())


def extract_features(candidate: Candidate, role: str, tracked: bool) -> dict[str, Any]:
    value = candidate.value
    classes = sum(
        bool(pattern.search(value))
        for pattern in (re.compile(r"[a-z]"), re.compile(r"[A-Z]"), re.compile(r"\d"), re.compile(r"[^A-Za-z0-9]"))
    )
    context = candidate.context.lower()
    name = candidate.name.lower()
    return {
        "length": len(value),
        "entropy": round(shannon_entropy(value), 3),
        "charset_classes": classes,
        "sensitive_identifier": bool(SECRET_NAME.search(name)),
        "auth_context": bool(AUTH_CONTEXT_RE.search(context)),
        "one_hop_flow": candidate.flow,
        "file_role": role,
        "nearby_comment": bool(re.search(r"#|//|/\*|<!--", context)),
        "tracked_by_git": tracked,
        "placeholder": bool(PLACEHOLDER.search(value)),
        "looks_like_hash": bool(HEX_RE.fullmatch(value)),
        "provider_hint": candidate.kind in {"known-token", "url-userinfo"},
    }


# Inspectable, deterministic score weights. The sigmoid maps the weighted
# feature total to a confidence-like ranking score; this is not a probability.
WEIGHTS: dict[str, float] = {
    "bias": -2.0,
    "sensitive_identifier": 1.5,
    "auth_context": 1.2,
    "one_hop_flow": 1.7,
    "length_16_plus": 0.35,
    "length_24_plus": 0.55,
    "entropy_3_plus": 0.45,
    "entropy_4_plus": 0.65,
    "provider_hint": 2.8,
    "tracked_by_git": 0.2,
    "role_test": -1.5,
    "role_docs": -1.0,
    "role_vendored": -2.0,
    "role_generated": -1.0,
    "placeholder": -3.0,
    "looks_like_hash": -1.3,
}


def rank_candidate(candidate: Candidate, features: dict[str, Any]) -> tuple[float, list[str]]:
    score = WEIGHTS["bias"]
    reasons: list[str] = []

    for key in (
        "sensitive_identifier",
        "auth_context",
        "one_hop_flow",
        "provider_hint",
        "tracked_by_git",
        "placeholder",
        "looks_like_hash",
    ):
        if features[key]:
            score += WEIGHTS[key]
            if key != "tracked_by_git":
                reasons.append(key.replace("_", " "))

    if features["length"] >= 16:
        score += WEIGHTS["length_16_plus"]
        reasons.append("length at least 16")
    if features["length"] >= 24:
        score += WEIGHTS["length_24_plus"]
    if features["entropy"] >= 3.0:
        score += WEIGHTS["entropy_3_plus"]
    if features["entropy"] >= 4.0:
        score += WEIGHTS["entropy_4_plus"]
        reasons.append("higher character diversity")

    role = features["file_role"]
    role_key = f"role_{role}"
    if role_key in WEIGHTS:
        score += WEIGHTS[role_key]
        reasons.append(f"{role} file role")

    # Numerically stable logistic transform.
    confidence = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, score))))
    if candidate.kind == "known-token":
        confidence = max(confidence, 0.98)
        reasons.append("recognized provider-shaped token")
    elif candidate.kind == "url-userinfo":
        confidence = max(confidence, 0.90)
        reasons.append("URL contains userinfo")

    if features["placeholder"]:
        reasons.append("placeholder-like value")
    return round(confidence, 3), reasons


def git_tracked_files(root: Path) -> set[str]:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files"], check=True, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    return {line.replace("\\", "/") for line in result.stdout.splitlines()}


def iter_files(root: Path) -> Iterable[Path]:
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for filename in sorted(files):
            path = Path(current) / filename
            try:
                if path.stat().st_size <= MAX_FILE_BYTES:
                    yield path
            except OSError:
                continue


def scan(root: Path, files: "list[Path] | None" = None) -> list[Finding]:
    root = root.resolve()
    tracked = git_tracked_files(root)
    findings: list[Finding] = []

    for file_path in iter_files(root) if files is None else files:
        try:
            raw = file_path.read_bytes()
        except OSError:
            continue
        if not is_text(raw):
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue

        relpath = file_path.relative_to(root).as_posix()
        role = file_role(relpath)
        is_tracked = relpath in tracked

        for candidate in generate_candidates(relpath, text):
            features = extract_features(candidate, role, is_tracked)
            confidence, reasons = rank_candidate(candidate, features)
            if features["placeholder"]:
                disposition = "likely-not"
            elif confidence >= 0.70:
                disposition = "confirmed"
            elif confidence >= 0.30:
                disposition = "likely"
            else:
                disposition = "likely-not"

            findings.append(
                Finding(
                    path=relpath,
                    line=candidate.line,
                    fingerprint=fingerprint(candidate.value),
                    length=len(candidate.value),
                    entropy=features["entropy"],
                    kind=candidate.kind,
                    score=confidence,
                    disposition=disposition,
                    reasons=reasons,
                    features=features,
                )
            )

    return sorted(findings, key=lambda f: (-f.score, f.path, f.line, f.fingerprint))


def load_baseline(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print(f"Warning: could not read baseline {path}", file=sys.stderr)
        return set()

    today = date.today().isoformat()
    result = set()
    for item in data.get("entries", []):
        expires = item.get("expires", "")
        if expires and expires >= today:
            result.add((item.get("path", ""), item.get("fingerprint", "")))
    return result


def apply_baseline(findings: list[Finding], suppressed: set[tuple[str, str]]) -> list[Finding]:
    return [finding for finding in findings if (finding.path, finding.fingerprint) not in suppressed]


def write_baseline(path: Path, findings: list[Finding], reason: str, expires: str) -> None:
    try:
        expiry = date.fromisoformat(expires)
    except ValueError as exc:
        msg = "--expires must be YYYY-MM-DD"
        raise SystemExit(msg) from exc
    if expiry <= date.today():
        msg = "--expires must be a future date"
        raise SystemExit(msg)
    entries = [
        {"path": item.path, "fingerprint": item.fingerprint, "reason": reason, "expires": expiry.isoformat()}
        for item in findings
    ]
    path.write_text(json.dumps({"version": 1, "entries": entries}, indent=2) + "\n", encoding="utf-8")


def as_json(findings: list[Finding]) -> str:
    # Finding contains no candidate value or source context.
    return json.dumps([asdict(finding) for finding in findings], indent=2)


def as_sarif(findings: list[Finding]) -> str:
    rules = [
        {
            "id": "semantic-secret-scan",
            "name": "PotentialSecret",
            "shortDescription": {"text": "Potential hard-coded credential"},
            "helpUri": "https://github.com/",
            "defaultConfiguration": {"level": "warning"},
        }
    ]
    results = []
    for finding in findings:
        results.append({
            "ruleId": "semantic-secret-scan",
            "level": "error" if finding.score >= 0.85 else "warning",
            "message": {
                "text": (
                    f"{finding.disposition}: {finding.kind}; "
                    f"fingerprint {finding.fingerprint}; "
                    f"{finding.length} chars; score {finding.score:.3f}"
                )
            },
            "locations": [
                {"physicalLocation": {"artifactLocation": {"uri": finding.path}, "region": {"startLine": finding.line}}}
            ],
            "partialFingerprints": {"secretFingerprint": finding.fingerprint},
        })
    return json.dumps(
        {
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "semantic-secret-scan",
                            "informationUri": "https://github.com/",
                            "rules": rules,
                        }
                    },
                    "results": results,
                }
            ],
        },
        indent=2,
    )


def print_report(findings: list[Finding], total: int, json_output: bool, sarif: bool) -> None:
    if json_output:
        print(as_json(findings))
        return
    if sarif:
        print(as_sarif(findings))
        return

    counts = {label: sum(f.disposition == label for f in findings) for label in ("confirmed", "likely", "likely-not")}
    print(
        f"CANDIDATES {total} → CONFIRMED {counts['confirmed']} · "
        f"LIKELY {counts['likely']} · LIKELY-NOT {counts['likely-not']}"
    )
    for finding in findings:
        if finding.disposition == "likely-not":
            continue
        level = "HIGH" if finding.score >= 0.85 else "MEDIUM"
        print(
            f"{level:6} {finding.path}:{finding.line}  "
            f"{finding.kind} · {finding.length} chars · "
            f"entropy {finding.entropy:.2f} · "
            f"fingerprint {finding.fingerprint} · score {finding.score:.2f}"
        )
        if finding.reasons:
            print(f"       signals: {', '.join(finding.reasons)}")

    print("\nRotation checklist:")
    print("- Assume every finding committed to git is compromised, even if later deleted.")
    print("- Revoke or rotate it with the provider; do not rely on deleting the file.")
    print("- Remove it from current code and consider appropriate history remediation.")
    print("- Review access logs and update dependent services.")
    print("Secret values are never printed. This scanner does not verify credentials.")


def explain(root: Path, target: str) -> int:
    try:
        path_text, line_text = target.rsplit(":", 1)
        target_line = int(line_text)
    except ValueError:
        print("Use: secret-scan explain PATH:LINE", file=sys.stderr)
        return 2

    file_path = (root / path_text).resolve()
    try:
        file_path.relative_to(root.resolve())
        text = file_path.read_text(encoding="utf-8")
    except (OSError, ValueError, UnicodeDecodeError):
        print("Could not read a text file beneath the scan root.", file=sys.stderr)
        return 2

    candidates = [c for c in generate_candidates(path_text, text) if c.line == target_line]
    if not candidates:
        print(f"No candidate found at {path_text}:{target_line}")
        return 1

    tracked = path_text.replace("\\", "/") in git_tracked_files(root.resolve())
    for candidate in candidates:
        features = extract_features(candidate, file_role(path_text), tracked)
        confidence, reasons = rank_candidate(candidate, features)
        print(f"{candidate.path}:{candidate.line} — {candidate.kind}")
        print(f"fingerprint: {fingerprint(candidate.value)}")
        print(f"score: {confidence:.3f}")
        print("features:")
        for key, value in features.items():
            print(f"  {key}: {value}")
        print(f"signals: {', '.join(reasons) if reasons else 'none'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="secret-scan", description="Offline, explainable source scanner; candidate values are never output."
    )
    parser.add_argument(
        "paths", nargs="*", default=["."], help="files or directories to scan (default: current directory, recursive)"
    )
    parser.add_argument("--json", action="store_true", help="print JSON report")
    parser.add_argument("--sarif", action="store_true", help="print SARIF 2.1.0")
    parser.add_argument("--report", action="store_true", help="print the human-readable report (the default)")
    parser.add_argument(
        "--fail-on",
        choices=("high", "medium", "low"),
        default=None,
        help="exit non-zero when a finding meets this confidence threshold",
    )
    parser.add_argument("--baseline", default=".secret-scan-baseline.json")
    parser.add_argument("--no-baseline", action="store_true")
    parser.add_argument("--explain", metavar="PATH:LINE")
    parser.add_argument("--baseline-update", action="store_true")
    parser.add_argument("--reason", help="required justification for baseline update")
    parser.add_argument("--expires", help="baseline expiry date (YYYY-MM-DD)")
    args = parser.parse_args(argv)

    roots = [Path(p).resolve() for p in args.paths]
    for r in roots:
        if not r.exists():
            print(f"Scan path not found: {r}", file=sys.stderr)
            return 2
    seen_roots: set[Path] = set()
    unique_roots: list[Path] = []
    for r in roots:
        if r not in seen_roots:
            seen_roots.add(r)
            unique_roots.append(r)
    roots = unique_roots
    root = next((r for r in roots if r.is_dir()), roots[0].parent)

    if args.explain:
        return explain(root, args.explain)

    all_findings: list[Finding] = []
    for r in roots:
        if r.is_dir():
            all_findings.extend(scan(r))
        else:
            all_findings.extend(scan(r.parent, files=[r]))
    baseline_path = root / args.baseline

    if args.baseline_update:
        if not args.reason or not args.expires:
            parser.error("--baseline-update requires --reason and --expires")
        write_baseline(baseline_path, all_findings, args.reason, args.expires)
        print(f"Baseline updated with {len(all_findings)} fingerprints. Entries expire on the specified date.")
        return 0

    findings = all_findings
    if not args.no_baseline:
        findings = apply_baseline(findings, load_baseline(baseline_path))

    print_report(findings, total=len(all_findings), json_output=args.json, sarif=args.sarif)

    if args.fail_on:
        threshold = {"high": 0.85, "medium": 0.70, "low": 0.30}[args.fail_on]
        if any(f.score >= threshold for f in findings):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
