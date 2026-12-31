#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: prompt-bench.py implements model-bench, a CLI that
benchmarks local LLMs served by Ollama or any OpenAI-compatible endpoint for memory fit,
latency (TTFT), throughput, and blind pairwise human preference, saving JSON reports.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI in a Linux/Termux bin repo; first line is the Termux env-python
  shebang (hash-bang followed by /data/data/com.termux/files/usr/bin/env python); begins with
  "from __future__ import annotations".
- Third-party dependency httpx only: wrap "import httpx" in try/except ImportError, on failure
  print "Missing dependency: install httpx with `python -m pip install httpx`." to stderr and
  raise SystemExit(2). Stdlib: argparse, dataclasses, hashlib, json, os, pathlib.Path, random,
  re, shutil, sys, time, typing.Any; statistics, subprocess imported lazily where used.
- Module constants: DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST",
  "http://localhost:11434"); DEFAULT_OPENAI_URL = os.environ.get(
  "MODEL_BENCH_OPENAI_BASE_URL", "http://localhost:8000/v1"); DEFAULT_REPORT =
  Path("model-bench-report.json"). Env var OPENAI_API_KEY is read by the OpenAI backend.

FUNCTIONAL REQUIREMENTS
- Subcommands (argparse prog "model-bench", description "Measure local model fit, latency,
  throughput, and preference.", add_subparsers dest="command" required=True); global options
  -o/--ollama-url (default DEFAULT_OLLAMA_URL), -O/--openai-url (default DEFAULT_OPENAI_URL),
  -t/--timeout (float, default 300.0):
  - list: prints a table of installed Ollama models (MODEL, SIZE, DIGEST columns; digest
    truncated to 20 chars, em-dash placeholder chr(0x2014) when absent); "No Ollama models
    found." (exit 0) when empty; unreachable server prints "Could not reach Ollama at {url}:
    {exc}" to stderr and exits 1.
  - run: options -m/--models (required, help "ollama:*, or comma-separated names."),
    -p/--prompt-file, -P/--prompt, -r/--runs (int, default 3), -c/--context (type=parse_size,
    default 8192), -u/--out (default str(DEFAULT_REPORT)). Requires a prompt: --prompt-file
    content (utf-8) overrides --prompt; neither -> "Provide --prompt or --prompt-file." on
    stderr, exit 2. Prints machine info, benchmarks each model, prints the results table and
    writes the JSON report; always returns 0 (partial results saved on Ctrl-C).
  - fit: options -M/--models (required), -C/--context (type=parse_size, default 8192). Prints
    machine info then a table (MODEL, SIZE, MEM EST., FIT, ESTIMATE BASIS) with fit verdicts
    and the line "Fit is a heuristic; verify with an actual run on your hardware."; exit 0.
  - compare: options -d/--models (required), -a/--cases (required, help "Directory of prompt
    files."), -n/--context (type=parse_size, default 8192), -s/--seed (int, default 42),
    -U/--out (default str(DEFAULT_REPORT)). Needs >= 2 models (else "Compare needs at least two
    models.", exit 2) and an existing cases directory (else "Cases directory not found: {dir}",
    exit 2) containing at least one non-empty file (else "No non-empty case files found.",
    exit 2). Interactive blind pairwise voting, then a Bradley-Terry table and JSON report.
  - report: options -i/--input (default str(DEFAULT_REPORT)), -j/--json (store_true),
    -T/--out. Missing file -> "Report not found: {path}" stderr, exit 1; unreadable JSON ->
    "Could not read report: {exc}" stderr, exit 1; with --out re-serializes (indent 2,
    ensure_ascii False, trailing newline) and prints "Report written to {out}"; with --json
    prints the JSON; elif the report has a non-empty "models" list of dicts, prints the run
    table; else prints the JSON. Exit 0.
- Model spec syntax (resolve_models): comma-separated names; "ollama:*" or "*" expands to all
  installed Ollama models; "openai:NAME" and "ollama:NAME" select a backend explicitly; bare
  names default to Ollama; an empty name after a prefix raises ValueError("A model name must
  follow the backend prefix."); results deduplicated by (backend, model) preserving order; an
  empty selection raises ValueError("No models selected."). Resolution failures in run/fit/
  compare print "Could not resolve models: {exc}" to stderr and exit 1.
- Generation requests are deterministic: temperature 0, seed 42, and Ollama option num_ctx =
  context; OpenAI payload adds stream_options include_usage and max_tokens =
  min(context, 4096). Both stream responses line by line. Ollama: POST /api/chat, JSON lines,
  message.content chunks, error field raises RuntimeError(str(error)), the final done chunk
  supplies eval_count/eval_duration (nanoseconds) for server-side tokens_per_second and
  load_duration for load_seconds. OpenAI: POST /chat/completions, SSE "data:" lines,
  [DONE] terminates, delta.content chunks, usage.completion_tokens gives the token count and
  throughput is client wall clock. Both return dicts with keys text, ttft_seconds,
  wall_seconds, tokens, tokens_per_second, throughput_source ("Ollama eval_count/
  eval_duration" / "client wall clock (includes network)" / "unavailable"), load_seconds
  (None for OpenAI). Ollama metadata comes from GET /api/tags plus POST /api/show; the
  modelfile text is hashed (sha256, stored as details["modelfile_sha256"]); an unknown model
  raises ValueError("Ollama model {model!r} is not installed.").
- Benchmark record (run_one): per model a dict with model, context, runs list, status ("ok",
  "skipped", "oom", "error", "interrupted"), backend ("ollama" or "openai-compatible"),
  size_bytes, digest, modelfile_sha256, model_details, estimated_memory_bytes,
  memory_estimate_method and a summary. Models whose file size exceeds detected VRAM + 60% of
  RAM are skipped with error "model file exceeds detected VRAM + 60% of system RAM". Each run
  records run_number (1-based), phase ("cold" for the first, else "warm"), vram_delta_bytes
  (nvidia-smi used-memory delta around the call, None when unavailable). Generation failures
  classify as "oom" when the message contains "out of memory" or "oom" (case-insensitive),
  else "error"; KeyboardInterrupt marks "interrupted" with "Interrupted; partial results
  retained." and keeps completed runs. The summary holds median_spread strings for ttft_seconds
  and tokens_per_second, the first cold load_seconds, and the first non-unavailable
  throughput_source.
- Memory estimate (model_memory_estimate): (size_bytes * 1.12 + kv_bytes_per_token *
  context), where kv_bytes_per_token = 2 * layers * kv_heads * head_dim * 2 from GGUF metadata
  keys llama.block_count, llama.attention.head_count_kv, llama.embedding_length and
  llama.attention.head_count (head_dim = embedding // heads), method "model metadata KV
  estimate"; on any lookup/arith failure, parse details["parameter_size"] with regex
  ([\d.]+)\s*([BM]) and use count * 0.00002, else the constant 160000, method "fallback KV
  heuristic"; a missing size gives (None, "model size unavailable"). Fit verdicts in the fit
  command: estimate None -> "unknown"; fits in total VRAM -> "GPU estimate: yes"; fits in
  VRAM + 60% of RAM -> "may fit with RAM/offload"; else "likely too large".
- Compare flow: generate every case against every model serially (failures stored as
  "[generation failed: {exc}]"); Ctrl-C during generation prints "Interrupted during
  generation." and exits 130. All unordered model pairs are shuffled once with
  random.Random(seed), then re-shuffled per case, and sides are swapped when rng.random() <
  0.5. For each pair the CLI prints the case name, "A" and "B" outputs (label lines "A" +
  space + em-dash chr(0x2014) + space + model name), then loops on input("Prefer A, B, tie,
  or q to stop? ") accepting a, b, tie, t, q (reprompt prints "Enter A, B, tie, or q.");
  "q" stops all voting. Votes are dicts {case, a, b, winner} where winner is a, b or "tie".
  Ranking uses bradley_terry (minorization-maximization, 1000 iterations, ties count 0.5 per
  side, strengths normalized to mean 1, convergence at max delta < 1e-10), printed under the
  header "Bradley-Terry relative strengths (not absolute quality scores):" as a RANK, MODEL,
  RELATIVE STRENGTH table (strengths formatted .3f, ranked descending).
- Reports: run reports are {"tool": "model-bench", "version": 1, "created_at" (UTC
  "%Y-%m-%dT%H:%M:%SZ" via time.strftime/gmtime), "context", "runs_per_model", "temperature":
  0, "seed": 42, "hardware", "prompt_file", "models": [...]}; compare reports are {"tool":
  "model-bench", "kind": "blind-pairwise-comparison", "created_at", "context", "seed",
  "models", "cases", "votes", "bradley_terry", "note": "Relative human preference estimate;
  not an absolute benchmark."}. save_report writes json.dumps(report, indent=2,
  ensure_ascii=False) + "\n" and prints "Report saved to {path}".
- Hardware detection: total RAM from /proc/meminfo MemTotal (KiB * 1024) falling back to
  os.sysconf SC_PHYS_PAGES * SC_PAGE_SIZE; GPUs from "nvidia-smi --query-gpu=name,
  memory.total,memory.used --format=csv,noheader,nounits" (MiB values * 1024 * 1024); CPU
  model from "bash -lc grep -m1 'model name' /proc/cpuinfo" (text after the first colon)
  falling back to env PROCESSOR_IDENTIFIER then "unknown CPU"; detector is "nvidia-smi" when
  GPUs were found else "CPU / GPU not detected". Machine line: "MACHINE  {gpus} " + chr(0x00B7)
  + " {ram} RAM " + chr(0x00B7) + " {detector}" where gpus joins "name total" per GPU or says
  "GPU not detected". All subprocess probes use call_command (which() gate, 3 s timeout,
  stdout only on exit code 0, None on any failure).
- Table rendering (format_table): columns joined by two spaces, cells left-justified to the
  max width of header and values, a dash rule under the header. The run table headers are
  MODEL, SIZE, TTFT, "tok/s (median " + chr(0x00B1) + " IQR)", MEM EST., CTX, STATUS, NOTE
  where NOTE is the error truncated to 45 chars and TTFT strings are converted from seconds
  to "Xms" + " " + chr(0x00B1) + " " + "Yms" (both parts times 1000, .0f).
- main(): parse argv; if getattr(args, "runs", 1) < 1 -> parser.error("--runs must be at
  least 1"); dispatch to command_list/run/fit/compare/report; KeyboardInterrupt prints
  "Interrupted." to stderr and returns 130; OSError/ValueError/httpx.HTTPError print
  "Error: {exc}" to stderr and return 1. __main__ guard: raise SystemExit(main()).

PUBLIC INTERFACE
- parse_size(value: str) -> int: argparse type for token counts; accepts forms like 8192, 8k,
  1m (case-insensitive, commas allowed, optional decimal); raises argparse.ArgumentTypeError
  ("Invalid size {value!r}; use a token count, e.g. 8192 or 8k." / "Context must be at least
  one token."); k = 1000, m = 1_000_000.
- human_size(size: float | None) -> str: decimal B/KB/MB/GB/TB with .1f; None -> chr(0x2014).
- percentile(values: list[float], fraction: float) -> float: linear interpolation on sorted
  values, 0.0 when empty. median_spread(values: list[float]) -> str: "{median:.3g}" + " " +
  chr(0x00B1) + " " + "{iqr:.2g}" (statistics.median, IQR = p75 - p25), chr(0x2014) when empty.
- call_command(args: list[str], timeout: float = 3.0) -> str | None; total_ram_bytes() ->
  int | None; hardware_info() -> dict[str, Any]; gpu_memory() -> tuple[int | None, int | None]
  (first GPU total/used).
- @dataclass Model: name: str, backend: str = "ollama", size_bytes: int | None = None, digest:
  str | None = None, details: dict[str, Any] = field(default_factory=dict).
- class Backend (abstract): metadata(self, model: str) -> Model and generate(self, model: str,
  prompt: str, context: int) -> dict[str, Any], both raising NotImplementedError.
- class OllamaBackend(Backend): __init__(base_url: str, timeout: float); _json(method, path,
  **kwargs); installed_models() -> list[Model]; metadata; generate. class OpenAIBackend(
  Backend): __init__(base_url: str, timeout: float) also reads OPENAI_API_KEY; metadata
  returns Model(name=model, backend="openai-compatible"); generate. Both use
  httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0)) and base_url.rstrip("/").
- class Backends: __init__(args: argparse.Namespace); select(name: str) -> tuple[Backend,
  str, str] implementing the prefix rules above.
- resolve_models(spec: str, backends: Backends) -> list[tuple[str, Backend, str]];
  model_memory_estimate(model: Model, context: int) -> tuple[int | None, str]; run_one(model:
  str, backend: Backend, prompt: str, context: int, runs: int, hardware: dict[str, Any]) ->
  dict[str, Any]; format_table(headers: list[str], rows: list[list[Any]]) -> str;
  display_run_records(records: list[dict[str, Any]]) -> None; print_machine(hw: dict[str,
  Any]) -> None; save_report(report: dict[str, Any], path: Path) -> None; command_list/
  command_run/command_fit/command_compare(args: argparse.Namespace, backends: Backends) ->
  int; command_report(args: argparse.Namespace) -> int; bradley_terry(names: list[str],
  votes: list[dict[str, Any]], iterations: int = 1000) -> dict[str, float]; load_cases(path:
  Path) -> list[tuple[str, str]] (sorted file names with stripped non-empty text);
  build_parser() -> argparse.ArgumentParser; main() -> int.

ARCHITECTURE & ALGORITHMS
- Backend abstraction: Ollama native API (/api/tags, /api/show, /api/chat NDJSON streaming)
  versus OpenAI-compatible /chat/completions SSE streaming; both measured with
  time.perf_counter around first content token (TTFT) and full wall time.
- Bradley-Terry strength estimation via multiplicative MM updates: expected wins
  denominator sum over games of count / (strength_a + strength_b); strengths renormalized to
  mean 1 each iteration; result sorted descending.
- No concurrency: models run strictly sequentially to keep memory measurements meaningful.
- parse_size uses re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", text) after lowercasing and
  comma removal.

EDGE CASES & ERROR HANDLING
- Unreachable backends, unknown models, malformed reports and missing directories all produce
  one-line stderr messages with nonzero exits (1 or 2), never tracebacks.
- Ollama /api/show failures degrade to empty details; per-run generation errors are captured
  in the record (status oom/error) without aborting the whole benchmark.
- Ctrl-C during benchmarking keeps and saves partial results; during generation of compare
  cases it exits 130 immediately.
- GPU probes silently return None on non-NVIDIA systems and Termux; RAM detection falls back
  through two mechanisms before returning None.
- httpx import failure exits 2 before any parsing.

NON-FUNCTIONAL
- Reports are written non-atomically with a trailing newline; output is UTF-8 (tables use
  the characters chr(0x2014), chr(0x00B1), chr(0x00B7)).
- Deterministic model selection order and compare shuffling given the same --seed.
- Timeouts: 300 s default per request (10 s connect); hardware probes 3 s."""

from __future__ import annotations
import argparse
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import sys
import time
from typing import Any


try:
    import httpx
except ImportError:
    print("Missing dependency: install httpx with `python -m pip install httpx`.", file=sys.stderr)
    raise SystemExit(2)

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
DEFAULT_OPENAI_URL = os.environ.get("MODEL_BENCH_OPENAI_BASE_URL", "http://localhost:8000/v1")
DEFAULT_REPORT: Path = Path("model-bench-report.json")


def parse_size(value: str) -> int:
    """Parse context sizes such as 8192, 8k, or 1m into token counts."""
    text = value.strip().lower().replace(",", "")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", text)
    if not match:
        msg = f"Invalid size {value!r}; use a token count, e.g. 8192 or 8k."
        raise argparse.ArgumentTypeError(msg)
    amount = float(match.group(1))
    multiplier = {"": 1, "k": 1_000, "m": 1_000_000}[match.group(2)]
    result = int(amount * multiplier)
    if result < 1:
        msg = "Context must be at least one token."
        raise argparse.ArgumentTypeError(msg)
    return result


def human_size(size: float | None) -> str:
    if size is None:
        return "—"
    amount = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1000 or unit == "TB":
            return f"{amount:.1f}{unit}"
        amount /= 1000
    return f"{amount:.1f}TB"


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = (len(ordered) - 1) * fraction
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    part = index - lower
    return ordered[lower] * (1 - part) + ordered[upper] * part


def median_spread(values: list[float]) -> str:
    import statistics

    if not values:
        return "—"
    med = statistics.median(values)
    return f"{med:.3g} ± {percentile(values, 0.75) - percentile(values, 0.25):.2g}"


def call_command(args: list[str], timeout: float = 3.0) -> str | None:
    import subprocess

    if not shutil.which(args[0]):
        return None
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def total_ram_bytes() -> int | None:
    """Read system memory without adding a dependency."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        return None


def hardware_info() -> dict[str, Any]:
    ram = total_ram_bytes()
    gpus: list[dict[str, Any]] = []
    output = call_command(["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"])
    if output:
        for line in output.splitlines():
            fields = [part.strip() for part in line.split(",")]
            if len(fields) >= 3:
                try:
                    gpus.append({
                        "name": fields[0],
                        "total_bytes": int(fields[1]) * 1024 * 1024,
                        "used_bytes": int(fields[2]) * 1024 * 1024,
                    })
                except ValueError:
                    continue

    cpu = call_command(["bash", "-lc", "grep -m1 'model name' /proc/cpuinfo"])
    if cpu:
        cpu = cpu.split(":", 1)[-1].strip()
    return {
        "cpu": cpu or os.environ.get("PROCESSOR_IDENTIFIER", "unknown CPU"),
        "ram_bytes": ram,
        "gpus": gpus,
        "detector": "nvidia-smi" if gpus else "CPU / GPU not detected",
    }


@dataclass
class Model:
    name: str
    backend: str = "ollama"
    size_bytes: int | None = None
    digest: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class Backend:
    def metadata(self, model: str) -> Model:
        raise NotImplementedError

    def generate(self, model: str, prompt: str, context: int) -> dict[str, Any]:
        raise NotImplementedError


class OllamaBackend(Backend):
    def __init__(self, base_url: str, timeout: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0))

    def _json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        response = self.client.request(method, self.base_url + path, **kwargs)
        response.raise_for_status()
        return response.json()

    def installed_models(self) -> list[Model]:
        data = self._json("GET", "/api/tags")
        return [
            Model(
                name=item.get("name") or item.get("model", "unknown"),
                size_bytes=item.get("size"),
                digest=item.get("digest"),
            )
            for item in data.get("models", [])
        ]

    def metadata(self, model: str) -> Model:
        known = next((m for m in self.installed_models() if m.name == model), None)
        if known is None:
            msg = f"Ollama model {model!r} is not installed."
            raise ValueError(msg)
        try:
            shown = self._json("POST", "/api/show", json={"name": model})
        except (httpx.HTTPError, ValueError):
            shown = {}
        # The modelfile can vary with template formatting; hash it for a
        # repeatable identifier rather than claiming it is Ollama's digest.
        modelfile = shown.get("modelfile")
        if modelfile:
            known.details["modelfile_sha256"] = hashlib.sha256(modelfile.encode("utf-8")).hexdigest()
        known.details.update(shown.get("details") or {})
        known.details["model_info"] = shown.get("model_info") or {}
        return known

    def generate(self, model: str, prompt: str, context: int) -> dict[str, Any]:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "options": {"temperature": 0, "seed": 42, "num_ctx": context},
        }
        started = time.perf_counter()
        first_token_at: float | None = None
        final: dict[str, Any] = {}
        chunks: list[str] = []

        with self.client.stream("POST", self.base_url + "/api/chat", json=payload) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("error"):
                    raise RuntimeError(str(item["error"]))
                content = (item.get("message") or {}).get("content", "")
                if content:
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    chunks.append(content)
                if item.get("done"):
                    final = item

        ended = time.perf_counter()
        eval_count = final.get("eval_count")
        eval_duration = final.get("eval_duration")  # Ollama reports nanoseconds.
        server_tps = (
            eval_count / (eval_duration / 1e9)
            if isinstance(eval_count, (int, float)) and isinstance(eval_duration, (int, float)) and eval_duration > 0
            else None
        )
        return {
            "text": "".join(chunks),
            "ttft_seconds": (first_token_at - started if first_token_at is not None else None),
            "wall_seconds": ended - started,
            "tokens": eval_count,
            "tokens_per_second": server_tps,
            "throughput_source": "Ollama eval_count/eval_duration" if server_tps is not None else "unavailable",
            "load_seconds": (
                final.get("load_duration", 0) / 1e9 if isinstance(final.get("load_duration"), (int, float)) else None
            ),
        }


class OpenAIBackend(Backend):
    """OpenAI-compatible chat completions; model name must be supplied by user."""

    def __init__(self, base_url: str, timeout: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.client = httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0))
        self.api_key = os.environ.get("OPENAI_API_KEY")

    def metadata(self, model: str) -> Model:
        return Model(name=model, backend="openai-compatible")

    def generate(self, model: str, prompt: str, context: int) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0,
            "seed": 42,
            "max_tokens": min(context, 4096),
        }
        started = time.perf_counter()
        first_token_at: float | None = None
        token_count: int | None = None
        chunks: list[str] = []

        with self.client.stream("POST", self.base_url + "/chat/completions", json=payload, headers=headers) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                usage = item.get("usage")
                if usage and isinstance(usage.get("completion_tokens"), int):
                    token_count = usage["completion_tokens"]
                for choice in item.get("choices", []):
                    content = (choice.get("delta") or {}).get("content")
                    if content:
                        if first_token_at is None:
                            first_token_at = time.perf_counter()
                        chunks.append(content)

        ended = time.perf_counter()
        elapsed = ended - started
        tps = token_count / elapsed if token_count is not None and elapsed > 0 else None
        return {
            "text": "".join(chunks),
            "ttft_seconds": (first_token_at - started if first_token_at is not None else None),
            "wall_seconds": elapsed,
            "tokens": token_count,
            "tokens_per_second": tps,
            "throughput_source": "client wall clock (includes network)" if tps is not None else "unavailable",
            "load_seconds": None,
        }


class Backends:
    def __init__(self, args: argparse.Namespace) -> None:
        self.ollama = OllamaBackend(args.ollama_url, args.timeout)
        self.openai = OpenAIBackend(args.openai_url, args.timeout)

    def select(self, name: str) -> tuple[Backend, str, str]:
        if name.startswith("openai:"):
            return self.openai, name.split(":", 1)[1], "openai-compatible"
        if name.startswith("ollama:"):
            return self.ollama, name.split(":", 1)[1], "ollama"
        # Bare names default to Ollama.
        return self.ollama, name, "ollama"


def resolve_models(spec: str, backends: Backends) -> list[tuple[str, Backend, str]]:
    names = [part.strip() for part in spec.split(",") if part.strip()]
    resolved: list[tuple[str, Backend, str]] = []
    for name in names:
        if name in ("ollama:*", "*"):
            resolved.extend((m.name, backends.ollama, "ollama") for m in backends.ollama.installed_models())
        else:
            backend, model, backend_name = backends.select(name)
            if not model:
                msg = "A model name must follow the backend prefix."
                raise ValueError(msg)
            resolved.append((model, backend, backend_name))
    seen: set[tuple[str, str]] = set()
    unique = []
    for model, backend, kind in resolved:
        key = (kind, model)
        if key not in seen:
            unique.append((model, backend, kind))
            seen.add(key)
    if not unique:
        msg = "No models selected."
        raise ValueError(msg)
    return unique


def model_memory_estimate(model: Model, context: int) -> tuple[int | None, str]:
    """Estimate resident memory from model file size and a KV-cache heuristic."""
    if model.size_bytes is None:
        return None, "model size unavailable"
    info = model.details.get("model_info") or {}
    # Common Ollama GGUF metadata names; calculate KV cache when available.
    try:
        layers = int(info["llama.block_count"])
        kv_heads = int(info["llama.attention.head_count_kv"])
        embedding = int(info["llama.embedding_length"])
        heads = int(info["llama.attention.head_count"])
        head_dim = embedding // heads
        kv_bytes_per_token = 2 * layers * kv_heads * head_dim * 2
        method = "model metadata KV estimate"
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        details = model.details
        params = details.get("parameter_size")
        match = re.search(r"([\d.]+)\s*([BM])", str(params or ""), re.IGNORECASE)
        if match:
            count = float(match.group(1)) * (1_000_000_000 if match.group(2).upper() == "B" else 1_000_000)
            kv_bytes_per_token = int(count * 0.00002)
        else:
            # Fallback heuristic; actual KV cache depends on architecture/precision.
            kv_bytes_per_token = 160_000
        method = "fallback KV heuristic"
    estimate = int(model.size_bytes * 1.12 + kv_bytes_per_token * context)
    return estimate, method


def gpu_memory() -> tuple[int | None, int | None]:
    hw = hardware_info()
    if not hw["gpus"]:
        return None, None
    # Use the first detected NVIDIA GPU for conservative skip checks.
    gpu = hw["gpus"][0]
    return gpu["total_bytes"], gpu["used_bytes"]


def run_one(
    model: str, backend: Backend, prompt: str, context: int, runs: int, hardware: dict[str, Any]
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "model": model,
        "context": context,
        "runs": [],
        "status": "ok",
        "backend": "ollama" if isinstance(backend, OllamaBackend) else "openai-compatible",
    }
    try:
        metadata = backend.metadata(model)
        record["size_bytes"] = metadata.size_bytes
        record["digest"] = metadata.digest
        record["modelfile_sha256"] = metadata.details.get("modelfile_sha256")
        record["model_details"] = metadata.details
        estimate, estimate_method = model_memory_estimate(metadata, context)
        record["estimated_memory_bytes"] = estimate
        record["memory_estimate_method"] = estimate_method

        ram = hardware.get("ram_bytes") or 0
        gpu_total = sum(g.get("total_bytes", 0) for g in hardware["gpus"])
        # Avoid starting an obviously oversized model. This is a conservative
        # coarse check, not a prediction of backend-specific offloading.
        if metadata.size_bytes and gpu_total and (metadata.size_bytes > gpu_total + ram * 0.6):
            record.update(status="skipped", error="model file exceeds detected VRAM + 60% of system RAM")
            return record

        for index in range(runs):
            _, before_used = gpu_memory()
            try:
                result = backend.generate(model, prompt, context)
            except KeyboardInterrupt:
                record["status"] = "interrupted"
                record["error"] = "Interrupted; partial results retained."
                break
            except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                message = str(exc)
                if "out of memory" in message.lower() or "oom" in message.lower():
                    record["status"] = "oom"
                else:
                    record["status"] = "error"
                record["error"] = message
                break
            _, after_used = gpu_memory()
            result["run_number"] = index + 1
            result["phase"] = "cold" if index == 0 else "warm"
            result["vram_delta_bytes"] = (
                after_used - before_used if before_used is not None and after_used is not None else None
            )
            record["runs"].append(result)
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        record.update(status="error", error=str(exc))

    successful = record["runs"]
    record["summary"] = {
        "ttft_seconds": median_spread([x["ttft_seconds"] for x in successful if x.get("ttft_seconds") is not None]),
        "tokens_per_second": median_spread([
            x["tokens_per_second"] for x in successful if x.get("tokens_per_second") is not None
        ]),
        "cold_load_seconds": next(
            (
                x.get("load_seconds")
                for x in successful
                if x.get("phase") == "cold" and x.get("load_seconds") is not None
            ),
            None,
        ),
        "throughput_source": next(
            (x.get("throughput_source") for x in successful if x.get("throughput_source") != "unavailable"),
            "unavailable",
        ),
    }
    return record


def format_table(headers: list[str], rows: list[list[Any]]) -> str:
    string_rows = [[str(value) for value in row] for row in rows]
    widths = [max(len(headers[i]), *(len(row[i]) for row in string_rows)) for i in range(len(headers))]
    lines = [
        "  ".join(headers[i].ljust(widths[i]) for i in range(len(headers))),
        "  ".join("-" * widths[i] for i in range(len(headers))),
    ]
    lines.extend("  ".join(row[i].ljust(widths[i]) for i in range(len(headers))) for row in string_rows)
    return "\n".join(lines)


def display_run_records(records: list[dict[str, Any]]) -> None:
    rows = []
    for item in records:
        summary = item.get("summary", {})
        ttft = summary.get("ttft_seconds", "—")
        if isinstance(ttft, str) and ttft != "—":
            ttft = f"{float(ttft.split(' ± ')[0]) * 1000:.0f}ms ± {float(ttft.split(' ± ')[1]) * 1000:.0f}ms"
        tps = summary.get("tokens_per_second", "—")
        size = human_size(item.get("size_bytes"))
        estimate = human_size(item.get("estimated_memory_bytes"))
        rows.append([
            item["model"],
            size,
            ttft,
            tps,
            estimate,
            str(item.get("context", "—")),
            item.get("status", "—"),
            item.get("error", "")[:45],
        ])
    print(format_table(["MODEL", "SIZE", "TTFT", "tok/s (median ± IQR)", "MEM EST.", "CTX", "STATUS", "NOTE"], rows))


def print_machine(hw: dict[str, Any]) -> None:
    gpu = ", ".join(f"{g['name']} {human_size(g['total_bytes'])}" for g in hw["gpus"]) or "GPU not detected"
    print(f"MACHINE  {gpu} · {human_size(hw.get('ram_bytes'))} RAM · {hw['detector']}")


def save_report(report: dict[str, Any], path: Path) -> None:
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(f"Report saved to {path}")


def command_list(args: argparse.Namespace, backends: Backends) -> int:
    try:
        models = backends.ollama.installed_models()
    except httpx.HTTPError as exc:
        print(f"Could not reach Ollama at {args.ollama_url}: {exc}", file=sys.stderr)
        return 1
    if not models:
        print("No Ollama models found.")
        return 0
    print(
        format_table(
            ["MODEL", "SIZE", "DIGEST"], [[m.name, human_size(m.size_bytes), (m.digest or "—")[:20]] for m in models]
        )
    )
    return 0


def command_run(args: argparse.Namespace, backends: Backends) -> int:
    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt:
        print("Provide --prompt or --prompt-file.", file=sys.stderr)
        return 2

    hw = hardware_info()
    print_machine(hw)
    try:
        selected = resolve_models(args.models, backends)
    except (ValueError, httpx.HTTPError) as exc:
        print(f"Could not resolve models: {exc}", file=sys.stderr)
        return 1

    report: dict[str, Any] = {
        "tool": "model-bench",
        "version": 1,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "context": args.context,
        "runs_per_model": args.runs,
        "temperature": 0,
        "seed": 42,
        "hardware": hw,
        "prompt_file": args.prompt_file,
        "models": [],
    }
    try:
        for model, backend, _ in selected:
            print(f"Benchmarking {model} ...", file=sys.stderr)
            entry = run_one(model, backend, prompt, args.context, args.runs, hw)
            report["models"].append(entry)
    except KeyboardInterrupt:
        print("\nInterrupted; saving completed and partial results.", file=sys.stderr)
    display_run_records(report["models"])
    save_report(report, Path(args.out))
    return 0


def command_fit(args: argparse.Namespace, backends: Backends) -> int:
    hw = hardware_info()
    print_machine(hw)
    try:
        selected = resolve_models(args.models, backends)
    except (ValueError, httpx.HTTPError) as exc:
        print(f"Could not resolve models: {exc}", file=sys.stderr)
        return 1

    gpu_total = sum(g.get("total_bytes", 0) for g in hw["gpus"])
    ram = hw.get("ram_bytes") or 0
    rows = []
    for name, backend, _ in selected:
        try:
            model = backend.metadata(name)
            estimate, method = model_memory_estimate(model, args.context)
            if estimate is None:
                fit = "unknown"
            elif gpu_total and estimate <= gpu_total:
                fit = "GPU estimate: yes"
            elif estimate <= gpu_total + int(ram * 0.6):
                fit = "may fit with RAM/offload"
            else:
                fit = "likely too large"
            rows.append([name, human_size(model.size_bytes), human_size(estimate), fit, method])
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            rows.append([name, "—", "—", "error", str(exc)[:50]])
    print(format_table(["MODEL", "SIZE", "MEM EST.", "FIT", "ESTIMATE BASIS"], rows))
    print("Fit is a heuristic; verify with an actual run on your hardware.")
    return 0


def bradley_terry(names: list[str], votes: list[dict[str, Any]], iterations: int = 1000) -> dict[str, float]:
    """Estimate relative strengths with an MM Bradley–Terry fit."""
    wins = dict.fromkeys(names, 0.0)
    games: dict[tuple[str, str], float] = {}
    for vote in votes:
        a, b, choice = vote["a"], vote["b"], vote["winner"]
        if a not in wins or b not in wins:
            continue
        key = tuple(sorted((a, b)))
        games[key] = games.get(key, 0.0) + 1
        if choice == a:
            wins[a] += 1
        elif choice == b:
            wins[b] += 1
        else:  # A tie counts as half a win for each model.
            wins[a] += 0.5
            wins[b] += 0.5
    strength = dict.fromkeys(names, 1.0)
    for _ in range(iterations):
        updated: dict[str, float] = {}
        for name in names:
            denominator = 0.0
            for (a, b), count in games.items():
                if name == a:
                    denominator += count / (strength[a] + strength[b])
                elif name == b:
                    denominator += count / (strength[a] + strength[b])
            updated[name] = wins[name] / denominator if denominator else 1e-9
        scale = sum(updated.values()) / max(len(updated), 1)
        if scale:
            updated = {name: value / scale for name, value in updated.items()}
        if max((abs(updated[n] - strength[n]) for n in names), default=0) < 1e-10:
            strength = updated
            break
        strength = updated
    return dict(sorted(strength.items(), key=lambda item: item[1], reverse=True))


def load_cases(path: Path) -> list[tuple[str, str]]:
    files = sorted(p for p in path.iterdir() if p.is_file())
    cases = [(p.name, p.read_text(encoding="utf-8").strip()) for p in files]
    return [(name, prompt) for name, prompt in cases if prompt]


def command_compare(args: argparse.Namespace, backends: Backends) -> int:
    try:
        selected = resolve_models(args.models, backends)
    except (ValueError, httpx.HTTPError) as exc:
        print(f"Could not resolve models: {exc}", file=sys.stderr)
        return 1
    if len(selected) < 2:
        print("Compare needs at least two models.", file=sys.stderr)
        return 2

    case_dir = Path(args.cases)
    if not case_dir.is_dir():
        print(f"Cases directory not found: {case_dir}", file=sys.stderr)
        return 2
    cases = load_cases(case_dir)
    if not cases:
        print("No non-empty case files found.", file=sys.stderr)
        return 2

    names = [model for model, _, _ in selected]
    # Generate serially, once per model and case. Human votes do not affect
    # the generated outputs, and outputs are not assigned permanent A/B labels.
    outputs: dict[tuple[str, str], str] = {}
    for case_name, prompt in cases:
        print(f"Generating case {case_name} ...", file=sys.stderr)
        for model, backend, _ in selected:
            try:
                outputs[(case_name, model)] = backend.generate(model, prompt, args.context)["text"]
            except KeyboardInterrupt:
                print("\nInterrupted during generation.", file=sys.stderr)
                return 130
            except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                print(f"{model} failed on {case_name}: {exc}", file=sys.stderr)
                outputs[(case_name, model)] = f"[generation failed: {exc}]"

    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1 :]]
    rng = random.Random(args.seed)
    rng.shuffle(pairs)
    votes: list[dict[str, Any]] = []
    for case_name, _ in cases:
        case_pairs = pairs[:]
        rng.shuffle(case_pairs)
        for first, second in case_pairs:
            a, b = (first, second) if rng.random() < 0.5 else (second, first)
            print(f"\nCase: {case_name}")
            print(f"\nA — {a}\n{outputs[(case_name, a)]}")
            print(f"\nB — {b}\n{outputs[(case_name, b)]}")
            while True:
                choice = input("\nPrefer A, B, tie, or q to stop? ").strip().lower()
                if choice in ("a", "b", "tie", "t", "q"):
                    break
                print("Enter A, B, tie, or q.")
            if choice == "q":
                break
            winner = a if choice == "a" else b if choice == "b" else "tie"
            votes.append({"case": case_name, "a": a, "b": b, "winner": winner})
        if choice == "q":
            break

    ranking = bradley_terry(names, votes)
    print("\nBradley–Terry relative strengths (not absolute quality scores):")
    print(
        format_table(
            ["RANK", "MODEL", "RELATIVE STRENGTH"],
            [[index, name, f"{score:.3f}"] for index, (name, score) in enumerate(ranking.items(), 1)],
        )
    )
    report = {
        "tool": "model-bench",
        "kind": "blind-pairwise-comparison",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "context": args.context,
        "seed": args.seed,
        "models": names,
        "cases": [name for name, _ in cases],
        "votes": votes,
        "bradley_terry": ranking,
        "note": "Relative human preference estimate; not an absolute benchmark.",
    }
    save_report(report, Path(args.out))
    return 0


