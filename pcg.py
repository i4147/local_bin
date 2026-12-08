#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import libcst as cst
import libcst.matchers as m
from dh import atomic_write


TERMUX_SHEBANGS: dict[str, str] = {
    "python": "#!/data/data/com.termux/files/usr/bin/env python",
    "bash": "#!/data/data/com.termux/files/usr/bin/bash",
    "sh": "#!/data/data/com.termux/files/usr/bin/sh",
    "zsh": "#!/data/data/com.termux/files/usr/bin/zsh",
    "rust": "#!/data/data/com.termux/files/home/.cargo/bin/rust-script",
}
EXTENSION_MAP: dict[str, str] = {
    ".py": "python",
    ".sh": "bash",
    ".zsh": "zsh",
    ".bash": "bash",
    ".rs": "rust",
}
SCRIPT_EXTENSIONS: set[str] = {".py", ".sh", ".rs", ".zsh"}
SCRIPT_DIRS: set[Path] = {
    (Path.home() / "bin").resolve(),
    (Path.home() / "bashbin").resolve(),
    (Path.home() / ".local" / "bin").resolve(),
    (Path.home() / ".cargo" / "bin").resolve(),
}
ARCHIVE_DIR = Path.home() / "isaac" / "may" / "scripts"


def _is_docstring_stmt(stmt: cst.BaseStatement) -> bool:
    """Return True when a statement is a standalone string literal docstring."""
    return m.matches(
        stmt,
        m.SimpleStatementLine(body=[m.Expr(value=m.SimpleString() | m.ConcatenatedString())]),
    )


def _strip_leading_docstring(
    body: list[cst.BaseStatement] | tuple[cst.BaseStatement, ...],
) -> list[cst.BaseStatement]:
    """Return body statements with a leading docstring removed if present."""
    items = list(body)
    if items and _is_docstring_stmt(items[0]):
        return items[1:]
    return items


class _StripCommentsAndDocstrings(cst.CSTTransformer):
    """Remove shebangs/comments and module, class, and function docstrings."""

    def leave_Comment(self, original_node: cst.Comment, updated_node: cst.Comment) -> cst.RemovalSentinel:
        return cst.RemoveFromParent()

    def leave_EmptyLine(self, original_node: cst.EmptyLine, updated_node: cst.EmptyLine) -> cst.EmptyLine:
        # Strip comment-only lines cleanly while keeping structural blank lines.
        if updated_node.comment is not None:
            return updated_node.with_changes(comment=None)
        return updated_node

    def leave_TrailingWhitespace(
        self,
        original_node: cst.TrailingWhitespace,
        updated_node: cst.TrailingWhitespace,
    ) -> cst.TrailingWhitespace:
        if updated_node.comment is not None:
            return updated_node.with_changes(comment=None)
        return updated_node

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        cleaned_body = _strip_leading_docstring(updated_node.body)
        return updated_node.with_changes(
            header=[],
            footer=[],
            body=cleaned_body,
        )

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        if isinstance(updated_node.body, cst.IndentedBlock):
            cleaned_body = _strip_leading_docstring(updated_node.body.body)
            return updated_node.with_changes(body=updated_node.body.with_changes(body=cleaned_body))
        return updated_node

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        if isinstance(updated_node.body, cst.IndentedBlock):
            cleaned_body = _strip_leading_docstring(updated_node.body.body)
            return updated_node.with_changes(body=updated_node.body.with_changes(body=cleaned_body))
        return updated_node


def normalize_python_code(source: str) -> str:
    """Parse Python source with libcst, strip comments/docstrings, and normalize."""
    tree = cst.parse_module(source)
    stripped = tree.visit(_StripCommentsAndDocstrings())
    code = stripped.code
    # Collapse excess blank lines created by removed comments/docstrings.
    lines = [line.rstrip() for line in code.splitlines()]
    collapsed: list[str] = []
    prev_blank = False
    for line in lines:
        is_blank = line == ""
        if is_blank and prev_blank:
            continue
        collapsed.append(line)
        prev_blank = is_blank
    return "\n".join(collapsed).strip()


def is_content_equivalent(old_content: str, new_content: str, filename: str) -> bool:
    """Compare existing and incoming content ignoring shebang, comments, and docstrings."""
    if Path(filename).suffix.lower() == ".py":
        try:
            return normalize_python_code(old_content) == normalize_python_code(new_content)
        except cst.ParserSyntaxError:
            # Fall back to line-based comparison if either snippet is incomplete/non-Python.
            pass

    def strip_shell_or_generic(text: str) -> str:
        lines = []
        for idx, line in enumerate(text.splitlines()):
            s = line.strip()
            if idx == 0 and s.startswith("#!"):
                continue
            if s.startswith("#"):
                continue
            lines.append(s)
        return "\n".join(lines).strip()

    return strip_shell_or_generic(old_content) == strip_shell_or_generic(new_content)


