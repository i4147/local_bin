#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: pano.py - a curses nano-style editor for Python with syntax
highlighting and an integrated step debugger.

PURPOSE & SCOPE
- Implement nano-py (VERSION '1.0'): a single-file curses TUI editor emulating GNU nano
  keybindings and nanorc configuration, specialized for Python editing (highlighting,
  auto-indent, indent/comment/justify commands), plus a built-in step debugger that executes
  the current buffer as __main__ inside a traced daemon thread and shows a four-pane
  source/locals/globals/output UI. Pure stdlib (curses, ctypes, re, json, ...); no third
  party. Begin with the Termux env-python shebang.
- IMPORTANT: the --help option prints the module docstring (__doc__), so this specification
  text is what --help must print.

CLI SURFACE (manual argv parsing in main(argv: list[str]) -> int, NOT argparse)
- Scan argv[1:]: an argument fully matching r'\+(\d+)(?:,(\d+))?' sets goto =
  (line, col-or-1); '-d'/'--debug' sets dbg; '--help' prints __doc__ and returns 0; '--' is
  skipped; any other argument becomes the edit path (last one wins).
- If not (stdin.isatty() and stdout.isatty()): print 'nano-py needs a terminal.' to stderr
  and return 1.
- Otherwise build Config() and State(cfg); os.environ.setdefault('ESCDELAY', '25');
  best-effort locale.setlocale(locale.LC_ALL, ''); write '\x1b[?2004h' (enable bracketed
  paste) to stdout; run curses.wrapper over a function applying curses.raw/nonl/noecho,
  scr.keypad(True) and best-effort curses.set_escdelay(25), constructing Editor(scr, cfg,
  state, path, goto).run(start_debug=dbg). The finally block restores sys.stdout/stderr/
  stdin to their dunder originals, builtins.input to the module-level saved _ORIG_INPUT,
  and writes '\x1b[?2004l'. Return 0. Guard: sys.exit(main(sys.argv)).

CONFIGURATION (class Config with __init__ and parse(text: str) -> None)
- State: flags set(), opts {'tabsize': 8, 'fill': -8} (tabsize clamped to >= 1 after all
  parsing), binds dict (starts as a copy of DEFAULT_BINDS).
- __init__ parses DEFAULT_RC, then the first existing file among $NANO_PY_RC,
  ~/.config/nano-py/nanorc and ~/.nanorc (utf-8, errors replaced, OSError ignored; only one
  rc file is loaded).
- parse(text) per non-empty line split on whitespace, '#' comments: 'set NAME [VAL]' stores
  tabsize/fill as ints (surrounding quotes stripped) or adds NAME to flags; 'unset NAME'
  discards from flags; 'bind KEY FUNC [MENU]' (menu defaults 'main', must be in MENUS =
  {'all','main','default'}; FUNC resolved through ALIASES then must exist in FUNCS; KEY
  normalized by norm_key); 'unbind KEY [MENU]' removes the binding.
- norm_key(s: str) -> str: single-char '^x' -> '^X'; 'M-x' -> 'M-X'; f-number -> uppercase;
  otherwise unchanged.
- DEFAULT_RC content (exact): set backup / saveonexit / positionlog / linenumbers /
  autoindent / historylog; set tabsize 4; bind ^X exit, ^S writeout, ^Z undo, ^Y redo, ^K
  cut, ^V paste, ^A mark, ^F whereis, ^R replace, ^I insert, M-W writeout, M-J justify,
  ^L refresh, M-H help (all menu 'all'); unbind ^J (all); bind ^D findnext and ^T gotoline
  (menu 'main'); a comment line, then 'set pyindent8'. Note 'pyindent8' is a distinct flag
  name: it does NOT enable the 'pyindent' behavior checked below.
