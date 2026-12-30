#!/data/data/com.termux/files/usr/bin/env python
"""
Detect (and optionally fix) typos in file and directory names
recursively.

"""

from __future__ import annotations
import argparse
from collections import Counter, deque
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import sys
import time


WORD_RE = re.compile(r"[A-Za-z]+")
BATCH = 128
DEFAULT_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    ".tox",
    "__pycache__",
    "node_modules",
    "venv",
    "env",
    "build",
    "dist",
}


# ---------------------------------------------------------------- backends


class PySpellBackend:
    """pyspellchecker: pure Python, word-frequency based."""

    name = "pyspellchecker"

    def __init__(self, custom_words, lang):

        from spellchecker import SpellChecker

        self._spell = SpellChecker()
        self._spell.word_frequency.load_words(custom_words)

    def unknown(self, word):
        return bool(self._spell.unknown([word]))

    def suggest(self, word):
        return self._spell.correction(word)


class HunspellBackend:
    """Hunspell via cyhunspell or the hunspell binding; needs .dic/.aff files."""

    name = "hunspell"

    def __init__(self, custom_words, lang):
        from cyhunspell import Hunspell
        from hunspell import HunSpell

        dic, aff = self._find_dictionary(lang)
        try:
            self._h = Hunspell(lang, hunspell_data_dir=str(Path(dic).parent))
            self._check, self._suggest = self._h.spell, self._h.suggest
        except ImportError:
            try:
                pass
            except ImportError as exc:
                msg = "hunspell backend needs 'cyhunspell' or 'hunspell' (pip install cyhunspell)"
                raise ImportError(msg) from exc
            self._h = HunSpell(dic, aff)
            self._check, self._suggest = self._h.spell, self._h.suggest

    @staticmethod
    def _find_dictionary(lang):
        prefix = os.environ.get("PREFIX", "")
        search = [
            os.environ.get("HUNSPELL_DICT_DIR", ""),
            f"{prefix}/share/hunspell",
            "/usr/share/hunspell",
            "/usr/share/myspell",
        ]
        for directory in filter(None, search):
            dic = Path(directory, f"{lang}.dic")
            aff = Path(directory, f"{lang}.aff")
            if dic.is_file() and aff.is_file():
                return str(dic), str(aff)
        msg = f"no Hunspell dictionary '{lang}' found; set HUNSPELL_DICT_DIR or install a hunspell dictionary package"
        raise FileNotFoundError(msg)

    def unknown(self, word):
        return not self._check(word)

    def suggest(self, word):
        for candidate in self._suggest(word):
            if candidate.isalpha():  # skip multi-word suggestions
                return candidate.lower()
        return None


class SymSpellBackend:
    """symspellpy: pure Python, very fast edit-distance lookup."""

    name = "symspellpy"

    def __init__(self, custom_words, lang):

        import importlib.resources

        from symspellpy import SymSpell, Verbosity

        self._verbosity = Verbosity.TOP
        self._sym = SymSpell(max_dictionary_edit_distance=2, prefix_length=7)
        dict_file = importlib.resources.files("symspellpy").joinpath("frequency_dictionary_en_82_765.txt")
        self._sym.load_dictionary(str(dict_file), term_index=0, count_index=1)
        for word in custom_words:
            self._sym.create_dictionary_entry(word.lower(), 1)

    def unknown(self, word):
        return not self._sym.lookup(word, self._verbosity, max_edit_distance=0)

    def suggest(self, word):
        results = self._sym.lookup(word, self._verbosity, max_edit_distance=2)
        return results[0].term if results else None


BACKENDS = {
    PySpellBackend.name: PySpellBackend,
    HunspellBackend.name: HunspellBackend,
    SymSpellBackend.name: SymSpellBackend,
}


def make_backend(name, custom_words, lang):
    return BACKENDS[name](custom_words, lang)


# ------------------------------------------------------------- per-worker state

_backend = None
_custom = frozenset()


def _init_worker(name, custom_words, lang):
    """Build the backend once per worker instead of once per file."""
    global _backend, _custom
    _backend = make_backend(name, custom_words, lang)
    _custom = frozenset(w.lower() for w in custom_words)


def _match_case(original, fixed):
    """Preserve the casing pattern of the original token."""
    if original.isupper():
        return fixed.upper()
    if original[0].isupper():
        return fixed.capitalize()
    return fixed


