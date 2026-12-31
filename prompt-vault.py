#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: prompt-vault.py, a file-first prompt runner
and evaluator CLI ("prompt-vault") for Python 3.11+ that stores prompts as
directories of markdown with YAML metadata, renders a tiny template syntax,
runs them against ollama/OpenAI-compatible/Anthropic chat APIs, evaluates
test cases with assertion checks, and versions prompts via Git tags.

PURPOSE & SCOPE
- Prompt layout on disk: <root>/<name>/prompt.md (required);
  <root>/<name>/meta.yaml (optional metadata); <root>/<name>/cases/<case>.md
  (test input); <root>/<name>/cases/<case>.expected.md (optional exact
  output); <root>/<name>/cases/<case>.yaml (optional assertions list).
- prompt.md may start with YAML front matter delimited by --- lines.
- Template syntax is deliberately minimal: {{name}}, {{name:-default}},
  {{> include.md}}. No conditionals.
- Default prompt root ./prompts, default cache .prompt-vault/cache.json.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python' (Termux).

CLI SURFACE (argparse, prog="prompt-vault", description "Versioned, runnable
prompts", subparsers dest="command" required=True)
- Global: -p/--prompts (type=Path, default Path("prompts"), help "prompt
  root (default: ./prompts)"); -c/--cache (type=Path, default
  Path(".prompt-vault/cache.json")).
- list: no flags. run: NAME; -i/--input (required, "input file (or path
  relative to prompt directory)"); -s/--set (repeatable, metavar
  NAME=VALUE); -m/--model; -t/--temperature (float); -n/--no-cache;
  -j/--json. eval: NAME; -M/--models ("comma-separated model specs");
  -s/--set (repeatable); -T/--temperature (float, default 0.0, help
  "defaults to deterministic temperature 0"); -C/--concurrency (int,
  default 2); -N/--no-cache; -b/--baseline ("previous JSON report for
  snapshot comparison"); -r/--report ("write a report file"); -f/--format
  (choices json|junit, default json). diff: NAME; -F/--from (dest
  from_version, required); -o/--to (dest to_version, default "working",
  help "Git version/tag or working"). promote: NAME; -O/--to (required).
- main() -> int: parse; if getattr(args, "concurrency", 1) < 1 ->
  parser.error("--concurrency must be at least 1"); dispatch args.func;
  VaultError -> "prompt-vault: <msg>" on stderr, exit 2;
  KeyboardInterrupt -> "prompt-vault: interrupted" on stderr, exit 130.
  Exit codes otherwise: run 0/1 by assertion pass, eval 0/1, list/diff/
  promote 0. __main__ guard: raise SystemExit(main()).

FUNCTIONAL REQUIREMENTS
- list: print "No prompts found under <root>" when empty; else one line per
  prompt: f"{name:24} version={version:14} model={models}" where models is
  meta "model" or the string "ollama (default)".
- run: load prompt; input path resolved against prompt directory when not
  absolute and not existing; -s values parsed as JSON when possible
  (parse_value); model = -m or meta "model" or "ollama:llama3.1:8b";
  temperature = -t or float(meta "temperature" or 0). With -j print the
  full result row as JSON (indent 2); otherwise print the output text then
  a footer line "[<latency>s; <in> in / <out> out; cached]" ("; cached"
  only when cached, latency formatted .2f). Exit 0 when all checks pass,
  else 1. Invalid -s item (no "=" or key not matching
  [A-Za-z_][A-Za-z0-9_]*) -> VaultError "Expected -s name=value, got
  <item!r>".
- eval: models = comma-split -M or [meta "model" or "ollama:llama3.1:8b"];
  run every (case, model) pair on a ThreadPoolExecutor(max_workers=
  concurrency); sort rows by (case, model); optional baseline JSON is
  attached for drift detection; print human summary (or -j prints nothing
  different: print_results is always called with json_output=False); -r
  writes a report in json or junit format; exit 1 when any row failed.
- diff: resolve old prompt text via "git show <name>/<from>:<relative
  prompt.md path>"; new side is the working-tree prompt.md when
  to_version == "working", else git ref <name>/<to>. Print "Variables
  added: ..." / "Variables removed: ..." (comma-joined sorted template
  variable names found in bodies, "(none)" when empty), a unified diff of
  both bodies rendered with no values (unresolved {{var}} shown as <var>)
  with fromfile/tofile set to the refs and lineterm="" ("(no rendered
  prompt changes)" when empty), and "Front-matter keys changed: <sorted
  keys whose values differ>".
- promote: -O value must fullmatch v[0-9A-Za-z._-]+ else VaultError
  "--to must look like v4 or v4.1"; tag "<name>/<to>" must not already
  exist (git tag --list) else VaultError "Git tag already exists: <tag>";
  rewrite meta.yaml "version:" line (regex (?m)^version\s*:.*$ replaced by
  "version: <to>") or append it; append to CHANGELOG.md (created with
  header "# Changelog" when missing) a section "\n\n## <to>\n\nPromoted
  prompt version.\n" (prior content rstripped); run "git tag -a <tag> -m
  'Prompt <name> <to>'"; print "Created tag <tag>. meta.yaml and
  CHANGELOG.md are modified but not committed.".

