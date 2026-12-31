#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: narrative-summary.py (prog "narrate"), a CLI that turns
configuration files (Kubernetes manifests, Docker Compose files, TOML/JSON/YAML app configs) and
JSON blobs into deterministic, source-cited narrative summaries, with an optional LLM polishing
pass and a two-file diff mode.

PURPOSE & SCOPE
- Single-file CLI, argparse description "Turn a config or JSON blob into a sourced, deterministic
  summary.", prog "narrate". Python 3.11+; Termux env-python shebang first line.
- Stdlib only except optional PyYAML: "import yaml" in a module-level try/except (yaml = None on
  ImportError); tomllib imported lazily inside parse_file.
- Deterministic core (no network) plus an optional --polish call to an OpenAI-compatible
  chat-completions endpoint guarded by a lexical grounding check.

FUNCTIONAL REQUIREMENTS - CLI
- Positional inputs (nargs="*", default ["."]): config file(s) or directories to scan, or OLD NEW
  with --change.
- -d/--domain: choices k8s, compose, app, auto; default auto.
- -c/--change: compare two input files (requires exactly two inputs, else parser.error("--change
  requires exactly OLD and NEW files")).
- -s/--shape: summarize JSON structure (forces the json extractor).
- -p/--polish: polish extracted facts with an LLM.
- -f/--format: choices md, text, json; default text. ("md" behaves exactly like "text".)
- Exit codes: 0 on success; 2 on any reported error (no input files, unreadable/unparseable
  input, missing PyYAML, Helm template detection, failed polish); argparse usage errors behave
  as usual. Errors print "narrate: {message}" to stderr; missing paths during expansion print
  "narrate: warning: path not found: {raw}".
- Multiple input files: a blank line between entries (except before the first) and a header line
  "# --- {filename} ---" before each.
- --change mode: parse both files, diff them, and print render_diff(changes) - or
  json.dumps(changes, indent=2, ensure_ascii=False) with -f json - then return 0.
- Normal mode: for each file, parse; domain = "json" when --shape else the -d value, with "auto"
  resolved by detect_domain(raw, data); facts = sorted_facts(extract(data, domain)). With -f
  json print the list of fact dicts (json.dumps([fact.as_dict() ...], indent=2,
  ensure_ascii=False)) and move on; otherwise render text (and optionally polish) and print.
  Per-file ValueError failures print to stderr and set the exit code to 2 but do not stop the
  loop.

FUNCTIONAL REQUIREMENTS - INPUT HANDLING
- collect_inputs: for each argument, a directory expands to every *.json, *.yaml, *.yml, *.toml
  file beneath it (per-extension sorted recursive glob), a file is taken as-is, anything else
  warns and is skipped; results are de-duplicated by resolved path and returned in discovery
  order. Empty result prints "narrate: no input files found" to stderr and exits 2.
- parse_file(filename) -> (raw_text, data): read utf-8 (ValueError "Cannot read {filename}:
  {exc}" on OSError); text containing "{{" or "}}" raises "{filename} appears to contain Helm
  templates; run 'helm template' first."; .toml parsed with tomllib.loads; .json with
  json.loads; .yaml/.yml (or text starting with "---" or "%YAML") with yaml.safe_load_all
  dropping None documents (single document unwrapped, otherwise a list); any other extension is
  tried as JSON then YAML. Error messages: "Invalid TOML/JSON/YAML in {filename}: {exc}",
  "Could not parse {filename}: {exc}", "YAML support requires PyYAML: python -m pip install
  PyYAML", "Could not parse input as JSON. YAML support requires PyYAML.".
- detect_domain(raw, data): k8s when any document (List-kind documents expanded) has both
  apiVersion and kind; compose when data is a dict with a dict at "services"; json when the raw
  text starts with "{" or "["; else app.

FUNCTIONAL REQUIREMENTS - FACT MODEL AND REDACTION
- Fact is a frozen dataclass with fields path: str, kind: str, value: Any, sentence: str,
  section: str = "enabled", severity: str = "info", and an as_dict() method returning
  dataclasses.asdict(self).
- is_secret_key(key): case-insensitive regex password|passwd|token|secret|private.?key|credential.
- looks_high_entropy(value): a string of length >= 24 with no whitespace and characters from at
  least 3 of the 4 classes [a-z], [A-Z], digits, non-alphanumerics.
- safe_value(value, key=""): secret-looking keys map to "[present]" (when the value is not
  None/""/[]/{}) else "[not set]"; dicts and lists recurse (dict keys stringified); high-entropy
  strings map to "[redacted]"; everything else passes through. add(facts, path, kind, value,
  sentence, section="enabled", severity="info") stores safe_value(value) in the Fact.
- scalar(value): booleans render "true"/"false", None renders "null", dicts/lists render
  json.dumps(sort_keys=True, ensure_ascii=False), anything else str(value).
- walk(obj, path="") yields (path, key, value) triples: dict entries as "{path}.{key}" (or bare
  key at the root) with the key stringified, list entries as "{path}[{i}]" with str(i) as key,
  recursing into containers.

FUNCTIONAL REQUIREMENTS - EXTRACTORS
- extract(data, domain): "auto" re-detects via detect_domain("", data); then dispatches to
  extract_k8s / extract_compose / extract_json_shape / extract_app.
- Kubernetes (extract_k8s): per document (path prefix "documents[{i}]." only when the top-level
  data is a list): an identity fact "This is a Kubernetes {kind} named {name}." (section
  what_this_is; name defaults "unnamed"). Workload kinds (deployment, statefulset, replicaset,
  daemonset, job, cronjob): "Runs {n} replicas."; per container: image facts - a mutable
  'latest' tag (risk) "Container {c} uses the mutable 'latest' image tag." else "Container {c}
  runs image {image}."; ports "Container {c} listens on port {n} ({protocol})." (protocol
  defaults TCP); resource requests/limits sorted by resource name "{c} has a {resource}
  {request|limit} of {amount}."; missing limits (risk) "No resource limits are set for container
  {c}."; equal memory request and limit (risk) "{c} has equal memory request and limit
  ({amount}), leaving no configured burst headroom."; probes "{c} has a {liveness|readiness|
  startup} probe[ on {httpGet.path}]."; securityContext: privileged (risk) "Container {c} is
  configured as privileged.", runAsUser 0 (risk) "Container {c} is configured to run as user
  0.", otherwise non-root configuration (notable) "Container {c} is configured to run as
  non-root[ (runAsUser {n})].", read-only root filesystem (notable) "Container {c} has a
  read-only root filesystem."; hostPath volumes (risk) "A hostPath volume mounts {path} from the
  node."; podAntiAffinity present (notable) "Pod anti-affinity rules are configured." or, for
  deployments/statefulsets with replicas > 1, (risk) "No pod anti-affinity is set; replicas may
  be scheduled on the same node.". Service kind: "The Service is internal-only (ClusterIP)." or
  "The Service is configured as {type}." (type defaults ClusterIP) plus "The Service exposes
  port {n}." per port. HorizontalPodAutoscaler: "Auto-scales between {min} and {max} replicas[ at
  {cpu}% CPU]." (notable; minReplicas defaults 1). Cross-document: deployments/statefulsets
  without any PodDisruptionBudget add (risk) "No PodDisruptionBudget is present; node drains may
  disrupt all replicas.".
- Docker Compose (extract_compose): services iterated sorted by name; "This is a Docker Compose
  service named {name}."; image/build "Service {n} uses {key} {value}."; ports - dict form
  "Service {n} publishes port {published} to port {target}." / "Service {n} exposes internal
  port {target}."; string form with a colon "Service {n} publishes host port {h} to container
  port {c}." else "Service {n} declares port {value}."; volumes - docker.sock (risk) "Service
  {n} mounts the Docker socket." else "Service {n} has a volume configured."; restart "Service
  {n} restart policy is {value}."; healthcheck present "Service {n} has a healthcheck
  configured." else (risk) "No healthcheck is set for service {n}.".
- App config (extract_app): walk every node; secret-looking keys yield (notable) "A
  secret-looking setting is {present|empty} at {path}." and skip further checks for that node;
  keys in APP_KEYS (environment, debug, log_level, timeout, replicas, workers, feature_flags)
  produce templated sentences with their fixed sections ("Configuration environment is {v}.",
  "Debug mode is {v}.", "Log level is {v}.", "Timeout is {v}.", "Configured replicas: {v}.",
  "Configured workers: {v}.", "Feature flags are configured: {v}."); list-valued
  allowed_hosts/allowlist/allowed_origins produce "{key} contains {n} entries."; boolean keys
  starting with enable_ or feature_ produce (notable) "{key} is {enabled|disabled}.".
- JSON shape (extract_json_shape): root shape fact at path "$" ("The response is an array with
  {n} items." / "The response is an object with {n} top-level keys." / "The response is a
  {typename} value.", section what_this_is); for the object population, a sorted key census at
  "$.keys" ("Object keys include: {first 20 keys}." with a trailing chr(0x2026) when more than
  20); per key a coverage fact {"present", "total", "nulls"} "Key {k} is present in {p} of {t}
  objects; {z} values are null." and, when numeric values exist, a numeric_range fact "Numeric
  values for {k} range from {min} to {max}."; every array encountered via walk yields "Array at
  {path} contains {n} items.".

FUNCTIONAL REQUIREMENTS - RENDERING
- Sections in fixed order (what_this_is, enabled, notable, risks) with titles "WHAT THIS IS",
  "WHAT'S ENABLED", "NOTABLE", "RISKS"; facts sorted by (section index, path, kind); duplicate
  sentences suppressed per section; normal bullets are "  - " and risk-severity bullets are two
  spaces + chr(0x26A0) + one space before the sentence. When any facts exist the output ends
  with a blank line and "SOURCES: " followed by the sorted unique fact paths joined by space +
  chr(0x00B7) + space. With no lines at all the text is "No notable facts were extracted.".
- Diff mode: flatten(old) / flatten(new) produce path -> safe scalar maps ("{a}.{b}" for dicts,
  "{a}[{i}]" for lists, "$" for a scalar root); diff_data walks the sorted key union emitting
  {"path", "change" ("added"|"removed"|"changed"), "old", "new"} records. render_diff prints
  "WHAT CHANGED" then "  - {path} added: {new}." / "  - {path} removed (was {old})." /
  "  - {path}: {old} {chr(0x2192)} {new}." and a SOURCES line of the change paths (same join
  separator); no changes yields "No configuration changes.".

FUNCTIONAL REQUIREMENTS - LLM POLISHING
- polish(facts) requires $NARRATE_OPENAI_API_KEY (ValueError "--polish requires
  NARRATE_OPENAI_API_KEY"); model from $NARRATE_MODEL (default "gpt-4o-mini"), endpoint from
  $NARRATE_API_URL (default "https://api.openai.com/v1/chat/completions"). POSTS a JSON payload
  with temperature 0, a system message "Rewrite the supplied fact objects as concise stakeholder
  prose. Use only claims directly supported by those facts. Do not add recommendations or
  assumptions. Return prose only." and the sorted fact dicts as user content, with an
  Authorization Bearer header and Content-Type application/json, urllib timeout 30 s; network or
  JSON failures raise ValueError "Polish request failed: {exc}". The response text is split into
  sentences on (?<=[.!?])\s+ and only sentences passing polish_is_grounded are kept, joined with
  single spaces (None when none survive).
- polish_is_grounded(sentence, facts): builds a lowercase JSON corpus of all fact dicts; every
  number (\b\d+(?:\.\d+)?\b) in the sentence must appear in the corpus, and every word token
  ([a-zA-Z][a-zA-Z0-9_-]*) must appear in the corpus or in STOP_WORDS.
- STOP_WORDS is a fixed lowercase stop-list: a, an, and, are, as, at, be, between, by,
  configured, does, for, from, has, have, in, is, it, may, no, of, on, or, the, this, to, with,
  what, which, will, not, there, set, present, object, array, response, key, keys, value,
  values, item, items, includes, include, contains, range, numeric, runs, uses, service,
  container, replicas, enabled, disabled, secret-looking, setting, settings, resource, limits,
  requests, policy, internal-only.
- In --polish runs the tool first prints "Polish: {model} via {NARRATE_API_URL or
  'OpenAI-compatible endpoint'}; only extracted facts were sent." then, when polishing
  succeeded, prints the polished prose followed by a blank line and the SOURCES block taken
  from the deterministic rendering; when no sentence survived it prints "Polish output failed
  the grounding check; using deterministic narration." and the deterministic text.

PUBLIC INTERFACE
- Fact (frozen dataclass) with as_dict(); module-level constants APP_KEYS (dict of lower-case
  key -> (label, sentence template, section)), SECTION_ORDER, SECTION_TITLES, STOP_WORDS.
- Top-level functions (exact signatures):
  - _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  - is_secret_key(key: str) -> bool; looks_high_entropy(value: Any) -> bool
  - safe_value(value: Any, key: str = "") -> Any; scalar(value: Any) -> str
  - get_path(obj: Any, *parts: str, default: Any = None) -> Any
  - walk(obj: Any, path: str = "") -> Iterator[str]
  - add(facts: list[Fact], path: str, kind: str, value: Any, sentence: str, section: str =
    "enabled", severity: str = "info") -> None
  - parse_file(filename: str) -> tuple[str, Any]; as_documents(data: Any) -> list[dict[str, Any]]
  - detect_domain(raw: str, data: Any) -> str
  - extract_k8s(data: Any) -> list[Fact]; extract_compose(data: Any) -> list[Fact];
    extract_app(data: Any) -> list[Fact]; extract_json_shape(data: Any) -> list[Fact]
  - extract(data: Any, domain: str) -> list[Fact]; sorted_facts(facts: list[Fact]) -> list[Fact]
  - render_text(facts: list[Fact]) -> str
  - flatten(data: Any, prefix: str = "") -> dict[str, Any]
  - diff_data(old: Any, new: Any) -> list[dict[str, Any]]; render_diff(changes: list[dict[str,
    Any]]) -> str
  - polish_is_grounded(sentence: str, facts: list[Fact]) -> bool; polish(facts: list[Fact]) ->
    str | None
  - collect_inputs(paths: list[str]) -> list[str]; main(argv: list[str] | None = None) -> int
- __main__ guard: raise SystemExit(main()).

EDGE CASES & ERROR HANDLING
- All fatal errors are ValueError-based and reported per file; the loop continues to the next
  input; the exit code is 2 when any file failed.
- Helm-templated YAML is rejected outright rather than mis-parsed.
- Secret-looking and high-entropy values are redacted before they can reach output, JSON facts,
  or the LLM payload.
- K8s List documents are flattened before domain detection and extraction; non-dict YAML
  documents are ignored; multi-document YAML becomes a list.
- Empty extraction renders "No notable facts were extracted."; an empty diff renders "No
  configuration changes.".
- LLM polishing degrades safely: missing key, network failure, or a failed grounding check all
  fall back to the deterministic narrative without crashing the run (the polish failure message
  is only for the grounding case; endpoint/key errors are per-file errors with exit code 2).

NON-FUNCTIONAL
- Determinism: no timestamps, sorted iteration everywhere (services, resource keys, key census,
  sources), fixed section order, temperature 0 for the LLM call.
- No state on disk; all output goes to stdout/stderr.
- Secret hygiene: only redacted values ever leave the process (fact values are safe_value'd at
  creation; the polish payload contains only Fact dicts).
- Performance: linear passes over the parsed data; directory expansion uses a scandir-based
  glob helper (_scandir_glob, a drop-in for Path.glob/rglob semantics without symlink descent)."""

from __future__ import annotations
import argparse
import dataclasses
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterator
import urllib.error
import urllib.request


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


@dataclasses.dataclass(frozen=True)
class Fact:
    path: str
    kind: str
    value: Any
    sentence: str
    section: str = "enabled"
    severity: str = "info"

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def is_secret_key(key: str) -> bool:
    return bool(re.search(r"password|passwd|token|secret|private.?key|credential", key, re.IGNORECASE))


def looks_high_entropy(value: Any) -> bool:
    if not isinstance(value, str) or len(value) < 24:
        return False
    if any(ch.isspace() for ch in value):
        return False
    classes = sum(bool(re.search(pattern, value)) for pattern in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    return classes >= 3


def safe_value(value: Any, key: str = "") -> Any:
    """Redact secret values and likely high-entropy credentials."""
    if is_secret_key(key):
        return "[present]" if value not in (None, "", [], {}) else "[not set]"
    if isinstance(value, dict):
        return {str(k): safe_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [safe_value(v, key) for v in value]
    if looks_high_entropy(value):
        return "[redacted]"
    return value


def scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return str(value)


def get_path(obj: Any, *parts: str, default: Any = None) -> Any:
    current = obj
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def walk(obj: Any, path: str = "") -> Iterator[str]:
    """Yield (path, key, value) for every node in a mapping/list."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            current = f"{path}.{key}" if path else str(key)
            yield current, str(key), value
            yield from walk(value, current)
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            current = f"{path}[{index}]"
            yield current, str(index), value
            yield from walk(value, current)


def add(
    facts: list[Fact], path: str, kind: str, value: Any, sentence: str, section: str = "enabled", severity: str = "info"
) -> None:
    facts.append(
        Fact(path=path, kind=kind, value=safe_value(value), sentence=sentence, section=section, severity=severity)
    )


def parse_file(filename: str) -> tuple[str, Any]:
    import tomllib

    path = Path(filename)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"Cannot read {filename}: {exc}"
        raise ValueError(msg) from exc

    if "{{" in raw or "}}" in raw:
        msg = f"{filename} appears to contain Helm templates; run 'helm template' first."
        raise ValueError(msg)

    suffix = path.suffix.lower()
    if suffix == ".toml":
        try:
            return raw, tomllib.loads(raw)
        except Exception as exc:
            msg = f"Invalid TOML in {filename}: {exc}"
            raise ValueError(msg) from exc

    if suffix == ".json":
        try:
            return raw, json.loads(raw)
        except json.JSONDecodeError as exc:
            msg = f"Invalid JSON in {filename}: {exc}"
            raise ValueError(msg) from exc

    if suffix in (".yaml", ".yml") or raw.lstrip().startswith(("---", "%YAML")):
        if yaml is None:
            msg = "YAML support requires PyYAML: python -m pip install PyYAML"
            raise ValueError(msg)
        try:
            docs = list(yaml.safe_load_all(raw))
        except Exception as exc:
            msg = f"Invalid YAML in {filename}: {exc}"
            raise ValueError(msg) from exc
        docs = [doc for doc in docs if doc is not None]
        return raw, docs[0] if len(docs) == 1 else docs

    try:
        return raw, json.loads(raw)
    except json.JSONDecodeError:
        if yaml is None:
            msg = "Could not parse input as JSON. YAML support requires PyYAML."
            raise ValueError(msg)
        try:
            docs = [d for d in yaml.safe_load_all(raw) if d is not None]
        except Exception as exc:
            msg = f"Could not parse {filename}: {exc}"
            raise ValueError(msg) from exc
        return raw, docs[0] if len(docs) == 1 else docs


def as_documents(data: Any) -> list[dict[str, Any]]:
    docs = data if isinstance(data, list) else [data]
    result: list[dict[str, Any]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        if doc.get("kind") == "List" and isinstance(doc.get("items"), list):
            result.extend(item for item in doc["items"] if isinstance(item, dict))
        else:
            result.append(doc)
    return result


def detect_domain(raw: str, data: Any) -> str:
    docs = as_documents(data)
    if any(doc.get("apiVersion") and doc.get("kind") for doc in docs):
        return "k8s"
    if isinstance(data, dict) and isinstance(data.get("services"), dict):
        return "compose"
    if raw.lstrip().startswith(("{", "[")):
        return "json"
    return "app"


def extract_k8s(data: Any) -> list[Fact]:
    facts: list[Fact] = []
    docs = as_documents(data)
    kinds = {str(doc.get("kind", "")): doc for doc in docs}

    for index, doc in enumerate(docs):
        metadata = doc.get("metadata") or {}
        name = metadata.get("name", "unnamed") if isinstance(metadata, dict) else "unnamed"
        kind = str(doc.get("kind", "Kubernetes resource"))
        prefix = f"documents[{index}]" if isinstance(data, list) else ""
        base = f"{prefix}." if prefix else ""
        add(
            facts, f"{base}kind", "identity", kind, f"This is a Kubernetes {kind} named {name}.", section="what_this_is"
        )

        spec = doc.get("spec") or {}
        if not isinstance(spec, dict):
            continue
        template = get_path(spec, "template", "spec", default={})
        pod_spec = template if isinstance(template, dict) else {}
        workload = kind.lower() in {"deployment", "statefulset", "replicaset", "daemonset", "job", "cronjob"}

        if workload:
            replicas = spec.get("replicas")
            if replicas is not None:
                add(
                    facts,
                    f"{base}spec.replicas",
                    "replicas",
                    replicas,
                    f"Runs {scalar(replicas)} replicas.",
                    section="what_this_is",
                )

            containers = pod_spec.get("containers", [])
            if not isinstance(containers, list):
                containers = []
            for ci, container in enumerate(containers):
                if not isinstance(container, dict):
                    continue
                cpath = f"{base}spec.template.spec.containers[{ci}]"
                cname = container.get("name", f"container {ci + 1}")
                image = container.get("image")
                if image:
                    tag = image.rsplit("/", 1)[-1].split(":", 1)[-1] if ":" in image.rsplit("/", 1)[-1] else ""
                    if image.endswith(":latest") or tag == "latest":
                        add(
                            facts,
                            f"{cpath}.image",
                            "finding",
                            image,
                            f"Container {cname} uses the mutable 'latest' image tag.",
                            section="risks",
                            severity="risk",
                        )
                    else:
                        add(
                            facts,
                            f"{cpath}.image",
                            "image",
                            image,
                            f"Container {cname} runs image {image}.",
                            section="what_this_is",
                        )

                ports = container.get("ports", [])
                for pi, port in enumerate(ports if isinstance(ports, list) else []):
                    if isinstance(port, dict) and port.get("containerPort") is not None:
                        number = port["containerPort"]
                        protocol = port.get("protocol", "TCP")
                        add(
                            facts,
                            f"{cpath}.ports[{pi}].containerPort",
                            "port",
                            number,
                            f"Container {cname} listens on port {scalar(number)} ({protocol}).",
                            section="what_this_is",
                        )

                resources = container.get("resources") or {}
                if isinstance(resources, dict):
                    limits = resources.get("limits") or {}
                    requests = resources.get("requests") or {}
                    for category, values in (("requests", requests), ("limits", limits)):
                        if isinstance(values, dict):
                            for resource, amount in sorted(values.items()):
                                add(
                                    facts,
                                    f"{cpath}.resources.{category}.{resource}",
                                    category,
                                    amount,
                                    f"{cname} has a {resource} {category[:-1]} of {scalar(amount)}.",
                                )
                    if not limits:
                        add(
                            facts,
                            f"{cpath}.resources.limits",
                            "missing_limits",
                            None,
                            f"No resource limits are set for container {cname}.",
                            section="risks",
                            severity="risk",
                        )
                    if (
                        isinstance(limits, dict)
                        and isinstance(requests, dict)
                        and limits.get("memory") is not None
                        and limits.get("memory") == requests.get("memory")
                    ):
                        add(
                            facts,
                            f"{cpath}.resources",
                            "memory_headroom",
                            limits["memory"],
                            f"{cname} has equal memory request and limit "
                            f"({scalar(limits['memory'])}), leaving no configured burst headroom.",
                            section="risks",
                            severity="risk",
                        )

                for probe_name in ("livenessProbe", "readinessProbe", "startupProbe"):
                    probe = container.get(probe_name)
                    if isinstance(probe, dict):
                        target = (
                            probe.get("httpGet", {}).get("path") if isinstance(probe.get("httpGet"), dict) else None
                        )
                        suffix = f" on {target}" if target else ""
                        add(
                            facts,
                            f"{cpath}.{probe_name}",
                            "probe",
                            safe_value(probe),
                            f"Container {cname} has a {probe_name.replace('Probe', '')} probe{suffix}.",
                        )

                security = container.get("securityContext") or {}
                if isinstance(security, dict):
                    if security.get("privileged") is True:
                        add(
                            facts,
                            f"{cpath}.securityContext.privileged",
                            "finding",
                            True,
                            f"Container {cname} is configured as privileged.",
                            section="risks",
                            severity="risk",
                        )
                    if security.get("runAsUser") == 0:
                        add(
                            facts,
                            f"{cpath}.securityContext.runAsUser",
                            "finding",
                            0,
                            f"Container {cname} is configured to run as user 0.",
                            section="risks",
                            severity="risk",
                        )
                    elif security.get("runAsNonRoot") is True or security.get("runAsUser") not in (None, 0):
                        user = security.get("runAsUser")
                        detail = f" (runAsUser {scalar(user)})" if user is not None else ""
                        add(
                            facts,
                            f"{cpath}.securityContext",
                            "security",
                            safe_value(security),
                            f"Container {cname} is configured to run as non-root{detail}.",
                            section="notable",
                        )
                    if security.get("readOnlyRootFilesystem") is True:
                        add(
                            facts,
                            f"{cpath}.securityContext.readOnlyRootFilesystem",
                            "security",
                            True,
                            f"Container {cname} has a read-only root filesystem.",
                            section="notable",
                        )

            volumes = pod_spec.get("volumes", [])
            for vi, volume in enumerate(volumes if isinstance(volumes, list) else []):
                if isinstance(volume, dict) and isinstance(volume.get("hostPath"), dict):
                    host_path = volume["hostPath"].get("path", "(path not specified)")
                    add(
                        facts,
                        f"{base}spec.template.spec.volumes[{vi}].hostPath",
                        "finding",
                        host_path,
                        f"A hostPath volume mounts {host_path} from the node.",
                        section="risks",
                        severity="risk",
                    )

            affinity = pod_spec.get("affinity")
            if isinstance(affinity, dict) and affinity.get("podAntiAffinity"):
                add(
                    facts,
                    f"{base}spec.template.spec.affinity.podAntiAffinity",
                    "placement",
                    safe_value(affinity["podAntiAffinity"]),
                    "Pod anti-affinity rules are configured.",
                    section="notable",
                )
            elif kind.lower() in ("deployment", "statefulset") and replicas and replicas > 1:
                add(
                    facts,
                    f"{base}spec.template.spec.affinity.podAntiAffinity",
                    "missing_anti_affinity",
                    None,
                    "No pod anti-affinity is set; replicas may be scheduled on the same node.",
                    section="risks",
                    severity="risk",
                )

        if kind.lower() == "service":
            service_type = spec.get("type", "ClusterIP")
            sentence = (
                "The Service is internal-only (ClusterIP)."
                if service_type == "ClusterIP"
                else f"The Service is configured as {service_type}."
            )
            add(facts, f"{base}spec.type", "service_type", service_type, sentence, "what_this_is")
            for pi, port in enumerate(spec.get("ports", []) if isinstance(spec.get("ports"), list) else []):
                if isinstance(port, dict) and port.get("port") is not None:
                    add(
                        facts,
                        f"{base}spec.ports[{pi}].port",
                        "service_port",
                        port["port"],
                        f"The Service exposes port {scalar(port['port'])}.",
                        section="what_this_is",
                    )

        if kind.lower() == "horizontalpodautoscaler":
            minimum = spec.get("minReplicas", 1)
            maximum = spec.get("maxReplicas")
            target = get_path(spec, "metrics", default=[])
            cpu = None
            if isinstance(target, list):
                for metric in target:
                    if isinstance(metric, dict) and get_path(metric, "resource", "name") == "cpu":
                        cpu = get_path(metric, "resource", "target", "averageUtilization")
            detail = f" at {scalar(cpu)}% CPU" if cpu is not None else ""
            if maximum is not None:
                add(
                    facts,
                    f"{base}spec.maxReplicas",
                    "autoscaling",
                    [minimum, maximum],
                    f"Auto-scales between {scalar(minimum)} and {scalar(maximum)} replicas{detail}.",
                    section="notable",
                )

    if any(str(d.get("kind", "")).lower() in ("deployment", "statefulset") for d in docs):
        if not any(str(d.get("kind", "")).lower() == "poddisruptionbudget" for d in docs):
            add(
                facts,
                "PodDisruptionBudget",
                "missing_pdb",
                None,
                "No PodDisruptionBudget is present; node drains may disrupt all replicas.",
                section="risks",
                severity="risk",
            )

    return facts


def extract_compose(data: Any) -> list[Fact]:
    facts: list[Fact] = []
    services = data.get("services", {}) if isinstance(data, dict) else {}
    if not isinstance(services, dict):
        return facts

    for name, service in sorted(services.items()):
        if not isinstance(service, dict):
            continue
        base = f"services.{name}"
        add(facts, base, "service", name, f"This is a Docker Compose service named {name}.", "what_this_is")

        for key in ("image", "build"):
            if service.get(key):
                val = safe_value(service[key], key)
                add(facts, f"{base}.{key}", key, val, f"Service {name} uses {key} {scalar(val)}.", "what_this_is")

        ports = service.get("ports", [])
        for i, port in enumerate(ports if isinstance(ports, list) else []):
            value = scalar(port)
            if isinstance(port, dict):
                published, target = port.get("published"), port.get("target")
                value = f"{published}:{target}" if published is not None else f"target {target}"
                sentence = (
                    f"Service {name} publishes port {scalar(published)} to port {scalar(target)}."
                    if published is not None
                    else f"Service {name} exposes internal port {scalar(target)}."
                )
            else:
                pieces = str(port).split(":")
                if len(pieces) >= 2:
                    sentence = f"Service {name} publishes host port {pieces[-2]} to container port {pieces[-1]}."
                else:
                    sentence = f"Service {name} declares port {value}."
            add(facts, f"{base}.ports[{i}]", "port", value, sentence, "what_this_is")

        volumes = service.get("volumes", [])
        for i, volume in enumerate(volumes if isinstance(volumes, list) else []):
            val = scalar(volume)
            if "/var/run/docker.sock" in val:
                add(
                    facts,
                    f"{base}.volumes[{i}]",
                    "finding",
                    val,
                    f"Service {name} mounts the Docker socket.",
                    section="risks",
                    severity="risk",
                )
            else:
                add(facts, f"{base}.volumes[{i}]", "volume", val, f"Service {name} has a volume configured.")

        if service.get("restart"):
            add(
                facts,
                f"{base}.restart",
                "restart",
                service["restart"],
                f"Service {name} restart policy is {scalar(service['restart'])}.",
            )
        if isinstance(service.get("healthcheck"), dict):
            add(
                facts,
                f"{base}.healthcheck",
                "healthcheck",
                safe_value(service["healthcheck"]),
                f"Service {name} has a healthcheck configured.",
            )
        else:
            add(
                facts,
                f"{base}.healthcheck",
                "missing_healthcheck",
                None,
                f"No healthcheck is set for service {name}.",
                section="risks",
                severity="risk",
            )
    return facts


APP_KEYS: dict[str, tuple[Any, ...]] = {
    "environment": ("environment", "Configuration environment is {value}.", "what_this_is"),
    "debug": ("debug", "Debug mode is {value}.", "notable"),
    "log_level": ("log level", "Log level is {value}.", "enabled"),
    "timeout": ("timeout", "Timeout is {value}.", "enabled"),
    "replicas": ("replicas", "Configured replicas: {value}.", "what_this_is"),
    "workers": ("workers", "Configured workers: {value}.", "what_this_is"),
    "feature_flags": ("feature flags", "Feature flags are configured: {value}.", "notable"),
}


def extract_app(data: Any) -> list[Fact]:
    facts: list[Fact] = []
    for path, key, value in walk(data):
        lower = key.lower()
        if is_secret_key(key):
            present = value not in (None, "", [], {})
            add(
                facts,
                path,
                "secret_presence",
                present,
                f"A secret-looking setting is {'present' if present else 'empty'} at {path}.",
                section="notable",
            )
            continue

        if lower in APP_KEYS:
            _label, template, section = APP_KEYS[lower]
            safe = safe_value(value, key)
            add(facts, path, lower, safe, template.format(value=scalar(safe)), section)

        if lower in {"allowed_hosts", "allowlist", "allowed_origins"} and isinstance(value, list):
            add(facts, path, "list_size", len(value), f"{key} contains {len(value)} entries.")

        if isinstance(value, bool) and lower.startswith(("enable_", "feature_")):
            add(
                facts, path, "feature_flag", value, f"{key} is {'enabled' if value else 'disabled'}.", section="notable"
            )
    return facts


def extract_json_shape(data: Any) -> list[Fact]:
    facts: list[Fact] = []
    if isinstance(data, list):
        add(facts, "$", "root_shape", "array", f"The response is an array with {len(data)} items.", "what_this_is")
    elif isinstance(data, dict):
        add(
            facts,
            "$",
            "root_shape",
            "object",
            f"The response is an object with {len(data)} top-level keys.",
            "what_this_is",
        )
    else:
        add(
            facts,
            "$",
            "root_shape",
            type(data).__name__,
            f"The response is a {type(data).__name__} value.",
            "what_this_is",
        )

    objects = (
        [v for v in data if isinstance(v, dict)]
        if isinstance(data, list)
        else ([data] if isinstance(data, dict) else [])
    )
    if objects:
        keys = sorted({str(k) for item in objects for k in item})
        add(
            facts,
            "$.keys",
            "key_coverage",
            keys,
            f"Object keys include: {', '.join(keys[:20])}{'…' if len(keys) > 20 else ''}.",
        )
        for key in keys:
            present = sum(key in obj for obj in objects)
            values = [obj.get(key) for obj in objects if key in obj]
            nulls = sum(v is None for v in values)
            add(
                facts,
                f"$.{key}",
                "coverage",
                {"present": present, "total": len(objects), "nulls": nulls},
                f"Key {key} is present in {present} of {len(objects)} objects; {nulls} values are null.",
            )
            numeric = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if numeric:
                add(
                    facts,
                    f"$.{key}",
                    "numeric_range",
                    {"min": min(numeric), "max": max(numeric)},
                    f"Numeric values for {key} range from {min(numeric)} to {max(numeric)}.",
                )

    for path, _key, value in walk(data):
        if isinstance(value, list):
            add(facts, path, "array_length", len(value), f"Array at {path} contains {len(value)} items.")
    return facts


def extract(data: Any, domain: str) -> list[Fact]:
    if domain == "auto":
        domain = detect_domain("", data)
    if domain == "k8s":
        return extract_k8s(data)
    if domain == "compose":
        return extract_compose(data)
    if domain == "json":
        return extract_json_shape(data)
    return extract_app(data)


SECTION_ORDER: tuple[str, str, str, str] = ("what_this_is", "enabled", "notable", "risks")
SECTION_TITLES: dict[str, str] = {
    "what_this_is": "WHAT THIS IS",
    "enabled": "WHAT'S ENABLED",
    "notable": "NOTABLE",
    "risks": "RISKS",
}


def sorted_facts(facts: list[Fact]) -> list[Fact]:
    return sorted(
        facts, key=lambda f: (SECTION_ORDER.index(f.section) if f.section in SECTION_ORDER else 99, f.path, f.kind)
    )


def render_text(facts: list[Fact]) -> str:
    lines: list[str] = []
    for section in SECTION_ORDER:
        selected = [f for f in sorted_facts(facts) if f.section == section]
        if not selected:
            continue
        lines.append(SECTION_TITLES[section])
        emitted: set[str] = set()
        for fact in selected:
            if fact.sentence in emitted:
                continue
            emitted.add(fact.sentence)
            prefix = "  - "
            if fact.severity == "risk":
                prefix = "  ⚠ "
            lines.append(prefix + fact.sentence)

    if facts:
        sources = sorted({f.path for f in facts})
        lines.extend(("", "SOURCES: " + " · ".join(sources)))
    return "\n".join(lines) if lines else "No notable facts were extracted."


def flatten(data: Any, prefix: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, (dict, list)):
                result.update(flatten(value, path))
            else:
                result[path] = safe_value(value, str(key))
    elif isinstance(data, list):
        for index, value in enumerate(data):
            path = f"{prefix}[{index}]"
            if isinstance(value, (dict, list)):
                result.update(flatten(value, path))
            else:
                result[path] = safe_value(value)
    else:
        result[prefix or "$"] = safe_value(data)
    return result


def diff_data(old: Any, new: Any) -> list[dict[str, Any]]:
    before, after = flatten(old), flatten(new)
    changes = []
    for path in sorted(before.keys() | after.keys()):
        if path not in before:
            changes.append({"path": path, "change": "added", "old": None, "new": after[path]})
        elif path not in after:
            changes.append({"path": path, "change": "removed", "old": before[path], "new": None})
        elif before[path] != after[path]:
            changes.append({"path": path, "change": "changed", "old": before[path], "new": after[path]})
    return changes


def render_diff(changes: list[dict[str, Any]]) -> str:
    if not changes:
        return "No configuration changes."
    lines = ["WHAT CHANGED"]
    for change in changes:
        path = change["path"]
        if change["change"] == "added":
            lines.append(f"  - {path} added: {scalar(change['new'])}.")
        elif change["change"] == "removed":
            lines.append(f"  - {path} removed (was {scalar(change['old'])}).")
        else:
            lines.append(f"  - {path}: {scalar(change['old'])} → {scalar(change['new'])}.")
    lines.append("SOURCES: " + " · ".join(c["path"] for c in changes))
    return "\n".join(lines)


STOP_WORDS: set[str] = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "between",
    "by",
    "configured",
    "does",
    "for",
    "from",
    "has",
    "have",
    "in",
    "is",
    "it",
    "may",
    "no",
    "of",
    "on",
    "or",
    "the",
    "this",
    "to",
    "with",
    "what",
    "which",
    "will",
    "not",
    "there",
    "set",
    "present",
    "object",
    "array",
    "response",
    "key",
    "keys",
    "value",
    "values",
    "item",
    "items",
    "includes",
    "include",
    "contains",
    "range",
    "numeric",
    "runs",
    "uses",
    "service",
    "container",
    "replicas",
    "enabled",
    "disabled",
    "secret-looking",
    "setting",
    "settings",
    "resource",
    "limits",
    "requests",
    "policy",
    "internal-only",
}


def polish_is_grounded(sentence: str, facts: list[Fact]) -> bool:
    """Conservative lexical check; it is not a semantic entailment proof."""
    corpus = json.dumps([f.as_dict() for f in facts], sort_keys=True, ensure_ascii=False).lower()
    corpus_words = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_-]*", corpus))
    corpus_numbers = set(re.findall(r"\b\d+(?:\.\d+)?\b", corpus))
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9_-]*", sentence.lower())
    numbers = re.findall(r"\b\d+(?:\.\d+)?\b", sentence)
    if any(number not in corpus_numbers for number in numbers):
        return False
    return all(word in corpus_words or word in STOP_WORDS for word in words)


def polish(facts: list[Fact]) -> str | None:
    """Send only extracted facts to an OpenAI-compatible chat-completions endpoint."""
    api_key = os.getenv("NARRATE_OPENAI_API_KEY")
    if not api_key:
        msg = "--polish requires NARRATE_OPENAI_API_KEY"
        raise ValueError(msg)
    model = os.getenv("NARRATE_MODEL", "gpt-4o-mini")
    endpoint = os.getenv("NARRATE_API_URL", "https://api.openai.com/v1/chat/completions")
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Rewrite the supplied fact objects as concise stakeholder prose. "
                    "Use only claims directly supported by those facts. Do not add "
                    "recommendations or assumptions. Return prose only."
                ),
            },
            {"role": "user", "content": json.dumps([f.as_dict() for f in sorted_facts(facts)])},
        ],
    }
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode())
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        msg = f"Polish request failed: {exc}"
        raise ValueError(msg) from exc

    text = result["choices"][0]["message"]["content"]
    accepted = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if sentence and polish_is_grounded(sentence, facts):
            accepted.append(sentence)
    return " ".join(accepted) if accepted else None