def analyze(entry):
    """Return (path, [(bad_token, suggestion), ...], new_name_or_None)."""
    path_str, is_dir = entry
    path = Path(path_str)
    stem = path.name if is_dir else path.stem

    pieces, issues, last = [], [], 0
    for match in WORD_RE.finditer(stem):
        token = match.group()
        lower = token.lower()
        if len(token) < 3 or lower in _custom:
            continue
        if not _backend.unknown(lower):
            continue
        fix = _backend.suggest(lower)
        if not fix or fix == lower:
            continue
        pieces.append(stem[last : match.start()])
        pieces.append(_match_case(token, fix))
        last = match.end()
        issues.append((token, fix))

    if not issues:
        return path_str, [], None

    pieces.append(stem[last:])
    new_stem = "".join(pieces)
    new_name = new_stem if is_dir else new_stem + path.suffix
    return path_str, issues, new_name


def analyze_batch(batch):
    return [analyze(entry) for entry in batch]


# ---------------------------------------------------------- progress / walking


@dataclass
class Stats:
    dirs: int = 0
    files: int = 0
    symlinks: int = 0
    skipped_dirs: int = 0
    skipped_names: Counter = field(default_factory=Counter)


class Progress:
    """Tracks counters and renders the live status line."""

    def __init__(self, root, verbose):
        self.root = root
        self.verbose = verbose
        self.stats = Stats()
        self.checked = 0
        self.total = 0
        self.hits = []
        self.current = "-"
        self.discovering = True
        self.start = time.monotonic()
        self.tty = sys.stderr.isatty()
        self._last_draw = 0.0

    def rel(self, path_str):
        try:
            return str(Path(path_str).relative_to(self.root))
        except ValueError:
            return path_str

    def log(self, message):
        if self.tty:
            sys.stderr.write("\r\x1b[K")
        sys.stderr.write(message + "\n")
        self.status(force=True)

    def status(self, force=False):
        if not self.tty:
            return
        now = time.monotonic()
        if not force and now - self._last_draw < 0.1:
            return
        self._last_draw = now
        s = self.stats
        elapsed = now - self.start
        rate = self.checked / elapsed if elapsed > 0 else 0.0
        eta = ""
        if not self.discovering and rate > 0:
            eta = f" eta {(self.total - self.checked) / rate:,.0f}s"
        width = shutil.get_terminal_size((100, 20)).columns - 1
        text = (
            f"[{elapsed:6.1f}s] dirs {s.dirs} files {s.files} | "
            f"checked {self.checked}/{self.total} | typos {len(self.hits)} | "
            f"{rate:,.0f}/s{eta} | skip links {s.symlinks} dirs {s.skipped_dirs} | "
            f"now: {self.current}"
        )
        if len(text) > width:
            text = text[: width - 3] + "..."
        sys.stderr.write("\r\x1b[K" + text)
        sys.stderr.flush()

    def finish(self):
        if self.tty:
            sys.stderr.write("\r\x1b[K")
            sys.stderr.flush()


def iter_entries(directory, prog, no_dirs, skip_dirs):
    """Yield (path_str, is_dir) recursively, counting and logging skips."""
    for child in directory.iterdir():
        if child.is_symlink():
            prog.stats.symlinks += 1
            if prog.verbose:
                prog.log(f"skip symlink: {prog.rel(str(child))}")
            continue
        if child.is_dir():
            if child.name.startswith(".") or child.name in skip_dirs:
                prog.stats.skipped_dirs += 1
                prog.stats.skipped_names[child.name] += 1
                if prog.verbose:
                    prog.log(f"skip dir: {prog.rel(str(child))}")
                continue
            prog.stats.dirs += 1
            if not no_dirs:
                yield str(child), True
            yield from iter_entries(child, prog, no_dirs, skip_dirs)
        else:
            prog.stats.files += 1
            yield str(child), False


def make_pool(workers, name, custom_words, lang, main_backend):
    """Prefer processes; fall back to threads where semaphores are unavailable."""
    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait

    try:
        pool = ProcessPoolExecutor(
            max_workers=workers,
            initializer=_init_worker,
            initargs=(name, custom_words, lang),
        )
        pool.submit(len, []).result()  # probe that the pool actually works
        return pool, "processes"
    except (OSError, NotImplementedError, PermissionError):
        global _backend
        _backend = main_backend
        return ThreadPoolExecutor(max_workers=workers), "threads"


# ------------------------------------------------------------------- main


