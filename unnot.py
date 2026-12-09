#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import NotRequired, TypedDict

import libcst as cst
from dh import SKIP_DIRS
from loguru import logger
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

if sys.version_info >= (3, 12):
    from typing import override
else:
    from typing_extensions import override

DEFAULT_JOBS: int = min(4, os.cpu_count() or 1)
CACHE_VERSION: int = 1
DEFAULT_CACHE_PATH: str = "/data/data/com.termux/files/home/.cache/strip_annot/.cache.json"


@dataclass(slots=True)
class FileResult:
    """Structured result emitted per processed Python file."""

    file: str
    status: str
    stripped: int = 0
    error: str = ""
    src_sha256: str = ""
    out_sha256: str = ""


class StripCache:
    """Thread-safe JSON cache supporting Ctrl+C save and resume."""

    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path
        self._lock = threading.Lock()
        self.entries: dict[str, dict[str, object]] = {}
        self._load()

    def _load(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == CACHE_VERSION:
                raw_entries = data.get("entries")
                if isinstance(raw_entries, dict):
                    self.entries = raw_entries
        except Exception as exc:
            logger.warning(f"Ignoring unreadable cache {self.cache_path}: {exc}")
            self.entries = {}

    def get_if_valid(self, file_key: str, src_sha256: str) -> FileResult | None:
        with self._lock:
            rec = self.entries.get(file_key)
            if not isinstance(rec, dict):
                return None
            if rec.get("src_sha256") != src_sha256:
                return None
            cached_res = rec.get("result")
            if not isinstance(cached_res, dict):
                return None
            return FileResult(
                file=str(cached_res.get("file", file_key)),
                status=str(cached_res.get("status", "cached")),
                stripped=int(cached_res.get("stripped", 0)),
                error=str(cached_res.get("error", "")),
                src_sha256=str(cached_res.get("src_sha256", src_sha256)),
                out_sha256=str(cached_res.get("out_sha256", "")),
            )

    def put(self, file_key: str, src_sha256: str, result: FileResult) -> None:
        with self._lock:
            self.entries[file_key] = {
                "src_sha256": src_sha256,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "result": asdict(result),
            }

    def save(self) -> None:
        with self._lock:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": CACHE_VERSION,
                "saved_at": datetime.now(timezone.utc).isoformat(),
                "entries": self.entries,
            }
            tmp_path = self.cache_path.with_suffix(f"{self.cache_path.suffix}.tmp")
            tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp_path, self.cache_path)