def collect_inputs(paths: list[str]) -> list[str]:
    """Expand files and directories into a sorted, de-duplicated list of config files."""
    exts = (".json", ".yaml", ".yml", ".toml")
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates: list[Path] = []
            for ext in exts:
                candidates.extend(sorted(_scandir_glob(path, f"*{ext}", recursive=True)))
        elif path.is_file():
            candidates = [path]
        else:
            print(f"narrate: warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = str(candidate.resolve())
            if key not in seen:
                seen.add(key)
                out.append(str(candidate))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="narrate", description="Turn a config or JSON blob into a sourced, deterministic summary."
    )
    parser.add_argument(
        "inputs", nargs="*", default=["."], help="Config file(s) or directories to scan, or OLD NEW with --change"
    )
    parser.add_argument("-d", "--domain", choices=("k8s", "compose", "app", "auto"), default="auto")
    parser.add_argument("-c", "--change", action="store_true", help="Compare two input files")
    parser.add_argument("-s", "--shape", action="store_true", help="Summarize JSON structure")
    parser.add_argument("-p", "--polish", action="store_true", help="Polish extracted facts with an LLM")
    parser.add_argument("-f", "--format", choices=("md", "text", "json"), default="text")
    args = parser.parse_args(argv)

    try:
        if args.change:
            if len(args.inputs) != 2:
                parser.error("--change requires exactly OLD and NEW files")
            _, old = parse_file(args.inputs[0])
            _, new = parse_file(args.inputs[1])
            changes = diff_data(old, new)
            if args.format == "json":
                print(json.dumps(changes, indent=2, ensure_ascii=False))
            else:
                print(render_diff(changes))
            return 0

        files = collect_inputs(args.inputs)
        if not files:
            print("narrate: no input files found", file=sys.stderr)
            return 2
        exit_code = 0
        for index, filename in enumerate(files):
            if len(files) > 1:
                if index:
                    print()
                print(f"# --- {filename} ---")
            try:
                raw, data = parse_file(filename)
                domain = "json" if args.shape else args.domain
                if domain == "auto":
                    domain = detect_domain(raw, data)
                facts = sorted_facts(extract(data, domain))

                if args.format == "json":
                    print(json.dumps([fact.as_dict() for fact in facts], indent=2, ensure_ascii=False))
                    continue

                output = render_text(facts)
                if args.polish:
                    polished = polish(facts)
                    print(
                        f"Polish: {os.getenv('NARRATE_MODEL', 'gpt-4o-mini')} "
                        f"via {os.getenv('NARRATE_API_URL', 'OpenAI-compatible endpoint')}; "
                        "only extracted facts were sent."
                    )
                    if polished:
                        output = (
                            polished + "\n\n" + render_text(facts).split("\n\nSOURCES:", 1)[-1].join(["SOURCES:", ""])
                        )
                    else:
                        print("Polish output failed the grounding check; using deterministic narration.")
                print(output)
            except ValueError as exc:
                print(f"narrate: {exc}", file=sys.stderr)
                exit_code = 2
        return exit_code
    except ValueError as exc:
        print(f"narrate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