def main():
    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait

    parser = argparse.ArgumentParser(
        description="Detect typos in filenames recursively and optionally fix them.",
        epilog=(
            "examples:\n"
            "  %(prog)s                              report typos under the current directory\n"
            "  %(prog)s --fix                        rename files and directories to fix typos\n"
            "  %(prog)s -b hunspell --lang en_GB     use Hunspell with British English\n"
            "  %(prog)s -b symspellpy -j 4           use symspellpy with 4 workers\n"
            "  %(prog)s ~/src --no-dirs -v           verbose, files only\n"
            "  %(prog)s --words kubectl,tmux         treat project-specific terms as valid\n\n"
            "backends: pyspellchecker (default, pure Python), hunspell (native dictionaries),\n"
            "          symspellpy (pure Python, fastest lookup).\n"
            "symlinks are never followed or renamed.\n"
            "exit status: 0 if no typos were found (or all were fixed), 1 otherwise, 2 on setup error."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "root", nargs="?", default=".", type=Path, help="directory to scan (default: current directory)"
    )
    parser.add_argument(
        "-b",
        "--backend",
        choices=sorted(BACKENDS),
        default="pyspellchecker",
        help="spell-checking engine (default: pyspellchecker)",
    )
    parser.add_argument("--lang", default="en_US", help="dictionary language, used by hunspell (default: en_US)")
    parser.add_argument("--fix", action="store_true", help="rename files with suggested corrections")
    parser.add_argument("--no-dirs", action="store_true", help="ignore directory names")
    parser.add_argument("-j", "--workers", type=int, default=None, help="parallel workers (default: CPU count)")
    parser.add_argument("--words", default="", help="comma-separated words to treat as valid")
    parser.add_argument(
        "--skip-dir", action="append", default=[], metavar="NAME", help="additional directory name to skip (repeatable)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log skips and typos as they are found")
    args = parser.parse_args()

    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root}")

    custom_words = [w.strip() for w in args.words.split(",") if w.strip()]
    skip_dirs = DEFAULT_SKIP_DIRS | set(args.skip_dir)

    try:
        main_backend = make_backend(args.backend, custom_words, args.lang)
    except (ImportError, FileNotFoundError) as exc:
        print(f"error: backend '{args.backend}' unavailable: {exc}", file=sys.stderr)
        return 2

    prog = Progress(root, args.verbose)
    pool, mode = make_pool(args.workers, args.backend, custom_words, args.lang, main_backend)
    max_pending = (args.workers or 4) * 4

    pending = set()
    order = deque()  # (future, first path in batch), oldest first

    def collect(timeout):
        if not pending:
            return
        done, _ = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
        for fut in done:
            pending.discard(fut)
            for path_str, issues, new_name in fut.result():
                prog.checked += 1
                if issues:
                    prog.hits.append((path_str, issues, new_name))
                    if args.verbose:
                        details = ", ".join(f"{b} -> {g}" for b, g in issues)
                        prog.log(f"typo: {prog.rel(path_str)} [{details}]")
        while order and order[0][0] not in pending:
            order.popleft()
        prog.current = prog.rel(order[0][1]) if order else "-"
        prog.status()

    def submit(batch):
        fut = pool.submit(analyze_batch, batch)
        pending.add(fut)
        order.append((fut, batch[0][0]))
        prog.total += len(batch)

    if args.verbose:
        prog.log(f"scanning {root} with backend {args.backend} ({mode})")

    batch = []
    for entry in iter_entries(root, prog, args.no_dirs, skip_dirs):
        batch.append(entry)
        if len(batch) == BATCH:
            submit(batch)
            batch = []
            while len(pending) >= max_pending:  # backpressure keeps memory bounded
                collect(0.2)
            collect(0)
        prog.status()
    if batch:
        submit(batch)

    prog.discovering = False
    while pending:
        collect(0.1)
    prog.status(force=True)
    prog.finish()
    pool.shutdown()

    elapsed = time.monotonic() - prog.start
    s = prog.stats
    rate = prog.checked / elapsed if elapsed > 0 else 0.0
    print(
        f"Backend {args.backend} ({mode}). Scanned {s.dirs} dirs and {s.files} files in {elapsed:.2f}s ({rate:,.0f}/s)."
    )
    print(f"Skipped {s.symlinks} symlink(s) and {s.skipped_dirs} directorie(s)", end="")
    if s.skipped_names:
        top = ", ".join(f"{n} x{c}" for n, c in s.skipped_names.most_common(5))
        print(f" [{top}]")
    else:
        print()

    hits = sorted(prog.hits)
    if not hits:
        print("No filename typos found.")
        return 0

    for path_str, issues, new_name in hits:
        details = ", ".join(f"{bad} -> {good}" for bad, good in issues)
        print(f"{prog.rel(path_str)}  [{details}]  => {new_name}")
    print(f"\n{len(hits)} name(s) with possible typos.")

    if not args.fix:
        print("Run with --fix to apply the suggested renames.")
        return 1

    # Deepest paths first, so a parent rename never invalidates a child path.
    fixed = skipped = 0
    for path_str, _, new_name in sorted(hits, key=lambda h: Path(h[0]).parts, reverse=True):
        source = Path(path_str)
        target = source.with_name(new_name)
        if target.exists():
            print(f"skip (target exists): {prog.rel(path_str)}", file=sys.stderr)
            skipped += 1
            continue
        source.rename(target)
        fixed += 1

    print(f"Renamed {fixed}, skipped {skipped}.")
    return 0 if skipped == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