class AnnotationStripper(cst.CSTTransformer):
    """Strips function parameter/return annotations and variable type annotations."""

    def __init__(self) -> None:
        super().__init__()
        self.stripped_count: int = 0

    @override
    def leave_Param(self, original_node: cst.Param, updated_node: cst.Param) -> cst.Param:
        if updated_node.annotation is not None:
            self.stripped_count += 1
            return updated_node.with_changes(annotation=None)
        return updated_node

    @override
    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        if updated_node.returns is not None:
            self.stripped_count += 1
            return updated_node.with_changes(returns=None)
        return updated_node

    @override
    def leave_AnnAssign(
        self, original_node: cst.AnnAssign, updated_node: cst.AnnAssign
    ) -> cst.BaseSmallStatement | cst.RemovalSentinel:
        # `x: int = 1` -> `x = 1`
        # `x: int` (no value) -> remove statement to keep valid Python
        if updated_node.value is not None:
            self.stripped_count += 1
            return cst.Assign(
                targets=[cst.AssignTarget(target=updated_node.target)],
                value=updated_node.value,
                semicolon=updated_node.semicolon,
            )
        self.stripped_count += 1
        return cst.RemovalSentinel.REMOVE


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _detect_encoding(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    return "utf-8"


def _strip_source(source: str) -> tuple[str, int]:
    tree = cst.parse_module(source)
    stripper = AnnotationStripper()
    new_tree = tree.visit(stripper)
    return new_tree.code, stripper.stripped_count


def _process_single_file(
    path_str: str,
    dry_run: bool,
    cached_src_sha: str | None,
) -> tuple[str, str, FileResult]:
    """Worker function for ProcessPoolExecutor. Returns (file_key, src_sha256, result)."""
    path = Path(path_str)
    file_key = str(path.resolve())

    try:
        raw = path.read_bytes()
    except OSError as exc:
        return (
            file_key,
            "",
            FileResult(file=file_key, status="read-error", error=str(exc)),
        )

    src_sha = _sha256_bytes(raw)
    if cached_src_sha is not None and cached_src_sha == src_sha:
        return (
            file_key,
            src_sha,
            FileResult(
                file=file_key,
                status="unchanged-cached",
                stripped=0,
                src_sha256=src_sha,
                out_sha256=src_sha,
            ),
        )

    encoding = _detect_encoding(raw)
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError as exc:
        return (
            file_key,
            src_sha,
            FileResult(file=file_key, status="encoding-error", error=str(exc), src_sha256=src_sha),
        )

    try:
        new_text, stripped_count = _strip_source(text)
    except cst.ParserSyntaxError as exc:
        return (
            file_key,
            src_sha,
            FileResult(file=file_key, status="parse-error", error=str(exc), src_sha256=src_sha),
        )
    except Exception as exc:
        return (
            file_key,
            src_sha,
            FileResult(file=file_key, status="strip-error", error=str(exc), src_sha256=src_sha),
        )

    out_bytes = new_text.encode(encoding)
    out_sha = _sha256_bytes(out_bytes)

    if stripped_count == 0 or out_bytes == raw:
        return (
            file_key,
            src_sha,
            FileResult(
                file=file_key,
                status="unchanged",
                stripped=0,
                src_sha256=src_sha,
                out_sha256=out_sha,
            ),
        )

    if not dry_run:
        try:
            tmp_file = path.with_name(f".{path.name}.tmp.{os.getpid()}")
            tmp_file.write_bytes(out_bytes)
            os.replace(tmp_file, path)
        except OSError as exc:
            return (
                file_key,
                src_sha,
                FileResult(
                    file=file_key,
                    status="write-error",
                    error=str(exc),
                    stripped=stripped_count,
                    src_sha256=src_sha,
                    out_sha256=out_sha,
                ),
            )

    return (
        file_key,
        src_sha,
        FileResult(
            file=file_key,
            status="dry-run" if dry_run else "stripped",
            stripped=stripped_count,
            src_sha256=src_sha,
            out_sha256=out_sha,
        ),
    )


def _iter_python_files(targets: list[Path], skip_dirs: set[str]) -> list[str]:
    files: list[str] = []
    seen: set[str] = set()

    for target in targets:
        if not target.exists():
            logger.warning(f"Target does not exist: {target}")
            continue
        if target.is_file():
            if target.suffix == ".py":
                resolved = str(target.resolve())
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(resolved)
            continue

        for root, dirs, filenames in os.walk(target, followlinks=False):
            dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
            for name in filenames:
                if name.endswith(".py"):
                    full = str(Path(root, name).resolve())
                    if full not in seen:
                        seen.add(full)
                        files.append(full)

    files.sort()
    return files


def _create_progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Strip Python type annotations fast with cache & resume.")
    parser.add_argument("paths", nargs="+", type=Path, help="Files or directories to process")
    parser.add_argument("-j", "--jobs", type=int, default=DEFAULT_JOBS, help="Worker processes")
    parser.add_argument("--cache", type=Path, default=Path(DEFAULT_CACHE_PATH), help="Cache file path")
    parser.add_argument("--no-cache", action="store_true", help="Disable reading/writing cache")
    parser.add_argument("--dry-run", action="store_true", help="Do not write changes to disk")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")
    args = parser.parse_args()

    skip_dirs: set[str] = set(SKIP_DIRS) if isinstance(SKIP_DIRS, (set, frozenset, list, tuple)) else set()
    files = _iter_python_files(args.paths, skip_dirs)
    if not files:
        logger.info("No Python files found.")
        return 0

    cache = None if args.no_cache else StripCache(args.cache)
    stop_event = threading.Event()
    interrupted = False

    def _handle_sigint(signum: int, frame: object) -> None:
        nonlocal interrupted
        interrupted = True
        stop_event.set()
        logger.warning("Interrupt received (Ctrl+C). Saving cache and stopping...")

    prev_sigint = signal.signal(signal.SIGINT, _handle_sigint)

    t0 = time.perf_counter()
    results: list[FileResult] = []
    total_stripped = 0
    modified_files = 0
    cached_hits = 0

    try:
        with _create_progress() as progress:
            task_id = progress.add_task("Stripping annotations", total=len(files))

            if args.jobs <= 1 or len(files) == 1:
                for fpath in files:
                    if stop_event.is_set():
                        break
                    cached_sha = None
                    if cache is not None:
                        rec = cache.entries.get(fpath)
                        if isinstance(rec, dict) and isinstance(rec.get("src_sha256"), str):
                            cached_sha = rec["src_sha256"]

                    fkey, src_sha, res = _process_single_file(fpath, args.dry_run, cached_sha)
                    if res.status == "unchanged-cached":
                        cached_hits += 1
                    elif res.stripped > 0 and not args.dry_run:
                        modified_files += 1
                        total_stripped += res.stripped
                    elif res.stripped > 0:
                        total_stripped += res.stripped

                    if (
                        cache is not None
                        and not args.dry_run
                        and src_sha
                        and res.status
                        not in {
                            "read-error",
                            "encoding-error",
                            "parse-error",
                            "strip-error",
                            "write-error",
                        }
                    ):
                        cache.put(fkey, src_sha, res)

                    results.append(res)
                    progress.advance(task_id)
            else:
                with ProcessPoolExecutor(max_workers=args.jobs) as pool:
                    futures = {}
                    for fpath in files:
                        cached_sha = None
                        if cache is not None:
                            rec = cache.entries.get(fpath)
                            if isinstance(rec, dict) and isinstance(rec.get("src_sha256"), str):
                                cached_sha = rec["src_sha256"]
                        fut = pool.submit(_process_single_file, fpath, args.dry_run, cached_sha)
                        futures[fut] = fpath

                    for fut in as_completed(futures):
                        if stop_event.is_set():
                            pool.shutdown(wait=False, cancel_futures=True)
                            break
                        try:
                            fkey, src_sha, res = fut.result()
                        except Exception as exc:
                            fpath = futures[fut]
                            res = FileResult(file=fpath, status="worker-error", error=str(exc))
                            results.append(res)
                            progress.advance(task_id)
                            continue

                        if res.status == "unchanged-cached":
                            cached_hits += 1
                        elif res.stripped > 0 and not args.dry_run:
                            modified_files += 1
                            total_stripped += res.stripped
                        elif res.stripped > 0:
                            total_stripped += res.stripped

                        if (
                            cache is not None
                            and not args.dry_run
                            and src_sha
                            and res.status
                            not in {
                                "read-error",
                                "encoding-error",
                                "parse-error",
                                "strip-error",
                                "write-error",
                            }
                        ):
                            cache.put(fkey, src_sha, res)

                        results.append(res)
                        progress.advance(task_id)
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        if cache is not None and not args.dry_run:
            try:
                cache.save()
                logger.info(f"Cache saved to {cache.cache_path} ({len(cache.entries)} entries).")
            except Exception as exc:
                logger.error(f"Failed to save cache: {exc}")

    elapsed = time.perf_counter() - t0
    if args.as_json:
        print(
            json.dumps(
                {
                    "interrupted": interrupted,
                    "elapsed_sec": round(elapsed, 3),
                    "files_scanned": len(files),
                    "files_processed": len(results),
                    "files_modified": modified_files,
                    "cached_hits": cached_hits,
                    "annotations_stripped": total_stripped,
                    "results": [asdict(r) for r in results],
                },
                indent=2,
            )
        )
    else:
        logger.info(
            f"Done in {elapsed:.2f}s | processed={len(results)}/{len(files)} | "
            f"modified={modified_files} | cached={cached_hits} | stripped={total_stripped} | "
            f"interrupted={interrupted}"
        )

    return 130 if interrupted else 0


if __name__ == "__main__":
    sys.exit(main())