def command_report(args: argparse.Namespace) -> int:
    source = Path(args.input)
    if not source.exists():
        print(f"Report not found: {source}", file=sys.stderr)
        return 1
    try:
        report = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read report: {exc}", file=sys.stderr)
        return 1
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Report written to {args.out}")
    elif args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif "models" in report and report["models"] and isinstance(report["models"][0], dict):
        display_run_records(report["models"])
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="model-bench", description="Measure local model fit, latency, throughput, and preference."
    )
    parser.add_argument("-o", "--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("-O", "--openai-url", default=DEFAULT_OPENAI_URL)
    parser.add_argument("-t", "--timeout", type=float, default=300.0)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List installed Ollama models.")

    run = sub.add_parser("run", help="Run prompt benchmarks sequentially.")
    run.add_argument("-m", "--models", required=True, help="ollama:*, or comma-separated names.")
    run.add_argument("-p", "--prompt-file")
    run.add_argument("-P", "--prompt")
    run.add_argument("-r", "--runs", type=int, default=3)
    run.add_argument("-c", "--context", type=parse_size, default=8192)
    run.add_argument("-u", "--out", default=str(DEFAULT_REPORT))

    fit = sub.add_parser("fit", help="Estimate model memory fit.")
    fit.add_argument("-M", "--models", required=True)
    fit.add_argument("-C", "--context", type=parse_size, default=8192)

    compare = sub.add_parser("compare", help="Blind pairwise human comparison.")
    compare.add_argument("-d", "--models", required=True)
    compare.add_argument("-a", "--cases", required=True, help="Directory of prompt files.")
    compare.add_argument("-n", "--context", type=parse_size, default=8192)
    compare.add_argument("-s", "--seed", type=int, default=42)
    compare.add_argument("-U", "--out", default=str(DEFAULT_REPORT))

    report = sub.add_parser("report", help="Display or convert a saved JSON report.")
    report.add_argument("-i", "--input", default=str(DEFAULT_REPORT))
    report.add_argument("-j", "--json", action="store_true")
    report.add_argument("-T", "--out")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "runs", 1) < 1:
        parser.error("--runs must be at least 1")
    try:
        backends = Backends(args)
        if args.command == "list":
            return command_list(args, backends)
        if args.command == "run":
            return command_run(args, backends)
        if args.command == "fit":
            return command_fit(args, backends)
        if args.command == "compare":
            return command_compare(args, backends)
        if args.command == "report":
            return command_report(args)
        parser.error("Unknown command")
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except (OSError, ValueError, httpx.HTTPError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
