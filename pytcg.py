#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: pytcg.py, a Termux CLI that saves the
termux-clipboard-get contents to a chosen file, prepending an
extension-appropriate shebang, optionally verifying syntax (ast for Python,
tree-sitter otherwise), optionally archiving the previous version, and
always saving atomically.

PURPOSE & SCOPE
- Clipboard-to-file saver for Termux/Android (Python 3.11+); needs the
  termux-clipboard-get helper; tree-sitter packages only for -v on
  non-Python files.

FUNCTIONAL REQUIREMENTS
- CLI: description "Save clipboard contents to a file."; positional
  'filename' help "Destination filename"; '-a/--archive' store_true help
  "Archive existing file before overwriting"; '-v/--verify' store_true
  help "Verify syntax before saving".
- Pipeline order (strict): read clipboard -> drop its first line if it
  starts with '#!' -> prepend the SHEBANGS entry for the destination
  extension (lowercased suffix) plus "\n" when one exists -> verify (only
  with -v, before touching the destination) -> handle an existing
  destination -> save atomically.
- Existing destination: not a regular file -> exit "Error: Destination is
  not a regular file: {path}"; prompt input "{path} already exists.
  Overwrite it? [y/N]: " - y/yes proceeds, anything else prints
  "Cancelled. Existing file preserved." and returns, EOF/^C prints
  "\nCancelled." and returns; with -a the old file is shutil.copy2'd to
  the archive path and "Archived: {destination}" printed; -a without an
  existing destination prints "Archive skipped: destination does not
  exist.".
- Success: print "Saved: {path}" then "Size: {n:,} bytes" (UTF-8 byte
  length of the final content).