PUBLIC INTERFACE
- VaultError(Exception): user-facing error type.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: drop-in for Path.glob()/rglob() with identical pattern
  semantics (*, ?, [...], whole-component **, dotfiles matched, ** does
  not descend into symlinked directories) but implemented with os.scandir
  so entries are classified without extra stat() calls; absolute patterns
  raise NotImplementedError("Non-relative patterns are unsupported");
  empty non-recursive pattern raises ValueError; "**" allowed only as a
  whole component; non-directory root yields nothing.
- require_yaml() -> None: VaultError "YAML support requires PyYAML:
  python -m pip install pyyaml" when PyYAML is missing (imported
  optionally at module load; module attribute yaml may be None).
- load_yaml(text: str, where: str) -> dict[str, Any]: yaml.safe_load or
  {}; parse failure -> VaultError "Invalid YAML in <where>: <exc>";
  non-mapping -> VaultError "<where> must contain a YAML mapping".
- split_front_matter(text: str) -> tuple[dict[str, Any], str]: ({}, text)
  when text does not start with "---"; otherwise match regex
  \A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$) with re.DOTALL (unclosed
  -> VaultError "Unclosed YAML front matter in prompt.md"); return (parsed
  mapping of group 1 with where "prompt.md", remainder after the match).
- sha(text: str) -> str: sha256 hexdigest of UTF-8 bytes.
- parse_value(raw: str) -> Any: json.loads when possible, else the raw
  string.
- display_value(value: Any) -> str: str unchanged; None -> "null";
  dict/list/bool/int/float -> json.dumps(ensure_ascii=False); else str().