- DEFAULT_BINDS (defaults before the rc file): ^X exit, ^O writeout, ^W whereis, ^\
  replace, ^U paste, ^K cut, ^G help, ^C curpos, ^_ and M-G gotoline, M-U undo, M-E redo,
  M-6 copy, M-A mark, M-J justify, ^L refresh, ^R insert, M-} indent, M-{ unindent, M-3
  comment, M-\ firstline, M-/ lastline, ^P up, ^N down, ^B left, ^F right, ^A home, ^E end,
  ^D delete, ^Y pageup, ^V pagedown, M-X togglehelp, F5 and M-D debug, M-I insert, M-W
  findnext, M-Q findprev. (DEFAULT_RC later rebinds ^S/^Z/^Y/^V/^A/^F/^R/^I and adds ^D/^T.)
- FIXED (non-rewritable key names): UP/DOWN/LEFT/RIGHT/HOME/END/PGUP/PGDN/DEL/BACKSPACE/
  ENTER/TAB/BTAB map to up/down/left/right/home/end/pageup/pagedown/delete/backspace/enter/
  tab/btab; CTRL-LEFT prevword, CTRL-RIGHT nextword, CTRL-HOME firstline, CTRL-END
  lastline. ALIASES: uncut->paste, prevpage->pageup, nextpage->pagedown.
- FUNCS maps every function name to its display label, e.g. exit Exit, writeout Write Out,
  whereis Where Is, findnext Next Match, findprev Prev Match, insert Insert File, curpos
  Location, gotoline Go To Line, togglehelp Toggle Help, btab Unindent, and the obvious
  Up/Down/Left/Right/Home/End/Delete/Page Up/Page Down/Cut/Copy/Paste/Mark/Help/Undo/Redo/
  Replace/Justify/Refresh/Indent/Unindent/Comment/First Line/Last Line/Prev Word/Next Word/
  Backspace/Enter/Tab/Debug labels. VERTICAL = {'up','down','pageup','pagedown'} (these
  keep the horizontal goal column). HINT_ORDER = [help, writeout, exit, debug, whereis,
  cut, paste, undo, replace, redo, mark, gotoline] drives the default hint bar.
- Recognized behavior flags (others are stored but unused): backup, saveonexit,
  positionlog, historylog, linenumbers, autoindent, tabstospaces, pyindent, nohighlight,
  nohelp; numeric opts tabsize and fill.

PERSISTENT STATE (class State)
- Directory $XDG_STATE_HOME or ~/.local/state plus 'nano-py', file state.json; in-memory
  data {'pos': {}, 'search': [], 'replace': []} merged from disk only when the loaded value
  matches the expected type; IO errors ignored.
- remember(key, value): remove existing equal entry, append, keep only the last 100.
- save(): atomically (tmp + os.replace) write pos (only with flag positionlog), search and
  replace (only with historylog); OSError swallowed.

SYNTAX HIGHLIGHTING
- TOK regex with named groups: comment '#.*'; str = an optional prefix of up to two chars
  from [rRbBuUfF] followed by one of the four quote forms (single, double, triple-single,
  triple-double); name [^\W\d]\w*; num = 0x/0o/0b hex-ish or decimal literals with
  underscores, optional exponent and j/J suffix, or a leading-dot float. DECO = r'\s*@[\w.]*'
  matches decorators.
- lex_line(line: str, state: Any) -> tuple[list[int], Any]: returns a per-character
  attribute list and the carried string state. Codes: 0 plain, 1 keyword (keyword.kwlist),
  2 builtin (non-underscore dir(builtins), suppressed when preceded by '.'), 3 string, 4
  comment, 5 number, 6 a name directly after 'def' or 'class', 7 decorator lead. Escapes
  (backslash) are skipped inside strings; an unterminated string colors to end-of-line and,
  when triple-quoted, carries its quote as state into the next line; a leading decorator
  match colors the @-lead. find_end(s, i, q) locates the closing quote (-1 when absent).
- cw(ch, col, ts): display width of one character: tabs take ts - col % ts cells, control
  characters and DEL take 2, everything else 1.

EDITOR (class Editor) - buffer and files
- __init__(self, scr, cfg, state, path: str | None = None, goto: Sequence | None = None):
  one-line buffer [''], cursor (y, x), scroll (top, left), goal column want=None, undo/redo
  stacks of (tuple(lines), y, x) snapshots capped at 1000, internal cutbuffer clip='',
  mark, msg, match, version counter, highlight caches keyed by (line, lexer-state) capped
  at 20000 entries, ts = cfg.opts['tabsize']; loads path when given and then positions to
  goto (1-based, clamped) or, with positionlog, to the saved [y, x] for the absolute path.
- load(path): read bytes; FileNotFoundError -> msg 'New File'; IsADirectoryError -> msg
  '"{path}" is a directory' and filename reset to None; OSError -> 'Error reading {path}:
  {strerror}' and filename None; decode utf-8 with surrogateescape; crlf is True when
  every newline is part of a CRLF pair (then normalize); trailing empty line dropped; msg
  'Read {n} line(s)'; saved snapshot recorded.
- write_file(path): body is '' when the buffer is exactly one empty line, else '\n'.join(
  lines) + '\n'; CRLF restored when crlf; with flag backup an existing file is first
  copy2'd to path + '~' (errors suppressed); written utf-8 with errors surrogateescape and
  newline=''; on success filename=path, modified=False, msg 'Wrote {n} line(s)'; OSError ->
  'Error writing {path}: {strerror}' and False.
- save(ask_name=True): prompt 'File Name to Write' (default current name), expanduser; a
  different existing path requires ask_yn 'File exists, OVERWRITE?' == 'y'; empty answer
  msg 'Cancelled'.
- f_exit: when modified, with saveonexit save directly (asking when unnamed) else ask_yn
  'Save modified buffer?'; sets running=False when safe.
- begin_edit(kind=None): push an undo snapshot unless kind equals the last edit's kind
  (coalescing typing as 'ins', backspace 'bs', delete 'del'); clears redo; sets modified
  and bumps version. f_undo/f_redo swap snapshots with messages 'Nothing to undo/redo' or
  'Undid/Redid action'.

EDITOR - editing commands
- insert_char, f_enter (autoindent copies the leading run of spaces/tabs; with pyindent it
  additionally appends one indent unit after a pre-'#' line ending in ':' and removes one
  unit after return/pass/break/continue/raise), f_tab (with an active selection -> indent;
  with pyindent and a space unit -> pad to the unit boundary; with tabstospaces -> pad to
  the tabsize boundary; else a literal tab), f_backspace/f_delete (joining lines at the
  boundaries), f_mark toggles the mark ('Mark Set'/'Mark Unset').
- unit(): tabstospaces -> ts spaces; pyindent -> detect_unit(); else tab.
  detect_unit(): tab when any line starts with a tab; else the minimum space indent of
  non-blank lines (that value when <= 8, else ts); else tab.
- sel_range()/sel_lines(): ordered mark-to-cursor region (None when equal), selection
  ending at column 0 of a later line excludes that line.
- cut (^K) via _region_or_line: with a selection delete and take it; otherwise take the
  whole current line plus newline (an only line becomes ''); consecutive cuts chain into
  the cutbuffer; copy (M-6) is the same without deletion; paste (^U) inserts the
  cutbuffer (msg 'Cutbuffer is empty' when blank).
- f_indent/f_unindent (also Shift-Tab) prefix/suffix-strip one unit over the selected
  lines, adjusting cursor and mark; unindent removes one tab or up to ts spaces (unit
  length for a space unit); blank lines skipped when indenting.
- f_comment (M-3): over the selected (or current) non-blank lines: when every lstrip'd
  line starts with '#', remove '#' or '# ' (adjusting the cursor when after the comment);
  otherwise insert '# ' at the minimum indent.
- f_justify: paragraph = the cursor's block of consecutive lines with the same quote
  prefix (regex: optional [ \t] then repeats of one of ! # % : ; > | } or //) and
  non-blank bodies; wrap width = max(10, W + fill) when fill <= 0 else fill; first line
  keeps its lead, continuation lines reuse the lead of the second line; single spaces
  between words; cursor to the end of the output; 'Nothing to justify' when no paragraph.
- f_insert (also M-I): prompt 'File to insert', read binary, decode utf-8 surrogateescape,
  normalize CRLF, insert; msg 'Read {n} lines' or 'Error reading {path}: {strerror}'.

EDITOR - movement, search, replace
- vmove keeps the goal column (want) across vertical moves; pageup/pagedown move by the
  text height less one, adjusting top first; left/right wrap across line boundaries;
  home/end/firstline (M-\)/lastline (M-/); next/prev word treat alnum + '_' as word
  characters; f_gotoline prompts 'Enter line number, column number' (first two ints found;
  negative line counts from the end); f_curpos msg 'line %d/%d (%d%%), col %d/%d (%d%%),
  char %d/%d (%d%%)'; f_refresh clears the screen; f_togglehelp flips the hint rows.
- compile_search: re.escape unless Regexp, re.IGNORECASE unless Case Sens; compile errors
  msg 'Bad regex: {e}'. search() wraps in both directions (the current line is searched
  from just after the cursor, wrapping to the start; the final wrap pass accepts only
  matches at or before the original position) and reports whether it wrapped.
  search_next moves and highlights the match (self.match = (line, start, end)); not found
  -> '"{pat}" not found'; wrapped -> 'Search Wrapped'.
- Prompt toggles: M-C Case Sens, M-R Regexp, M-B Backwards (sflags dict, all default
  False); prompt history from state.data['search'/'replace'].
- f_replace: prompt 'Search (to replace)' then 'Replace with'; iterate matches from the
  cursor wrapping once back to the start position; each hit ask_yn 'Replace this
  instance?' with All; replacements use m.expand(rep) in Regexp mode (expand errors fall
  back to the literal text); zero-width matches advance by one; msg 'Replaced {n}
  occurrence(s)' or 'No replacements'.

EDITOR - rendering, colors, keyboard
- init_colors(): attribute fallbacks (A_REVERSE/A_BOLD/A_DIM mixes) and, when colors are
  available, init_pair 1-14: keywords magenta+bold, builtins cyan, strings green, comments
  dim gray (color 244 with 256 colors else blue), numbers yellow, def/class names
  yellow+bold, decorators magenta+bold; A_match black on yellow, A_cur black on green,
  A_err white on red+bold, A_red red+bold, A_chg yellow+bold, A_gut gray, A_ok green+bold.
- draw(prompt=None, hint=None): when the debugger is active it renders DebugUI.body;
  otherwise draw_text: reversed title row ' nano-py {VERSION}   {filename or New Buffer}'
  plus '  [Modified]' when dirty, right-aligned '{line+1}/{lines},{col+1} '; optional
  line-number gutter (width len(str(n)) + 1) under flag linenumbers; vertical scrolling
  keeps the cursor row inside the text height (st - 1), horizontal scrolling by display
  columns keeps the cursor column inside W - gutter. Status row: the prompt line (label +
  text, scrolled, bold) when prompting, else the debugger status, else the centered
  reversed message '[ {msg} ]'. Hint rows hr: 2 when showhelp and H >= 12 else 0 (1 while
  the debugger shows hints); draw_hints lays out (key, label) pairs in one or two rows.
  'Too small' when H < 5 or W < 12; cursor hidden except while editing/prompting.
- line_cells(idx, sel, match, maxcol): expands tabs to the tabstop, control characters to
  '^' + chr(code + 64) (DEL as '^?'), lone surrogates to '?'; selection in A_REVERSE
  (including one virtual cell past end-of-line), the current match in A_match; highlight
  attributes from row_attrs (cached per (line, lexer state) keyed off the buffer version).
- read_key(): scr.get_wch; a printable str returns (None, ch); ESC dispatches
  read_escape (30 ms sub-timeout): bare ESC, Alt combos ('M-' + upper), CSI sequences are
  consumed up to 8 chars; the paste opener ESC[200~ collects read_paste until ESC[201~
  (300 ms per char) normalizing \r\n and \r to \n -> ('PASTE', text); \r/\n ENTER, \t TAB,
  8/127 BACKSPACE, NUL '^@', control chars '^' + chr(o + 64); curses keys map through
  KEYMAP (arrows, home/end, pgup/pgdn, dc/ic/backspace/enter/btab, resize, keypad corners
  A1/C1/A3/C3), KEY_F0+n -> 'F{n}', terminfo names kLFT5/kRIT5/kHOM5/kEND5 -> CTRL-LEFT/
  RIGHT/HOME/END; unknown -> 'KEY'; timeout -> ('TIMEOUT', None). _getw(ms) temporarily
  sets the window timeout.
- handle(name, ch): PASTE inserts the text (cut_chain cleared); a plain character resets
  the goal column and cut chain then inserts; otherwise look up cfg.binds then FIXED and
  call f_{func}; cut_chain survives only for 'cut'; the goal column survives only for
  VERTICAL functions; finally clamp y/x.
- run(start_debug=False): optionally f_debug immediately; loop draw + read_key (TIMEOUT
  and RESIZE redraw without clearing msg); handler exceptions set msg 'Internal error:
  %r' and append a timestamped traceback to state_dir/crash.log; finally persist():
  positionlog records [y, x] per absolute filename (refreshed to the end, capped 200) and
  State.save().

EDITOR - prompts and help
- prompt(label, default='', hist=None, toggles=None, tstate=None): full in-prompt editing
  (insert, backspace, DEL/^D, ^B/^F/home/end arrows, ^K kill-to-end, Up/Down history,
  pasted newlines become spaces, toggle keys flip tstate booleans shown as ' [Name]'
  suffixes in the label); ENTER accepts; ^C/ESC -> None.
- ask_yn(msg, allow_all=False): keys y/n (and a with allow_all); ^C/ESC -> None.
- show_text(title, text): full-screen pager; textwrap.wrap per line at max(10, W - 1)
  with a subsequent indent of min(lead + 2, W // 2); scroll with Up/Down (also k/j),
  PgUp/PgDn (also space), Home/End; reversed title bar ' {title}' and footer ' Up/Down
  PgUp/PgDn Home/End: scroll    q/Esc: close'; close on ESC, ^C, ^X, ENTER, q, Q.
- help_text(): 'nano-py {VERSION} - help' header; movement and editing summaries (Tab
  indents to the file's style, Shift-Tab/M-{ unindents, M-} indents, M-3 comments, all
  block-aware; bracketed paste avoids autoindent mangling); the binding table from
  cfg.binds grouped by function label (btab excluded); the note that Tab and ^I are the
  same byte so 'insert file' lives on M-I; the prompt toggles; then a DEBUGGER section
  enumerating all debugger keys. f_help (and '?' inside the debugger) shows it.

DEBUGGER ENGINE (class DebugEngine)
- f_debug (M-D/F5) builds the source ('\n'.join(lines) + '\n'), fname (absolute path or
  '<unnamed>'), and, when the source matches r'\b(argv|argparse)\b', prompts
  'Command-line arguments' (answer remembered across runs; shlex.split with a plain
  split() fallback on ValueError). Compile failures: SyntaxError moves the cursor to
  (lineno, offset - 1) with msg 'SyntaxError: {msg} (line {n})'; others 'Cannot compile:
  {e}'. Success constructs DebugEngine + DebugUI and runs it.
- DebugEngine(source, fname, args=()): three queues (q_ui events to the UI, q_cmd
  commands, q_in program input), an OutBuf, breakpoint sets bps/temp, mode 'step', and
  two reprlib.Repr configs: short (maxstring/maxother 60, list/tuple/set/deque/array 8,
  dict 6, level 3) and long (500, 40, 30, level 5, truncated to 2000 chars).
- compile(): compile(source, fname, 'exec', dont_inherit=True) under suppressed warnings.
- install(): save and replace sys.stdout/stderr (OutStream into the shared OutBuf, kinds
  0/1), sys.stdin (InStream), builtins.input (writes the prompt to the output buffer,
  EOFError when the UI cancels), sys.argv = [fname] + args; sys.path gets the source
  directory (or cwd) prepended; a fresh __main__ ModuleType with __file__, __builtins__,
  __doc__ None and __name__ '__main__' replaces sys.modules['__main__']; linecache.cache
  is seeded with the source lines so tracebacks show real code. restore(streams=True)
  undoes all of it.
- start(): daemon thread named 'nano-py-debuggee' running _run. stop(): request stop,
  queue ('stop',) and a None input, join(1.0); if still alive raise DebugStop (a
  BaseException) into the thread via ctypes PyThreadState_SetAsyncExc and join(0.5);
  returns whether the thread ended.
- _run(): sys.settrace(_gtrace) then exec; DebugStop -> ('stopped', None); SystemExit ->
  ('exit', e.code); any other BaseException: walk the traceback to frames whose
  co_filename equals fname, format it (fallback repr), snapshot the deepest matching
  frame; finally settrace(None) and put ('done', kind, payload, post-mortem snapshot).
- _gtrace traces only frames of this file; _ltrace pauses on 'line' when the lineno is a
  breakpoint or temp breakpoint, mode is 'step', or mode is 'next' in the same frame;
  'return' events reset next/out modes to step. _pause(frame): clear temp, emit
  ('pause', snapshot), then block for a command: step, next/out (remember the frame),
  cont, to LINENO (temp breakpoint), stop (raise DebugStop).
- _vars(d): skip dunders; mark module/function/builtin/method/type values hidden; short
  repr (failure -> '<repr failed>'); a long repr when the short one contains '...';
  tuples (name, type name, short, long, hidden). snapshot(frame, lineno): dict with line,
  func, stack (matching frames as (name, lineno)), locals (None at module level),
  globals and the frame id.
- OutBuf: thread-safe list of [text, kind] rows (0 stdout, 1 stderr, 2 notes); write
  normalizes \r\n to \n and treats a lone \r as carriage-return (last segment wins);
  capped at 5000 rows (drop the oldest 1000); a version counter signals redraws; note()
  appends a highlighted row. OutStream wraps it (encoding utf-8, errors replace, isatty
  False, fileno -> io.UnsupportedOperation('fileno'), reconfigure no-op). InStream:
  readline pulls one line through the engine's ask_input (None -> '' = EOF), read drains
  to EOF, iterator protocol, fileno unsupported.

DEBUGGER UI (class DebugUI)
- Panes NAMES ['Source', 'Locals', 'Globals', 'Output']; states running/paused/input/
  finished; focus cycles with Tab/BTab or keys '1'-'4'; layout: source height =
  max(3, avail * 2 // 5), the rest split with pane height max(1, rest // 3) for locals
  and globals and the remainder for output.
- Source pane: header 'Source' plus the stack joined with ' < ' (function:line,
  '<module>' shown as 'module'); gutter columns breakpoint marker '*' (red) and current
  line '>' with the line number; the executing line highlighted A_cur (A_err after an
  exception); an independent cursor (vline) navigable when focused.
- Locals/Globals panes: rows '*name = value' (star = changed since the last pause,
  detected by comparing short reprs; locals diffed only within the same frame id);
  functions/modules hidden unless 'v'; Enter opens the full (long) repr via show_text;
  module-level locals show the note '(module level - the variables are the Globals)'.
- Output pane: OutBuf rows, stderr red and notes dim; scrolls from the end (out_off).
- Status line: transient notes, else the focused variable 'name: type = value', else
  'No debugger snapshot yet', 'Running...  (q or ^C stops the program)', 'Waiting for
  program input', the finish text, or 'Paused at line {n} in {func}()' plus
  '   [auto-step {delay:.2f}s]' while auto-stepping.
- Keys: q/Q, ^C, ESC, F10 quit; s/F7 step into; n/F8 step over; r/F9 step out; c/F5
  continue; t run to the source-cursor line; b toggle a breakpoint on that line; a
  auto-step (delay 0.4 s; '+'/'=' divide by 1.5, floor 0.03; '-' multiply by 1.5, cap
  5.0, both showing a note); v show all variables; '?' opens the DEBUGGER help section;
  Up/Down/PgUp/PgDn (page = 8)/Home/End navigate the focused pane.
- Events from the engine queue: 'pause' -> diff and store the snapshot, paused; 'input'
  -> prompt 'Program input' (cancel answers None = EOF; an answer is echoed to the
  output buffer and delivered to the program); 'done' -> finished: an exception writes
  the traceback as stderr rows and sets 'Program stopped by an exception - variables
  shown as they were at the error' with post-mortem highlighting; SystemExit notes
  '[exit {code}]' with 'Program exited ({code}). q: back to the editor'; a stop notes
  '[stopped]' with 'Stopped'; normal completion notes '[program finished]' with 'Program
  finished - final global values shown. q: back to the editor'.
- run(): install + start the engine, set the editor key timeout to 50 ms, loop pumping
  events, auto-stepping when due, redrawing on events or output changes, and handling
  keys; on quit stop the engine, restore streams (only when the stop succeeded), reset
  the timeout to -1, and finally park the editor cursor on the last snapshot's line.

EDGE CASES & ERROR HANDLING
- Files keep their CRLF style when every newline is CRLF; content that is not valid
  UTF-8 round-trips through surrogateescape; a read-only or unwritable path surfaces as
  'Error writing {path}: {strerror}' without data loss; the backup copy failure is
  suppressed; the state file is best-effort and never fatal.
- The undo history is bounded (1000 snapshots) and coalesces runs of typing, backspace
  and delete; restoring recomputes the modified flag against the last saved snapshot.
- Search treats an empty pattern as reuse of the last pattern; gotoline accepts negative
  line numbers (from the end) and clamps everything; the debugger never traces frames
  from other files; program stdout/stderr are capped at 5000 lines.
- KeyboardInterrupt at the main loop surfaces as '^C' from read_key (curses raw mode) and
  cancels prompts; internal handler exceptions are caught, shown as 'Internal error:
  {exc!r}' and logged to crash.log.

NON-FUNCTIONAL
- Single-threaded UI with one daemon debuggee thread communicating exclusively through
  three queues; all UI mutations happen on the curses thread; bracketed paste is enabled
  and disabled around the session; ESCDELAY is forced to 25 ms for snappy escape
  handling; highlighting is cached per (line text, lexer state) and invalidated by a
  buffer version counter; the whole editor degrades to monochrome when colors are absent
  and to a 'Too small' message on tiny terminals."""

from __future__ import annotations
import builtins
import contextlib
import ctypes
import curses
import io
import json
import keyword
import linecache
import locale
import os
import queue
import re
import reprlib
import shlex
import shutil
import sys
import textwrap
import threading
import time
import traceback
import types
from typing import Any, Callable, Iterable, NoReturn, Sequence, cast
import warnings


VERSION: str = "1.0"
_ORIG_INPUT = builtins.input
DEFAULT_RC: str = """
set backup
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
# --- nano-py extras (safe to delete) ---
set pyindent8
"""
FUNCS: dict[str, str] = {
    "exit": "Exit",
    "writeout": "Write Out",
    "savefile": "Save",
    "whereis": "Where Is",
    "findnext": "Next Match",
    "findprev": "Prev Match",
    "replace": "Replace",
    "paste": "Paste",
    "cut": "Cut",
    "copy": "Copy",
    "mark": "Mark",
    "help": "Help",
    "curpos": "Location",
    "gotoline": "Go To Line",
    "undo": "Undo",
    "redo": "Redo",
    "justify": "Justify",
    "refresh": "Refresh",
    "insert": "Insert File",
    "indent": "Indent",
    "unindent": "Unindent",
    "comment": "Comment",
    "firstline": "First Line",
    "lastline": "Last Line",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "delete": "Delete",
    "pageup": "Page Up",
    "pagedown": "Page Down",
    "togglehelp": "Toggle Help",
    "debug": "Debug",
    "prevword": "Prev Word",
    "nextword": "Next Word",
    "backspace": "Backspace",
    "enter": "Enter",
    "tab": "Tab",
    "btab": "Unindent",
}
ALIASES: dict[str, str] = {"uncut": "paste", "prevpage": "pageup", "nextpage": "pagedown", "curpos": "curpos"}
MENUS: set[str] = {"all", "main", "default"}
DEFAULT_BINDS: dict[str, str] = {
    "^X": "exit",
    "^O": "writeout",
    "^W": "whereis",
    "^\\": "replace",
    "^U": "paste",
    "^K": "cut",
    "^G": "help",
    "^C": "curpos",
    "^_": "gotoline",
    "M-G": "gotoline",
    "M-U": "undo",
    "M-E": "redo",
    "M-6": "copy",
    "M-A": "mark",
    "M-J": "justify",
    "^L": "refresh",
    "^R": "insert",
    "M-}": "indent",
    "M-{": "unindent",
    "M-3": "comment",
    "M-\\": "firstline",
    "M-/": "lastline",
    "^P": "up",
    "^N": "down",
    "^B": "left",
    "^F": "right",
    "^E": "end",
    "^A": "home",
    "^D": "delete",
    "^V": "pagedown",
    "^Y": "pageup",
    "M-X": "togglehelp",
    "F5": "debug",
    "M-D": "debug",
    "M-I": "insert",
    "M-W": "findnext",
    "M-Q": "findprev",
}
FIXED: dict[str, str] = {
    "UP": "up",
    "DOWN": "down",
    "LEFT": "left",
    "RIGHT": "right",
    "HOME": "home",
    "END": "end",
    "PGUP": "pageup",
    "PGDN": "pagedown",
    "DEL": "delete",
    "BACKSPACE": "backspace",
    "ENTER": "enter",
    "TAB": "tab",
    "BTAB": "btab",
    "CTRL-LEFT": "prevword",
    "CTRL-RIGHT": "nextword",
    "CTRL-HOME": "firstline",
    "CTRL-END": "lastline",
}
VERTICAL: set[str] = {"up", "down", "pageup", "pagedown"}
HINT_ORDER: list[str] = [
    "help",
    "writeout",
    "exit",
    "debug",
    "whereis",
    "cut",
    "paste",
    "undo",
    "replace",
    "redo",
    "mark",
    "gotoline",
]


def norm_key(s: str) -> str:
    s = s.strip()
    if s.startswith("^") and len(s) == 2:
        return "^" + s[1].upper()
    if s[:2].upper() == "M-" and len(s) == 3:
        return "M-" + s[2].upper()
    if re.fullmatch(r"[Ff]\d+", s):
        return s.upper()
    return s


class Config:
    def __init__(self) -> None:
        self.flags = set()
        self.opts = {"tabsize": 8, "fill": -8}
        self.binds = dict(DEFAULT_BINDS)
        self.parse(DEFAULT_RC)
        home = os.path.expanduser("~")
        for p in (
            os.environ.get("NANO_PY_RC"),
            os.path.join(home, ".config", "nano-py", "nanorc"),
            os.path.join(home, ".nanorc"),
        ):
            if p and os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        self.parse(f.read())
                except OSError:
                    pass
                break
        self.opts["tabsize"] = max(1, self.opts["tabsize"])

    def parse(self, text: str) -> None:
        for raw in text.splitlines():
            parts = raw.strip().split()
            if not parts or parts[0].startswith("#"):
                continue
            cmd = parts[0]
            if cmd == "set" and len(parts) >= 2:
                name = parts[1]
                if name in ("tabsize", "fill") and len(parts) > 2:
                    with contextlib.suppress(ValueError):
                        self.opts[name] = int(parts[2].strip('"'))
                else:
                    self.flags.add(name)
            elif cmd == "unset" and len(parts) >= 2:
                self.flags.discard(parts[1])
            elif cmd == "bind" and len(parts) >= 3:
                fn = ALIASES.get(parts[2], parts[2])
                menu = parts[3] if len(parts) > 3 else "main"
                if menu in MENUS and fn in FUNCS:
                    self.binds[norm_key(parts[1])] = fn
            elif cmd == "unbind" and len(parts) >= 2:
                menu = parts[2] if len(parts) > 2 else "main"
                if menu in MENUS:
                    self.binds.pop(norm_key(parts[1]), None)


class State:
    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
        self.dir = os.path.join(base, "nano-py")
        self.file = os.path.join(self.dir, "state.json")
        self.data: dict[str, Any] = {"pos": {}, "search": [], "replace": []}
        try:
            with open(self.file, encoding="utf-8") as f:
                d = json.load(f)
            for k in self.data:
                if isinstance(d.get(k), type(self.data[k])):
                    self.data[k] = d[k]
        except (OSError, ValueError):
            pass

    def remember(self, key: str, value: Any) -> None:
        lst: list[Any] = self.data[key]
        if value in lst:
            lst.remove(value)
        lst.append(value)
        del lst[:-100]

    def save(self) -> None:
        out = {"pos": {}, "search": [], "replace": []}
        if "positionlog" in self.cfg.flags:
            out["pos"] = self.data["pos"]
        if "historylog" in self.cfg.flags:
            out["search"] = self.data["search"]
            out["replace"] = self.data["replace"]
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = self.file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(out, f)
            os.replace(tmp, self.file)
        except OSError:
            pass


KW = set(keyword.kwlist)
BUILTINS: set[Any] = {n for n in dir(builtins) if not n.startswith("_")}
# fmt: on
TOK = re.compile(
    r"(?P<comment>#.*)"
    r"|(?P<str>(?P<pfx>[rRbBuUfF]{0,2})(?P<q>'''|\"\"\"|'|\"))"
    r"|(?P<name>[^\W\d]\w*)"
    r"|(?P<num>(?<![\w.])(?:0[xXoObB][0-9a-fA-F_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[jJ]?))"
)  # editor: '''

DECO = re.compile(r"\s*@[\w.]*")


def find_end(s: str, i: int, q: str) -> int:
    n = len(s)
    ql = len(q)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == q[0] and s.startswith(q, i):
            return i + ql
        i += 1
    return -1


def lex_line(line: str, state: Any) -> tuple[list[int], Any]:
    n = len(line)
    at = [0] * n
    i = 0
    if state:
        j = find_end(line, 0, state)
        if j < 0:
            return [3] * n, state
        at[0:j] = [3] * j
        i = j
        state = None
    elif n:
        m0 = DECO.match(line)
        if m0:
            at[0 : m0.end()] = [7] * m0.end()
            i = m0.end()
    prev = None
    while i < n:
        m = TOK.search(line, i)
        if not m:
            break
        kind = m.lastgroup
        if kind in ("pfx", "q"):
            kind = "str"
        s, e = m.span()
        if kind == "comment":
            at[s:n] = [4] * (n - s)
            break
        if kind == "str":
            q = m.group("q")
            end = find_end(line, e, q)
            if end < 0:
                at[s:n] = [3] * (n - s)
                if len(q) == 3:
                    state = q
                break
            at[s:end] = [3] * (end - s)
            i = end
            prev = None
            continue
        if kind == "name":
            w = m.group()
            if w in KW:
                at[s:e] = [1] * (e - s)
            elif prev in ("def", "class"):
                at[s:e] = [6] * (e - s)
            elif w in BUILTINS and not (s > 0 and line[s - 1] == "."):
                at[s:e] = [2] * (e - s)
            prev = w
        else:
            at[s:e] = [5] * (e - s)
            prev = None
        i = e
    return at, state


def cw(ch: str, col: Any, ts: Any):
    if ch == "\t":
        return ts - col % ts
    if ch < " " or ch == "\x7f":
        return 2
    return 1


KEYMAP: dict[Any, str] = {
    curses.KEY_UP: "UP",
    curses.KEY_DOWN: "DOWN",
    curses.KEY_LEFT: "LEFT",
    curses.KEY_RIGHT: "RIGHT",
    curses.KEY_HOME: "HOME",
    curses.KEY_END: "END",
    curses.KEY_PPAGE: "PGUP",
    curses.KEY_NPAGE: "PGDN",
    curses.KEY_DC: "DEL",
    curses.KEY_IC: "INS",
    curses.KEY_BACKSPACE: "BACKSPACE",
    curses.KEY_ENTER: "ENTER",
    curses.KEY_BTAB: "BTAB",
    curses.KEY_RESIZE: "RESIZE",
    curses.KEY_A1: "HOME",
    curses.KEY_C1: "END",
    curses.KEY_A3: "PGUP",
    curses.KEY_C3: "PGDN",
}
KEYNAMES: dict[str, str] = {"kLFT5": "CTRL-LEFT", "kRIT5": "CTRL-RIGHT", "kHOM5": "CTRL-HOME", "kEND5": "CTRL-END"}


class DebugStop(BaseException):
    pass


class OutBuf:
    def __init__(self) -> None:
        self.lines: list[list[Any]] = [["", 0]]
        self.lock = threading.Lock()
        self.version = 0

    def write(self, s: str, kind: int = 0) -> None:
        if not s:
            return
        with self.lock:
            parts = s.replace("\r\n", "\n").split("\n")
            for i, p in enumerate(parts):
                if i:
                    self.lines.append(["", kind])
                cur = self.lines[-1]
                cur[0] = p.rsplit("\r", 1)[-1] if "\r" in p else cur[0] + p
                cur[1] = kind
            if len(self.lines) > 5000:
                del self.lines[:1000]
            self.version += 1

    def note(self, text: str) -> None:
        with self.lock:
            if self.lines[-1][0] == "":
                self.lines.pop()
            self.lines.append([text, 2])
            self.lines.append(["", 0])
            self.version += 1


class OutStream:
    encoding = "utf-8"
    errors = "replace"

    def __init__(self, buf: OutBuf, kind: int) -> None:
        self.buf, self.kind = buf, kind

    def write(self, s: str) -> int:
        s = str(s)
        self.buf.write(s, self.kind)
        return len(s)

    def writelines(self, seq: Iterable[Any]) -> None:
        for s in seq:
            self.write(s)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def fileno(self) -> NoReturn:
        msg = "fileno"
        raise io.UnsupportedOperation(msg)

    def reconfigure(self, **kw: Any) -> None:
        pass


class InStream:
    encoding = "utf-8"

    def __init__(self, eng: Any) -> None:
        self.eng = eng

    def readline(self, size: int = -1) -> str:
        s = self.eng.ask_input()
        return "" if s is None else s + "\n"

    def read(self, size: int = -1) -> str:
        out = []
        while True:
            line = self.readline()
            if not line:
                break
            out.append(line)
        return "".join(out)

    def __iter__(self):
        return self

    def __next__(self) -> Any:
        line = self.readline()
        if not line:
            raise StopIteration
        return line

    def isatty(self) -> bool:
        return False

    def readable(self) -> bool:
        return True

    def fileno(self) -> NoReturn:
        msg = "fileno"
        raise io.UnsupportedOperation(msg)

    def close(self) -> None:
        pass


class DebugEngine:
    def __init__(self, source: str, fname: str, args: tuple[Any, ...] = ()) -> None:
        self.source, self.fname, self.args = source, fname, list(args)
        self.q_ui, self.q_cmd, self.q_in = queue.Queue(), queue.Queue(), queue.Queue()
        self.out = OutBuf()
        self.bps, self.temp = set(), set()
        self.mode, self.step_frame, self.stop_req = "step", None, False
        self.thread = None
        self.code: types.CodeType | None = None
        self.saved: dict[str, Any] | None = None
        self.R = reprlib.Repr()
        self.R.maxstring = self.R.maxother = 60
        self.R.maxlist = self.R.maxtuple = self.R.maxset = self.R.maxdeque = self.R.maxarray = 8
        self.R.maxdict = 6
        self.R.maxlevel = 3
        self.RL = reprlib.Repr()
        self.RL.maxstring = self.RL.maxother = 500
        self.RL.maxlist = self.RL.maxtuple = self.RL.maxset = self.RL.maxarray = 40
        self.RL.maxdict = 30
        self.RL.maxlevel = 5

    def compile(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.code: types.CodeType = compile(self.source, self.fname, "exec", dont_inherit=True)

    def install(self) -> None:
        self.saved: dict[str, Any] | None = dict(
            out=sys.stdout,
            err=sys.stderr,
            inp=sys.stdin,
            input=builtins.input,
            argv=sys.argv,
            main=sys.modules.get("__main__"),
        )
        self.pdir = os.path.dirname(self.fname) if os.path.isabs(self.fname) else ""
        sys.stdout = OutStream(self.out, 0)
        sys.stderr = OutStream(self.out, 1)
        sys.stdin = InStream(self)
        builtins.input = cast("Any", self._input)
        sys.argv = [self.fname] + self.args
        sys.path.insert(0, self.pdir or os.getcwd())
        self.mod = types.ModuleType("__main__")
        self.mod.__dict__.update({
            "__file__": self.fname,
            "__builtins__": builtins,
            "__doc__": None,
            "__name__": "__main__",
        })
        sys.modules["__main__"] = self.mod
        linecache.cache[self.fname] = (len(self.source), None, self.source.splitlines(True), self.fname)

    def restore(self, streams: bool = True) -> None:
        s = self.saved
        if not s:
            return
        if streams:
            sys.stdout, sys.stderr, sys.stdin = s["out"], s["err"], s["inp"]
            builtins.input = s["input"]
        sys.argv = s["argv"]
        if s["main"] is not None:
            sys.modules["__main__"] = s["main"]
        with contextlib.suppress(ValueError):
            sys.path.remove(self.pdir or os.getcwd())
        linecache.cache.pop(self.fname, None)
        self.saved = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="nano-py-debuggee", daemon=True)
        self.thread.start()

    def stop(self) -> bool:
        self.stop_req = True
        self.q_cmd.put(("stop",))
        self.q_in.put(None)
        t = self.thread
        if t and t.is_alive():
            t.join(1.0)
            if t.is_alive():
                with contextlib.suppress(Exception):
                    ident = t.ident
                    if ident is not None:
                        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(ident), ctypes.py_object(DebugStop))
                t.join(0.5)
        return not (t and t.is_alive())

    def cmd(self, *c: Any) -> None:
        self.q_cmd.put(c)

    def poll(self):
        evs = []
        while True:
            try:
                evs.append(self.q_ui.get_nowait())
            except queue.Empty:
                return evs

    def ask_input(self):
        if self.stop_req:
            raise DebugStop
        self.q_ui.put(("input",))
        s = self.q_in.get()
        if self.stop_req:
            raise DebugStop
        return s

    def _input(self, prompt: object = "", /) -> str:
        if prompt:
            self.out.write(str(prompt))
        s = self.ask_input()
        if s is None:
            msg = "EOF when reading a line"
            raise EOFError(msg)
        return s

    def _exec(self) -> None:
        assert self.code is not None
        exec(self.code, self.mod.__dict__)

    def _run(self) -> None:
        result, pm = ("finished", None), None
        try:
            sys.settrace(self._gtrace)
            self._exec()
        except DebugStop:
            result = ("stopped", None)
        except SystemExit as e:
            result = ("exit", e.code)
        except BaseException:
            sys.settrace(None)
            et, ev, tb = sys.exc_info()
            while tb is not None and tb.tb_frame.f_code.co_filename != self.fname:
                tb = tb.tb_next
            last = None
            t2 = tb
            while t2 is not None:
                if t2.tb_frame.f_code.co_filename == self.fname:
                    last = t2
                t2 = t2.tb_next
            try:
                text = "".join(traceback.format_exception(et, ev, tb))
            except Exception:
                text = repr(ev)
            if last is not None:
                pm = self.snapshot(last.tb_frame, last.tb_lineno)
            result = ("error", text)
        finally:
            sys.settrace(None)
        if pm is None:
            pm = self.snapshot(None, None)
        self.q_ui.put(("done", result[0], result[1], pm))

    def _gtrace(self, frame: Any, event: Any, arg: Any):
        if frame.f_code.co_filename != self.fname:
            return None
        if self.stop_req:
            raise DebugStop
        return self._ltrace

    def _ltrace(self, frame: Any, event: Any, arg: Any):
        if self.stop_req:
            raise DebugStop
        if event == "line":
            ln = frame.f_lineno
            m = self.mode
            if ln in self.bps or ln in self.temp or m == "step" or (m == "next" and frame is self.step_frame):
                self._pause(frame)
        elif event == "return" and self.mode in ("next", "out") and frame is self.step_frame:
            self.mode = "step"
        return self._ltrace

    def _pause(self, frame: Any) -> None:
        self.temp = set()
        self.q_ui.put(("pause", self.snapshot(frame, frame.f_lineno)))
        c = self.q_cmd.get()
        if c[0] == "stop" or self.stop_req:
            raise DebugStop
        if c[0] == "step":
            self.mode = "step"
        elif c[0] in ("next", "out"):
            self.mode, self.step_frame = c[0], frame
        elif c[0] == "cont":
            self.mode = "cont"
        elif c[0] == "to":
            self.mode, self.temp = "cont", {c[1]}

    def _vars(self, d: dict[str, Any]):
        out = []
        for k, v in list(d.items()):
            k = str(k)
            if k.startswith("__") and k.endswith("__"):
                continue
            hidden = isinstance(
                v, (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, types.MethodType, type)
            )
            try:
                s = self.R.repr(v)
            except Exception:
                s = "<repr failed>"
            long = None
            if "..." in s:
                try:
                    long = self.RL.repr(v)[:2000]
                except Exception:
                    long = None
            out.append((k, type(v).__name__, s, long, hidden))
        return out

    def snapshot(self, frame: Any, lineno: int | None):
        if frame is None:
            return dict(line=None, func="<module>", stack=[], locals=None, globals=self._vars(self.mod.__dict__), fid=0)
        stack, f = [], frame
        while f is not None:
            if f.f_code.co_filename == self.fname:
                stack.append((f.f_code.co_name, lineno if f is frame else f.f_lineno))
            f = f.f_back
        loc = frame.f_locals
        is_mod = loc is frame.f_globals or frame.f_code.co_name == "<module>"
        return dict(
            line=lineno,
            func=frame.f_code.co_name,
            stack=stack,
            locals=None if is_mod else self._vars(loc),
            globals=self._vars(frame.f_globals),
            fid=id(frame),
        )


class Editor:
    def __init__(
        self, scr: Any, cfg: Any, state: Any, path: str | None = None, goto: Sequence[Any] | None = None
    ) -> None:
        self.scr, self.cfg, self.state = scr, cfg, state
        self.ts = cfg.opts["tabsize"]
        self.lines = [""]
        self.y = self.x = self.top = self.left = 0
        self.want = None
        self.filename = None
        self.modified = False
        self.crlf = False
        self.undo, self.redo = [], []
        self.last_kind = None
        self.version = 0
        self.saved = tuple(self.lines)
        self.mark = None
        self.clip = ""
        self.cut_chain = False
        self.msg = ""
        self.match = None
        self.running = True
        self.dbg = None
        self.dbg_args = ""
        self.sflags = {"Case Sens": False, "Regexp": False, "Backwards": False}
        self.last_pat = ""
        self.hl_cache, self.hl_ver, self.hl_rows, self.hl_states = {}, -1, [], [None]
        self.hl_on = "nohighlight" not in cfg.flags
        self.kto = -1
        self.th = 10
        self.H = self.W = 0
        self.showhelp = "nohelp" not in cfg.flags
        self.init_colors()
        if path:
            self.load(path)
            if goto:
                self.y = min(max(goto[0] - 1, 0), len(self.lines) - 1)
                self.x = min(max(goto[1] - 1, 0), len(self.lines[self.y]))
            elif "positionlog" in cfg.flags:
                p = state.data["pos"].get(os.path.abspath(path))
                if p and len(p) == 2:
                    self.y = min(max(int(p[0]), 0), len(self.lines) - 1)
                    self.x = min(max(int(p[1]), 0), len(self.lines[self.y]))

    # ---- colours
    def init_colors(self) -> None:
        R, B = curses.A_REVERSE, curses.A_BOLD
        self.A_match = R | B
        self.A_cur = R
        self.A_err = R | B
        self.A_red = B
        self.A_chg = B
        self.A_gut = curses.A_DIM
        self.hl_attr = [0, B, 0, 0, curses.A_DIM, 0, B, B]
        try:
            if not curses.has_colors():
                return
            curses.use_default_colors()
            c = curses
            gray = 244 if c.COLORS >= 256 else c.COLOR_BLUE
            specs = {
                1: (c.COLOR_MAGENTA, -1),
                2: (c.COLOR_CYAN, -1),
                3: (c.COLOR_GREEN, -1),
                4: (gray, -1),
                5: (c.COLOR_YELLOW, -1),
                6: (c.COLOR_YELLOW, -1),
                7: (c.COLOR_MAGENTA, -1),
                8: (c.COLOR_BLACK, c.COLOR_YELLOW),
                9: (c.COLOR_BLACK, c.COLOR_GREEN),
                10: (c.COLOR_WHITE, c.COLOR_RED),
                11: (c.COLOR_RED, -1),
                12: (c.COLOR_YELLOW, -1),
                13: (gray, -1),
                14: (c.COLOR_GREEN, -1),
            }
            for n, (fg, bg) in specs.items():
                c.init_pair(n, fg, bg)
            cp = c.color_pair
            self.hl_attr = [0, cp(1) | B, cp(2), cp(3), cp(4), cp(5), cp(6) | B, cp(7)]
            self.A_match, self.A_cur, self.A_err = cp(8), cp(9), cp(10) | B
            self.A_red, self.A_chg, self.A_gut = cp(11) | B, cp(12) | B, cp(13)
            self.A_ok = cp(14) | B
        except curses.error:
            pass

    def put(self, y: int, x: int, s: Sequence[Any], attr: int = 0) -> None:
        if y < 0 or y >= self.H or x < 0 or x >= self.W or not s:
            return
        with contextlib.suppress(curses.error):
            self.scr.addstr(y, x, s[: self.W - x], attr)

    def put_cells(self, y: Any, x: Any, chars: Sequence[Any], attrs: Any) -> None:
        i, n = 0, len(chars)
        while i < n:
            j, a = i, attrs[i]
            while j < n and attrs[j] == a:
                j += 1
            self.put(y, x + i, "".join(chars[i:j]), a)
            i = j

    # ---- keyboard
    def read_key(self):
        try:
            k = self.scr.get_wch()
        except curses.error:
            return ("TIMEOUT", None)
        except KeyboardInterrupt:
            return ("^C", None)
        if isinstance(k, str):
            o = ord(k)
            if k == "\x1b":
                return self.read_escape()
            if k in ("\r", "\n"):
                return ("ENTER", None)
            if k == "\t":
                return ("TAB", None)
            if o in (8, 127):
                return ("BACKSPACE", None)
            if o == 0:
                return ("^@", None)
            if o < 32:
                return ("^" + chr(o + 64), None)
            return (None, k)
        if k in KEYMAP:
            return (KEYMAP[k], None)
        if curses.KEY_F0 < k <= curses.KEY_F0 + 24:
            return ("F%d" % (k - curses.KEY_F0), None)
        try:
            nm = curses.keyname(k).decode("ascii", "replace")
        except (ValueError, curses.error):
            nm = ""
        return (KEYNAMES.get(nm, "KEY"), None)

    def _getw(self, ms: Any):
        self.scr.timeout(ms)
        try:
            return self.scr.get_wch()
        except curses.error:
            return None
        finally:
            self.scr.timeout(self.kto)

    def read_escape(self):
        c = self._getw(30)
        if c is None or isinstance(c, int) or c == "\x1b":
            return ("ESC", None)
        if c == "[":
            seq = ""
            while len(seq) < 8:
                c2 = self._getw(30)
                if not isinstance(c2, str):
                    break
                seq += c2
                if c2.isalpha() or c2 == "~":
                    break
            if seq == "200~":
                return ("PASTE", self.read_paste())
            return ("ESC", None)
        if ord(c) < 32:
            return ("ESC", None)
        return ("M-" + c.upper(), None)

    def read_paste(self) -> str:
        buf, end = [], "\x1b[201~"
        while True:
            c = self._getw(300)
            if c is None:
                break
            if isinstance(c, str):
                buf.append(c)
                if len(buf) >= 6 and "".join(buf[-6:]) == end:
                    del buf[-6:]
                    break
        return "".join(buf).replace("\r\n", "\n").replace("\r", "\n")

    def col_of(self, y: Any, x: Any):
        col, ts = 0, self.ts
        for ch in self.lines[y][:x]:
            col += cw(ch, col, ts)
        return col

    def x_from_col(self, y: Any, want: Any):
        line, col, ts = self.lines[y], 0, self.ts
        for i, ch in enumerate(line):
            w = cw(ch, col, ts)
            if col + w > want:
                return i
            col += w
        return len(line)

    def row_attrs(self, idx: int):
        if self.hl_ver != self.version:
            self.hl_ver, self.hl_rows, self.hl_states = self.version, [], [None]
            if len(self.hl_cache) > 20000:
                self.hl_cache.clear()
        while len(self.hl_rows) <= idx:
            i = len(self.hl_rows)
            line, st = self.lines[i], self.hl_states[i]
            r = self.hl_cache.get((line, st))
            if r is None:
                r = self.hl_cache[(line, st)] = lex_line(line, st)
            self.hl_rows.append(r[0])
            self.hl_states.append(r[1])
        return self.hl_rows[idx]

    def line_cells(
        self, idx: int, sel: Any = None, match: Sequence[Any] | None = None, maxcol: int | None = None
    ) -> tuple[list[str], list[Any]]:
        line, ts = self.lines[idx], self.ts
        hl = self.row_attrs(idx) if self.hl_on else None
        A = self.hl_attr
        s0 = s1 = m0 = m1 = -1
        if sel:
            (y1, x1), (y2, x2) = sel
            if y1 <= idx <= y2:
                s0 = x1 if idx == y1 else 0
                s1 = x2 if idx == y2 else len(line) + 1
        if match and match[0] == idx:
            m0, m1 = match[1], match[2]
        chars, attrs, col = [], [], 0
        for i, ch in enumerate(line):
            a = A[hl[i]] if hl else 0
            if s0 <= i < s1:
                a = curses.A_REVERSE
            elif m0 <= i < m1:
                a = self.A_match
            if ch == "\t":
                s = " " * (ts - col % ts)
            elif ch < " " or ch == "\x7f":
                s = "^" + ("?" if ch == "\x7f" else chr(ord(ch) + 64))
            elif "\ud800" <= ch <= "\udfff":
                s = "?"
            else:
                s = ch
            for c in s:
                chars.append(c)
                attrs.append(a)
            col += len(s)
            if maxcol is not None and col >= maxcol:
                break
        if s0 <= len(line) < s1:
            chars.append(" ")
            attrs.append(curses.A_REVERSE)
        return chars, attrs

    # ---- drawing
    def kl(self, func: Callable[..., Any]) -> str | None:
        keys = [k for k, f in self.cfg.binds.items() if f == func]
        if not keys:
            return None
        rank = lambda k: (0 if k.startswith("^") else 1 if k.startswith("M-") else 2, len(k), k)
        return min(keys, key=rank)

    def default_hints(self, W: int) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = []
        for f in HINT_ORDER:
            k = self.kl(getattr(self, "f_" + f))
            if k:
                items.append((k, FUNCS[f]))
        return items[: 2 * max(1, W // 12)]

    def draw_hints(self, items: list[tuple[str, str]], row0: int, rows: int, W: int) -> None:
        if rows == 1:
            x = 0
            for k, l in items:
                if x + len(k) + 1 + len(l) > W:
                    break
                self.put(row0, x, k, curses.A_REVERSE)
                self.put(row0, x + len(k) + 1, l)
                x += len(k) + len(l) + 3
            return
        per = (len(items) + rows - 1) // rows or 1
        cwid = W // per
        for i, (k, l) in enumerate(items):
            r, c = divmod(i, per)
            x = c * cwid
            self.put(row0 + r, x, k[: cwid - 1], curses.A_REVERSE)
            self.put(row0 + r, x + len(k) + 1, l[: max(0, cwid - len(k) - 2)])

    def draw(self, prompt: tuple[str, str, int] | None = None, hint: list[tuple[str, str]] | None = None) -> None:
        scr = self.scr
        H, W = scr.getmaxyx()
        self.H, self.W = H, W
        scr.erase()
        if H < 5 or W < 12:
            self.put(0, 0, "Too small")
            scr.refresh()
            return
        dbg = self.dbg
        hr = 1 if dbg else (2 if (self.showhelp and H >= 12) else 0)
        st = H - 1 - hr
        cur = None
        if dbg:
            dbg.body(0, st)
        else:
            cur = self.draw_text(st)
        if prompt is not None:
            label, text, pos = prompt
            off = max(0, len(label) + pos - (W - 1))
            self.put(st, 0, (label + text)[off : off + W - 1], curses.A_BOLD)
            cur = (st, len(label) + pos - off)
        elif dbg:
            self.put(st, 0, dbg.status()[: W - 1], curses.A_BOLD)
        elif self.msg:
            s = "[ %s ]" % self.msg[: W - 4]
            self.put(st, max(0, (W - len(s)) // 2), s, curses.A_REVERSE)
        if hr:
            items = hint if hint is not None else (dbg.hints() if dbg else self.default_hints(W))
            self.draw_hints(items, H - hr, hr, W)
        with contextlib.suppress(curses.error):
            curses.curs_set(1 if cur else 0)
        if cur:
            with contextlib.suppress(curses.error):
                scr.move(min(cur[0], H - 1), min(cur[1], W - 1))
        scr.refresh()

    def draw_text(self, st: int) -> tuple[int, int]:
        W, n, cfg = self.W, len(self.lines), self.cfg
        th = max(1, st - 1)
        self.th = th
        gw = len(str(n)) + 1 if "linenumbers" in cfg.flags else 0
        tw = max(1, W - gw)
        col = self.col_of(self.y, self.x)
        if self.y < self.top:
            self.top = self.y
        elif self.y >= self.top + th:
            self.top = self.y - th + 1
        if col < self.left:
            self.left = col
        elif col >= self.left + tw:
            self.left = col - tw + 1
        left_t = " nano-py %s   %s%s" % (
            VERSION,
            self.filename or "New Buffer",
            "  [Modified]" if self.modified else "",
        )
        right_t = "%d/%d,%d " % (self.y + 1, n, col + 1)
        bar = left_t[:W].ljust(W)
        if len(left_t) + len(right_t) < W:
            bar = bar[: W - len(right_t)] + right_t
        self.put(0, 0, bar, curses.A_REVERSE)
        sel = self.sel_range()
        for r in range(th):
            idx = self.top + r
            if idx >= n:
                break
            if gw:
                self.put(1 + r, 0, ("%*d " % (gw - 1, idx + 1)), self.A_gut)
            chars, attrs = self.line_cells(idx, sel, self.match, self.left + tw)
            self.put_cells(1 + r, gw, chars[self.left : self.left + tw], attrs[self.left : self.left + tw])
        return (1 + self.y - self.top, gw + col - self.left)

    # ---- prompts
    def prompt(
        self,
        label: str,
        default: str = "",
        hist: Sequence[str] | None = None,
        toggles: Sequence[tuple[str, str]] | None = None,
        tstate: dict[str, Any] | None = None,
    ) -> str | None:
        buf, pos = list(default), len(default)
        hi = len(hist) if hist is not None else 0
        while True:
            tg = "".join(" [%s]" % nm for _, nm in (toggles or []) if tstate and tstate.get(nm))
            hint = [("^C", "Cancel"), ("Enter", "Accept")]
            hint += [(k, nm) for k, nm in (toggles or [])]
            self.draw(prompt=(label + tg + ": ", "".join(buf), pos), hint=hint)
            name, ch = self.read_key()
            if name is None:
                buf.insert(pos, ch)
                pos += 1
            elif name == "ENTER":
                return "".join(buf)
            elif name in ("^C", "ESC"):
                return None
            elif name == "BACKSPACE":
                if pos:
                    del buf[pos - 1]
                    pos -= 1
            elif name in ("DEL", "^D"):
                if pos < len(buf):
                    del buf[pos]
            elif name in ("LEFT", "^B"):
                pos = max(0, pos - 1)
            elif name in ("RIGHT", "^F"):
                pos = min(len(buf), pos + 1)
            elif name in ("HOME", "^A"):
                pos = 0
            elif name in ("END", "^E"):
                pos = len(buf)
            elif name == "^K":
                del buf[pos:]
            elif name in ("UP", "DOWN") and hist:
                hi = max(0, hi - 1) if name == "UP" else min(len(hist), hi + 1)
                buf = list(hist[hi]) if hi < len(hist) else []
                pos = len(buf)
            elif name == "PASTE":
                t = (ch or "").replace("\n", " ")
                buf[pos:pos] = list(t)
                pos += len(t)
            elif toggles and tstate is not None:
                for k, nm in toggles:
                    if name == k:
                        tstate[nm] = not tstate[nm]

    def ask_yn(self, msg: str, allow_all: bool = False) -> str | None:
        items = [("Y", "Yes"), ("N", "No")] + ([("A", "All")] if allow_all else []) + [("^C", "Cancel")]
        while True:
            self.draw(prompt=(msg + " ", "", 0), hint=items)
            name, ch = self.read_key()
            if name is None:
                c = ch.lower()
                if c in "yn" or (allow_all and c == "a"):
                    return c
            elif name in ("^C", "ESC"):
                return None

    def show_text(self, title: str, text: str) -> None:
        top = 0
        while True:
            H, W = self.scr.getmaxyx()
            self.H, self.W = H, W
            wrapped = []
            for ln in text.split("\n"):
                ind = len(ln) - len(ln.lstrip())
                wrapped.extend(textwrap.wrap(ln, max(10, W - 1), subsequent_indent=" " * min(ind + 2, W // 2)) or [""])
            rows = max(1, H - 2)
            top = max(0, min(top, max(0, len(wrapped) - rows)))
            self.scr.erase()
            self.put(0, 0, (" " + title).ljust(W), curses.A_REVERSE)
            for i in range(rows):
                if top + i < len(wrapped):
                    self.put(1 + i, 0, wrapped[top + i])
            self.put(H - 1, 0, " Up/Down PgUp/PgDn Home/End: scroll    q/Esc: close".ljust(W), curses.A_REVERSE)
            with contextlib.suppress(curses.error):
                curses.curs_set(0)
            self.scr.refresh()
            name, ch = self.read_key()
            if name in ("ESC", "^C", "^X", "ENTER") or (name is None and ch in "qQ"):
                return
            if name == "UP" or ch == "k":
                top -= 1
            elif name == "DOWN" or ch == "j":
                top += 1
            elif name == "PGUP":
                top -= rows - 1
            elif name == "PGDN" or ch == " ":
                top += rows - 1
            elif name == "HOME":
                top = 0
            elif name == "END":
                top = len(wrapped)

    def begin_edit(self, kind: str | None = None) -> None:
        if kind is None or kind != self.last_kind:
            self.undo.append((tuple(self.lines), self.y, self.x))
            if len(self.undo) > 1000:
                del self.undo[0]
            self.redo.clear()
        self.last_kind = kind
        self.modified = True
        self.version += 1

    def _restore(self, s: Any) -> None:
        lines, self.y, self.x = s
        self.lines = list(lines)
        self.version += 1
        self.modified = tuple(self.lines) != self.saved
        self.last_kind = None
        self.mark = None

    def f_undo(self) -> None:
        if not self.undo:
            self.msg = "Nothing to undo"
            return
        self.redo.append((tuple(self.lines), self.y, self.x))
        self._restore(self.undo.pop())
        self.msg = "Undid action"

    def f_redo(self) -> None:
        if not self.redo:
            self.msg = "Nothing to redo"
            return
        self.undo.append((tuple(self.lines), self.y, self.x))
        self._restore(self.redo.pop())
        self.msg = "Redid action"

    def _insert(self, s: str) -> None:
        parts = s.split("\n")
        line = self.lines[self.y]
        head, tail = line[: self.x], line[self.x :]
        if len(parts) == 1:
            self.lines[self.y] = head + s + tail
            self.x += len(s)
        else:
            new = [head + parts[0]] + parts[1:-1] + [parts[-1] + tail]
            self.lines[self.y : self.y + 1] = new
            self.y += len(parts) - 1
            self.x = len(parts[-1])

    def _delete_range(self, a: tuple[int, int], b: tuple[int, int]) -> str:
        (y1, x1), (y2, x2) = a, b
        L = self.lines
        if y1 == y2:
            text = L[y1][x1:x2]
            L[y1] = L[y1][:x1] + L[y1][x2:]
        else:
            text = "\n".join([L[y1][x1:]] + L[y1 + 1 : y2] + [L[y2][:x2]])
            L[y1 : y2 + 1] = [L[y1][:x1] + L[y2][x2:]]
        self.y, self.x = y1, x1
        return text

    def clamp(self, p: Sequence[int]) -> tuple[int, int]:
        y = min(max(p[0], 0), len(self.lines) - 1)
        return (y, min(max(p[1], 0), len(self.lines[y])))

    def sel_range(self) -> tuple[Any, ...] | None:
        if not self.mark:
            return None
        a, b = self.clamp(self.mark), (self.y, self.x)
        if a == b:
            return None
        return (a, b) if a < b else (b, a)

    def sel_lines(self):
        r = self.sel_range()
        if not r:
            return self.y, self.y
        (y1, _x1), (y2, x2) = r
        if x2 == 0 and y2 > y1:
            y2 -= 1
        return y1, y2

    def detect_unit(self):
        mn = None
        for l in self.lines:
            if l.startswith("\t"):
                return "\t"
            if l.startswith(" ") and l.strip():
                n = len(l) - len(l.lstrip(" "))
                mn = n if mn is None else min(mn, n)
        if mn:
            return " " * (mn if mn <= 8 else self.ts)
        return "\t"

    def unit(self):
        if "tabstospaces" in self.cfg.flags:
            return " " * self.ts
        if "pyindent" in self.cfg.flags:
            return self.detect_unit()
        return "\t"

    def insert_char(self, ch: Any) -> None:
        self.begin_edit("ins")
        line = self.lines[self.y]
        self.lines[self.y] = line[: self.x] + ch + line[self.x :]
        self.x += 1

    def f_enter(self) -> None:
        self.begin_edit(None)
        before = self.lines[self.y][: self.x]
        ind = ""
        if "autoindent" in self.cfg.flags:
            ind = " " * (len(before) - len(before.lstrip(" \t")))
            if "pyindent" in self.cfg.flags:
                u = self.unit()
                if before.split("#")[0].rstrip().endswith(":"):
                    ind += u
                elif ind and re.match(r"(return|pass|break|continue|raise)\b", before.strip()):
                    ind = ind[: -len(u)] if ind.endswith(u) else ind[:-1]
        self._insert("\n" + ind)

    def f_tab(self) -> None:
        if self.mark and self.sel_range():
            return self.f_indent()
        self.begin_edit("ins")
        u = self.unit()
        if "pyindent" in self.cfg.flags and u != "\t":
            col = self.col_of(self.y, self.x)
            s = " " * (len(u) - col % len(u))
        elif "tabstospaces" in self.cfg.flags:
            s = " " * (self.ts - self.col_of(self.y, self.x) % self.ts)
        else:
            s = "\t"
        line = self.lines[self.y]
        self.lines[self.y] = line[: self.x] + s + line[self.x :]
        self.x += len(s)
        return None

    def f_backspace(self) -> None:
        if self.x > 0:
            self.begin_edit("bs")
            line = self.lines[self.y]
            self.lines[self.y] = line[: self.x - 1] + line[self.x :]
            self.x -= 1
        elif self.y > 0:
            self.begin_edit(None)
            prev = self.lines[self.y - 1]
            self.lines[self.y - 1 : self.y + 1] = [prev + self.lines[self.y]]
            self.y -= 1
            self.x = len(prev)

    def f_delete(self) -> None:
        line = self.lines[self.y]
        if self.x < len(line):
            self.begin_edit("del")
            self.lines[self.y] = line[: self.x] + line[self.x + 1 :]
        elif self.y < len(self.lines) - 1:
            self.begin_edit(None)
            self.lines[self.y : self.y + 2] = [line + self.lines[self.y + 1]]

    def f_mark(self) -> None:
        if self.mark:
            self.mark = None
            self.msg = "Mark Unset"
        else:
            self.mark = (self.y, self.x)
            self.msg = "Mark Set"

    def _region_or_line(self, cut: Any) -> None:
        r = self.sel_range()
        if r:
            if cut:
                self.begin_edit(None)
                text = self._delete_range(*r)
            else:
                (y1, x1), (y2, x2) = r
                L = self.lines
                text = L[y1][x1:x2] if y1 == y2 else "\n".join([L[y1][x1:]] + L[y1 + 1 : y2] + [L[y2][:x2]])
            self.clip = text
            self.mark = None
            self.cut_chain = False
            return
        text = self.lines[self.y] + "\n"
        if cut:
            self.begin_edit(None)
            if len(self.lines) == 1:
                self.lines[0] = ""
            else:
                del self.lines[self.y]
                self.y = min(self.y, len(self.lines) - 1)
            self.x = 0
        self.clip = self.clip + text if (self.cut_chain and cut) else text
        self.cut_chain = cut

    def f_cut(self) -> None:
        self._region_or_line(True)

    def f_copy(self) -> None:
        self._region_or_line(False)
        self.msg = "Copied"

    def f_paste(self) -> None:
        if not self.clip:
            self.msg = "Cutbuffer is empty"
            return
        self.begin_edit(None)
        self._insert(self.clip)
        self.mark = None

    def f_indent(self) -> None:
        a, b = self.sel_lines()
        u = self.unit()
        self.begin_edit(None)
        for i in range(a, b + 1):
            if self.lines[i].strip():
                self.lines[i] = u + self.lines[i]
                if i == self.y:
                    self.x += len(u)
                if self.mark and self.mark[0] == i:
                    self.mark = (i, self.mark[1] + len(u))

    def f_unindent(self) -> None:
        a, b = self.sel_lines()
        u = self.unit()
        self.begin_edit(None)
        for i in range(a, b + 1):
            l = self.lines[i]
            if l.startswith("\t"):
                r = 1
            else:
                lim = len(u) if u.strip() == "" and u != "\t" else self.ts
                r = min(len(l) - len(l.lstrip(" ")), lim)
            self.lines[i] = l[r:]
            if i == self.y:
                self.x = max(0, self.x - r)
            if self.mark and self.mark[0] == i:
                self.mark = (i, max(0, self.mark[1] - r))

    def f_btab(self) -> None:
        self.f_unindent()

    def f_comment(self) -> None:
        a, b = self.sel_lines()
        idxs = [i for i in range(a, b + 1) if self.lines[i].strip()]
        if not idxs:
            return
        self.begin_edit(None)
        if all(self.lines[i].lstrip().startswith("#") for i in idxs):
            for i in idxs:
                l = self.lines[i]
                p = len(l) - len(l.lstrip())
                n = 2 if l[p : p + 2] == "# " else 1
                self.lines[i] = l[:p] + l[p + n :]
                if i == self.y:
                    self.x = max(0, self.x - n) if self.x > p else self.x
        else:
            ind = min(len(self.lines[i]) - len(self.lines[i].lstrip()) for i in idxs)
            for i in idxs:
                l = self.lines[i]
                self.lines[i] = l[:ind] + "# " + l[ind:]
                if i == self.y and self.x >= ind:
                    self.x += 2

    QUOTE = re.compile(r"^(?:[ \t]*(?:[!#%:;>|}]|//))*")
    LEAD = re.compile(r"^(?:[ \t]*(?:[!#%:;>|}]|//))*[ \t]*")

    @classmethod
    def _quote_of(cls, line: str) -> str:
        m = cls.QUOTE.match(line)
        assert m is not None
        return m.group()

    @classmethod
    def _lead_length(cls, line: str) -> int:
        m = cls.LEAD.match(line)
        assert m is not None
        return m.end()

    def f_justify(self) -> None:
        L = self.lines
        body = lambda i: L[i][self._lead_length(L[i]) :]
        y = self.y
        while y < len(L) and not body(y).strip():
            y += 1
        if y >= len(L):
            self.msg = "Nothing to justify"
            return
        q = self._quote_of(L[y])
        same = lambda i: body(i).strip() and self._quote_of(L[i]) == q
        a = b = y
        while a > 0 and same(a - 1):
            a -= 1
        while b + 1 < len(L) and same(b + 1):
            b += 1
        fill = self.cfg.opts["fill"]
        wrap = max(10, self.W + fill if fill <= 0 else fill)
        first = L[a][: self._lead_length(L[a])]
        rest = L[a + 1][: self._lead_length(L[a + 1])] if b > a else first
        words = [w for i in range(a, b + 1) for w in body(i).split()]
        out, cur, content = [], first, False
        for w in words:
            if content and len(cur) + 1 + len(w) > wrap:
                out.append(cur)
                cur, content = rest + w, True
            else:
                cur += (" " if content else "") + w
                content = True
        out.append(cur)
        self.begin_edit(None)
        L[a : b + 1] = out
        self.y = min(a + len(out), len(L) - 1)
        self.x = 0
        self.msg = "Justified paragraph"

    def f_insert(self) -> None:
        p = self.prompt("File to insert")
        if not p:
            return
        p = os.path.expanduser(p.strip())
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError as e:
            self.msg = "Error reading %s: %s" % (p, e.strerror)
            return
        text = data.decode("utf-8", "surrogateescape").replace("\r\n", "\n")
        self.begin_edit(None)
        self._insert(text)
        self.msg = "Read %d lines" % (text.count("\n") + (0 if text.endswith("\n") else 1))

    # ---- movement
    def vmove(self, d: Any) -> None:
        self.last_kind = None
        if self.want is None:
            self.want = self.col_of(self.y, self.x)
        self.y = min(max(self.y + d, 0), len(self.lines) - 1)
        self.x = self.x_from_col(self.y, self.want)

    def f_up(self) -> None:
        self.vmove(-1)

    def f_down(self) -> None:
        self.vmove(1)

    def f_pageup(self) -> None:
        d = max(1, self.th - 1)
        self.top = max(0, self.top - d)
        self.vmove(-d)

    def f_pagedown(self) -> None:
        d = max(1, self.th - 1)
        self.top = min(self.top + d, max(0, len(self.lines) - 1))
        self.vmove(d)

    def f_left(self) -> None:
        self.last_kind = None
        if self.x > 0:
            self.x -= 1
        elif self.y > 0:
            self.y -= 1
            self.x = len(self.lines[self.y])

    def f_right(self) -> None:
        self.last_kind = None
        if self.x < len(self.lines[self.y]):
            self.x += 1
        elif self.y < len(self.lines) - 1:
            self.y += 1
            self.x = 0

    def f_home(self) -> None:
        self.last_kind = None
        self.x = 0

    def f_end(self) -> None:
        self.last_kind = None
        self.x = len(self.lines[self.y])

    def f_firstline(self) -> None:
        self.last_kind = None
        self.y = self.x = 0

    def f_lastline(self) -> None:
        self.last_kind = None
        self.y = len(self.lines) - 1
        self.x = len(self.lines[self.y])

    def f_nextword(self) -> None:
        self.last_kind = None
        line, x = self.lines[self.y], self.x
        isw = lambda c: c.isalnum() or c == "_"
        if x >= len(line):
            if self.y < len(self.lines) - 1:
                self.y += 1
                self.x = 0
            return
        while x < len(line) and isw(line[x]):
            x += 1
        while x < len(line) and not isw(line[x]):
            x += 1
        self.x = x

    def f_prevword(self) -> None:
        self.last_kind = None
        if self.x == 0:
            if self.y > 0:
                self.y -= 1
                self.x = len(self.lines[self.y])
            return
        line, x = self.lines[self.y], self.x - 1
        isw = lambda c: c.isalnum() or c == "_"
        while x > 0 and not isw(line[x]):
            x -= 1
        while x > 0 and isw(line[x - 1]):
            x -= 1
        self.x = x

    def f_gotoline(self) -> None:
        r = self.prompt("Enter line number, column number")
        if not r:
            return
        nums = re.findall(r"-?\d+", r)
        if not nums:
            self.msg = "Invalid line or column number"
            return
        n = len(self.lines)
        ln = int(nums[0])
        ln = n + 1 + ln if ln < 0 else ln
        self.y = min(max(ln - 1, 0), n - 1)
        col = int(nums[1]) if len(nums) > 1 else 1
        self.x = min(max(col - 1, 0), len(self.lines[self.y]))
        self.last_kind = None

    def f_curpos(self) -> None:
        n, L = len(self.lines), self.lines
        total = sum(len(l) + 1 for l in L)
        pos = sum(len(l) + 1 for l in L[: self.y]) + self.x + 1
        ll = len(L[self.y]) + 1
        self.msg = "line %d/%d (%d%%), col %d/%d (%d%%), char %d/%d (%d%%)" % (
            self.y + 1,
            n,
            100 * (self.y + 1) // n,
            self.x + 1,
            ll,
            100 * (self.x + 1) // ll,
            pos,
            total,
            100 * pos // total,
        )

    def f_refresh(self) -> None:
        self.scr.clear()

    def f_togglehelp(self) -> None:
        self.showhelp = not self.showhelp

    # ---- search / replace
    def compile_search(self, pat: Any) -> re.Pattern[str] | None:
        fl = 0 if self.sflags["Case Sens"] else re.IGNORECASE
        try:
            return re.compile(pat if self.sflags["Regexp"] else re.escape(pat), fl)
        except re.error as e:
            self.msg = "Bad regex: %s" % e
            return None

    def search(self, rx: Any, back: Any) -> tuple[int, re.Match[str], bool] | None:
        L, n, y, x = self.lines, len(self.lines), self.y, self.x
        for i in range(n + 1):
            if not back:
                yy = (y + i) % n
                line = L[yy]
                if i == 0:
                    m = rx.search(line, x + 1)
                elif i == n:
                    m = rx.search(line)
                    if m and m.start() > x:
                        m = None
                else:
                    m = rx.search(line)
            else:
                yy = (y - i) % n
                m = None
                for mm in rx.finditer(L[yy]):
                    if (i == 0 and mm.start() >= x) or (i == n and mm.start() < x):
                        continue
                    m = mm
            if m:
                return yy, m, (yy, m.start()) <= (y, x) if not back else (yy, m.start()) >= (y, x)
        return None

    def search_next(self, back: Any) -> None:
        rx = self.compile_search(self.last_pat)
        if not rx:
            return
        r = self.search(rx, back)
        if not r:
            self.msg = '"%s" not found' % self.last_pat
            return
        yy, m, wrapped = r
        self.y, self.x = yy, m.start()
        self.match = (yy, m.start(), m.end())
        self.last_kind = None
        if wrapped:
            self.msg = "Search Wrapped"

    TOGGLES = [("M-C", "Case Sens"), ("M-R", "Regexp"), ("M-B", "Backwards")]

    def ask_pattern(self, label: str) -> str | None:
        hint = " [%s]" % self.last_pat if self.last_pat else ""
        r = self.prompt(label + hint, "", self.state.data["search"], self.TOGGLES, self.sflags)
        if r is None:
            self.msg = "Cancelled"
            return None
        r = r or self.last_pat
        if r:
            self.last_pat = r
            self.state.remember("search", r)
        return r or None

    def f_whereis(self) -> None:
        if self.ask_pattern("Search"):
            self.search_next(self.sflags["Backwards"])

    def f_findnext(self) -> None:
        if not self.last_pat:
            return self.f_whereis()
        self.search_next(self.sflags["Backwards"])
        return None

    def f_findprev(self) -> None:
        if not self.last_pat:
            return self.f_whereis()
        self.search_next(not self.sflags["Backwards"])
        return None

    def f_replace(self) -> None:
        if not self.ask_pattern("Search (to replace)"):
            return
        rep = self.prompt("Replace with", "", self.state.data["replace"])
        if rep is None:
            self.msg = "Cancelled"
            return
        self.state.remember("replace", rep)
        rx = self.compile_search(self.last_pat)
        if not rx:
            return
        lim = (self.y, self.x)
        y, x = lim
        wrapped = allm = started = False
        count = 0
        while True:
            hit = None
            for yy in range(y, len(self.lines)):
                m = rx.search(self.lines[yy], x if yy == y else 0)
                if m:
                    hit = (yy, m)
                    break
            if hit is None or (wrapped and (hit[0], hit[1].start()) >= lim):
                if wrapped or lim == (0, 0):
                    break
                wrapped, y, x = True, 0, 0
                continue
            yy, m = hit
            self.y, self.x = yy, m.start()
            self.match = (yy, m.start(), m.end())
            step = m.end() if m.end() > m.start() else m.start() + 1
            if not allm:
                ans = self.ask_yn("Replace this instance?", True)
                if ans is None:
                    break
                if ans == "n":
                    y, x = yy, step
                    continue
                allm = ans == "a"
            if not started:
                self.begin_edit(None)
                started = True
            try:
                repl = m.expand(rep) if self.sflags["Regexp"] else rep
            except (re.error, IndexError):
                repl = rep
            line = self.lines[yy]
            self.lines[yy] = line[: m.start()] + repl + line[m.end() :]
            self.version += 1
            count += 1
            self.x = m.start() + len(repl)
            y, x = yy, self.x + (1 if m.end() == m.start() else 0)
        self.match = None
        self.msg = "Replaced %d occurrence%s" % (count, "" if count == 1 else "s") if count else "No replacements"

    # ---- files
    def load(self, path: str) -> None:
        self.filename = path
        try:
            with open(path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            self.msg = "New File"
            return
        except IsADirectoryError:
            self.msg, self.filename = '"%s" is a directory' % path, None
            return
        except OSError as e:
            self.msg, self.filename = "Error reading %s: %s" % (path, e.strerror), None
            return
        text = data.decode("utf-8", "surrogateescape")
        nl = text.count("\n")
        self.crlf = nl > 0 and text.count("\r\n") == nl
        if self.crlf:
            text = text.replace("\r\n", "\n")
        lines = text.split("\n")
        if len(lines) > 1 and lines[-1] == "":
            lines.pop()
        self.lines = lines
        self.saved = tuple(lines)
        self.msg = "Read %d line%s" % (len(lines), "" if len(lines) == 1 else "s")

    def write_file(self, path: str) -> bool:
        data = "" if self.lines == [""] else "\n".join(self.lines) + "\n"
        if self.crlf:
            data = data.replace("\n", "\r\n")
        try:
            if "backup" in self.cfg.flags and os.path.isfile(path):
                with contextlib.suppress(OSError):
                    shutil.copy2(path, path + "~")
            with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
                f.write(data)
        except OSError as e:
            self.msg = "Error writing %s: %s" % (path, e.strerror)
            return False
        self.filename = path
        self.modified = False
        self.saved = tuple(self.lines)
        self.msg = "Wrote %d line%s" % (len(self.lines), "" if len(self.lines) == 1 else "s")
        return True

    def save(self, ask_name: bool = True) -> bool:
        path = self.filename
        if path is None or ask_name:
            p = self.prompt("File Name to Write", path or "")
            if not p or not p.strip():
                self.msg = "Cancelled"
                return False
            p = os.path.expanduser(p.strip())
            if p != self.filename and os.path.exists(p) and self.ask_yn("File exists, OVERWRITE?") != "y":
                self.msg = "Cancelled"
                return False
            path = p
        return self.write_file(path)

    def f_writeout(self) -> None:
        self.save(True)

    def f_savefile(self) -> None:
        self.save(False)

    def f_exit(self) -> None:
        if self.modified:
            if "saveonexit" in self.cfg.flags:
                if not self.save(self.filename is None):
                    return
            else:
                r = self.ask_yn("Save modified buffer?")
                if r is None:
                    return
                if r == "y" and not self.save(self.filename is None):
                    return
        self.running = False

    # ---- help
    def help_text(self) -> str:
        b = self.cfg.binds
        by = {}
        for k, f in b.items():
            by.setdefault(f, []).append(k)
        L = [
            "nano-py %s - help" % VERSION,
            "",
            "Movement:  arrows, Home/End, PgUp/PgDn, Ctrl-arrows (word), M-\\ first line, M-/ last line",
            "Editing:   Tab = indent (aligned to the file's indentation style), Shift-Tab / M-{ = unindent,",
            '           M-} indent, M-3 toggle "# " comment (all work on the marked block too)',
            "Pasting from the terminal uses bracketed paste: no auto-indent mangling.",
            "",
            "Key bindings (from nanorc):",
        ]
        for f in sorted(by, key=lambda f: FUNCS[f]):
            if f == "btab":
                continue
            L.append("  %-14s %s" % (", ".join(sorted(by[f])), FUNCS[f]))
        L += [
            "",
            "Note: the Tab key and ^I are the same byte in a terminal, so Tab always indents and",
            '"insert file" is reachable on M-I as well.',
            "In prompts: M-C case-sensitive, M-R regex, M-B backwards (search); Up/Down = history.",
            "",
            "DEBUGGER (M-D or F5; needs no breakpoint - stops at the first line):",
            "  s / F7  step into        n / F8  step over       r / F9  step out",
            "  c / F5  continue         t       run to cursor   b       toggle breakpoint",
            "  a       auto-step (live) +/- speed               Tab/1-4 switch pane",
            "  Up/Down move in the focused pane (source cursor / variables / output)",
            "  Enter   full value of the selected variable      v       show functions/modules too",
            "  q / ^C  stop and return to the editor",
            "  Variables that changed on the last step are marked with *.",
        ]
        return "\n".join(L)

    def f_help(self) -> None:
        self.show_text("nano-py help", self.help_text())

    def f_debug(self) -> None:
        if self.dbg:
            return
        src = "\n".join(self.lines) + "\n"
        fname = os.path.abspath(self.filename) if self.filename else "<unnamed>"
        args = []
        if re.search(r"\b(argv|argparse)\b", src):
            a = self.prompt("Command-line arguments", self.dbg_args)
            if a is None:
                return
            self.dbg_args = a
            try:
                args = shlex.split(a)
            except ValueError:
                args = a.split()
        eng = DebugEngine(src, fname, tuple(args))
        try:
            eng.compile()
        except SyntaxError as e:
            ln = e.lineno or 1
            self.y = min(max(ln - 1, 0), len(self.lines) - 1)
            self.x = min(max((e.offset or 1) - 1, 0), len(self.lines[self.y]))
            self.msg = "SyntaxError: %s (line %d)" % (e.msg, ln)
            return
        except Exception as e:
            self.msg = "Cannot compile: %s" % e
            return
        self.dbg = DebugUI(self, eng)
        try:
            self.dbg.run()
        finally:
            self.dbg = None
            self.kto = -1
            self.scr.timeout(-1)

    def handle(self, name: str, ch: Any) -> None:
        self.match = None
        if name == "PASTE":
            self.cut_chain = False
            if ch:
                self.begin_edit(None)
                self._insert(ch)
            return
        if name is None:
            self.cut_chain = False
            self.want = None
            self.insert_char(ch)
            return
        func = self.cfg.binds.get(name) or FIXED.get(name)
        if not func:
            return
        if func != "cut":
            self.cut_chain = False
        getattr(self, "f_" + func)()
        if func not in VERTICAL:
            self.want = None
        self.y = min(max(self.y, 0), len(self.lines) - 1)
        self.x = min(max(self.x, 0), len(self.lines[self.y]))

    def run(self, start_debug: bool = False) -> None:
        try:
            if start_debug:
                self.f_debug()
            while self.running:
                self.draw()
                name, ch = self.read_key()
                if name in ("TIMEOUT", "RESIZE"):
                    continue
                self.msg = ""
                try:
                    self.handle(name, ch)
                except Exception as e:
                    self.msg = "Internal error: %r" % (e,)
                    self.log_crash()
        finally:
            self.persist()

    def log_crash(self) -> None:
        try:
            os.makedirs(self.state.dir, exist_ok=True)
            with open(os.path.join(self.state.dir, "crash.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%F %T\n") + traceback.format_exc() + "\n")
        except OSError:
            pass

    def persist(self) -> None:
        if self.filename and "positionlog" in self.cfg.flags:
            pos = self.state.data["pos"]
            key = os.path.abspath(self.filename)
            pos.pop(key, None)
            pos[key] = [self.y, self.x]
            while len(pos) > 200:
                pos.pop(next(iter(pos)))
        self.state.save()


class DebugUI:
    NAMES = ["Source", "Locals", "Globals", "Output"]

    def __init__(self, ed: Any, eng: Any) -> None:
        self.ed, self.eng = ed, eng
        self.snap: dict[str, Any] | None = None
        self.prev: dict[str, Any] | None = None
        self.chg = {1: set(), 2: set()}
        self.items: dict[int, list[tuple[Any, ...]]] = {1: [], 2: []}
        self.state = "running"
        self.focus = 0
        self.sel = {1: 0, 2: 0}
        self.off = {0: 0, 1: 0, 2: 0}
        self.out_off = 0
        self.show_all = False
        self.auto = False
        self.delay = 0.4
        self.t_pause = 0.0
        self.vline = 0
        self.note = ""
        self.result = ""
        self.pm = False

    # ---- control
    def go(self, c: Any) -> None:
        self.state = "running"
        self.eng.cmd(*c)

    def pump(self) -> bool:
        evs = self.eng.poll()
        for ev in evs:
            if ev[0] == "pause":
                self.on_pause(ev[1])
            elif ev[0] == "input":
                self.do_input()
            elif ev[0] == "done":
                self.on_done(ev)
        return bool(evs)

    def on_pause(self, snap: dict[str, Any]) -> None:
        old = self.snap
        self.chg = {1: set(), 2: set()}
        if old:

            def diff(a: Iterable[Any], b: Iterable[Any]):
                od = {n: s for n, _, s, _, _ in a}
                return {n for n, _, s, _, _ in b if od.get(n) != s}

            self.chg[2] = diff(old["globals"], snap["globals"])
            if old["fid"] == snap["fid"] and old["locals"] is not None and snap["locals"] is not None:
                self.chg[1] = diff(old["locals"], snap["locals"])
        self.snap = snap
        self.state = "paused"
        self.t_pause = time.time()
        self.vline = min(max(snap["line"] - 1, 0), len(self.ed.lines) - 1)

    def do_input(self) -> None:
        self.state = "input"
        ans = self.ed.prompt("Program input")
        if ans is None:
            self.eng.q_in.put(None)
        else:
            self.eng.out.write(ans + "\n")
            self.eng.q_in.put(ans)
        self.state = "running"

    def on_done(self, ev: Any) -> None:
        _, kind, payload, pm = ev
        self.state = "finished"
        self.auto = False
        out = self.eng.out
        if kind == "error":
            for ln in payload.rstrip("\n").split("\n"):
                out.write(ln + "\n", 1)
            self.result = "Program stopped by an exception - variables shown as they were at the error"
            self.pm = True
        elif kind == "exit":
            out.note("[exit %s]" % (payload,))
            self.result = "Program exited (%s). q: back to the editor" % (payload,)
        elif kind == "stopped":
            out.note("[stopped]")
            self.result = "Stopped"
        else:
            out.note("[program finished]")
            self.result = "Program finished - final global values shown. q: back to the editor"
        self.snap = pm
        if pm.get("line"):
            self.vline = min(max(pm["line"] - 1, 0), len(self.ed.lines) - 1)

    def run(self) -> None:
        ed, scr, eng = self.ed, self.ed.scr, self.eng
        eng.install()
        eng.start()
        ed.kto = 50
        scr.timeout(50)
        last_ver, dirty = -1, True
        try:
            while True:
                ev = self.pump()
                if self.auto and self.state == "paused" and time.time() - self.t_pause >= self.delay:
                    self.go(("step",))
                    ev = True
                ver = eng.out.version
                if dirty or ev or ver != last_ver:
                    ed.draw()
                    last_ver, dirty = ver, False
                name, ch = ed.read_key()
                if name == "TIMEOUT":
                    continue
                dirty = True
                if name == "RESIZE":
                    continue
                self.note = ""
                if self.handle(name, ch) == "quit":
                    break
        finally:
            ok = eng.stop()
            eng.restore(streams=ok)
            ed.kto = -1
            scr.timeout(-1)
        if self.snap and self.snap.get("line"):
            ed.y = min(len(ed.lines) - 1, self.snap["line"] - 1)
            ed.x = 0

    def handle(self, name: str, ch: Any) -> str | None:
        ed = self.ed
        c = ch if name is None else ""
        if name in ("^C", "F10", "ESC") or c in ("q", "Q"):
            return "quit"
        was_auto = self.auto
        if c not in ("+", "=", "-"):
            self.auto = False
        if name == "TAB":
            self.focus = (self.focus + 1) % 4
        elif name == "BTAB":
            self.focus = (self.focus - 1) % 4
        elif c in ("1", "2", "3", "4"):
            self.focus = int(c) - 1
        elif c == "?":
            ed.show_text("Debugger keys", ed.help_text().split("DEBUGGER")[1].split("\n", 1)[1])
        elif c == "v":
            self.show_all = not self.show_all
        elif c == "a":
            if self.state == "paused" and not was_auto:
                self.auto = True
                self.note = "Auto-step on (any key pauses; + / - change speed)"
        elif c in ("+", "="):
            self.delay = max(0.03, self.delay / 1.5)
            self.note = "Auto-step delay %.2fs" % self.delay
        elif c == "-":
            self.delay = min(5.0, self.delay * 1.5)
            self.note = "Auto-step delay %.2fs" % self.delay
        elif c == "b":
            ln = self.vline + 1
            if ln in self.eng.bps:
                self.eng.bps.discard(ln)
            else:
                self.eng.bps.add(ln)
        elif name in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            self.navigate(name)
        elif name == "ENTER" and self.focus in (1, 2) and self.items[self.focus]:
            it = self.items[self.focus][self.sel[self.focus]]
            ed.show_text(it[0], "%s: %s\n\n%s" % (it[0], it[1], it[3] or it[2]))
        elif self.state == "paused":
            if name == "F7" or c == "s" or (name == "ENTER" and self.focus == 0):
                self.go(("step",))
            elif name == "F8" or c == "n":
                self.go(("next",))
            elif name == "F9" or c == "r":
                self.go(("out",))
            elif name == "F5" or c == "c":
                self.go(("cont",))
            elif c == "t":
                self.go(("to", self.vline + 1))
        return None

    def navigate(self, name: str) -> None:
        f, n = self.focus, len(self.ed.lines)
        page = 8
        step = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page}.get(name, 0)
        if f == 0:
            if name == "HOME":
                self.vline = 0
            elif name == "END":
                self.vline = n - 1
            else:
                self.vline = min(max(self.vline + step, 0), n - 1)
        elif f in (1, 2):
            m = len(self.items[f])
            if name == "HOME":
                self.sel[f] = 0
            elif name == "END":
                self.sel[f] = max(0, m - 1)
            else:
                self.sel[f] = min(max(self.sel[f] + step, 0), max(0, m - 1))
        elif name == "HOME":
            self.out_off = 10**9
        elif name == "END":
            self.out_off = 0
        else:
            self.out_off = max(0, self.out_off - step)

    def hints(self) -> list[tuple[str, str]]:
        if self.state == "finished":
            return [("q", "Quit"), ("Tab", "Pane"), ("v", "AllVars"), ("?", "Help")]
        return [
            ("s", "Into"),
            ("n", "Over"),
            ("c", "Cont"),
            ("q", "Quit"),
            ("r", "Out"),
            ("a", "Auto"),
            ("b", "Break"),
            ("t", "RunTo"),
            ("Tab", "Pane"),
            ("?", "Help"),
        ]

    def status(self):
        if self.note:
            return self.note
        f, snap = self.focus, self.snap
        if f in (1, 2) and self.items[f]:
            it = self.items[f][min(self.sel[f], len(self.items[f]) - 1)]
            return "%s: %s = %s" % (it[0], it[1], it[3] or it[2])
        if snap is None:
            return "No debugger snapshot yet"
        if self.state == "running":
            return "Running...  (q or ^C stops the program)"
        if self.state == "input":
            return "Waiting for program input"
        if self.state == "finished":
            return self.result
        s = "Paused at line %d in %s()" % (snap["line"], snap["func"])
        if self.auto:
            s += "   [auto-step %.2fs]" % self.delay
        return s

    def header(self, y: Any, text: str, idx: int) -> None:
        ed = self.ed
        mark = ">" if self.focus == idx else " "
        ed.put(
            y,
            0,
            ("%s%d %s" % (mark, idx + 1, text)).ljust(ed.W),
            curses.A_REVERSE | (curses.A_BOLD if self.focus == idx else 0),
        )

    def body(self, top: Any, bot: Any) -> None:
        ed = self.ed
        avail = bot - top
        src_h = max(3, avail * 2 // 5)
        rest = max(3, avail - src_h)
        ph = max(1, rest // 3)
        hs = [src_h, ph, ph, max(1, rest - 2 * ph)]
        ys = [top, top + hs[0], top + hs[0] + ph, top + hs[0] + 2 * ph]
        self.draw_source(ys[0], hs[0], bot)
        self.draw_vars(1, ys[1], hs[1], bot)
        self.draw_vars(2, ys[2], hs[2], bot)
        self.draw_output(ys[3], hs[3], bot)

    def draw_source(self, y0: int, h: int, bot: Any) -> None:
        ed, snap = self.ed, self.snap
        cur = snap.get("line") if snap else None
        stack = ""
        if snap and snap["stack"]:
            stack = " < ".join("%s:%d" % (f if f != "<module>" else "module", l) for f, l in snap["stack"])
        self.header(y0, "Source  %s" % stack, 0)
        rows, n = h - 1, len(ed.lines)
        off = self.off[0]
        if self.vline < off:
            off = self.vline
        elif self.vline >= off + rows:
            off = self.vline - rows + 1
        self.off[0] = off = max(0, off)
        gw = len(str(n))
        for r in range(rows):
            idx = off + r
            y = y0 + 1 + r
            if idx >= n or y >= bot:
                break
            iscur = cur == idx + 1
            bp = (idx + 1) in self.eng.bps
            g = "%s%s%*d " % ("*" if bp else " ", ">" if iscur else " ", gw, idx + 1)
            ga = ed.A_red if bp else (ed.A_ok if iscur and hasattr(ed, "A_ok") else ed.A_gut)
            if idx == self.vline and self.focus == 0:
                ga |= curses.A_REVERSE
            ed.put(y, 0, g, ga)
            chars, attrs = ed.line_cells(idx, None, None, ed.W)
            avail = max(1, ed.W - len(g))
            if iscur:
                a = ed.A_err if (self.pm and self.state == "finished") else ed.A_cur
                ed.put(y, len(g), "".join(chars[:avail]).ljust(avail), a)
            else:
                ed.put_cells(y, len(g), chars[:avail], attrs[:avail])

    def draw_vars(self, idx: int, y0: int, h: int, bot: Any) -> None:
        ed, snap = self.ed, self.snap
        lst, note = [], None
        if snap:
            lst = snap["locals"] if idx == 1 else snap["globals"]
            if lst is None:
                lst, note = [], "(module level - the variables are the Globals)"
        items = [it for it in lst if self.show_all or not it[4]]
        self.items[idx] = items
        if idx == 1:
            title = "Locals" + (" in %s()" % snap["func"] if snap and snap["locals"] is not None else "")
        else:
            title = "Globals" + (" (all)" if self.show_all else "")
        self.header(y0, title, idx)
        rows = h - 1
        sel = self.sel[idx] = min(self.sel[idx], max(0, len(items) - 1))
        off = self.off[idx]
        if sel < off:
            off = sel
        elif sel >= off + rows:
            off = sel - rows + 1
        self.off[idx] = off = max(0, off)
        if note and not items:
            ed.put(y0 + 1, 1, note, ed.A_gut)
        elif not items and snap:
            ed.put(y0 + 1, 1, "(empty)", ed.A_gut)
        for r in range(rows):
            k, y = off + r, y0 + 1 + r
            if k >= len(items) or y >= bot:
                break
            name, _tn, val, _lg, _hid = items[k]
            changed = name in self.chg[idx]
            text = "%s%s = %s" % ("*" if changed else " ", name, val)
            a = ed.A_chg if changed else 0
            if self.focus == idx and k == sel:
                ed.put(y, 0, text.ljust(ed.W), a | curses.A_REVERSE)
            else:
                ed.put(y, 0, text, a)

    def draw_output(self, y0: int, h: int, bot: Any) -> None:
        ed, eng = self.ed, self.eng
        self.header(y0, "Output", 3)
        rows = h - 1
        with eng.out.lock:
            lines = [tuple(l) for l in eng.out.lines[-(rows + self.out_off + 2) :]]
        if lines and lines[-1][0] == "":
            lines.pop()
        self.out_off = min(self.out_off, max(0, len(lines) - rows)) if len(lines) >= rows else 0
        end = len(lines) - self.out_off
        for r, (text, kind) in enumerate(lines[max(0, end - rows) : end]):
            y = y0 + 1 + r
            if y >= bot:
                break
            ed.put(y, 0, text, ed.A_red if kind == 1 else (ed.A_gut if kind == 2 else 0))


def main(argv: list[str]) -> int:
    goto, path, dbg = None, None, False
    for a in argv[1:]:
        m = re.fullmatch(r"\+(\d+)(?:,(\d+))?", a)
        if m:
            goto = (int(m.group(1)), int(m.group(2) or 1))
        elif a in ("-d", "--debug"):
            dbg = True
        elif a in ("--help"):
            print(__doc__)
            return 0
        elif a != "--":
            path = a
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("nano-py needs a terminal.", file=sys.stderr)
        return 1
    cfg = Config()
    state = State(cfg)
    os.environ.setdefault("ESCDELAY", "25")
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")

    def run(scr: Any) -> None:
        curses.raw()
        curses.nonl()
        curses.noecho()
        scr.keypad(True)
        with contextlib.suppress(AttributeError, curses.error):
            curses.set_escdelay(25)
        Editor(scr, cfg, state, path, goto).run(start_debug=dbg)

    if sys.stdout is not None:
        sys.stdout.write("\x1b[?2004h")
        sys.stdout.flush()
    try:
        curses.wrapper(run)
    finally:
        sys.stdout = sys.__stdout__
        sys.stderr = sys.__stderr__
        sys.stdin = sys.__stdin__
        builtins.input = _ORIG_INPUT
        if sys.stdout is not None:
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