PUBLIC INTERFACE
- PREFIX = Path(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"));
  HOME = Path.home(); ARCHIVE_DIR = HOME / "isaac" / "may" / "scripts".
- SHEBANGS: ".py" -> "#!/data/data/com.termux/files/usr/bin/env python";
  ".sh" -> "#!" + PREFIX/"bin"/"bash"; ".zsh" -> "#!" + PREFIX/"bin"/
  "zsh"; ".rs" -> "#!" + HOME/".cargo"/"bin"/"rust-script".
- LANGUAGES (extension -> tree-sitter name): .sh/.zsh bash, .rs rust,
  .js/.jsx javascript, .ts typescript, .tsx tsx, .json json, .toml toml,
  .yaml/.yml yaml, .go go, .c/.h c, .cpp/.cc cpp, .java java, .rb ruby,
  .lua lua, .html html, .css css.
- get_clipboard(): lazily import subprocess; run ["termux-clipboard-get"]
  (capture_output, text, check=True); FileNotFoundError -> exit "Error:
  termux-clipboard-get not found. Install Termux:API."; CalledProcessError
  -> exit "Clipboard error: {stderr}"; return stdout.
- remove_shebang(content): drop the first line when it starts with "#!".
- verify_python(content): ast.parse; SyntaxError -> exit "Python syntax
  error at line {lineno}, column {offset}: {msg}".
- verify_treesitter(content, extension): LANGUAGES lookup (missing ->
  exit "Error: No Tree-sitter language configured for {extension or
  'this file'}."); parser via tspack.get_parser(language), falling back to
  the module-level get_parser on ImportError/LookupError; ImportError ->
  exit "Tree-sitter is not installed.\nInstall it using:\npip install
  tspack (or tree-sitter-language-pack)"; other Exception -> exit
  "Tree-sitter error: {exc}"; parse content.encode("utf-8"); when
  root.has_error, DFS for the first is_error/is_missing node and exit
  "{Missing syntax element if is_missing else Syntax error} at line
  {row+1}, column {col+1}: {node.type}", or exit "Syntax error detected by
  Tree-sitter." if none found; success prints "Syntax verified
  ({language}).".
- verify_content(content, extension): ".py" -> verify_python then print
  "Python syntax verified."; else verify_treesitter.
- archive_name(path): mkdir ARCHIVE_DIR (parents, exist_ok); return
  ARCHIVE_DIR / "{name}.{%Y%m%d_%H%M%S_%f}" (datetime.now()), appending
  ".{n}" (n from 1) while the destination exists.
- save_atomically(path, content): lazily import tempfile; mkdir parents;
  NamedTemporaryFile(mode "w", encoding "utf-8", newline "", dir
  path.parent, prefix ".{name}.", suffix ".tmp", delete=False); write,
  flush, os.fsync; chmod 0o755 when content starts with "#!"; os.replace
  onto path; finally unlink the temp if it still exists.
- main(): parser + pipeline, returns None; guard raises SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Imports: argparse, ast, contextlib, datetime, os, pathlib, shutil, sys;
  tree-sitter surface: import tspack and get_parser from
  tree_sitter_languages, preceded by an identical get_parser import from
  tree_sitter_language_pack whose binding the later import shadows (keep
  both import lines in that order).
- Nothing is written unless verification passed and the user consented.

EDGE CASES & ERROR HANDLING
- Destination exists but is not a regular file: hard exit, no writes;
  cancelled prompts leave the destination untouched.
- OSError from save_atomically: exit "Error saving file: {exc}".
- Extension without a SHEBANGS entry: saved with no shebang; unknown
  extension with -v: exit via the LANGUAGES lookup error.

NON-FUNCTIONAL
- Atomic saves (same-dir temp + fsync + os.replace); executable bit only
  for shebang'd content; archives preserve metadata (copy2) with
  timestamped collision-safe names.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

from __future__ import annotations
import argparse
import ast
import contextlib
from datetime import datetime
import os
from pathlib import Path
import shutil
import sys

from tree_sitter_language_pack import get_parser
from tree_sitter_languages import get_parser
import tspack


PREFIX = Path(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"))
HOME = Path.home()
ARCHIVE_DIR = HOME / "isaac" / "may" / "scripts"

SHEBANGS = {
    ".py": "#!/data/data/com.termux/files/usr/bin/env python",
    ".sh": f"#!{PREFIX}/bin/bash",
    ".zsh": f"#!{PREFIX}/bin/zsh",
    ".rs": f"#!{HOME}/.cargo/bin/rust-script",
}

# Extension -> Tree-sitter language name
LANGUAGES = {
    ".sh": "bash",
    ".zsh": "bash",
    ".rs": "rust",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".json": "json",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".go": "go",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".java": "java",
    ".rb": "ruby",
    ".lua": "lua",
    ".html": "html",
    ".css": "css",
}


def get_clipboard():
    import subprocess

    try:
        result = subprocess.run(["termux-clipboard-get"], capture_output=True, text=True, check=True)
        return result.stdout
    except FileNotFoundError:
        sys.exit("Error: termux-clipboard-get not found. Install Termux:API.")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Clipboard error: {exc.stderr}")


def remove_shebang(content):
    lines = content.splitlines(keepends=True)

    if lines and lines[0].startswith("#!"):
        lines.pop(0)

    return "".join(lines)


def verify_python(content):
    try:
        ast.parse(content)
    except SyntaxError as exc:
        sys.exit(f"Python syntax error at line {exc.lineno}, column {exc.offset}: {exc.msg}")


def verify_treesitter(content, extension):
    language = LANGUAGES.get(extension)

    if not language:
        sys.exit(f"Error: No Tree-sitter language configured for {extension or 'this file'}.")

    try:
        try:
            parser = tspack.get_parser(language)
        except (ImportError, LookupError):
            with contextlib.suppress(ImportError):
                pass

            parser = get_parser(language)
        tree = parser.parse(content.encode("utf-8"))

    except ImportError:
        sys.exit("Tree-sitter is not installed.\nInstall it using:\npip install tspack (or tree-sitter-language-pack)")
    except Exception as exc:
        sys.exit(f"Tree-sitter error: {exc}")

    root = tree.root_node

    if root.has_error:

        def find_error(node):
            if node.is_error or node.is_missing:
                return node

            for child in node.children:
                found = find_error(child)
                if found:
                    return found

            return None

        error = find_error(root)

        if error:
            row, column = error.start_point
            kind = "Missing syntax element" if error.is_missing else "Syntax error"

            sys.exit(f"{kind} at line {row + 1}, column {column + 1}: {error.type}")

        sys.exit("Syntax error detected by Tree-sitter.")

    print(f"Syntax verified ({language}).")


def verify_content(content, extension):
    if extension == ".py":
        verify_python(content)
        print("Python syntax verified.")
    else:
        verify_treesitter(content, extension)


def archive_name(path):
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    destination = ARCHIVE_DIR / f"{path.name}.{timestamp}"

    counter = 1
    while destination.exists():
        destination = ARCHIVE_DIR / f"{path.name}.{timestamp}.{counter}"
        counter += 1

    return destination


def save_atomically(path, content):
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)

    temp_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temp:
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
            temp_path = Path(temp.name)

        # Make scripts executable when they have a shebang.
        if content.startswith("#!"):
            temp_path.chmod(0o755)

        os.replace(temp_path, path)

    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()


def main():
    parser = argparse.ArgumentParser(description="Save clipboard contents to a file.")

    parser.add_argument("filename", help="Destination filename")

    parser.add_argument("-a", "--archive", action="store_true", help="Archive existing file before overwriting")

    parser.add_argument("-v", "--verify", action="store_true", help="Verify syntax before saving")

    args = parser.parse_args()

    path = Path(args.filename).expanduser()
    extension = path.suffix.lower()

    # Get clipboard content and remove its original shebang.
    content = get_clipboard()
    content = remove_shebang(content)

    # Add a new shebang based on destination extension.
    shebang = SHEBANGS.get(extension)

    if shebang:
        content = shebang + "\n" + content

    # Verify before touching the destination.
    if args.verify:
        verify_content(content, extension)

    # Ask before overwriting.
    if path.exists():
        if not path.is_file():
            sys.exit(f"Error: Destination is not a regular file: {path}")

        try:
            answer = input(f"{path} already exists. Overwrite it? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.")
            return

        if answer not in ("y", "yes"):
            print("Cancelled. Existing file preserved.")
            return

        # Archive existing file if requested.
        if args.archive:
            destination = archive_name(path)
            shutil.copy2(path, destination)
            print(f"Archived: {destination}")

    elif args.archive:
        print("Archive skipped: destination does not exist.")

    try:
        save_atomically(path, content)
    except OSError as exc:
        sys.exit(f"Error saving file: {exc}")

    print(f"Saved: {path}")
    print(f"Size: {len(content.encode('utf-8')):,} bytes")


if __name__ == "__main__":
    raise SystemExit(main())