- class Renderer: class regexes TOKEN = re.compile(r"{{\s*(.*?)\s*}}",
  re.DOTALL), INCLUDE = re.compile(r"^>\s*(.+?)\s*$"), VARIABLE =
  re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?::-([\s\S]*))?$"); __init__(root:
  Path) stores root.resolve(); render(text, values) -> str; _render(text,
  values, stack: tuple[Path, ...]) substitutes each {{...}} token:
  include form "> path" -> path must be relative (absolute -> VaultError
  "Include paths must be relative"), resolved under root and must satisfy
  Path.is_relative_to(root) (else "Include escapes prompt directory:
  <rel>"), cycle via stack checked ("Include cycle detected: <names joined
  ' -> '>"), read errors become "Cannot read include <rel>: <exc>", and
  the included file is rendered recursively with the extended stack;
  variable form -> known name renders display_value(value), unknown name
  with default renders the default, unknown without default raises
  VaultError "Missing template variable: <name>"; anything else raises
  VaultError "Invalid template expression {{<token>}}".
- @dataclass Prompt: name: str, directory: Path, system: str, body: str,
  meta: dict[str, Any]; property version -> str(meta.get("version",
  "unversioned")); property prompt_hash -> sha(system + "\0" + body).
- discover_prompts(root: Path) -> list[str]: sorted parent directory names
  of matches for pattern "*/prompt.md"; [] when root missing.
- load_prompt(root: Path, name: str) -> Prompt: resolved directory must
  stay under root (else VaultError "Invalid prompt name"); prompt.md must
  exist (else "Prompt not found: <name> (looked for <path>)"); front
  matter split; optional meta.yaml loaded; merged = {**meta, **front}
  (front matter wins); "system" popped from merged as str default "".
- read_case(prompt, case_path) -> (input_text, expected | None,
  assertions list): expected read from <stem>.expected.md when present;
  assertions from case_path.with_suffix(".yaml") key "assertions" (must be
  a list, else VaultError "<path>: assertions must be a list"); unreadable
  case -> "Cannot read case <path>: <exc>".
- load_cache(path) -> dict: JSON file or {} on missing/corrupt.
- provider_completion(model_spec, system, user, temperature: float,
  max_tokens: int, stop: list[str] | None = None, timeout: int = 120) ->
  {"text": str, "usage": {"input", "output"}, "provider": str, "model":
  str}: provider is the prefix before ":" (default "ollama" when no
  colon), lowercased. ollama: POST {OLLAMA_HOST or
  http://localhost:11434}/api/chat (rstrip "/") with model, messages
  (system first only when non-empty, then user), stream False, options
  {temperature, num_predict, stop?}. openai/openai-compatible: requires
  OPENAI_API_KEY (else VaultError "Set OPENAI_API_KEY to use the
  OpenAI-compatible provider"); POST {OPENAI_BASE_URL or
  https://api.openai.com/v1}/chat/completions with model, messages,
  temperature, max_tokens, stop? and Bearer auth. anthropic: requires
  ANTHROPIC_API_KEY; POST https://api.anthropic.com/v1/messages with
  model, max_tokens, temperature, system, messages, stop_sequences? and
  headers x-api-key + anthropic-version 2023-06-01. Unknown provider ->
  VaultError "Unknown provider in model <spec!r>". HTTPError ->
  "<provider> HTTP <code>: <body first 1000 chars>"; URLError/TimeoutError
  -> "Could not reach <provider>: <exc>". Response text: ollama
  data.message.content (usage prompt_eval_count/eval_count); openai
  choices[0].message.content (usage prompt_tokens/completion_tokens);
  anthropic concatenation of content blocks with type "text" (usage
  input_tokens/output_tokens).
- estimate_tokens(text) -> int: max(1, round(len(text.split()) * 1.3)).
- assertion_results(output: str, expected: str | None, assertions: list)
  -> list[{"type", "passed", "detail"}]: imports jsonschema.validate at
  call time (missing jsonschema propagates ImportError); an {"type":
  "exact", "value": expected} check is prepended when expected is not
  None. Check types: exact (stripped equality, detail "exact output
  match"); regex (re.search with re.DOTALL, detail "matches /<pat>/");
  json (json.loads; when "schema" given validate against it via
  jsonschema; detail "valid JSON" plus " and schema"); length (min
  default 0, max default inf, detail "length <n> in [<min>, <max>]");
  keywords (case-insensitive required/forbidden substring lists, detail
  "missing=[...]; forbidden_present=[...]"); refusal (default phrases
  ["as an ai", "i can't help", "i cannot help", "i'm unable to help"],
  passed == whether a marker was found equals bool "should_refuse"
  default False, detail "refusal markers=[...]; expected refusal=<b>");
  language (heuristic word lists for en/es/fr/de over words matching
  [a-zA-Z<192-255>']+ i.e. ASCII letters plus chr(192)-chr(255) plus
  apostrophe, case-insensitive; unsupported code -> VaultError "Language
  heuristic supports en/es/fr/de, not <lang>"; passed when at least one
  indicator word present); unknown type -> VaultError "Unknown assertion
  type: <kind!r>". KeyError/ValueError/TypeError/json.JSONDecodeError
  during a check mark it failed with detail "assertion error: <exc>".
- case_files(prompt) -> list[Path]: sorted *.md in <dir>/cases excluding
  names ending ".expected.md"; [] when the folder is absent.
- run_one(prompt, case_path, model, supplied, temperature, use_cache,
  cache_path) -> row dict with keys prompt, case (stem), model, version,
  prompt_hash, output, output_hash, assertions, passed (all checks),
  latency_seconds (round 4; 0.0 when cached), input_tokens, output_tokens,
  token_counts_estimated, cost, cached. Semantics: values = {**supplied,
  "input": input_text}; render system (empty string when absent) and body
  with Renderer(prompt.directory); params = {temperature, max_tokens:
  int(meta "max_tokens" default 512), stop: meta "stop" default []};
  cache_key = sha(json.dumps([system, user, model, params, version],
  sort_keys=True, ensure_ascii=False)); cache hit returns the stored
  result; on miss call the provider and, when caching, reload + update the
  cache file under module lock _cache_lock (threading.Lock), creating
  parent dirs, writing JSON indent 2 ensure_ascii False; usage values
  falling back to estimate_tokens; cost = (input_tokens *
  pricing[model].input_per_1k + output_tokens * pricing[model].
  output_per_1k) / 1000 when meta "pricing" has an entry for the model
  containing either rate key (defaults 0), else None.
- snapshot_key(row) -> "<prompt>/<model>/<case>".
- attach_drift(rows, baseline | None): baseline is a dict, snapshots read
  from baseline["snapshots"] or the baseline itself; per row set row
  ["drift"] = bool(old and old != row["output_hash"]) and, when drifting,
  row["drift_note"] = "Output hash differs from baseline; possible model
  drift or non-determinism.".
- save_report(rows, path, fmt): fmt "json" -> {"results": rows,
  "snapshots": {snapshot_key: output_hash}} as JSON indent 2
  ensure_ascii False; fmt "junit" -> xml.etree.ElementTree testsuite
  name="prompt-vault" tests=<sum of len(assertions) or 1 per row>;
  per row use row["assertions"] or fallback [{"type": "run", "passed":
  True, "detail": "completed"}]; each check becomes a testcase with
  classname=<prompt> name="<model>:<case>:<type>" and, on failure, a
  failure child (message=detail) whose text is the output truncated to
  2000 chars; serialized with xml_declaration=True, encoding utf-8.
- print_results(rows, json_output=False): json mode prints the rows as
  JSON indent 2; otherwise per row print "PASS"/"FAIL" plus " DRIFT" when
  drifted, then "<prompt> / <model> / <case> (<latency:.2f>s[ cached])";
  per assertion "  <mark> <type>: <detail>" where mark is chr(10003) when
  passed else chr(10007); rows without assertions print "  (no assertions
  configured)".
- execute_eval(prompt, models, supplied, temperature, concurrency,
  cache_path, no_cache) -> rows: no cases -> VaultError "No cases found in
  <dir>/cases"; submit run_one per (case, model) to a
  concurrent.futures.ThreadPoolExecutor(max_workers=concurrency); return
  rows sorted by (case, model).
- git(*args, cwd) -> str: subprocess.run(["git", *args], check=True,
  text=True, captured), return stdout stripped; OSError/CalledProcessError
  -> VaultError "Git command failed: <stderr or str(exc)>".
- prompt_git_path(prompt) -> prompt.directory relative to cwd as posix +
  "/prompt.md"; resolve_git_prompt(prompt, ref) -> git("show",
  "<ref>:<path>").
- command_list/command_run/command_eval/command_diff/command_promote
  (args) -> int implement the subcommands; build_parser() ->
  ArgumentParser; main() -> int.

ARCHITECTURE & ALGORITHMS
- stdlib only for core: argparse, dataclasses, difflib (unified_diff),
  fnmatch.translate, hashlib, json, os, pathlib, re, sys, threading,
  time, typing, urllib.error, urllib.request, xml.etree.ElementTree,
  concurrent.futures (imported inside execute_eval), subprocess (imported
  inside git).
- Optional third-party: PyYAML (yaml.safe_load; all YAML features gated by
  require_yaml); jsonschema (imported inside assertion_results; required
  whenever any assertion is evaluated).
- Cache file shared across concurrent workers: read-modify-write guarded by
  a module-level threading.Lock; key is a sha256 of the JSON array
  [system, user, model, params, version] so any prompt/model/parameter
  change busts it.
- Determinism: eval defaults temperature 0.0; rows sorted; discovery
  sorted.

EDGE CASES & ERROR HANDLING
- All expected failures raise VaultError and surface as "prompt-vault:
  <msg>" with exit 2; include cycles, escaping includes, absolute include
  paths, unclosed front matter, invalid -s items, unknown providers and
  unknown assertion types are all VaultErrors.
- Missing/absent optional files (meta.yaml, expected, case yaml, cache,
  CHANGELOG.md) have defined defaults.
- Corrupt cache JSON is treated as empty.
- KeyboardInterrupt exits 130 with a message on stderr.

NON-FUNCTIONAL
- UTF-8 everywhere for reads and writes; JSON output uses
  ensure_ascii=False.
- Token estimates are a documented heuristic (words * 1.3), flagged via
  token_counts_estimated in each row.
- No conditional template syntax by design; keep it that way.
- Latency measured with time.perf_counter; network timeout 120 s default."""

from __future__ import annotations
import argparse
from dataclasses import dataclass
import difflib
from fnmatch import translate
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import TYPE_CHECKING, Any
import urllib.error
import urllib.request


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


try:
    import yaml
except ImportError:
    yaml = None


class VaultError(Exception):
    """Expected, user-facing application error."""


def require_yaml() -> None:
    if yaml is None:
        msg = "YAML support requires PyYAML: python -m pip install pyyaml"
        raise VaultError(msg)


def load_yaml(text: str, where: str) -> dict[str, Any]:
    require_yaml()
    try:
        value = yaml.safe_load(text) or {}
    except Exception as exc:
        msg = f"Invalid YAML in {where}: {exc}"
        raise VaultError(msg) from exc
    if not isinstance(value, dict):
        msg = f"{where} must contain a YAML mapping"
        raise VaultError(msg)
    return value


def split_front_matter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    match = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.DOTALL)
    if not match:
        msg = "Unclosed YAML front matter in prompt.md"
        raise VaultError(msg)
    return load_yaml(match.group(1), "prompt.md"), text[match.end() :]


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_value(raw: str) -> Any:
    """Parse JSON scalars/containers where possible; otherwise retain a string."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def display_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return "null"
    if isinstance(value, (dict, list, bool, int, float)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class Renderer:
    TOKEN = re.compile(r"{{\s*(.*?)\s*}}", re.DOTALL)
    INCLUDE = re.compile(r"^>\s*(.+?)\s*$")
    VARIABLE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?::-([\s\S]*))?$")

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def render(self, text: str, values: dict[str, Any]) -> str:
        return self._render(text, values, ())

    def _render(self, text: str, values: dict[str, Any], stack: tuple[Path, ...]) -> str:

        def replace(match: re.Match[str]) -> str:
            token = match.group(1).strip()
            include_match = self.INCLUDE.match(token)
            if include_match:
                relative = Path(include_match.group(1))
                if relative.is_absolute():
                    msg = "Include paths must be relative"
                    raise VaultError(msg)
                path = (self.root / relative).resolve()
                if not path.is_relative_to(self.root):
                    msg = f"Include escapes prompt directory: {relative}"
                    raise VaultError(msg)
                if path in stack:
                    chain = " -> ".join(p.name for p in (*stack, path))
                    msg = f"Include cycle detected: {chain}"
                    raise VaultError(msg)
                try:
                    included = path.read_text(encoding="utf-8")
                except OSError as exc:
                    msg = f"Cannot read include {relative}: {exc}"
                    raise VaultError(msg) from exc
                return self._render(included, values, (*stack, path))

            variable_match = self.VARIABLE.match(token)
            if not variable_match:
                msg = f"Invalid template expression {{{{{token}}}}}"
                raise VaultError(msg)
            name, default = variable_match.groups()
            if name in values:
                return display_value(values[name])
            if default is not None:
                return default
            msg = f"Missing template variable: {name}"
            raise VaultError(msg)

        return self.TOKEN.sub(replace, text)


@dataclass
class Prompt:
    name: str
    directory: Path
    system: str
    body: str
    meta: dict[str, Any]

    @property
    def version(self) -> str:
        return str(self.meta.get("version", "unversioned"))

    @property
    def prompt_hash(self) -> str:
        return sha(self.system + "\0" + self.body)


def discover_prompts(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(p.parent.name for p in _scandir_glob(root, "*/prompt.md"))


def load_prompt(root: Path, name: str) -> Prompt:
    directory = (root / name).resolve()
    if not directory.is_relative_to(root.resolve()):
        msg = "Invalid prompt name"
        raise VaultError(msg)
    path = directory / "prompt.md"
    if not path.is_file():
        msg = f"Prompt not found: {name} (looked for {path})"
        raise VaultError(msg)
    front, body = split_front_matter(path.read_text(encoding="utf-8"))
    meta_path = directory / "meta.yaml"
    meta = load_yaml(meta_path.read_text(encoding="utf-8"), str(meta_path)) if meta_path.exists() else {}
    merged = {**meta, **front}
    system = str(merged.pop("system", ""))
    return Prompt(name, directory, system, body, merged)


def read_case(prompt: Prompt, case_path: Path) -> tuple[str, str | None, list[dict[str, Any]]]:
    try:
        input_text = case_path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"Cannot read case {case_path}: {exc}"
        raise VaultError(msg) from exc
    expected_path = case_path.with_name(case_path.stem + ".expected.md")
    expected = expected_path.read_text(encoding="utf-8") if expected_path.exists() else None
    config_path = case_path.with_suffix(".yaml")
    assertions: list[dict[str, Any]] = []
    if config_path.exists():
        config = load_yaml(config_path.read_text(encoding="utf-8"), str(config_path))
        assertions = config.get("assertions", [])
        if not isinstance(assertions, list):
            msg = f"{config_path}: assertions must be a list"
            raise VaultError(msg)
    return input_text, expected, assertions


def load_cache(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


_cache_lock = threading.Lock()


def provider_completion(
    model_spec: str,
    system: str,
    user: str,
    temperature: float,
    max_tokens: int,
    stop: list[str] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """Return text, usage counts, and provider metadata."""
    provider, separator, model = model_spec.partition(":")
    if not separator:
        provider, model = "ollama", model_spec
    provider = provider.lower()
    stop = stop or []

    if provider == "ollama":
        base = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        payload = {
            "model": model,
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": user}],
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if stop:
            payload["options"]["stop"] = stop
        request = urllib.request.Request(
            f"{base}/api/chat",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    elif provider in ("openai", "openai-compatible"):
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            msg = "Set OPENAI_API_KEY to use the OpenAI-compatible provider"
            raise VaultError(msg)
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        payload = {
            "model": model,
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": user}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if stop:
            payload["stop"] = stop
        request = urllib.request.Request(
            f"{base}/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST",
        )
    elif provider == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            msg = "Set ANTHROPIC_API_KEY to use Anthropic"
            raise VaultError(msg)
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if stop:
            payload["stop_sequences"] = stop
        request = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"},
            method="POST",
        )
    else:
        msg = f"Unknown provider in model {model_spec!r}"
        raise VaultError(msg)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        msg = f"{provider} HTTP {exc.code}: {detail}"
        raise VaultError(msg) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        msg = f"Could not reach {provider}: {exc}"
        raise VaultError(msg) from exc

    if provider == "ollama":
        text = data.get("message", {}).get("content", "")
        usage = {"input": data.get("prompt_eval_count"), "output": data.get("eval_count")}
    elif provider in ("openai", "openai-compatible"):
        choices = data.get("choices", [])
        text = choices[0].get("message", {}).get("content", "") if choices else ""
        usage_data = data.get("usage", {})
        usage = {"input": usage_data.get("prompt_tokens"), "output": usage_data.get("completion_tokens")}
    else:
        text = "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")
        usage_data = data.get("usage", {})
        usage = {"input": usage_data.get("input_tokens"), "output": usage_data.get("output_tokens")}
    return {"text": text, "usage": usage, "provider": provider, "model": model}


def estimate_tokens(text: str) -> int:
    # Clearly labeled fallback; this is not a model-specific tokenizer.
    return max(1, round(len(text.split()) * 1.3))


def assertion_results(output: str, expected: str | None, assertions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from jsonschema import validate

    checks = list(assertions)
    if expected is not None:
        checks.insert(0, {"type": "exact", "value": expected})
    results = []
    for check in checks:
        kind = str(check.get("type", ""))
        passed, detail = False, ""
        try:
            if kind == "exact":
                passed = output.strip() == str(check.get("value", "")).strip()
                detail = "exact output match"
            elif kind == "regex":
                pattern = str(check["pattern"])
                passed = re.search(pattern, output, re.DOTALL) is not None
                detail = f"matches /{pattern}/"
            elif kind == "json":
                parsed = json.loads(output)
                schema = check.get("schema")
                if schema is not None:
                    try:
                        pass
                    except ImportError as exc:
                        msg = "JSON Schema checks require: python -m pip install jsonschema"
                        raise VaultError(msg) from exc
                    validate(parsed, schema)
                passed, detail = True, "valid JSON" + (" and schema" if schema else "")
            elif kind == "length":
                minimum, maximum = check.get("min", 0), check.get("max", float("inf"))
                passed = minimum <= len(output) <= maximum
                detail = f"length {len(output)} in [{minimum}, {maximum}]"
            elif kind == "keywords":
                required = check.get("required", [])
                forbidden = check.get("forbidden", [])
                missing = [word for word in required if str(word).lower() not in output.lower()]
                present = [word for word in forbidden if str(word).lower() in output.lower()]
                passed = not missing and not present
                detail = f"missing={missing}; forbidden_present={present}"
            elif kind == "refusal":
                markers = check.get("phrases", ["as an ai", "i can't help", "i cannot help", "i'm unable to help"])
                found = [p for p in markers if str(p).lower() in output.lower()]
                should_refuse = bool(check.get("should_refuse", False))
                passed = bool(found) == should_refuse
                detail = f"refusal markers={found}; expected refusal={should_refuse}"
            elif kind == "language":
                language = str(check.get("language", "en")).lower()
                words = re.findall(r"[a-zA-ZÀ-ÿ']+", output.lower())
                indicators = {
                    "en": {"the", "and", "is", "are", "this", "that", "with"},
                    "es": {"el", "la", "los", "las", "que", "una", "con"},
                    "fr": {"le", "la", "les", "une", "des", "est", "avec"},
                    "de": {"der", "die", "das", "und", "ist", "mit", "ein"},
                }
                vocabulary = indicators.get(language)
                if vocabulary is None:
                    msg = f"Language heuristic supports en/es/fr/de, not {language}"
                    raise VaultError(msg)
                hits = sum(word in vocabulary for word in words)
                passed = hits > 0
                detail = f"heuristic detected {hits} {language} indicator words (estimate)"
            else:
                msg = f"Unknown assertion type: {kind!r}"
                raise VaultError(msg)
        except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
            detail = f"assertion error: {exc}"
            passed = False
        results.append({"type": kind, "passed": passed, "detail": detail})
    return results


def case_files(prompt: Prompt) -> list[Path]:
    folder = prompt.directory / "cases"
    return (
        sorted(p for p in _scandir_glob(folder, "*.md") if not p.name.endswith(".expected.md"))
        if folder.exists()
        else []
    )


def run_one(
    prompt: Prompt,
    case_path: Path,
    model: str,
    supplied: dict[str, Any],
    temperature: float,
    use_cache: bool,
    cache_path: Path,
) -> dict[str, Any]:
    input_text, expected, assertions = read_case(prompt, case_path)
    values = {**supplied, "input": input_text}
    renderer = Renderer(prompt.directory)
    rendered_system = renderer.render(prompt.system, values) if prompt.system else ""
    rendered_user = renderer.render(prompt.body, values)
    params = {
        "temperature": temperature,
        "max_tokens": int(prompt.meta.get("max_tokens", 512)),
        "stop": prompt.meta.get("stop", []),
    }
    version = prompt.version
    cache_key = sha(
        json.dumps([rendered_system, rendered_user, model, params, version], sort_keys=True, ensure_ascii=False)
    )
    cache = load_cache(cache_path)
    started = time.perf_counter()
    cached = use_cache and cache_key in cache
    if cached:
        result = cache[cache_key]
    else:
        result = provider_completion(
            model, rendered_system, rendered_user, params["temperature"], params["max_tokens"], params["stop"]
        )
        if use_cache:
            with _cache_lock:
                cache = load_cache(cache_path)
                cache[cache_key] = result
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    latency = 0.0 if cached else time.perf_counter() - started
    usage = result.get("usage", {})
    input_tokens = usage.get("input") or estimate_tokens(rendered_system + rendered_user)
    output_tokens = usage.get("output") or estimate_tokens(result["text"])
    price = prompt.meta.get("pricing", {}).get(model, {})
    cost = None
    if isinstance(price, dict) and ("input_per_1k" in price or "output_per_1k" in price):
        cost = (
            input_tokens * float(price.get("input_per_1k", 0)) + output_tokens * float(price.get("output_per_1k", 0))
        ) / 1000
    checks = assertion_results(result["text"], expected, assertions)
    return {
        "prompt": prompt.name,
        "case": case_path.stem,
        "model": model,
        "version": version,
        "prompt_hash": prompt.prompt_hash,
        "output": result["text"],
        "output_hash": sha(result["text"]),
        "assertions": checks,
        "passed": all(c["passed"] for c in checks),
        "latency_seconds": round(latency, 4),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "token_counts_estimated": not bool(usage.get("input") and usage.get("output")),
        "cost": cost,
        "cached": cached,
    }


def snapshot_key(row: dict[str, Any]) -> str:
    return f"{row['prompt']}/{row['model']}/{row['case']}"


def attach_drift(rows: list[dict[str, Any]], baseline: dict[str, Any] | None) -> None:
    if not baseline:
        return
    snapshots = baseline.get("snapshots", baseline)
    for row in rows:
        old = snapshots.get(snapshot_key(row))
        row["drift"] = bool(old and old != row["output_hash"])
        if row["drift"]:
            row["drift_note"] = "Output hash differs from baseline; possible model drift or non-determinism."


def save_report(rows: list[dict[str, Any]], path: Path, fmt: str) -> None:
    import xml.etree.ElementTree as ET

    if fmt == "json":
        snapshots = {snapshot_key(row): row["output_hash"] for row in rows}
        payload = {"results": rows, "snapshots": snapshots}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        suite = ET.Element("testsuite", name="prompt-vault", tests=str(sum(len(r["assertions"]) or 1 for r in rows)))
        for row in rows:
            checks = row["assertions"] or [{"type": "run", "passed": True, "detail": "completed"}]
            for check in checks:
                case = ET.SubElement(
                    suite, "testcase", classname=row["prompt"], name=f"{row['model']}:{row['case']}:{check['type']}"
                )
                if not check["passed"]:
                    failure = ET.SubElement(case, "failure", message=check["detail"])
                    failure.text = row["output"][:2000]
        path.write_bytes(ET.tostring(suite, encoding="utf-8", xml_declaration=True))


def print_results(rows: list[dict[str, Any]], json_output: bool = False) -> None:
    if json_output:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    for row in rows:
        state = "PASS" if row["passed"] else "FAIL"
        drift = " DRIFT" if row.get("drift") else ""
        print(
            f"{state}{drift}  {row['prompt']} / {row['model']} / {row['case']} "
            f"({row['latency_seconds']:.2f}s{' cached' if row['cached'] else ''})"
        )
        for assertion in row["assertions"]:
            print(f"  {'✓' if assertion['passed'] else '✗'} {assertion['type']}: {assertion['detail']}")
        if not row["assertions"]:
            print("  (no assertions configured)")


def execute_eval(
    prompt: Prompt,
    models: list[str],
    supplied: dict[str, Any],
    temperature: float,
    concurrency: int,
    cache_path: Path,
    no_cache: bool,
) -> list[dict[str, Any]]:
    import concurrent.futures

    cases = case_files(prompt)
    if not cases:
        msg = f"No cases found in {prompt.directory / 'cases'}"
        raise VaultError(msg)
    tasks = [(case, model) for case in cases for model in models]
    rows: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [
            pool.submit(run_one, prompt, case, model, supplied, temperature, not no_cache, cache_path)
            for case, model in tasks
        ]
        for future in concurrent.futures.as_completed(futures):
            rows.append(future.result())
    return sorted(rows, key=lambda row: (row["case"], row["model"]))


def git(*args: str, cwd: Path) -> str:
    import subprocess

    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        return result.stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        msg = f"Git command failed: {detail.strip()}"
        raise VaultError(msg) from exc


def prompt_git_path(prompt: Prompt) -> str:
    return prompt.directory.relative_to(Path.cwd()).as_posix() + "/prompt.md"


def resolve_git_prompt(prompt: Prompt, ref: str) -> str:
    return git("show", f"{ref}:{prompt_git_path(prompt)}", cwd=Path.cwd())


def command_list(args: argparse.Namespace) -> int:
    names = discover_prompts(args.prompts)
    if not names:
        print(f"No prompts found under {args.prompts}")
    for name in names:
        prompt = load_prompt(args.prompts, name)
        models = prompt.meta.get("model", "ollama (default)")
        print(f"{name:24} version={prompt.version:14} model={models}")
    return 0


def command_run(args: argparse.Namespace) -> int:
    prompt = load_prompt(args.prompts, args.name)
    case_path = Path(args.input)
    if not case_path.is_absolute() and not case_path.exists():
        case_path = prompt.directory / case_path
    supplied = {}
    for item in args.set:
        key, sep, value = item.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            msg = f"Expected -s name=value, got {item!r}"
            raise VaultError(msg)
        supplied[key] = parse_value(value)
    model = args.model or str(prompt.meta.get("model", "ollama:llama3.1:8b"))
    row = run_one(
        prompt,
        case_path,
        model,
        supplied,
        args.temperature if args.temperature is not None else float(prompt.meta.get("temperature", 0)),
        not args.no_cache,
        args.cache,
    )
    if args.json:
        print(json.dumps(row, ensure_ascii=False, indent=2))
    else:
        print(row["output"])
        print(
            f"\n[{row['latency_seconds']:.2f}s; {row['input_tokens']} in / {row['output_tokens']} out"
            f"{'; cached' if row['cached'] else ''}]"
        )
    return 0 if row["passed"] else 1


def command_eval(args: argparse.Namespace) -> int:
    prompt = load_prompt(args.prompts, args.name)
    models = (
        [m.strip() for m in args.models.split(",") if m.strip()]
        if args.models
        else [str(prompt.meta.get("model", "ollama:llama3.1:8b"))]
    )
    supplied = {}
    for item in args.set:
        key, sep, value = item.partition("=")
        if not sep:
            msg = f"Expected -s name=value, got {item!r}"
            raise VaultError(msg)
        supplied[key] = parse_value(value)
    rows = execute_eval(prompt, models, supplied, args.temperature, args.concurrency, args.cache, args.no_cache)
    baseline = None
    if args.baseline:
        try:
            baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Cannot read baseline JSON {args.baseline}: {exc}"
            raise VaultError(msg) from exc
        attach_drift(rows, baseline)
    print_results(rows)
    if args.report:
        save_report(rows, Path(args.report), args.format)
    return 1 if any(not row["passed"] for row in rows) else 0


def command_diff(args: argparse.Namespace) -> int:
    prompt = load_prompt(args.prompts, args.name)
    old_ref = f"{prompt.name}/{args.from_version}"
    old_text = resolve_git_prompt(prompt, old_ref)
    if args.to_version == "working":
        new_text = (prompt.directory / "prompt.md").read_text(encoding="utf-8")
        new_ref = "working tree"
    else:
        new_ref = f"{prompt.name}/{args.to_version}"
        new_text = resolve_git_prompt(prompt, new_ref)
    old_front, old_body = split_front_matter(old_text)
    new_front, new_body = split_front_matter(new_text)
    vars_re = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)")
    old_vars, new_vars = set(vars_re.findall(old_body)), set(vars_re.findall(new_body))
    print(f"Variables added: {', '.join(sorted(new_vars - old_vars)) or '(none)'}")
    print(f"Variables removed: {', '.join(sorted(old_vars - new_vars)) or '(none)'}")
    old_rendered = Renderer(prompt.directory).render(old_body, {})
    new_rendered = Renderer(prompt.directory).render(new_body, {})
    # Show unresolved variables in a stable, readable way for a no-input diff.
    print("Rendered prompt diff (variables without defaults shown as placeholders):")
    old_rendered = re.sub(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}", r"<\1>", old_rendered)
    new_rendered = re.sub(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}", r"<\1>", new_rendered)
    diff = difflib.unified_diff(
        old_rendered.splitlines(), new_rendered.splitlines(), fromfile=old_ref, tofile=new_ref, lineterm=""
    )
    print("\n".join(diff) or "(no rendered prompt changes)")
    changed_meta = sorted(k for k in set(old_front) | set(new_front) if old_front.get(k) != new_front.get(k))
    print(f"Front-matter keys changed: {', '.join(changed_meta) or '(none)'}")
    return 0


def command_promote(args: argparse.Namespace) -> int:
    prompt = load_prompt(args.prompts, args.name)
    if not re.fullmatch(r"v[0-9A-Za-z._-]+", args.to):
        msg = "--to must look like v4 or v4.1"
        raise VaultError(msg)
    tag = f"{prompt.name}/{args.to}"
    tags = git("tag", "--list", tag, cwd=Path.cwd())
    if tags:
        msg = f"Git tag already exists: {tag}"
        raise VaultError(msg)
    meta_path = prompt.directory / "meta.yaml"
    text = meta_path.read_text(encoding="utf-8") if meta_path.exists() else ""
    if re.search(r"(?m)^version\s*:", text):
        text = re.sub(r"(?m)^version\s*:.*$", f"version: {args.to}", text)
    else:
        text += ("" if not text or text.endswith("\n") else "\n") + f"version: {args.to}\n"
    meta_path.write_text(text, encoding="utf-8")
    changelog = prompt.directory / "CHANGELOG.md"
    prior = changelog.read_text(encoding="utf-8") if changelog.exists() else "# Changelog\n"
    changelog.write_text(prior.rstrip() + f"\n\n## {args.to}\n\nPromoted prompt version.\n", encoding="utf-8")
    # Tag the current HEAD; metadata and changelog remain working-tree changes for review/commit.
    git("tag", "-a", tag, "-m", f"Prompt {prompt.name} {args.to}", cwd=Path.cwd())
    print(f"Created tag {tag}. meta.yaml and CHANGELOG.md are modified but not committed.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prompt-vault", description="Versioned, runnable prompts")
    parser.add_argument("-p", "--prompts", type=Path, default=Path("prompts"), help="prompt root (default: ./prompts)")
    parser.add_argument("-c", "--cache", type=Path, default=Path(".prompt-vault/cache.json"))
    sub = parser.add_subparsers(dest="command", required=True)

    listing = sub.add_parser("list", help="list discovered prompts")
    listing.set_defaults(func=command_list)

    run = sub.add_parser("run", help="run a prompt on one input file")
    run.add_argument("name")
    run.add_argument("-i", "--input", required=True, help="input file (or path relative to prompt directory)")
    run.add_argument("-s", "--set", action="append", default=[], metavar="NAME=VALUE")
    run.add_argument("-m", "--model")
    run.add_argument("-t", "--temperature", type=float)
    run.add_argument("-n", "--no-cache", action="store_true")
    run.add_argument("-j", "--json", action="store_true")
    run.set_defaults(func=command_run)

    evaluate = sub.add_parser("eval", help="evaluate all cases across models")
    evaluate.add_argument("name")
    evaluate.add_argument("-M", "--models", help="comma-separated model specs")
    evaluate.add_argument("-s", "--set", action="append", default=[], metavar="NAME=VALUE")
    evaluate.add_argument(
        "-T", "--temperature", type=float, default=0.0, help="defaults to deterministic temperature 0"
    )
    evaluate.add_argument("-C", "--concurrency", type=int, default=2)
    evaluate.add_argument("-N", "--no-cache", action="store_true")
    evaluate.add_argument("-b", "--baseline", help="previous JSON report for snapshot comparison")
    evaluate.add_argument("-r", "--report", help="write a report file")
    evaluate.add_argument("-f", "--format", choices=("json", "junit"), default="json")
    evaluate.set_defaults(func=command_eval)

    diff = sub.add_parser("diff", help="diff prompt versions in Git")
    diff.add_argument("name")
    diff.add_argument("-F", "--from", dest="from_version", required=True)
    diff.add_argument("-o", "--to", dest="to_version", default="working", help="Git version/tag or working")
    diff.set_defaults(func=command_diff)

    promote = sub.add_parser("promote", help="update metadata/changelog and create a Git tag")
    promote.add_argument("name")
    promote.add_argument("-O", "--to", required=True)
    promote.set_defaults(func=command_promote)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "concurrency", 1) < 1:
        parser.error("--concurrency must be at least 1")
    try:
        return args.func(args)
    except VaultError as exc:
        print(f"prompt-vault: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("prompt-vault: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