def get_clipboard_content() -> str:
    "Return clipboard content."
    try:
        result = subprocess.run(
            ["termux-clipboard-get"],
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout
    except subprocess.CalledProcessError as e:
        print(f"Failed to read clipboard: {e}", file=sys.stderr)
        sys.exit(1)
    except FileNotFoundError:
        print("Error: termux-clipboard-get not found", file=sys.stderr)
        sys.exit(1)


def get_language_from_extension(filename: str) -> str:
    "Return language from extension."
    return EXTENSION_MAP.get(Path(filename).suffix.lower(), "bash")


def detect_language(content: str, filename: str) -> str:
    "Detect script language from content first, then fall back to extension."
    lines = content.splitlines()
    first_line = lines[0].strip() if lines else ""

    if first_line.startswith("#!"):
        shebang_lower = first_line.lower()
        if "python" in shebang_lower:
            return "python"
        if "zsh" in shebang_lower:
            return "zsh"
        if "bash" in shebang_lower:
            return "bash"
        if "rust" in shebang_lower or "rustc" in shebang_lower or "cargo" in shebang_lower:
            return "rust"
        if re.search(r"(?:^|[\s/])sh$", shebang_lower):
            return "sh"

    stripped = content.lstrip()
    if stripped:
        if re.search(
            r"^\s*(?:fn\s+\w+|use\s+std::|pub\s+(?:fn|struct|enum|mod)\b|#\[(?:tokio::main|test)\])",
            content,
            re.MULTILINE,
        ):
            return "rust"
        if re.search(
            r"^\s*(?:def\s+\w+|async\s+def\s+\w+|class\s+\w+|from\s+\S+\s+import\b|import\s+\S+)",
            content,
            re.MULTILINE,
        ):
            return "python"
        if re.search(
            r"^\s*(?:autoload\b|zparseopts\b|compdef\b|emulate\s+-L\s+zsh\b|typeset\s+-[A-Za-z]*[A-Z])",
            content,
            re.MULTILINE,
        ):
            return "zsh"
        if re.search(
            r"^\s*(?:\[\[|\bdeclare\s+-[a-zA-Z]+|\breadarray\b|\bmapfile\b|\bshopt\b|function\s+\w+\s*\(\))",
            content,
            re.MULTILINE,
        ):
            return "bash"

    return get_language_from_extension(filename)


def replace_shebang(content: str, lang: str) -> str:
    lines = content.splitlines()
    if lines and lines[0].startswith("#!"):
        lines.pop(0)
    lines.insert(0, TERMUX_SHEBANGS[lang])
    result = "\n".join(lines)
    return result if result.endswith("\n") else result + "\n"


def archive_existing_file(path: Path) -> None:
    if not path.exists():
        return
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    archive_path = ARCHIVE_DIR / path.name
    counter = 1
    while archive_path.exists():
        archive_name = f"{path.stem}_{counter}{path.suffix}"
        archive_path = ARCHIVE_DIR / archive_name
        counter += 1
    try:
        shutil.move(str(path), str(archive_path))
        print(f"📦 Archived to: {archive_path}")
    except OSError as e:
        print(f"❌ Failed to archive: {e}", file=sys.stderr)
        sys.exit(1)


def create_symlink(script_path: Path) -> None:
    "Create symlink."
    if script_path.suffix.lower() == ".rs":
        return
    symlink_path = script_path.parent / script_path.stem
    if symlink_path.exists() and symlink_path.is_symlink():
        symlink_path.unlink()
    if not symlink_path.exists():
        try:
            symlink_path.symlink_to(script_path)
            print(f"  → Symlink: {symlink_path.name}")
        except OSError as e:
            print(f"  ⚠️  Symlink failed: {e}", file=sys.stderr)


def is_target_script(output_path: Path) -> bool:
    "Return True when creating a script inside one of the configured directories."
    target_dir = output_path.resolve().parent
    in_script_dir = target_dir in SCRIPT_DIRS or target_dir.name == "bin"
    return in_script_dir and output_path.suffix.lower() in SCRIPT_EXTENSIONS


def main() -> None:
    "Run the command-line interface."
    archive = "-a" in sys.argv
    args = [arg for arg in sys.argv[1:] if arg != "-a"]
    if len(args) != 1:
        print(f"Usage: {sys.argv[0]} [-a] <filename>", file=sys.stderr)
        sys.exit(1)
    filename = args[0]
    output_path = Path(filename)
    script_mode = is_target_script(output_path)

    existing_content: str | None = None
    if output_path.exists():
        try:
            existing_content = output_path.read_text(encoding="utf-8")
        except OSError as e:
            print(f"Warning: could not read existing file: {e}", file=sys.stderr)

    if archive and output_path.exists():
        archive_existing_file(output_path)

    content = get_clipboard_content()
    if not content.strip():
        lang = get_language_from_extension(filename)
        content = (TERMUX_SHEBANGS[lang] + "\n\n") if script_mode else "\n"
    elif script_mode:
        lang = detect_language(content, filename)
        content = replace_shebang(content, lang)

    if existing_content is not None and is_content_equivalent(existing_content, content, filename):
        print(
            f"ℹ️ Target file '{output_path}' already exists and the new content is "
            "identical (ignoring shebang, comments, and docstrings)."
        )

    try:
        atomic_write(output_path, content)
    except OSError as e:
        print(f"Error writing file: {e}", file=sys.stderr)
        sys.exit(1)

    if script_mode:
        output_path.chmod(0o755)
        create_symlink(output_path)


if __name__ == "__main__":
    raise SystemExit(main())
