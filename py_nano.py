#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: py_nano.py, a curses-based nano-like terminal editor for
Python files with line numbers, undo/redo, search/replace, a script runner, and a live
step-debugger pane showing local variables.

PURPOSE & SCOPE
- Implement "Nano-Python": a single-file full-screen curses editor (GNU nano style) that edits
  one file given as sys.argv[1] (optional), runs the buffer as a Python subprocess (F5), and
  step-debugs it in a background thread using a bdb.Bdb subclass whose stops are surfaced in a
  right-hand "LIVE PYTHON VARIABLES" pane (F6/F7/F8).
- Stdlib only: ast, bdb, contextlib, curses (guarded: ImportError -> raise SystemExit("This
  script requires curses.")), dataclasses, json, os, pathlib, subprocess (lazy), sys, threading,
  time, typing.Any. Python 3.11+. Entry: main() reads sys.argv[1], builds NanoPythonEditor,
  wraps editor.event_loop in curses.wrapper; __main__ guard raises SystemExit(main()).

PUBLIC INTERFACE (exact signatures)
- DEFAULT_NANORC: str - a raw-string default ~/.nanorc written on first run. Content lines (in
  order): a commented-out '#set backup' line; 'set saveonexit'; 'set positionlog'; 'set
  linenumbers'; 'set tabsize 4'; 'set autoindent'; 'set historylog'; a blank line; then bind
  directives 'bind ^X exit all', 'bind ^S writeout all', 'bind ^Z undo all', 'bind ^Y redo
  all', 'bind ^K cut all', 'unbind ^J all', 'bind ^V paste all', 'bind ^A mark all', 'bind ^F
  whereis all', 'bind ^R replace all', 'bind ^I insert all', 'bind M-W writeout all', 'bind
  M-J justify all', 'bind ^L refresh all', 'bind M-H help all', 'bind ^D findnext main', 'bind
  ^T gotoline main'. The file is written but never parsed: behavior is hardcoded.
- @dataclass GapBuffer: left: list[str]; right: list[str] - character lists around the gap.
  classmethod from_text(cls, text: str) -> GapBuffer; to_text(self) -> str (join left+right);
  pos(self) -> int (len(left)); set_pos(self, pos: int) -> None (clamp to 0..total, rebuild).
- class TextBuffer: __init__(self, text: str = "") -> None; text(self) -> str; pos(self) -> int;
  set_pos(self, pos: int) -> None; insert(self, text: str, record: bool = True) -> None;
  delete(self, count: int, record: bool = True) -> str; backspace(self, record: bool = True)
  -> str; undo(self) -> bool; redo(self) -> bool. Undo entries are tuples (old_pos, deleted,
  inserted); insert records ("", text), delete/backspace record (deleted, ""); recording clears
  the redo stack. delete clamps count to len(right) and deletes forward from the cursor.
  undo: set_pos(old_pos), remove len(inserted) chars before cursor (only when they fit),
  re-insert deleted chars at cursor, push to redo. redo mirrors it.
- @dataclass PythonStop: filename: str; lineno: int; event: str; frame_values: dict[str, str];
  locals_before: dict[str, str]; locals_after: dict[str, str].
- class PythonDebugger(bdb.Bdb): __init__(self) -> None; staticmethod safe_repr(value: object)
  -> str (repr, "<repr failed>" on exception, truncate to 500 chars as text[:497] + "...");
  snapshot(self, frame: Any) -> dict[str, str] (sorted frame.f_locals minus dunder names, each
  safe_repr'd; exceptions swallowed); emit_stop(self, frame: Any, event: str) -> None;
  user_line/user_call/user_return/user_exception(self, frame, ...) overrides;
  run_script(self, filename: str) -> None. State: stop_queue: list[PythonStop], threading
  Events paused, continue_requested, done, previous_locals: dict[str, str], filename: str.
- class NanoPythonEditor: __init__(self, filename: str | None = None) -> None plus the exact
  method set: read_options, save_history, save_position, restore_position, save, run_python,
  start_debug, debugger_step, debugger_continue, line_col, pos_from_line_col, insert_char,
  lines, current_line_text, properties tabsize (always 4) and autoindent (always True),
  move_vertical, move_left, move_right, move_up, move_down, move_word_left, move_word_right,
  delete_line, prompt, prompt_curses, find, replace, goto_line, mark_text, yank_selection,
  cut_selection, paste_selection, help_lines, render, event_loop (signatures as listed in the
  source: e.g. find(self, stdscr: Any, direction: int = 1) -> None).
- def main() -> None.

FUNCTIONAL REQUIREMENTS - EDITING MODEL
- The buffer is a character-level gap buffer; the cursor is a byte-independent character index.
  line_col() -> (line, col) counted from "\n" boundaries; pos_from_line_col clamps col to the
  line length and out-of-range lines to EOF.
- insert_char("\n") with autoindent (always on) and col > 0 also inserts the current line's
  leading spaces after the newline. Ctrl-I inserts exactly tabsize (4) spaces. Printable keys
  (ord >= 32) are inserted as characters; every mutation sets modified = True and status
  "Modified".
- delete_line cuts the current line including its trailing newline (unless it is the last
  line). Word motion skips whitespace then non-whitespace in the movement direction.
- Mark/selection: Ctrl-A toggles mark_anchor (statuses "Mark set"/"Mark cleared");
  yank_selection returns text between anchor and cursor (or ""); cut_selection deletes the
  selection (rebuilding the buffer, leaving the cursor at the cut start, status "Cut N chars")
  or, with no mark, deletes the line; Ctrl-K sets the clipboard to the selection (or the
  current line text when unmarked) then cuts; Ctrl-V pastes the clipboard.
- prompt(self, label, initial="") is a stub returning initial unchanged; prompt_curses(self,
  stdscr, label, initial="") implements the real minibuffer prompt on row h-2: renders
  "label: text", reads get_wch in a loop, Enter/\r returns the text, ESC (\x1b) returns "",
  BACKSPACE/\b/\x7f deletes before cursor, KEY_LEFT/KEY_RIGHT move within the input, printable
  characters (ord >= 32) insert; the cursor is drawn at column len(label)+2+pos.
- find (Ctrl-F and Ctrl-D): prompt "Find"; empty answer aborts; forward search uses
  haystack.find(text, pos + 1), backward (direction < 0) haystack.rfind(text, 0, pos); hit ->
  cursor moves there, status "Found: {text}"; miss -> "Not found".
- replace (Ctrl-R): prompt "Replace" then "With"; replaces every occurrence by rebuilding the
  whole TextBuffer per occurrence (text[:pos] + replacement + text[pos+len(needle):]), leaving
  the cursor after the last replacement; status "Replace complete".
- goto_line (Ctrl-T): prompt "Go to line"; parses int, moves to pos_from_line_col(n - 1, 0),
  status "Line {n}"; ValueError -> "Invalid line number".
- help_lines() returns the static help text list (header "Nano-Python Python Editor", then the
  Ctrl/M/F5-F9 binding list, ending with "This editor includes live local-variable
  reporting.").

FUNCTIONAL REQUIREMENTS - RUN AND DEBUG
- run_python (F5): saves first; runs [sys.executable, filename] with cwd = the file's resolved
  parent, text=True, stdout PIPE, stderr redirected to STDOUT, timeout 30; debug_output keeps
  the last 500 stdout lines; status "Program exited with code {rc}"; TimeoutExpired ->
  debug_output ["Execution timed out."], status "Timeout".
- start_debug (F6): saves, then ast.parse checks syntax (SyntaxError -> status "Syntax error:
  line {lineno}: {msg}" and debug_output ["{lineno}: {msg}"]); otherwise spawns a daemon
  thread running PythonDebugger.run_script on the resolved path, status "Debugger running".
- PythonDebugger protocol: user_line/user_call -> emit_stop; user_return adds key "<return>"
  (safe_repr of the return value) to the snapshot; user_exception adds "<exception>" as
  "{TypeName}: {value}". Each stop is a PythonStop appended to stop_queue with
  locals_before/locals_after diffs, then paused.set(), then the thread blocks on
  continue_requested.wait() before clearing both events (the editor steps the traced program
  through these two events).
- run_script: compile the file text, exec with globals {"__name__": "__main__", "__file__":
  filename, "__builtins__": __builtins__} under sys.settrace(self.trace_dispatch); any
  exception appends a synthetic PythonStop (event "exception", frame_values {"<exception>":
  "{Type}: {exc}"}, lineno from the traceback or 0); finally sys.settrace(None) and done.set().
- debugger_step (F7): no debugger yet -> start_debug; done -> status "Debugger finished";
  otherwise pop stop_queue[0] into current_stop; if paused, set continue_requested, sleep
  0.02 s, then pop any newly queued stop. debugger_continue (F8/F9): set continue_requested
  when paused (starting the debugger when absent).
- The event loop's 100 ms input timeout drains the debugger: on curses.error (no key), if the
  stop_queue is non-empty, pop its head into current_stop and re-render.

FUNCTIONAL REQUIREMENTS - PERSISTENCE
- Paths: ~/.nanorc (created with DEFAULT_NANORC when missing), ~/.nano_history (search
  history, capped at the last 500 lines, written on exit), ~/.nano_positionlog (JSON mapping
  resolved filename -> {"cursor": int, "top_line": int}; saved on save and on exit; restored at
  loop start; OSError/JSONDecodeError silently ignored).
- Startup content: filename given -> load the file (missing file -> buffer empty, modified
  True); else when environment variable NANO_PY_START_CONTENT is set -> its value as initial
  text; else an empty new buffer.
- save(): no filename -> prompt "File Name to Write" (the stub prompt returns "", so an
  unnamed buffer cannot be saved and Ctrl-X on it stays in the loop; preserve this exact
  behavior); writes utf-8 text via Path.write_text, clears modified, status "Written",
  saves position; OSError -> status "Save failed: {exc}", return False.
- Exit (Ctrl-X): if modified, save() must succeed first, then save_position, save_history,
  break. Ctrl-S saves in place. Ctrl-Z/Ctrl-Y undo/redo via TextBuffer and set modified True.
  Ctrl-L -> status "Screen refreshed". ESC alone is ignored.

FUNCTIONAL REQUIREMENTS - RENDERING
- curses setup: use_default_colors(), curs_set(1), stdscr.keypad(True), stdscr.timeout(100).
- Layout: editor area height h-3 (min 1). Each visible line shows a 6-column prefix
  f"{lineno + 1:>5} " (reverse-video when it is the cursor line) then the line content with
  tabs expanded to tabsize columns, clipped to the pane width. Vertical scrolling keeps the
  cursor line within [top_line, top_line + editor_h).
- When a debugger stop is current and the screen is at least 100 columns wide, a right pane of
  width min(42, w // 3) is separated by an ACS_VLINE column, titled " LIVE PYTHON VARIABLES ",
  showing f"Line {stop.lineno} [{stop.event}]" then rows "name = value" for frame_values, bold
  when locals_before[name] differs from locals_after[name], clipped to the editor height.
- Status bar on row h-3: f"[{status}]".ljust(w) when w >= 40, else status[:w]. Bottom bar:
  left " {basename or 'New Buffer'}" plus " Modified" when modified, right-aligned
  f"Ln {line + 1},Col {col + 1} ". Footer: " ^G Help  ^X Exit  F5 Run  F6 Debug  F7 Step
  F8 Continue ". The physical cursor is placed at (line - top_line, 6 + col), clamped.

EDGE CASES & ERROR HANDLING
- KEY_HOME moves to the line start (pos - col); KEY_END to the next newline or EOF; KEY_DC
  forward-deletes one character; BACKSPACE and \x08 call backspace().
- Cursor motions clamp at buffer boundaries; set_pos always clamps.
- safe_repr and snapshot must never raise (repr failures -> "<repr failed>"); debugger thread
  is a daemon so the editor can exit regardless of the debugged program.
- Save/position/history failures are swallowed or shown in the status bar, never fatal.

NON-FUNCTIONAL
- Deterministic, single-threaded UI; the only background thread is the traced program.
- Interactive latencies: 100 ms poll timeout, 0.02 s step settle delay.
- Runs on Linux and Termux/Android terminals (shebang: env python) requiring a curses-capable
  terminal; utf-8 everywhere."""

from __future__ import annotations
import ast
import bdb
import contextlib
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any


try:
    import curses
except ImportError as exc:
    msg = "This script requires curses."
    raise SystemExit(msg) from exc

DEFAULT_NANORC: str = r"""#set backup
set saveonexit
set positionlog
set linenumbers
set tabsize 4
set autoindent
set historylog

bind ^X exit all
bind ^S writeout all
bind ^Z undo all
bind ^Y redo all
bind ^K cut all
unbind ^J all
bind ^V paste all
bind ^A mark all
bind ^F whereis all
bind ^R replace all
bind ^I insert all
bind M-W writeout all
bind M-J justify all
bind ^L refresh all
bind M-H help all
bind ^D findnext main
bind ^T gotoline main
"""


@dataclass
class GapBuffer:
    """Small-gap text buffer with cursor-oriented access."""

    left: list[str]
    right: list[str]

    @classmethod
    def from_text(cls, text: str) -> "GapBuffer":
        return cls(list(text), [])

    def to_text(self) -> str:
        return "".join(self.left + self.right)

    def pos(self) -> int:
        return len(self.left)

    def set_pos(self, pos: int) -> None:
        pos = max(0, min(pos, len(self.left) + len(self.right)))
        text = self.to_text()
        self.left = list(text[:pos])
        self.right = list(text[pos:])


class TextBuffer:
    def __init__(self, text: str = "") -> None:
        self.buf = GapBuffer.from_text(text)
        self.undo_stack: list[tuple[int, str, str]] = []
        self.redo_stack: list[tuple[int, str, str]] = []

    def text(self) -> str:
        return self.buf.to_text()

    def pos(self) -> int:
        return self.buf.pos()

    def set_pos(self, pos: int) -> None:
        self.buf.set_pos(pos)

    def insert(self, text: str, record: bool = True) -> None:
        if not text:
            return
        old_pos = self.pos()
        if record:
            self.undo_stack.append((old_pos, "", text))
            self.redo_stack.clear()
        self.buf.left.extend(text)
        self.buf.right = self.buf.right

    def delete(self, count: int, record: bool = True) -> str:
        count = max(0, min(count, len(self.buf.right)))
        deleted = "".join(self.buf.right[:count])
        old_pos = self.pos()
        if record:
            self.undo_stack.append((old_pos, deleted, ""))
            self.redo_stack.clear()
        del self.buf.right[:count]
        return deleted

    def backspace(self, record: bool = True) -> str:
        if not self.buf.left:
            return ""
        deleted = self.buf.left[-1]
        old_pos = self.pos()
        if record:
            self.undo_stack.append((old_pos, deleted, ""))
            self.redo_stack.clear()
        self.buf.left.pop()
        return deleted

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        pos, deleted, inserted = self.undo_stack.pop()
        self.set_pos(pos)
        if inserted and len(inserted) <= len(self.buf.left):
            del self.buf.left[len(inserted) :]

        if deleted:
            self.buf.left.extend(deleted)
        self.redo_stack.append((pos, deleted, inserted))
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        pos, deleted, inserted = self.redo_stack.pop()
        self.set_pos(pos)
        if deleted and len(deleted) <= len(self.buf.left):
            del self.buf.left[-len(deleted) :]
        if inserted:
            self.buf.left.extend(inserted)
        self.undo_stack.append((pos, deleted, inserted))
        return True


@dataclass
class PythonStop:
    filename: str
    lineno: int
    event: str
    frame_values: dict[str, str]
    locals_before: dict[str, str]
    locals_after: dict[str, str]


class PythonDebugger(bdb.Bdb):
    def __init__(self) -> None:
        super().__init__()
        self.stop_queue: list[PythonStop] = []
        self.paused = threading.Event()
        self.continue_requested = threading.Event()
        self.done = threading.Event()
        self.previous_locals: dict[str, str] = {}
        self.filename = ""

    @staticmethod
    def safe_repr(value: object) -> str:
        try:
            text = repr(value)
        except Exception:
            return "<repr failed>"
        return text if len(text) <= 500 else text[:497] + "..."

    def snapshot(self, frame: Any) -> dict[str, str]:
        result: dict[str, str] = {}
        if frame is None:
            return result
        try:
            names = sorted(frame.f_locals.keys())
            for name in names:
                if name.startswith("__"):
                    continue
                result[name] = self.safe_repr(frame.f_locals[name])
        except Exception:
            pass
        return result

    def emit_stop(self, frame: Any, event: str) -> None:
        if not frame or not getattr(frame, "f_code", None):
            return
        filename = frame.f_code.co_filename
        lineno = frame.f_lineno
        current = self.snapshot(frame)

        stop = PythonStop(
            filename=filename,
            lineno=lineno,
            event=event,
            frame_values=current,
            locals_before=dict(self.previous_locals),
            locals_after=dict(current),
        )
        self.stop_queue.append(stop)
        self.previous_locals = dict(current)

        self.paused.set()
        self.continue_requested.wait()
        self.continue_requested.clear()
        self.paused.clear()

    def user_line(self, frame: Any) -> None:
        self.emit_stop(frame, "line")

    def user_call(self, frame: Any, args: list[Any]) -> None:
        self.emit_stop(frame, "call")

    def user_return(self, frame: Any, return_value: Any) -> None:
        values = self.snapshot(frame)
        values["<return>"] = self.safe_repr(return_value)
        stop = PythonStop(
            filename=frame.f_code.co_filename,
            lineno=frame.f_lineno,
            event="return",
            frame_values=values,
            locals_before=dict(self.previous_locals),
            locals_after=dict(values),
        )
        self.stop_queue.append(stop)
        self.previous_locals = dict(values)
        self.paused.set()
        self.continue_requested.wait()
        self.continue_requested.clear()
        self.paused.clear()

    def user_exception(self, frame: Any, exc_info: Any) -> None:
        typ, value, _tb = exc_info
        values = self.snapshot(frame)
        values["<exception>"] = f"{typ.__name__}: {value}"
        stop = PythonStop(
            filename=frame.f_code.co_filename,
            lineno=frame.f_lineno,
            event="exception",
            frame_values=values,
            locals_before=dict(self.previous_locals),
            locals_after=dict(values),
        )
        self.stop_queue.append(stop)
        self.paused.set()
        self.continue_requested.wait()
        self.continue_requested.clear()
        self.paused.clear()

    def run_script(self, filename: str) -> None:
        self.filename = filename
        try:
            code = compile(Path(filename).read_text(encoding="utf-8"), filename, "exec")
            globals_dict = {"__name__": "__main__", "__file__": filename, "__builtins__": __builtins__}
            sys.settrace(self.trace_dispatch)
            exec(code, globals_dict, globals_dict)
        except Exception as exc:
            stop = PythonStop(
                filename=filename,
                lineno=getattr(exc, "__traceback__", None).tb_lineno if exc.__traceback__ else 0,
                event="exception",
                frame_values={"<exception>": f"{type(exc).__name__}: {exc}"},
                locals_before={},
                locals_after={},
            )
            self.stop_queue.append(stop)
        finally:
            sys.settrace(None)
            self.done.set()


class NanoPythonEditor:
    def __init__(self, filename: str | None = None) -> None:
        self.filename = filename
        self.buffer = TextBuffer()
        self.modified = False
        self.message = ""
        self.status = "Nano-Python"
        self.cursor = 0
        self.top_line = 0
        self.mark_anchor: int | None = None
        self.search_text = ""
        self.replace_text = ""
        self.nanorc = Path.home() / ".nanorc"
        self.history_file = Path.home() / ".nano_history"
        self.position_file = Path.home() / ".nano_positionlog"
        self.history: list[str] = []
        self.debugger: PythonDebugger | None = None
        self.debug_thread: threading.Thread | None = None
        self.debug_output: list[str] = []
        self.current_stop: PythonStop | None = None
        self.read_options()

        if filename:
            path = Path(filename)
            if path.exists():
                self.buffer = TextBuffer(path.read_text(encoding="utf-8"))
            else:
                self.modified = True
        elif os.getenv("NANO_PY_START_CONTENT") is not None:
            self.buffer = TextBuffer(os.environ["NANO_PY_START_CONTENT"])

    def read_options(self) -> None:
        if not self.nanorc.exists():
            self.nanorc.write_text(DEFAULT_NANORC, encoding="utf-8")
        if self.history_file.exists():
            self.history = self.history_file.read_text(encoding="utf-8").splitlines()

    def save_history(self) -> None:
        with contextlib.suppress(OSError):
            self.history_file.write_text("\n".join(self.history[-500:]), encoding="utf-8")

    def save_position(self) -> None:
        if not self.filename:
            return
        try:
            data = {}
            if self.position_file.exists():
                data = json.loads(self.position_file.read_text(encoding="utf-8"))
            data[str(Path(self.filename).resolve())] = {"cursor": self.buffer.pos(), "top_line": self.top_line}
            self.position_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except (OSError, json.JSONDecodeError):
            pass

    def restore_position(self) -> None:
        if not self.filename:
            return
        try:
            data = json.loads(self.position_file.read_text(encoding="utf-8"))
            value = data.get(str(Path(self.filename).resolve()))
            if value:
                self.buffer.set_pos(int(value.get("cursor", 0)))
                self.top_line = int(value.get("top_line", 0))
        except (OSError, json.JSONDecodeError):
            pass

    def save(self) -> bool:
        if not self.filename:
            name = self.prompt("File Name to Write")
            if not name:
                return False
            self.filename = name
        try:
            path = Path(self.filename)
            path.write_text(self.buffer.text(), encoding="utf-8")
            self.modified = False
            self.status = "Written"
            self.save_position()
            return True
        except OSError as exc:
            self.status = f"Save failed: {exc}"
            return False

    def run_python(self) -> None:
        import subprocess

        if not self.filename:
            self.save()
        if not self.filename:
            return
        self.save()
        try:
            result = subprocess.run(
                [sys.executable, self.filename],
                cwd=str(Path(self.filename).resolve().parent),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=30,
            )
            self.debug_output = result.stdout.splitlines()[-500:]
            self.status = f"Program exited with code {result.returncode}"
        except subprocess.TimeoutExpired:
            self.debug_output = ["Execution timed out."]
            self.status = "Timeout"

    def start_debug(self) -> None:
        if not self.filename:
            self.save()
        if not self.filename:
            return
        self.save()

        try:
            ast.parse(self.buffer.text(), filename=self.filename)
        except SyntaxError as exc:
            self.status = f"Syntax error: line {exc.lineno}: {exc.msg}"
            self.debug_output = [f"{exc.lineno}: {exc.msg}"]
            return

        self.current_stop = None
        self.debug_output = []
        self.debugger = PythonDebugger()
        self.debug_thread = threading.Thread(
            target=self.debugger.run_script, args=(str(Path(self.filename).resolve()),), daemon=True
        )
        self.debug_thread.start()
        self.status = "Debugger running"

    def debugger_step(self) -> None:
        if not self.debugger:
            self.start_debug()
            return
        if self.debugger.done.is_set():
            self.status = "Debugger finished"
            return
        if self.debugger.stop_queue:
            self.current_stop = self.debugger.stop_queue.pop(0)
        if self.debugger.paused.is_set():
            self.debugger.continue_requested.set()
            time.sleep(0.02)
            if self.debugger.stop_queue:
                self.current_stop = self.debugger.stop_queue.pop(0)

    def debugger_continue(self) -> None:
        if not self.debugger:
            self.start_debug()
            return
        if self.debugger.paused.is_set():
            self.debugger.continue_requested.set()

    def line_col(self) -> tuple[int, int]:
        text = self.buffer.text()
        pos = self.buffer.pos()
        line = text.count("\n", 0, pos)
        last_nl = text.rfind("\n", 0, pos)
        col = pos if last_nl < 0 else pos - last_nl - 1
        return line, col

    def pos_from_line_col(self, line: int, col: int) -> int:
        text = self.buffer.text()
        start = 0
        for _ in range(line):
            nl = text.find("\n", start)
            if nl < 0:
                return len(text)
            start = nl + 1
        end = text.find("\n", start)
        if end < 0:
            end = len(text)
        return start + min(col, end - start)

    def insert_char(self, char: str) -> None:
        line, col = self.line_col()
        if char == "\n" and self.autoindent and col:
            current = self.lines()[line]
            indent = current[: len(current) - len(current.lstrip(" "))]
            char += indent
        self.buffer.insert(char)
        self.modified = True
        self.status = "Modified"

    def lines(self) -> list[str]:
        return self.buffer.text().split("\n")

    def current_line_text(self) -> str:
        line, _ = self.line_col()
        lines = self.lines()
        return lines[line] if 0 <= line < len(lines) else ""

    @property
    def tabsize(self) -> int:
        return 4

    @property
    def autoindent(self) -> bool:
        return True

    def move_vertical(self, delta: int) -> None:
        line, col = self.line_col()
        self.buffer.set_pos(self.pos_from_line_col(line + delta, col))

    def move_left(self) -> None:
        pos = max(0, self.buffer.pos() - 1)
        self.buffer.set_pos(pos)

    def move_right(self) -> None:
        pos = min(len(self.buffer.text()), self.buffer.pos() + 1)
        self.buffer.set_pos(pos)

    def move_up(self) -> None:
        self.move_vertical(-1)

    def move_down(self) -> None:
        self.move_vertical(1)

    def move_word_left(self) -> None:
        text = self.buffer.text()
        pos = self.buffer.pos()
        pos = max(0, pos - 1)
        while pos > 0 and text[pos - 1].isspace():
            pos -= 1
        while pos > 0 and not text[pos - 1].isspace():
            pos -= 1
        self.buffer.set_pos(pos)

    def move_word_right(self) -> None:
        text = self.buffer.text()
        pos = self.buffer.pos()
        length = len(text)
        while pos < length and not text[pos].isspace():
            pos += 1
        while pos < length and text[pos].isspace():
            pos += 1
        self.buffer.set_pos(pos)

    def delete_line(self) -> None:
        line, _ = self.line_col()
        lines = self.lines()
        if not lines:
            return
        start = sum(len(x) + 1 for x in lines[:line])
        end = start + len(lines[line])
        if line < len(lines) - 1:
            end += 1
        self.buffer.set_pos(start)
        self.buffer.delete(end - start)
        self.modified = True
        self.status = "Cut line"

    def prompt(self, label: str, initial: str = "") -> str:
        return f"{initial}"

    def prompt_curses(self, stdscr: Any, label: str, initial: str = "") -> str:
        curses.curs_set(1)
        h, w = stdscr.getmaxyx()
        stdscr.move(h - 2, 0)
        stdscr.clrtoeol()
        stdscr.addnstr(h - 2, 0, f"{label}: {initial}", w - 1)
        stdscr.refresh()

        text = list(initial)
        pos = len(text)
        while True:
            key = stdscr.get_wch()
            if key in ("\n", "\r", "\x1b"):
                if key == "\x1b":
                    return ""
                return "".join(text)
            if key in ("\b", "\x7f", curses.KEY_BACKSPACE):
                if pos:
                    text.pop(pos - 1)
                    pos -= 1
            elif key == curses.KEY_LEFT:
                pos = max(0, pos - 1)
            elif key == curses.KEY_RIGHT:
                pos = min(len(text), pos + 1)
            elif isinstance(key, str) and ord(key) >= 32:
                text.insert(pos, key)
                pos += 1
            stdscr.move(h - 2, 0)
            stdscr.clrtoeol()
            stdscr.addnstr(h - 2, 0, f"{label}: {''.join(text)}", w - 1)
            stdscr.move(h - 2, len(label) + 2 + pos)
            stdscr.refresh()

    def find(self, stdscr: Any, direction: int = 1) -> None:
        text = self.prompt_curses(stdscr, "Find")
        if not text:
            return
        self.search_text = text
        haystack = self.buffer.text()
        pos = self.buffer.pos()
        found = haystack.find(text, pos + 1) if direction > 0 else haystack.rfind(text, 0, pos)
        if found >= 0:
            self.buffer.set_pos(found)
            self.status = f"Found: {text}"
        else:
            self.status = "Not found"

    def replace(self, stdscr: Any) -> None:
        needle = self.prompt_curses(stdscr, "Replace")
        if not needle:
            return
        replacement = self.prompt_curses(stdscr, "With")
        haystack = self.buffer.text()
        pos = haystack.find(needle)
        while pos >= 0:
            self.buffer.set_pos(pos)
            self.buffer.backspace if False else None
            # Replace exactly one occurrence safely.
            text = haystack
            text = text[:pos] + replacement + text[pos + len(needle) :]
            self.buffer = TextBuffer(text)
            self.buffer.set_pos(pos + len(replacement))
            haystack = text
            pos = haystack.find(needle, pos + len(replacement))
        self.modified = True
        self.status = "Replace complete"

    def goto_line(self, stdscr: Any) -> None:
        value = self.prompt_curses(stdscr, "Go to line")
        if not value:
            return
        try:
            line = int(value) - 1
            self.buffer.set_pos(self.pos_from_line_col(line, 0))
            self.status = f"Line {line + 1}"
        except ValueError:
            self.status = "Invalid line number"

    def mark_text(self) -> None:
        if self.mark_anchor is None:
            self.mark_anchor = self.buffer.pos()
            self.status = "Mark set"
        else:
            self.status = "Mark cleared"
            self.mark_anchor = None

    def yank_selection(self) -> str:
        if self.mark_anchor is None:
            return ""
        a = min(self.mark_anchor, self.buffer.pos())
        b = max(self.mark_anchor, self.buffer.pos())
        return self.buffer.text()[a:b]

    def cut_selection(self) -> None:
        if self.mark_anchor is None:
            self.delete_line()
            return
        a = min(self.mark_anchor, self.buffer.pos())
        b = max(self.mark_anchor, self.buffer.pos())
        self.buffer.set_pos(a)
        deleted = self.buffer.text()[a:b]
        self.buffer = TextBuffer(self.buffer.text()[:a] + self.buffer.text()[b:])
        self.buffer.set_pos(a)
        self.mark_anchor = None
        self.status = f"Cut {len(deleted)} chars"
        self.modified = True

    def paste_selection(self, clipboard: str) -> None:
        if clipboard:
            self.buffer.insert(clipboard)
            self.modified = True
            self.status = "Pasted"

    def help_lines(self) -> list[str]:
        return [
            "Nano-Python Python Editor",
            "",
            "Ctrl-X  Exit       Ctrl-S  Save",
            "Ctrl-Z  Undo       Ctrl-Y  Redo",
            "Ctrl-K  Cut        Ctrl-V  Paste",
            "Ctrl-A  Mark       Ctrl-F  Find",
            "Ctrl-R  Replace    Ctrl-I  Insert tab",
            "Ctrl-D  Find next  Ctrl-T  Go to line",
            "Ctrl-L  Refresh",
            "M-W     Save       M-J     Justify",
            "M-H     Help",
            "F5      Run script",
            "F6      Start debugger",
            "F7      Step line",
            "F8      Continue",
            "F9      Run / stop debug",
            "",
            "This editor includes live local-variable reporting.",
        ]

    def render(self, stdscr: Any) -> None:
        h, w = stdscr.getmaxyx()
        editor_h = max(1, h - 3)
        text = self.buffer.text()
        lines = text.split("\n")
        line, col = self.line_col()

        self.top_line = min(self.top_line, line)
        if line >= self.top_line + editor_h:
            self.top_line = line - editor_h + 1

        # Main editor and optional right-side variables pane.
        pane_width = w
        vars_width = 0
        if self.current_stop is not None and w >= 100:
            vars_width = min(42, w // 3)
            pane_width = w - vars_width

        stdscr.erase()

        for row in range(editor_h):
            lineno = self.top_line + row
            if lineno >= len(lines):
                break
            prefix = f"{lineno + 1:>5} " if True else ""
            content = lines[lineno].expandtabs(self.tabsize)
            if lineno == line:
                prefix_attr = curses.A_REVERSE
            else:
                prefix_attr = 0
            stdscr.addnstr(row, 0, prefix, 6, prefix_attr)
            stdscr.addnstr(row, 6, content, max(1, pane_width - 7))

        if vars_width:
            stdscr.vline(0, pane_width - 1, curses.ACS_VLINE, editor_h)
            title = " LIVE PYTHON VARIABLES "
            stdscr.addnstr(0, pane_width, title[:vars_width], vars_width)
            stop = self.current_stop
            row = 1
            if stop:
                stdscr.addnstr(row, pane_width, f"Line {stop.lineno} [{stop.event}]", vars_width)
                row += 1
                for name, value in stop.frame_values.items():
                    if row >= editor_h:
                        break
                    item = f"{name} = {value}"
                    attr = 0
                    before = stop.locals_before.get(name)
                    if before != stop.locals_after.get(name):
                        attr = curses.A_BOLD
                    stdscr.addnstr(row, pane_width, item, vars_width, attr)
                    row += 1

        if w >= 40:
            stdscr.addnstr(h - 3, 0, f"[{self.status}]".ljust(w), w)
        else:
            stdscr.addnstr(h - 3, 0, self.status[:w], w)

        left = f" {os.path.basename(self.filename) if self.filename else 'New Buffer'}"
        if self.modified:
            left += " Modified"
        right = f"Ln {line + 1},Col {col + 1} "
        stdscr.addnstr(h - 2, 0, left[: max(0, w - len(right))], w)
        stdscr.addnstr(h - 2, max(0, w - len(right)), right, w)

        footer = " ^G Help  ^X Exit  F5 Run  F6 Debug  F7 Step  F8 Continue "
        stdscr.addnstr(h - 1, 0, footer[:w], w)
        try:
            screen_col = 6 + col
            stdscr.move(min(editor_h - 1, line - self.top_line), min(pane_width - 1, screen_col))
        except curses.error:
            pass
        stdscr.refresh()

    def event_loop(self, stdscr: Any) -> None:
        curses.use_default_colors()
        curses.curs_set(1)
        stdscr.keypad(True)
        stdscr.timeout(100)
        self.restore_position()

        clipboard = ""
        while True:
            self.render(stdscr)
            try:
                key = stdscr.get_wch()
            except curses.error:
                if self.debugger and self.debugger.stop_queue:
                    self.current_stop = self.debugger.stop_queue.pop(0)
                continue

            if isinstance(key, str) and key == "\x18":  # Ctrl-X
                if self.modified and not self.save():
                    continue
                self.save_position()
                self.save_history()
                break
            if isinstance(key, str) and key == "\x13":  # Ctrl-S
                self.save()
                continue
            if isinstance(key, str) and key == "\x1a":
                self.buffer.undo()
                self.modified = True
                continue
            if isinstance(key, str) and key == "\x19":
                self.buffer.redo()
                self.modified = True
                continue
            if isinstance(key, str) and key == "\x0b":  # Ctrl-K
                clipboard = self.yank_selection() or self.current_line_text()
                self.cut_selection()
                continue
            if isinstance(key, str) and key == "\x16":  # Ctrl-V
                self.paste_selection(clipboard)
                continue
            if isinstance(key, str) and key == "\x01":
                self.mark_text()
                continue
            if isinstance(key, str) and key == "\x06":
                self.find(stdscr)
                continue
            if isinstance(key, str) and key == "\x12":
                self.replace(stdscr)
                continue
            if isinstance(key, str) and key == "\x09":
                self.insert_char(" " * self.tabsize)
                continue
            if isinstance(key, str) and key == "\x04":
                self.find(stdscr)
                continue
            if isinstance(key, str) and key == "\x14":
                self.goto_line(stdscr)
                continue
            if isinstance(key, str) and key == "\x0c":
                self.status = "Screen refreshed"
                continue
            if isinstance(key, str) and key == "\x1b":
                continue

            if key == curses.KEY_F5:
                self.run_python()
                continue
            if key == curses.KEY_F6:
                self.start_debug()
                continue
            if key == curses.KEY_F7:
                self.debugger_step()
                continue
            if key == curses.KEY_F8:
                self.debugger_continue()
                continue
            if key == curses.KEY_F9:
                self.debugger_continue()
                continue
            if key == curses.KEY_LEFT:
                self.move_left()
            elif key == curses.KEY_RIGHT:
                self.move_right()
            elif key == curses.KEY_UP:
                self.move_up()
            elif key == curses.KEY_DOWN:
                self.move_down()
            elif key == curses.KEY_HOME:
                _, col = self.line_col()
                self.buffer.set_pos(self.buffer.pos() - col)
            elif key == curses.KEY_END:
                _line, col = self.line_col()
                next_nl = self.buffer.text().find("\n", self.buffer.pos())
                if next_nl < 0:
                    next_nl = len(self.buffer.text())
                self.buffer.set_pos(next_nl)
            elif key in (curses.KEY_BACKSPACE, "\x08"):
                self.buffer.backspace()
                self.modified = True
            elif key == curses.KEY_DC:
                self.buffer.delete(1)
                self.modified = True
            elif isinstance(key, str) and ord(key) >= 32:
                self.insert_char(key)


def main() -> None:
    filename = sys.argv[1] if len(sys.argv) > 1 else None
    editor = NanoPythonEditor(filename)
    curses.wrapper(editor.event_loop)


if __name__ == "__main__":
    raise SystemExit(main())
