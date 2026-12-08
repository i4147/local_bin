#!/data/data/com.termux/files/usr/bin/env python
import ast
from concurrent.futures import ProcessPoolExecutor, as_completed
import re
from pathlib import Path

IGNORE_DIRS: set[str] = {".git", ".venv", "venv", "__pycache__", "node_modules", "build", "dist"}


def get_short_flag(long_flag: str, used_shorts: set[str]) -> str | None:
    """Finds an available 1-letter flag (lowercase, then uppercase) from the option name."""
    name = long_flag.lstrip("-")
    letters = re.sub(r"[^a-zA-Z]", "", name)
    candidates = [c.lower() for c in letters] + [c.upper() for c in letters]

    for char in candidates:
        flag = f"-{char}"
        if flag not in used_shorts:
            used_shorts.add(flag)
            return flag
    return None


def extract_flags(call_node: ast.Call) -> list[tuple[ast.Constant, str]]:
    """Extracts string literal arguments that look like CLI flags from an AST Call."""
    return [
        (arg, arg.value)
        for arg in call_node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-")
    ]


def is_target_call(node: ast.Call) -> bool:
    """Checks if an AST Call is argparse.add_argument, click.option, or typer.Option."""
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return name in {"add_argument", "option", "Option"}


def process_file(filepath: Path) -> tuple[Path, bool, str | None]:
    """Processes a single Python file in-place. Returns (path, was_modified, error_msg)."""
    try:
        source = filepath.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(filepath))
    except SyntaxError:
        return filepath, False, "SyntaxError"
    except UnicodeDecodeError:
        return filepath, False, "UnicodeDecodeError"

    # 1. Gather all existing short flags in the file to prevent collisions
    used_shorts = {"-h"}
    target_calls = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and is_target_call(node):
            target_calls.append(node)
            for _, val in extract_flags(node):
                if len(val) == 2 and val.startswith("-") and not val.startswith("--"):
                    used_shorts.add(val)

    # 2. Plan byte/character-level insertions to preserve original formatting
    lines = source.splitlines(keepends=True)
    line_offsets = [0]
    for line in lines:
        line_offsets.append(line_offsets[-1] + len(line))

    def to_offset(lineno: int, col_offset: int) -> int:
        line_bytes = lines[lineno - 1].encode("utf-8")
        char_col = len(line_bytes[:col_offset].decode("utf-8"))
        return line_offsets[lineno - 1] + char_col

    edits: list[tuple[int, str]] = []

    for call in target_calls:
        flags = extract_flags(call)
        if not flags:
            continue

        has_short = any(len(val) == 2 and val.startswith("-") and not val.startswith("--") for _, val in flags)
        long_flags = [(node, val) for node, val in flags if val.startswith("--")]

        if has_short or not long_flags:
            continue

        first_long_node, first_long_val = long_flags[0]
        short_flag = get_short_flag(first_long_val, used_shorts)
        if not short_flag:
            continue

        start_idx = to_offset(first_long_node.lineno, first_long_node.col_offset)
        quote_char = source[start_idx] if source[start_idx] in ('"', "'") else '"'

        func_name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")

        if func_name == "Option":
            end_idx = to_offset(first_long_node.end_lineno, first_long_node.end_col_offset)
            edits.append((end_idx, f", {quote_char}{short_flag}{quote_char}"))
        else:
            edits.append((start_idx, f"{quote_char}{short_flag}{quote_char}, "))

    if not edits:
        return filepath, False, None

    new_source = source
    for offset, insert_text in sorted(edits, key=lambda x: x[0], reverse=True):
        new_source = new_source[:offset] + insert_text + new_source[offset:]

    filepath.write_text(new_source, encoding="utf-8")
    return filepath, True, None


def iter_python_files(base_dir: Path):
    """Recursively yields .py files using Path.walk(), pruning ignored directories."""
    for root, dirs, files in base_dir.walk():
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
        for file in files:
            if file.endswith(".py"):
                yield root / file


def main() -> None:
    base_dir = Path(".")
    py_files = list(iter_python_files(base_dir))

    if not py_files:
        print("No Python files found.")
        return

    modified_count = 0

    with ProcessPoolExecutor() as executor:
        futures = [executor.submit(process_file, path) for path in py_files]

        for future in as_completed(futures):
            path, modified, error = future.result()
            if error:
                print(f"Skipping ({error}): {path}")
            elif modified:
                print(f"Updated: {path}")
                modified_count += 1

    print(f"\nDone. Scanned {len(py_files)} file(s), modified {modified_count} file(s).")


if __name__ == "__main__":
    main()
