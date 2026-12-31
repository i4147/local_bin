#!/data/data/com.termux/files/usr/bin/env python
# -*- coding: utf-8 -*-
r"""PROMPT: turbo-text-editor.py, a single-file, stdlib-only Turbo-style
(Borland blue) curses text editor for Linux/Termux with multiple buffers, drop-down menus, block
commands, search/replace, undo/redo and CJK-aware display math.

PURPOSE & SCOPE
- Implement a terminal text editor named turbo-text-editor (__version__ = "1.0.0", APP_NAME =
"turbo-text-editor") that runs entirely on the curses module; it never spawns processes and has
no third-party dependencies (Python 3.11+).
- Line 1 is the Termux shebang "#!/data/data/com.termux/files/usr/bin/env python"; line 2 is the
coding cookie "# -*- coding: utf-8 -*-"; the module docstring follows them.
- The module must stay importable as a library: Buffer and the width helpers are pure Python with
no curses dependency and are unit-testable; export __all__ = ["Buffer", "char_width",
"line_width", "main", "visual_col"].

FUNCTIONAL REQUIREMENTS - CLI AND STARTUP
- main(argv: Optional[list[str]] = None) -> int builds an argparse.ArgumentParser with prog
"turbo-text-editor", description "A single-file Turbo-style text editor (curses, stdlib only)."
and epilog "Happy editing " + chr(8212) + " Alt+H or F1 for help inside the editor." (chr(8212)
is an em dash). Positional files: nargs="*", help "file(s) to edit (each gets a buffer)".
-V/--version prints "turbo-text-editor 1.0.0".
- If stdin or stdout is not a tty, print "turbo-text-editor: this editor needs an interactive
terminal (tty)" to stderr and return 3. Otherwise run curses.wrapper(_run, files, box); a
RuntimeError from _run prints "{APP_NAME}: {e}" to stderr and returns 3; otherwise return the
editor exit code from the box.
- Exit codes: 0 normal exit; 1 argparse usage error; 2 an initial file could not be loaded (the
editor still runs with an empty buffer); 3 not a terminal or terminal init failed.
- _run(stdscr, filenames, exit_code_box) sets up the terminal: curses.raw() (Ctrl+S/Q/C reach the
editor), curses.curs_set(1), stdscr.keypad(False) (escape sequences are decoded manually),
curses.nonl(); color support is required (curses.has_colors()), else raise RuntimeError("terminal
has no color support"); ESCDELAY is set to 25 ms via os.environ.setdefault("ESCDELAY", "25") and
curses.set_escdelay(25) (suppressed AttributeError). It then builds Editor(stdscr, filenames),
copies curses.LINES/COLS into editor.screen_rows/screen_cols and stores editor.mainloop() into
exit_code_box[0].
- _init_colors() calls start_color(), use_default_colors() and initializes 14 pairs: C_MENU 1
black/cyan, C_MENUTXT 2 white/blue, C_STATUS 3 black/cyan, C_BLOCK 4 yellow/blue, C_BLOCKBG 5
yellow/blue, C_SHADOW 6 black/black, C_DIALOG 7 white/blue, C_INPUT 8 black/white, C_SEL 9
yellow/blue, C_TITLE 10 yellow/blue, C_ERROR 11 yellow/red, C_SCROLL 12 cyan/blue, C_HOT 13
red/cyan, C_HOT2 14 red/white (module constants C_MENU..C_HOT2).

FUNCTIONAL REQUIREMENTS - SCREEN LAYOUT
- The Editor owns the whole screen: text_top = 2, text_height = max(1, rows - 4), text_width =
max(1, cols - 1) (rightmost column reserved for the scrollbar).
- Row 0: menu bar (black on cyan) drawing " {name} " for each of the seven menus starting at column
2, the hotkey letter in red (C_HOT, bold), the open menu in C_SEL bold, and the tag "
turbo-text-editor " right-aligned when it fits.
- Row 1: ruler (black on cyan) printing the column number at every visual column that is a positive
multiple of TAB_SIZE (8), plus a chr(9662) marker at the cursor's visual column.
- Text area: one buffer line per row from buffer.top; lines past EOF show "~" followed by spaces in
C_SCROLL. Tabs are expanded to spaces to the next multiple of 8. Horizontal scrolling skips left
columns width-aware. The marked block is drawn in C_BLOCK bold unless hidden; the rest is
C_MENUTXT. A vertical scrollbar occupies the last column: a full-height chr(9608) column, then
per row a space inside the thumb range and chr(9617) outside, the thumb computed from top/total
fractions.
- Status line (rows - 2, black on cyan): a flash message (visible for exactly one keypress) or else
" {cy+1}:{cx+1}  {Insert|Overwrite}{Readonly }{*}" on the left (asterisk when modified),
"[{cur+1}/{n}] {name} (modified)" on the right, the pending two-key label while a ^K/^Q prefix is
active, and a bold "Block" indicator when a selection exists.
- Hints line (rows - 1): STATUS_HINTS = "F1 Help  F2 Save  F3 Find next  F6 Next buf  F10 Menu
Alt+X Quit" in reversed C_MENUTXT.
- Drop-down menus: double-line frames using chr(9556), chr(9552), chr(9559), chr(9553), chr(9562),
chr(9565) with chr(9472) separator rows, items black on white (C_INPUT) and the marked item in
C_SEL, the hotkey letter bright+underlined, the shortcut hint right-aligned, and a two-column
drop shadow plus a bottom shadow row in C_SHADOW.
- All writes go through _put(y, x, s, attr), which clips to the screen and suppresses curses.error
and UnicodeEncodeError (bottom-right corner, non-encodable chars).

FUNCTIONAL REQUIREMENTS - MENUS AND ACTIONS
- MENUS is a class attribute of (name, hotkey, items) where each item is (label, hotkey, action)
and ("-", "", "") is a separator: File(F): New/N, Open.../O, Save/S, Save as.../A, Save all/L,
Change dir.../D, DOS/Shell out/D, Quit/Q. Edit(E): Cut/T, Copy/C, Paste/P, Clear/L, Show
clipboard/S. Search(S): Find/F, Replace/R, Search again/A. Undo(U): Undo/U, Redo/R, Clear
history/C. Move(M): Go to line.../L, Go to column.../C, Go to top/T, Go to bottom/B, Toggle
bookmark/K, Go to bookmark.../G. Windows(W): Buffer list/B, Next buffer/N, Close buffer/C, Split
window/S, Zoom window/Z. Help(H): Editor help/E, About/A.
- menu_shortcut(action) returns right-aligned hints: save "F2", find "^Q F", replace "^Q A",
search_again "F3", undo "Alt+Bksp", redo "Alt+Sh+Bksp", quit "Alt+X", cut "Sh+Del", copy "^Ins",
paste "Sh+Ins", clear "Del", nextbuf "F6", closebuf "Alt+F3", zoom "^F5", help "F1", goto_top "^Q
R", goto_bottom "^Q C", bm_toggle "^K 0-9", bm_goto "^Q 0-9", else "".
- run_action dispatches named actions: "new" inserts an empty buffer after the current one; "open"
prompts ("Open file" / "File name:") and loads via open_file (inserts after current, flash
"Loaded {name} ({n} lines)"); "save"/"saveas"/"saveall" (flashes "Saved {n} bytes to {name}" /
"Saved {saved} file(s)"); "cd" prompts ("Change directory" / "Directory:", initial os.getcwd())
and os.chdir with error dialog; "shell" only shows the "DOS/Shell out" message box explaining the
editor never spawns subprocesses; "quit" runs try_quit; "cut" and "copy" copy the selection to
the editor clipboard (cut also deletes, flash "Block cut"/"Block copied"); "paste" inserts the
clipboard; "clear" deletes the selection; "showclip" shows the clipboard in a message box
("(clipboard empty)" when empty); "find", "replace", "search_again"; "undo"/"redo" (flash
"Undo"/"Redo" or "Nothing to undo"/"Nothing to redo" as error); "clearundo";
"goto_line"/"goto_col" (numeric prompts, 1-based); "goto_top"/"goto_bottom";
"bm_toggle"/"bm_goto" (bookmark numbers 0-9); "buffers"; "nextbuf" (cycles only when more than
one buffer); "closebuf"; "split"/"zoom" toggle state flags and flash "Split window on/off" /
"Zoom on/off" (no layout change); "help"; "about" (message box with APP_NAME, version and "A
single-file Turbo-style text editor.\nPython 3.11+ / curses. No dependencies.").
- Menu navigation: F10 opens the first menu; Esc or F10 closes; Left/Right cycle menus wrapping;
Up/Down move skipping separators; Enter runs the marked item; a plain letter runs the item whose
hotkey matches (case-insensitive) and closes; any unhandled key closes the menu and is dispatched
normally (unless it is Esc).
- try_quit visits every modified buffer (switching to it), asks confirm("Quit", "{name} is
modified.\nSave before quitting?") and saves on Yes, then stops the mainloop. close_buffer asks
confirm("Close buffer", "{name} has been modified.\nSave before closing?"), saves on Yes, removes
the buffer (or replaces the last one with an empty UNTITLED buffer).

FUNCTIONAL REQUIREMENTS - KEY BINDINGS
- F1 help, F2 save, F3 search again, F5 zoom toggle, F6 next buffer, F10 menu.
- Arrows move (horizontal motion joins across line ends; vertical clamps); Home/End (and KEY_BEG)
go to line start/end; PgUp/PgDn move cursor and top by text_height. Shift+arrows
(KEY_SR/KEY_SF/KEY_SLEFT/KEY_SRIGHT) and Shift+Home/End (KEY_SHOME/KEY_SEND) extend the
selection.
- KEY_SDC (Shift+Del) cut, KEY_SIC (Shift+Ins) paste, KEY_IC (Ins) toggles insert mode, KEY_DC
(Del) deletes the shift-selection or the char at the cursor, KEY_BACKSPACE (also 8 and 127)
deletes backward, KEY_BTAB (Shift+Tab) outdents the selection, Tab (9) indents the selection or
inserts a literal tab character, Enter (10/13/KEY_ENTER) splits the line, KEY_RESIZE re-reads the
terminal size.
- Plain printable characters (codepoints 32..0x10FFFF that are not KEY_ constants and
chr(ch).isprintable()) replace a Shift-made selection, then insert; a ^K-marked block is kept
while typing.
- Ctrl+letter (codes 1..26): ^A toggles undo recording (flash "Undo recording on/off"); ^C copies
the block; ^K and ^Q arm the two-key prefixes (pending labels "^K: B K C V Y R W P H T I O 0-9"
and "^Q: F A S D E X R C Y 0-9"); ^L repeats the last search; ^S saves; ^T deletes the word right
of the cursor (at end of line, the word left); ^V toggles insert mode; ^Y deletes the current
line; ^Z undoes; any other Ctrl combo flashes "^{chr(ch + 64)}: unassigned".
- ^K second key: B block begin, K block end (at cursor), C copy block to cursor, V move block to
cursor, Y delete block, H hide/show the highlight, T mark the word under the cursor, R read a
file into the block area (prompt "Read block" / "File to read into block:"), W write the block to
a file (prompt "Write block" / "Write block to file:", error flash "No block marked" without a
selection), P write the block to BLOCK.PRN in the current directory (flash "Printed block to
BLOCK.PRN ({n} bytes)"), I indent and O outdent the block by one tab, digits 0-9 set a bookmark
(flash "Bookmark {c} set"); anything else flashes "^K ?: unknown block command".
- ^Q second key: F find, A replace, S line start, D line end, E screen top, X screen bottom, R file
top (resets cy/cx/top/left), C file bottom, Y delete to end of line, digits 0-9 jump to a
bookmark (error flash "Bookmark {c} not set"); anything else flashes "^Q ?: unknown command".
- Alt combos are decoded from ESC sequences: Alt+Backspace (also bytes 8/127) undoes, Alt+X quits,
Alt+F3 closes the buffer, Alt+<letter> opens the menu with that hotkey, Alt+G jumps to a line,
anything else flashes "Alt+{c}: unassigned". Plain Esc alone is ignored in the main loop.

FUNCTIONAL REQUIREMENTS - SEARCH AND REPLACE
- cmd_find prompts ("Find" / "Text to find:", initial last_search, history search_hist) then ("Find
options" / "Options (U/B/W/G, blank=none):", initial last_opts); Esc on the options prompt keeps
the previous options. Options: U case-insensitive, W whole words only, B search backwards, G
entire file from the top (or from the bottom when combined with B), N (replace only) replace
without asking.
- search_step continues from (cy, cx + 1) forward or (cy, cx - 1) backwards, selects the match,
scrolls it into view and flashes "Found at {line+1}:{col+1}"; a miss flashes '"{needle}" not
found' (error) and clears the selection.
- cmd_replace prompts ("Replace" / "Text to find:"), ("Replace" / 'Replace "{s}" with:') and
("Replace options" / "Options (U/B/W/G/N):"). With N it runs replace_all immediately and flashes
"Replaced {n} occurrence(s)". Otherwise replace_interactive: find without wrap from the cursor
(from (0, 0) with G), wrap once more from (0, 0) when the first pass misses, select each
occurrence, and ask via a "Replace" dialog with [ Yes ] [ No ] [ All ] [ Stop ] buttons (arrow
keys, Tab and letters y/n/a/s/q; Esc = Stop). Yes replaces the occurrence and continues after it;
All replaces the rest globally and flashes "Replaced {n + 1} occurrence(s)"; No skips; Stop ends
with the selection cleared.
- Buffer.find(needle, opts, start, wrap) returns the next (line, col) or None; whole-word matching
uses the [A-Za-z0-9_] character class as word characters. replace_all rewrites every line,
records a single undo step and returns the count.

FUNCTIONAL REQUIREMENTS - DIALOGS
- prompt(title, label, initial="", history=None) -> Optional[str]: modal 7-row dialog, width
min(60, max(40, cols - 4)); label, an input field showing the tail of the value, the hint
"Enter=OK  Esc=Cancel" (plus "  " + chr(8593) + "=History" with history); Enter returns the text,
Esc returns None, Backspace deletes, Ctrl+U clears, Up/Down cycle the history (Up wraps to the
last entry), printable non-combining characters append.
- message(title, text, err=False): modal box with the text lines (yellow on red when err), an "[ OK
]" button; Enter, Esc and F10 dismiss.
- confirm(title, text) -> bool: "[ Yes ]" and "[ No ]" buttons; Left/Right/Tab toggle, Enter picks,
y/Y -> True, n/N and Esc -> False.
- help_screen: full-screen paged help built from a box-framed header ("turbo-text-editor Help") and
a static body with the sections MOVING, EDITING, BLOCKS (Turbo style), SEARCH, FILES / WINDOWS,
OTHER listing the bindings above (arrows written with chr(8593), chr(8595), chr(8592),
chr(8594)); navigation line " PgDn/PgUp/" + chr(8593) + chr(8595) + " navigate   Esc exit help
{from}-{to}/{total}"; PgDn/Down and PgUp/Up page, Home goes to the top, Esc/q/Q/F1 exits.
- buffer_list_dialog: entries "{i+1}. {name}{ *}" plus "  ({n} lines)"; Up/Down move, Enter
switches, D closes the selected buffer (with save confirm), Esc cancels; footer "Enter=switch
D=close  Esc=cancel".

PUBLIC INTERFACE
- def _F(n: int) -> int: curses.KEY_F0 + n (function-key code helper).
- def char_width(ch: str) -> int: 8 for a raw tab, 0 for combining characters, 2 for East Asian W/F
widths, else 1 (unicodedata). def visual_col(line: str, logical: int) -> int: logical char index
to screen column with tab stops of 8. def line_width(line: str) -> int: visual_col(line,
len(line)). def _expand_tabs(line: str) -> str: replace tabs with spaces up to the next multiple
of 8 (width-aware). def _wordch(ch: str) -> bool: word-character test via _WORD_RE =
re.compile(r"[A-Za-z0-9_]"). def _replace_line(line, old, new, caseless, whole) -> tuple[str,
int]: one-line replace returning (new_line, count).
- @dataclass UndoEntry: cy: int; cx: int; removed: list[str]; added: list[str]; kind: str = "edit".
- class Buffer(filename: Optional[str] = None, lines: Optional[list[str]] = None): a list-of-lines
document with cursor (cy, cx as character offset), scroll (top, left as visual column), modified
flag, insert_mode (default True), selection state, undo/redo stacks (bounded to 10000 entries,
redo cleared on each new edit), undo_on toggle, last_search/last_replace/last_opts, bookmarks
dict, readonly flag and vertical_scrollbar (True). An empty or absent lines list becomes [""];
name = basename or "UNTITLED". Methods: __len__() -> int; property line -> str; clamp_cursor();
do_undo() -> bool; do_redo() -> bool; insert_text(text: str) (raises PermissionError("buffer is
read-only") when readonly); newline(); delete_forward() -> bool; delete_backward() -> bool;
sel_sorted() -> Optional[tuple[int, int, int, int]]; sel_text() -> str; delete_selection();
mark_block_begin(); mark_block_end(); mark_word(); copy_block_to_cursor(move: bool) -> bool;
write_block(path: str) -> int; read_block(path: str) -> int; indent_selection(outdent: bool =
False) -> bool; load(filename: Optional[str] = None); save(filename: Optional[str] = None) ->
int; find(needle: str, opts: str = "", start: Optional[tuple[int, int]] = None, wrap: bool =
True) -> Optional[tuple[int, int]]; replace_all(old: str, new: str, opts: str = "") -> int. The
private atoms _push_undo, _apply and _splice(ln, n_del, new_lines, kind) implement the undo
journal.
- class Editor(stdscr: "curses.window", filenames: list[str]): the curses application; class
attributes MENUS, STATUS_HINTS = "F1 Help  F2 Save  F3 Find next  F6 Next buf  F10 Menu  Alt+X
Quit", the sentinel _ALT_HANDLED = -2 and the decode tables _CSI_KEYS, _CSI_MOD, _SS3_KEYS. Key
public methods: mainloop() -> int; run_action(action: str); handle_key(ch: int); get_key() ->
int; menu_nav(ch: int) -> bool; prompt(title: str, label: str, initial: str = "", history:
Optional[list[str]] = None) -> Optional[str]; message(title: str, text: str, err: bool = False);
confirm(title: str, text: str) -> bool; help_screen(); open_file(name: str); save_current();
close_buffer(); try_quit(); cmd_find(); cmd_replace(); search_step(); replace_interactive(old:
str, new: str, opts: str); buffer_list_dialog(); draw(); scroll_into_view(); set_flash(msg: str,
err: bool = False); _handle_resize().
- def _init_colors() -> None; def _run(stdscr: "curses.window", filenames: list[str],
exit_code_box: list[int]) -> None; def main(argv: Optional[list[str]] = None) -> int.
- Constants: __version__ = "1.0.0"; APP_NAME = "turbo-text-editor"; TAB_SIZE = 8; _CURSES_KEYS =
frozenset of every int value in vars(curses) named KEY_*; the color pair ids C_MENU through
C_HOT2; module guard if __name__ == "__main__": raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Startup: each requested file becomes a Buffer loaded eagerly; a load failure (OSError or
UnicodeError) records the message "Cannot open {fn}: {e.strerror or e}", sets exit code 2 and
substitutes an empty buffer; the first message becomes the initial status flash (cut to 60 chars,
reverse+bold).
- Mainloop: draw, read one key, ignore the _ALT_HANDLED sentinel (its flash stays visible), clear
the flash, dispatch to menu_nav when a menu is open (closing it first for unhandled keys) or
handle_key; a PermissionError from a readonly buffer flashes "Buffer is read-only" as an error.
- Input decoding: stdscr.keypad(False); get_key() loops on getch(), maps KeyboardInterrupt to 27
(Esc), absorbs KEY_RESIZE via _handle_resize (update_lines_cols, reset left, clamp top), and on
27 calls _decode_escape. _read_more(timeout_ms) reads one more byte via select on stdin (40 ms
timeout; -1 when nothing arrives). ESC + "[" collects a CSI body (max 8 bytes, ended by a letter
or "~") for _decode_csi; ESC + "O" handles SS3 (P/Q/R/S map to F1-F4, letters A-D/H/F to
arrows/home/end); ESC + printable dispatches _alt_key and returns _ALT_HANDLED; a lone ESC after
the timeout returns 27. _decode_csi maps A/B/C/D/H/F, "Z" (backtab), the n~ forms (1/7 and 4/8
home/end, 5/6 PgUp/PgDn, 2 Ins, 3 Del), 11-15 to F1-F5, 17-21 to F6-F10, 23-24 to F11-F12, "3;2~"
to Shift+Del, "2;2~" to Shift+Ins and n;2<letter> to the shifted arrow/home/end keys; anything
unknown returns 27.
- Buffer model: lines is a plain list[str]; every mutation goes through _splice (records
removed/added lines, sets modified, clears the selection) or records an equivalent undo entry;
undo and redo are inverse journals applied by swapping the added lines back for the removed ones
and restoring (cy, cx). Selections are (bl, bc, el, ec) tuples, inclusive start / exclusive end,
normalized by sel_sorted; sel_shift distinguishes Shift-made selections (typing replaces them)
from ^K-marked blocks (typing keeps them); hidden_block suppresses the highlight only.
- Block operations: copy_block_to_cursor(move) remembers the drop target, for a move first deletes
the block (adjusting the target row: above the block shifts up by the block height, a target
inside the block clamps to its start), then splices the block lines in at the cursor and moves
the cursor behind the inserted text. indent_selection drops a last line that ends at column 0,
prefixes every line with a tab (or removes one tab or up to 4 leading spaces when outdenting),
re-marks the block and sets sel_shift False. write_block/read_block use UTF-8 with
surrogateescape on write and errors="replace" on read plus CRLF/CR normalization, returning byte
counts.
- File I/O: load decodes UTF-8 (errors="replace"), normalizes newlines, splits on "\n", resets
cursor/undo/selection and marks the buffer readonly when the file exists and os.access(filename,
os.W_OK) is False; save joins with "\n", encodes UTF-8 with surrogateescape and writes atomically
to "{filename}.swp" (flush + os.fsync) then os.replace onto the target; both return the byte
count.
- Drawing runs every loop iteration: erase, menu bar, ruler, text (with per-character selection
highlighting and CJK-aware columns), status, hints, dropdown, then the curses cursor is moved to
the visual cursor position when on-screen.

EDGE CASES & ERROR HANDLING
- Non-tty stdout/stdin, and terminals without color, exit with code 3 and a stderr message; curses
errors while writing at screen edges are suppressed by _put.
- Read-only buffers: insert_text raises PermissionError which the mainloop converts into an error
flash; save clears the readonly flag; loads set it from filesystem permissions.
- Load failures at startup never abort the editor (exit code 2, empty buffer). Save failures raise
OSError into an "Error" message dialog ("Cannot save {name}:\n{reason}").
- Unassigned keys flash and are otherwise ignored: "^X: unassigned", "^K ?"/"^Q ? unknown", "Alt+c:
unassigned". An unbound F-key must not insert its codepoint (KEY_ constants are filtered before
insertion).
- Empty files, empty lines and a cursor at end-of-buffer are always valid states; the buffer never
holds zero lines. Overwrite mode only eats characters for single-line inserts. Combining
characters are appended but measure zero width.
- Terminal resize resets horizontal scroll (left = 0) and clamps the vertical scroll of every
buffer; the pending ^K/^Q prefix and open menus survive since they live on the Editor.
- Ctrl+C behaves as Esc inside dialogs (get_key maps KeyboardInterrupt to 27).

NON-FUNCTIONAL
- Stdlib only: argparse, contextlib, curses, dataclasses, os, re, select, sys, textwrap, typing,
unicodedata; no subprocesses, no network, no filesystem writes except saves, block writes and
BLOCK.PRN.
- Deterministic, single-threaded, blocking input loop; screen updates are a full redraw per
keypress, which is fast enough for interactive use.
- CJK correctness: cursor motion, ruler, selection highlight and horizontal scroll all use display
width (east_asian_width W/F = 2, combining = 0), tabs stop every 8 columns.
- The editor never modifies a file on disk until the user saves (atomic .swp + rename). Undo
history is bounded to 10000 entries per buffer. Linux/Termux first (Termux shebang), works on any
POSIX terminal; the manual ESC decoding keeps CSI-arrow terminals working without ncurses keypad
mode."""

from __future__ import annotations
import argparse
import contextlib
import curses
from dataclasses import dataclass
import os
import re
import select as _select
import sys
from textwrap import dedent
from typing import Optional
import unicodedata


__version__: str = "1.0.0"
__all__: list[str] = ["Buffer", "char_width", "line_width", "main", "visual_col"]

APP_NAME: str = "turbo-text-editor"


def _F(n: int) -> int:
    """curses code for function key n (curses has KEY_F0, not KEY_F)."""
    return curses.KEY_F0 + n


# Every value getch() can return that is a *key constant* (not a character).
_CURSES_KEYS = frozenset(v for k, v in vars(curses).items() if k.startswith("KEY_") and isinstance(v, int))


# ------------------------------------------------------------------ widths

TAB_SIZE: int = 8


def char_width(ch: str) -> int:
    """Display width of one character (2 for CJK/fullwidth, 0 for combining)."""
    if ch == "\t":
        return TAB_SIZE  # only reached when measuring raw; tabs expanded earlier
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def visual_col(line: str, logical: int) -> int:
    """Map a logical index in ``line`` to its on-screen column (tabs expanded)."""
    col = 0
    for i, ch in enumerate(line):
        if i >= logical:
            break
        if ch == "\t":
            col += TAB_SIZE - (col % TAB_SIZE)
        else:
            col += char_width(ch)
    return col


def line_width(line: str) -> int:
    """Display width of a whole line with tabs expanded."""
    return visual_col(line, len(line))


def _expand_tabs(line: str) -> str:
    out = []
    col = 0
    for ch in line:
        if ch == "\t":
            n = TAB_SIZE - (col % TAB_SIZE)
            out.append(" " * n)
            col += n
        else:
            out.append(ch)
            col += char_width(ch)
    return "".join(out)


# ------------------------------------------------------------------ Buffer


@dataclass
class UndoEntry:
    """One undo step: (line, col, lines-removed, lines-added)."""

    cy: int
    cx: int
    removed: list[str]
    added: list[str]
    kind: str = "edit"


class Buffer:
    """A text buffer: list of lines, cursor, selection, undo stack, filename.

    Pure-python, no curses; unit-testable.  Coordinates are
    (line_index, char_index) — ``cx`` is a *character* offset into the
    line's ``str``, not a screen column.
    """

    def __init__(self, filename: Optional[str] = None, lines: Optional[list[str]] = None) -> None:
        self.filename = filename
        self.name = os.path.basename(filename) if filename else "UNTITLED"
        self.lines: list[str] = list(lines) if lines is not None else [""]
        if not self.lines:
            self.lines = [""]
        self.cy = 0
        self.cx = 0
        self.top = 0  # first visible line
        self.left = 0  # first visible column (visual)
        self.modified = False
        self.insert_mode = True
        # block / selection: (bl, bc, el, ec) inclusive start, exclusive end
        self.sel: Optional[tuple[int, int, int, int]] = None
        self.sel_shift = False  # True = made with Shift+arrows (typing replaces)
        self.hidden_block = False
        self.clip: list[str] = []  # internal clipboard (shared global)
        self.undo: list[UndoEntry] = []
        self.redo: list[UndoEntry] = []
        self.undo_on = True
        self.last_search: Optional[str] = None
        self.last_replace: Optional[str] = None
        self.last_opts: str = ""
        self.bookmarks: dict = {}
        self.readonly = False
        self.vertical_scrollbar = True

    # ------------------------------------------------------------- basics
    def __len__(self) -> int:
        return len(self.lines)

    @property
    def line(self) -> str:
        return self.lines[self.cy]

    def clamp_cursor(self) -> None:
        self.cy = max(0, min(self.cy, len(self.lines) - 1))
        self.cx = max(0, min(self.cx, len(self.lines[self.cy])))

    # -------------------------------------------------------------- undo
    def _push_undo(self, removed: list[str], added: list[str], kind: str = "edit") -> None:
        if not self.undo_on:
            return
        self.undo.append(UndoEntry(self.cy, self.cx, list(removed), list(added), kind))
        if len(self.undo) > 10000:
            del self.undo[: len(self.undo) - 10000]
        self.redo.clear()

    def _apply(self, entry: UndoEntry) -> UndoEntry:
        """Apply an undo entry to the buffer; returns the inverse entry."""
        ln = entry.cy
        removed, added = entry.removed, entry.added
        new = list(self.lines)
        # replace added lines with removed lines
        new[ln : ln + len(added)] = removed
        if not new:
            new = [""]
        self.lines = new
        self.cy = max(0, min(entry.cy, len(new) - 1))
        self.cx = max(0, min(entry.cx, len(self.lines[self.cy])))
        inverse = UndoEntry(entry.cy, entry.cx, added, removed, entry.kind)
        return inverse

    def do_undo(self) -> bool:
        if not self.undo:
            return False
        entry = self.undo.pop()
        inv = self._apply(entry)
        self.redo.append(inv)
        return True

    def do_redo(self) -> bool:
        if not self.redo:
            return False
        entry = self.redo.pop()
        inv = self._apply(entry)
        self.undo.append(inv)
        return True

    # -------------------------------------------------------- edit atoms
    def _splice(self, ln: int, n_del: int, new_lines: list[str], kind: str = "edit") -> None:
        """Replace ``n_del`` lines at index ``ln`` with ``new_lines`` (records undo)."""
        removed = self.lines[ln : ln + n_del]
        self._push_undo(removed, new_lines, kind)
        self.lines[ln : ln + n_del] = new_lines
        if not self.lines:
            self.lines = [""]
        self.modified = True
        self.sel = None

    def insert_text(self, text: str) -> None:
        """Insert ``text`` at the cursor (may contain newlines)."""
        if self.readonly:
            msg = "buffer is read-only"
            raise PermissionError(msg)
        cy, cx = self.cy, self.cx
        cur = self.lines[cy]
        before, after = cur[:cx], cur[cx:]
        parts = text.split("\n")
        if len(parts) == 1:
            if not self.insert_mode:
                # overwrite: eat as many chars as inserted
                after = after[len(text) :]
            self.lines[cy] = before + text + after
            self._push_undo([cur], [self.lines[cy]])
            self.cx += len(text)
            if self.sel_shift:
                self.sel = None
        else:
            new = [before + parts[0]] + parts[1:-1] + [parts[-1] + after]
            self._splice(cy, 1, new, "insert")
            self.cy = cy + len(parts) - 1
            self.cx = len(parts[-1])
        self.modified = True
        if self.sel_shift:
            self.sel = None  # a shift-selection is consumed by typing
        self.clamp_cursor()

    def newline(self) -> None:
        self.insert_text("\n")

    def delete_forward(self) -> bool:
        """Delete char at cursor (or join lines). Returns True if changed."""
        if self.readonly:
            return False
        cy, cx = self.cy, self.cx
        cur = self.lines[cy]
        if self.sel and self.sel_shift:
            self.delete_selection()
            return True
        if cx < len(cur):
            self._push_undo([cur], [cur[:cx] + cur[cx + 1 :]])
            self.lines[cy] = cur[:cx] + cur[cx + 1 :]
            self.modified = True
            return True
        if cy < len(self.lines) - 1:
            nxt = self.lines[cy + 1]
            self._push_undo([cur, nxt], [cur + nxt])
            self.lines[cy : cy + 2] = [cur + nxt]
            self.modified = True
            return True
        return False

    def delete_backward(self) -> bool:
        if self.readonly:
            return False
        if self.sel and self.sel_shift:
            self.delete_selection()
            return True
        cy, cx = self.cy, self.cx
        cur = self.lines[cy]
        if cx > 0:
            self._push_undo([cur], [cur[: cx - 1] + cur[cx:]])
            self.lines[cy] = cur[: cx - 1] + cur[cx:]
            self.cx -= 1
            self.modified = True
        elif cy > 0:
            prev = self.lines[cy - 1]
            self._push_undo([prev, cur], [prev + cur])
            self.lines[cy - 1 : cy + 1] = [prev + cur]
            self.cy -= 1
            self.cx = len(prev)
            self.modified = True
        return True

    # ------------------------------------------------------- selection
    def sel_sorted(self) -> Optional[tuple[int, int, int, int]]:
        """Selection normalized so start <= end."""
        if not self.sel:
            return None
        bl, bc, el, ec = self.sel
        if (bl, bc) > (el, ec):
            bl, bc, el, ec = el, ec, bl, bc
        return bl, bc, el, ec

    def sel_text(self) -> str:
        s = self.sel_sorted()
        if not s:
            return ""
        bl, bc, el, ec = s
        if bl == el:
            return self.lines[bl][bc:ec]
        out = [self.lines[bl][bc:]]
        out.extend(self.lines[bl + 1 : el])
        out.append(self.lines[el][:ec])
        return "\n".join(out)

    def delete_selection(self) -> None:
        s = self.sel_sorted()
        if not s:
            return
        bl, bc, el, ec = s
        joined = self.lines[bl][:bc] + self.lines[el][ec:]
        self._splice(bl, el - bl + 1, [joined])
        self.cy, self.cx = bl, bc
        self.sel = None
        self.sel_shift = False

    def mark_block_begin(self) -> None:
        self.sel = (self.cy, self.cx, *self.sel[2:]) if self.sel else (self.cy, self.cx, self.cy, self.cx)
        if (self.sel[0], self.sel[1]) > (self.sel[2], self.sel[3]):
            self.sel = (self.sel[2], self.sel[3], self.sel[0], self.sel[1])
        self.sel_shift = False
        self.hidden_block = False

    def mark_block_end(self) -> None:
        if self.sel:
            bl, bc = self.sel[0], self.sel[1]
            self.sel = (bl, bc, self.cy, self.cx)
        else:
            self.sel = (self.cy, self.cx, self.cy, self.cx)
        self.sel_shift = False
        self.hidden_block = False

    def mark_word(self) -> None:
        """Select the word under (or left of) the cursor."""
        line = self.lines[self.cy]
        n = len(line)
        cx = min(self.cx, n)
        start = cx
        while start > 0 and _wordch(line[start - 1]):
            start -= 1
        end = cx
        while end < n and _wordch(line[end]):
            end += 1
        if start == end:  # cursor on whitespace: grab next word
            while end < n and not _wordch(line[end]):
                end += 1
            while end < n and _wordch(line[end]):
                end += 1
        self.sel = (self.cy, start, self.cy, end)
        self.sel_shift = False
        self.hidden_block = False

    def copy_block_to_cursor(self, move: bool) -> bool:
        """Ctrl+K C / Ctrl+K V: copy or move the marked block to the cursor."""
        s = self.sel_sorted()
        if not s:
            return False
        bl, _bc, el, _ec = s
        text_lines = self.sel_text().split("\n")
        ty, tx = self.cy, self.cx  # remember the drop target
        if move:
            # remove the original block first (records undo), then re-insert
            # at the remembered target
            self.delete_selection()
            if ty > el:
                ty -= el - bl  # block sat entirely above target
            elif ty >= bl:
                ty = bl  # target was inside the block
            ty = max(0, min(ty, len(self.lines) - 1))
            tx = min(tx, len(self.lines[ty]))
            self.cy, self.cx = ty, tx
        cur = self.lines[self.cy]
        cx = self.cx
        before, after = cur[:cx], cur[cx:]
        if len(text_lines) == 1:
            new = [before + text_lines[0] + after]
        else:
            new = [before + text_lines[0]] + text_lines[1:-1] + [text_lines[-1] + after]
        self._splice(self.cy, 1, new, "block")
        self.cy = self.cy + len(text_lines) - 1
        self.cx = cx + len(text_lines[-1])
        self.clamp_cursor()
        return True

    def write_block(self, path: str) -> int:
        text = self.sel_text()
        data = text.encode("utf-8", errors="surrogateescape")
        with open(path, "wb") as f:
            f.write(data)
        return len(data)

    def read_block(self, path: str) -> int:
        with open(path, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8", errors="replace")
        self.insert_text(text.replace("\r\n", "\n").replace("\r", "\n"))
        return len(raw)

    def indent_selection(self, outdent: bool = False) -> bool:
        s = self.sel_sorted()
        if not s:
            return False
        bl, _bc, el, ec = s
        if el > bl and ec == 0:  # selection ending at col 0 excludes last line
            el -= 1
        new = []
        for i in range(bl, el + 1):
            line = self.lines[i]
            if outdent:
                if line.startswith("\t"):
                    line = line[1:]
                else:
                    stripped = line.lstrip(" ")
                    cut = min(4, len(line) - len(stripped))
                    line = line[cut:]
            else:
                line = "\t" + line
            new.append(line)
        self._splice(bl, el - bl + 1, new, "indent")
        self.cy, self.cx = bl, 0
        # keep the block marked over the same lines (Turbo keeps ^K marks)
        self.sel = (bl, 0, el, 0)
        self.sel_shift = False
        return True

    # ------------------------------------------------------------ file
    def load(self, filename: Optional[str] = None) -> None:
        if filename:
            self.filename = filename
            self.name = os.path.basename(filename)
        if not self.filename:
            return
        with open(self.filename, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8", errors="replace")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.lines = text.split("\n") or [""]
        self.cy = self.cx = self.top = self.left = 0
        self.modified = False
        self.undo.clear()
        self.redo.clear()
        self.sel = None
        if os.access(self.filename, os.W_OK) is False and os.path.exists(self.filename):
            self.readonly = True

    def save(self, filename: Optional[str] = None) -> int:
        if filename:
            self.filename = filename
            self.name = os.path.basename(filename)
        data = "\n".join(self.lines).encode("utf-8", errors="surrogateescape")
        # atomic-ish write: write to tmp then rename
        tmp = self.filename + ".swp"
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.filename)
        self.modified = False
        self.readonly = False
        return len(data)

    # --------------------------------------------------------- search
    def find(
        self, needle: str, opts: str = "", start: Optional[tuple[int, int]] = None, wrap: bool = True
    ) -> Optional[tuple[int, int]]:
        """Return (line, col) of the next match, or None.

        opts: U case-insensitive, W whole-word, B backwards, G global-from-top
        """
        if not needle:
            return None
        caseless = "U" in opts.upper()
        whole = "W" in opts.upper()
        back = "B" in opts.upper()
        if start is None:
            start = (self.cy, self.cx)
        lines = self.lines
        hay = [ln.lower() for ln in lines] if caseless else lines
        ndl = needle.lower() if caseless else needle
        n = len(lines)

        def match_at(l: int, c: int) -> bool:
            if not whole:
                return hay[l][c : c + len(ndl)] == ndl
            if hay[l][c : c + len(ndl)] != ndl:
                return False
            before_ok = c == 0 or not _wordch(lines[l][c - 1])
            end = c + len(ndl)
            after_ok = end >= len(lines[l]) or not _wordch(lines[l][end])
            return before_ok and after_ok

        if "G" in opts.upper():
            pos_list = [(0, 0)] if not back else [(n - 1, len(lines[n - 1]))]
            start = pos_list[0]

        if back:
            l, c = start
            c -= len(ndl)  # search strictly before current position
            while l >= 0:
                line = hay[l]
                while c >= 0:
                    if match_at(l, c):
                        return (l, c)
                    c -= 1
                l -= 1
                c = len(hay[l]) - len(ndl) if l >= 0 else 0
                if l >= 0 and c < 0:
                    c = len(hay[l]) - len(ndl)
            if wrap and start != (0, 0):
                return self.find(needle, opts, (len(lines) - 1, len(lines[-1])), wrap=False)
            return None
        # forward
        l, c = start
        if l >= n:
            return None
        first = True
        while l < n:
            line = hay[l]
            begin = c if first else 0
            idx = line.find(ndl, begin)
            while idx != -1:
                if match_at(l, idx):
                    return (l, idx)
                idx = line.find(ndl, idx + 1)
            l += 1
            first = False
        if wrap and start != (0, 0):
            return self.find(needle, opts, (0, 0), wrap=False)
        return None

    def replace_all(self, old: str, new: str, opts: str = "") -> int:
        """Global replace; returns number of replacements."""
        count = 0
        old_lines = list(self.lines)
        caseless = "U" in opts.upper()
        whole = "W" in opts.upper()
        for i, line in enumerate(self.lines):
            if not line:
                continue
            replaced, cnt = _replace_line(line, old, new, caseless, whole)
            if cnt:
                self.lines[i] = replaced
                count += cnt
        if count:
            if self.undo_on:
                self.undo.append(UndoEntry(0, 0, old_lines, list(self.lines), "replace"))
                if len(self.undo) > 10000:
                    del self.undo[: len(self.undo) - 10000]
                self.redo.clear()
            self.modified = True
        return count


_WORD_RE = re.compile(r"[A-Za-z0-9_]")


def _wordch(ch: str) -> bool:
    return bool(_WORD_RE.match(ch))


def _replace_line(line: str, old: str, new: str, caseless: bool, whole: bool) -> tuple[str, int]:
    if not old:
        return line, 0
    hay = line.lower() if caseless else line
    ndl = old.lower() if caseless else old
    out = []
    i = 0
    cnt = 0
    while i <= len(line):
        idx = hay.find(ndl, i)
        if idx == -1:
            out.append(line[i:])
            break
        ok = True
        if whole:
            before_ok = idx == 0 or not _wordch(line[idx - 1])
            end = idx + len(ndl)
            after_ok = end >= len(line) or not _wordch(line[end])
            ok = before_ok and after_ok
        if ok:
            out.append(line[i:idx])
            out.append(new)
            i = idx + len(ndl)
            cnt += 1
        else:
            out.append(line[i : idx + 1])
            i = idx + 1
    return "".join(out), cnt


# ------------------------------------------------------------------ editor UI

# Color pairs (Turbo palette)
C_MENU: int = 1  # menu bar: black on cyan
C_MENUTXT: int = 2  # normal text: white on blue
C_STATUS: int = 3  # status line: black on cyan
C_BLOCK: int = 4  # block highlight: white on red  (actually yellow on blue)
C_BLOCKBG: int = 5  # block: yellow on blue
C_SHADOW: int = 6  # drop shadow: dark gray on black
C_DIALOG: int = 7  # dialog frame: white on blue
C_INPUT: int = 8  # input field: black on white
C_SEL: int = 9  # menu selection: black on green  -> yellow on blue
C_TITLE: int = 10  # title: yellow on blue
C_ERROR: int = 11  # error msg: yellow on red
C_SCROLL: int = 12  # scrollbar: black on cyan
C_HOT: int = 13  # hotkey letter: red on cyan
C_HOT2: int = 14  # hotkey in dropdown: red on white


class Editor:
    """The curses application: owns the screen, buffers, menus, dialogs."""

    MENUS = [
        (
            "File",
            "F",
            [
                ("New", "N", "new"),
                ("Open...", "O", "open"),
                ("Save", "S", "save"),
                ("Save as...", "A", "saveas"),
                ("Save all", "L", "saveall"),
                ("-", "", ""),
                ("Change dir...", "D", "cd"),
                ("DOS/Shell out", "D", "shell"),
                ("-", "", ""),
                ("Quit", "Q", "quit"),
            ],
        ),
        (
            "Edit",
            "E",
            [
                ("Cut", "T", "cut"),
                ("Copy", "C", "copy"),
                ("Paste", "P", "paste"),
                ("Clear", "L", "clear"),
                ("-", "", ""),
                ("Show clipboard", "S", "showclip"),
            ],
        ),
        ("Search", "S", [("Find", "F", "find"), ("Replace", "R", "replace"), ("Search again", "A", "search_again")]),
        (
            "Undo",
            "U",
            [("Undo", "U", "undo"), ("Redo", "R", "redo"), ("-", "", ""), ("Clear history", "C", "clearundo")],
        ),
        (
            "Move",
            "M",
            [
                ("Go to line...", "L", "goto_line"),
                ("Go to column...", "C", "goto_col"),
                ("-", "", ""),
                ("Go to top", "T", "goto_top"),
                ("Go to bottom", "B", "goto_bottom"),
                ("-", "", ""),
                ("Toggle bookmark", "K", "bm_toggle"),
                ("Go to bookmark...", "G", "bm_goto"),
            ],
        ),
        (
            "Windows",
            "W",
            [
                ("Buffer list", "B", "buffers"),
                ("Next buffer", "N", "nextbuf"),
                ("Close buffer", "C", "closebuf"),
                ("-", "", ""),
                ("Split window", "S", "split"),
                ("Zoom window", "Z", "zoom"),
            ],
        ),
        ("Help", "H", [("Editor help", "E", "help"), ("About", "A", "about")]),
    ]

    STATUS_HINTS = "F1 Help  F2 Save  F3 Find next  F6 Next buf  F10 Menu  Alt+X Quit"

    def __init__(self, stdscr: "curses.window", filenames: list[str]) -> None:
        self.stdscr = stdscr
        self.buffers: list[Buffer] = []
        self.cur = 0
        self.running = True
        self.exit_code = 0
        self.menu_open = -1  # index into MENUS, -1 = closed
        self.menu_item = 0
        self.zoomed = False
        self.split = False
        self.split_pos = 0.5  # fraction of text area given to top pane
        self.clip = []  # global clipboard
        self.global_clip = []  # OS clipboard is not touched
        self.messages: list[str] = []
        self.pending_key = None  # key awaiting a second key (Ctrl+K/Ctrl+Q)
        self.pending_label = ""  # status hint for pending state
        self.search_hist: list[str] = []
        self.status_flash: str = ""
        self.status_flash_attr = 0
        self.screen_rows = 24
        self.screen_cols = 80
        self.resize_flag = False
        for fn in filenames:
            b = Buffer(fn)
            try:
                b.load(fn)
            except (OSError, UnicodeError) as e:
                self.messages.append(f"Cannot open {fn}: {e.strerror or e}")
                self.exit_code = 2
                b = Buffer(None)
            self.buffers.append(b)
        if not self.buffers:
            self.buffers.append(Buffer(None))
        if self.messages:
            self.status_flash = self.messages[0][:60]
            self.status_flash_attr = curses.A_REVERSE | curses.A_BOLD

    # ------------------------------------------------------- properties
    @property
    def buf(self) -> Buffer:
        return self.buffers[self.cur]

    @property
    def text_top(self) -> int:
        return 2  # menu bar + ruler

    @property
    def text_height(self) -> int:
        h = self.screen_rows - 4  # menu, ruler, status, hints
        return max(1, h)

    @property
    def text_width(self) -> int:
        return max(1, self.screen_cols - 1)  # reserve the scrollbar column

    def set_flash(self, msg: str, err: bool = False) -> None:
        self.status_flash = msg
        self.status_flash_attr = curses.A_REVERSE | (curses.A_BOLD if err else 0)

    # ------------------------------------------------------------ drawing
    def _put(self, y: int, x: int, s: str, attr: int) -> None:
        """Write string at (y,x) clipped to the screen."""
        if y < 0 or y >= self.screen_rows or x >= self.screen_cols:
            return
        try:
            self.stdscr.addstr(y, x, s[: max(0, self.screen_cols - x)], attr)
        except (curses.error, UnicodeEncodeError):
            pass  # bottom-right corner write / char not in terminal encoding

    def draw_menu_bar(self) -> None:
        attr = curses.color_pair(C_MENU)
        self._put(0, 0, " " * self.screen_cols, attr)
        x = 2
        for i, (name, hot, _items) in enumerate(self.MENUS):
            label = f" {name} "
            if i == self.menu_open:
                self._put(0, x, label, curses.color_pair(C_SEL) | curses.A_BOLD)
            else:
                # hotkey letter in red
                pos = name.find(hot) if hot else -1
                if pos >= 0:
                    self._put(0, x, " ", attr)
                    self._put(0, x + 1, name[:pos], attr)
                    self._put(0, x + 1 + pos, name[pos], curses.color_pair(C_HOT) | curses.A_BOLD)
                    self._put(0, x + 2 + pos, name[pos + 1 :] + " ", attr)
                else:
                    self._put(0, x, label, attr)
            x += len(label)
        # clock / app name at right
        tag = f" {APP_NAME} "
        if len(tag) < self.screen_cols - x:
            self._put(0, self.screen_cols - len(tag), tag, attr)

    def draw_ruler(self) -> None:
        b = self.buf
        y = 1
        attr = curses.color_pair(C_MENU)
        self._put(y, 0, " " * self.screen_cols, attr)
        # ruler: column numbers every 10, based on b.left offset
        cells = []
        for col in range(self.text_width):
            vcol = b.left + col
            if vcol % TAB_SIZE == 0 and vcol > 0:
                mark = str(vcol)
                cells.append((col, mark))
        for col, mark in cells:
            for k, ch in enumerate(mark):
                if col + k < self.text_width - 1:
                    self._put(y, col + k, ch, attr)
        # little arrow at cursor column
        vcur = visual_col(b.lines[b.cy], b.cx)
        if 0 <= vcur - b.left < self.text_width - 1:
            self._put(y, vcur - b.left, "▾", attr | curses.A_BOLD)

    def draw_text(self) -> None:
        b = self.buf
        attr_text = curses.color_pair(C_MENUTXT)
        attr_block = curses.color_pair(C_BLOCK) | curses.A_BOLD
        sel = b.sel_sorted()
        top, height = b.top, self.text_height
        # selection range in lines
        sel_line = (sel[0], sel[2]) if sel else (10**9, -1)
        for row in range(height):
            ln = top + row
            y = self.text_top + row
            if ln >= len(b.lines):
                self._put(y, 0, "~" + " " * (self.text_width - 1), curses.color_pair(C_SCROLL))
                continue
            line = b.lines[ln]
            disp = _expand_tabs(line)
            # horizontal scroll: by characters (approx for wide chars ok)
            if b.left > 0:
                # skip left columns (width-aware)
                w = 0
                i = 0
                while i < len(disp) and w < b.left:
                    w += char_width(disp[i])
                    i += 1
                disp = disp[i:]
            # selection columns (visual)
            sel_start_v = sel_end_v = None
            if sel and sel[0] <= ln <= sel[2]:
                sel_start_v = visual_col(b.lines[sel[0]], sel[1]) if ln == sel[0] else 0
                sel_end_v = visual_col(b.lines[sel[2]], sel[3]) if ln == sel[2] else line_width(b.lines[ln])
            # draw char by char for selection correctness
            x = 0
            in_sel = False
            for ch in disp:
                if x >= self.text_width:
                    break
                w = char_width(ch)
                if sel and sel_start_v is not None and sel_end_v is not None:
                    in_sel = (not b.hidden_block) and (sel_start_v <= x + b.left < sel_end_v)
                a = attr_block if in_sel else attr_text
                self._put(y, x, ch, a)
                x += w
            if x < self.text_width:
                self._put(y, x, " " * (self.text_width - x), attr_text if not in_sel else attr_block)
            # cursor position marker on this line
            if ln == b.cy:
                vcur = visual_col(line, b.cx)
                if 0 <= vcur - b.left < self.text_width:
                    pass  # curses draws the cursor itself
        # vertical scrollbar on right edge
        if b.vertical_scrollbar and self.screen_cols > 8:
            sbx = self.screen_cols - 1
            attr = curses.color_pair(C_SCROLL)
            self._put(self.text_top, sbx, "█" * self.text_height, attr)  # overwritten below
            total = len(b.lines)
            if total <= self.text_height:
                frac_top = 0
                frac_bot = 1
            else:
                frac_top = b.top / total
                frac_bot = (b.top + self.text_height) / total
            y1 = self.text_top + int(frac_top * (self.text_height - 1))
            y2 = self.text_top + int(frac_bot * (self.text_height - 1))
            for row in range(self.text_height):
                ch = " " if y1 <= self.text_top + row <= y2 else "░"
                self._put(self.text_top + row, sbx, ch, attr)
        self.stdscr.refresh()

    def draw_status(self) -> None:
        b = self.buf
        y = self.screen_rows - 2
        attr = curses.color_pair(C_STATUS)
        self._put(y, 0, " " * self.screen_cols, attr)
        if self.status_flash:
            self._put(y, 0, " " + self.status_flash[: self.screen_cols - 2] + " ", attr | self.status_flash_attr)
            return
        mod = "*" if b.modified else " "
        ro = "Readonly " if b.readonly else ""
        ins = "Insert" if b.insert_mode else "Overwrite"
        left = f" {b.cy + 1}:{b.cx + 1}  {ins}{ro}{mod}"
        name = b.name + (" (modified)" if b.modified else "")
        center = f"[{self.cur + 1}/{len(self.buffers)}] {name}"
        # pending two-key hint
        if self.pending_key:
            center = self.pending_label[: self.screen_cols - len(left) - 2]
        self._put(y, 0, left, attr | curses.A_BOLD)
        cx_end = len(left)
        if len(left) + len(center) < self.screen_cols - 1:
            self._put(y, self.screen_cols - len(center) - 1, center, attr)
        # block indicator
        if b.sel:
            self._put(y, cx_end + 1, "Block", attr | curses.A_BOLD)

    def draw_hints(self) -> None:
        y = self.screen_rows - 1
        attr = curses.color_pair(C_MENUTXT) | curses.A_REVERSE
        self._put(y, 0, " " * self.screen_cols, attr)
        self._put(y, 0, " " + self.STATUS_HINTS[: self.screen_cols - 2] + " ", attr)

    def draw_dropdown(self) -> None:
        if self.menu_open < 0:
            return
        name, _hot, items = self.MENUS[self.menu_open]
        x = 2
        for i in range(self.menu_open):
            x += len(f" {self.MENUS[i][0]} ")
        width = max(len(it[0]) + len(self.menu_shortcut(it[2]) or "") for it in items) + 8
        width = max(width, len(name) + 4)
        height = len(items)
        y = 1
        attr_frame = curses.color_pair(C_DIALOG)
        # frame
        self._put(y, x, "╔" + "═" * (width - 2) + "╗", attr_frame)
        for r in range(height):
            yy = y + 1 + r
            row_attr = curses.color_pair(C_INPUT)
            self._put(yy, x, "║", attr_frame)
            self._put(yy, x + width - 1, "║", attr_frame)
            label, lhot, action = items[r]
            if label == "-":
                self._put(yy, x + 2, "─" * (width - 4), attr_frame)
                continue
            marked = r == self.menu_item
            row_attr = curses.color_pair(C_SEL) if marked else curses.color_pair(C_INPUT)
            self._put(yy, x + 1, " " * (width - 2), row_attr)
            pos = label.find(lhot) if lhot else -1
            self._put(yy, x + 2, " " + label, row_attr)
            if pos >= 0:
                self._put(yy, x + 3 + pos, label[pos], row_attr | curses.A_BOLD | curses.A_UNDERLINE)
            # shortcut hint right-aligned
            sc = self.menu_shortcut(action)
            if sc:
                self._put(yy, x + width - 1 - len(sc) - 1, sc, row_attr)
        self._put(y + 1 + height, x, "╚" + "═" * (width - 2) + "╝", attr_frame)
        # drop shadow
        sh = curses.color_pair(C_SHADOW)
        for r in range(height + 3):
            self._put(y + r, x + width, " " * 2, sh)
        self._put(y + height + 2, x + 2, " " * width, sh)

    def menu_shortcut(self, action: str) -> str:
        return {
            "save": "F2",
            "find": "^Q F",
            "replace": "^Q A",
            "search_again": "F3",
            "undo": "Alt+Bksp",
            "redo": "Alt+Sh+Bksp",
            "quit": "Alt+X",
            "cut": "Sh+Del",
            "copy": "^Ins",
            "paste": "Sh+Ins",
            "clear": "Del",
            "nextbuf": "F6",
            "closebuf": "Alt+F3",
            "zoom": "^F5",
            "help": "F1",
            "goto_top": "^Q R",
            "goto_bottom": "^Q C",
            "bm_toggle": "^K 0-9",
            "bm_goto": "^Q 0-9",
        }.get(action, "")

    def draw(self) -> None:
        self.stdscr.erase()
        self.draw_menu_bar()
        self.draw_ruler()
        self.draw_text()
        self.draw_status()
        self.draw_hints()
        if self.menu_open >= 0:
            self.draw_dropdown()
        # place curses cursor
        b = self.buf
        vcur = visual_col(b.lines[b.cy], b.cx) - b.left
        cy_screen = self.text_top + (b.cy - b.top)
        if 0 <= vcur < self.text_width and 0 <= cy_screen < self.screen_rows - 2:
            with contextlib.suppress(curses.error):
                self.stdscr.move(cy_screen, vcur)
        self.stdscr.refresh()

    # ------------------------------------------------------- scroll logic
    def scroll_into_view(self) -> None:
        b = self.buf
        h = self.text_height
        b.top = min(b.top, b.cy)
        if b.cy >= b.top + h:
            b.top = b.cy - h + 1
        vcur = visual_col(b.lines[b.cy], b.cx)
        if vcur < b.left:
            b.left = max(0, vcur)
        if vcur >= b.left + self.text_width - 1:
            b.left = vcur - self.text_width + 2

    # ---------------------------------------------------------- dialogs
    def dialog_frame(self, w: int, h: int, title: str) -> tuple[int, int]:
        """Draw a centered dialog frame; returns (y, x) of its top-left."""
        y = max(1, (self.screen_rows - h) // 2)
        x = max(0, (self.screen_cols - w) // 2)
        frame = curses.color_pair(C_DIALOG)
        # clear area
        for r in range(h + 1):  # +1 shadow row
            self._put(y + r, x, " " * (w + 2), curses.color_pair(C_SHADOW) if r == h else frame)
        for r in range(h):
            self._put(y + r, x + w, "  ", curses.color_pair(C_SHADOW))
        self._put(y, x, "╔" + "═" * (w - 2) + "╗", frame | curses.A_BOLD)
        self._put(y + h - 1, x, "╚" + "═" * (w - 2) + "╝", frame | curses.A_BOLD)
        for r in range(1, h - 1):
            self._put(y + r, x, "║", frame)
            self._put(y + r, x + w - 1, "║", frame)
        t = f" {title} "
        tx = x + max(0, (w - len(t)) // 2)
        self._put(y, tx, t, curses.color_pair(C_TITLE) | curses.A_BOLD)
        return y, x

    def prompt(self, title: str, label: str, initial: str = "", history: Optional[list[str]] = None) -> Optional[str]:
        """Modal input dialog. Returns text, or None on Esc."""
        w = min(60, max(40, self.screen_cols - 4))
        h = 7
        curses.curs_set(1)
        value = initial
        while True:
            self.draw()
            curses.curs_set(1)
            y, x = self.dialog_frame(w, h, title)
            self._put(y + 2, x + 2, label[: w - 4], curses.color_pair(C_MENUTXT))
            # input field
            fw = w - 6
            self._put(y + 4, x + 2, " " * fw, curses.color_pair(C_INPUT))
            shown = value[-(fw - 1) :] if len(value) > fw - 1 else value
            self._put(y + 4, x + 2, shown, curses.color_pair(C_INPUT))
            # history hint
            hint = "Enter=OK  Esc=Cancel" + ("  ↑=History" if history else "")
            self._put(y + 5, x + 2, hint[: w - 4], curses.color_pair(C_MENUTXT))
            self.stdscr.refresh()
            # move curses cursor into field
            with contextlib.suppress(curses.error):
                self.stdscr.move(y + 4, x + 2 + len(shown))
            ch = self.get_key()
            if ch in (10, 13, curses.KEY_ENTER):
                return value
            if ch == 27:
                return None
            if ch == curses.KEY_BACKSPACE or ch in (8, 127):
                value = value[:-1]
                continue
            if ch == 21:  # Ctrl+U: clear field
                value = ""
                continue
            if ch == curses.KEY_UP and history:
                # cycle history
                if value in history:
                    i = history.index(value)
                    value = history[i - 1]
                else:
                    value = history[-1]
                continue
            if ch == curses.KEY_DOWN and history:
                if value in history:
                    i = history.index(value)
                    value = history[(i + 1) % len(history)]
                continue
            if isinstance(ch, int) and 32 <= ch < 1114112:
                c = chr(ch)
                if not unicodedata.combining(c):
                    value += c
        # not reached

    def message(self, title: str, text: str, err: bool = False) -> None:
        """Modal message box; any key dismisses."""
        lines = text.split("\n")
        w = min(self.screen_cols - 2, max(30, max(len(l) for l in lines) + 6))
        h = len(lines) + 5
        y, x = self.dialog_frame(w, h, title)
        attr = curses.color_pair(C_ERROR if err else C_MENUTXT)
        for i, l in enumerate(lines):
            self._put(y + 2 + i, x + 2, l[: w - 4], attr)
        self._put(y + h - 2, x + 2, "[ OK ]", curses.color_pair(C_INPUT) | curses.A_BOLD)
        self.stdscr.refresh()
        while True:
            ch = self.get_key()
            if ch in (10, 13, 27, curses.KEY_ENTER, _F(10)):
                return

    def confirm(self, title: str, text: str) -> bool:
        lines = text.split("\n")
        w = min(self.screen_cols - 2, max(34, max(len(l) for l in lines) + 6))
        h = len(lines) + 5
        y, x = self.dialog_frame(w, h, title)
        for i, l in enumerate(lines):
            self._put(y + 2 + i, x + 2, l[: w - 4], curses.color_pair(C_MENUTXT))
        choice = 0  # 0=yes 1=no
        while True:
            ybtn = y + h - 2
            yes_attr = curses.color_pair(C_INPUT) | curses.A_BOLD if choice == 0 else curses.color_pair(C_MENUTXT)
            no_attr = curses.color_pair(C_INPUT) | curses.A_BOLD if choice == 1 else curses.color_pair(C_MENUTXT)
            self._put(ybtn, x + 4, "[ Yes ]", yes_attr)
            self._put(ybtn, x + 14, "[ No ]", no_attr)
            self.stdscr.refresh()
            ch = self.get_key()
            if ch in (10, 13, curses.KEY_ENTER):
                return choice == 0
            if ch == 27:
                return False
            if ch in (curses.KEY_LEFT, curses.KEY_RIGHT, 9):
                choice = 1 - choice
            elif ch in (ord("y"), ord("Y")):
                return True
            elif ch in (ord("n"), ord("N")):
                return False

    def help_screen(self) -> None:
        """Full-screen help (paged)."""

        text = (
            dedent("""
        ╔══════════════════════════════════════════╗
        ║        turbo-text-editor  Help            ║
        ╚══════════════════════════════════════════╝
        """)
            + self._help_body()
        )
        lines = text.strip("\n").split("\n")
        top = 0
        while True:
            self.stdscr.erase()
            attr = curses.color_pair(C_MENUTXT)
            for i, l in enumerate(lines[top : top + self.screen_rows - 1]):
                self._put(i, 0, l[: self.screen_cols], attr)
            self._put(self.screen_rows - 1, 0, " " * self.screen_cols, curses.color_pair(C_STATUS))
            nav = f" PgDn/PgUp/↑↓ navigate   Esc exit help   {top + 1}-{min(len(lines), top + self.screen_rows - 1)}/{len(lines)}"
            self._put(self.screen_rows - 1, 0, nav[: self.screen_cols - 1], curses.color_pair(C_STATUS))
            self.stdscr.refresh()
            ch = self.get_key()
            if ch in (27, ord("q"), ord("Q"), _F(1)):
                return
            if ch in (curses.KEY_NPAGE, curses.KEY_DOWN):
                top = min(top + self.screen_rows - 1, max(0, len(lines) - (self.screen_rows - 1)))
            elif ch in (curses.KEY_PPAGE, curses.KEY_UP):
                top = max(0, top - (self.screen_rows - 1))
            elif ch == curses.KEY_HOME:
                top = 0

    @staticmethod
    def _help_body() -> str:
        return """
MOVING
  ↑↓←→, Home/End, PgUp/PgDn, Ctrl+PgUp/PgDn file top/bottom,
  Ctrl+Q S/D line start/end, Ctrl+Q E/X screen top/bottom.

EDITING
  Ins insert/overwrite, Del, Backspace, Ctrl+Y delete line,
  Ctrl+Q Y delete to line end, Ctrl+T delete word right,
  Ctrl+Backspace delete word left, Tab / Shift+Tab indent block.

BLOCKS (Turbo style)
  Ctrl+K B mark begin, Ctrl+K K mark end, Ctrl+K C copy block,
  Ctrl+K V move block, Ctrl+K Y delete block, Ctrl+K H hide/show,
  Ctrl+K W write block to file, Ctrl+K R read file as block,
  Ctrl+K P print block (writes BLOCK.PRN), Ctrl+K T mark word,
  Ctrl+K I/O indent/outdent block, Ctrl+K 0-9 set bookmark,
  Ctrl+Q 0-9 goto bookmark.
  Shift+arrows also select; Shift+Del/Ctrl+Ins/Shift+Ins cut/copy/paste.

SEARCH
  Ctrl+Q F find, Ctrl+Q A replace, F3/Ctrl+L search again.
  Options: U case-insensitive, B backwards, W whole words, G from top,
  N replace without asking.

FILES / WINDOWS
  F2 save, Alt+F3 close buffer, F6 next buffer, Alt+F File menu.
  Multiple files: turbo-text-editor.py a.txt b.txt

OTHER
  Alt+Backspace undo, Alt+Shift+Backspace redo, F1 help, Alt+X quit.
"""

    # ------------------------------------------------------ key decoding
    # neutral key code for "an Alt-combo was already dispatched"
    _ALT_HANDLED = -2

    # Manual decodings for terminals that keep sending CSI arrow sequences
    # even while ncurses has enabled application cursor mode (smkx).
    _CSI_KEYS = {
        "A": "KEY_UP",
        "B": "KEY_DOWN",
        "C": "KEY_RIGHT",
        "D": "KEY_LEFT",
        "H": "KEY_HOME",
        "F": "KEY_END",
        "1~": "KEY_HOME",
        "4~": "KEY_END",
        "5~": "KEY_PPAGE",
        "6~": "KEY_NPAGE",
        "2~": "KEY_IC",
        "3~": "KEY_DC",
        "7~": "KEY_HOME",
        "8~": "KEY_END",
    }
    # modifier = param - 1; 2 = Shift
    _CSI_MOD = {
        ("A", 2): "KEY_SR",
        ("B", 2): "KEY_SF",
        ("C", 2): "KEY_SRIGHT",
        ("D", 2): "KEY_SLEFT",
        ("H", 2): "KEY_SHOME",
        ("F", 2): "KEY_SEND",
        ("3", "2~"): "KEY_SDC",
        ("2", "2~"): "KEY_SIC",
    }

    def _read_more(self, timeout_ms: int) -> int:
        """Read one more byte with a short timeout; -1 if nothing arrives."""

        try:
            r, _, _ = _select.select([sys.stdin], [], [], timeout_ms / 1000)
        except (OSError, ValueError):
            return -1
        if not r:
            return -1
        return self.stdscr.getch()

    _SS3_KEYS = {
        "A": "KEY_UP",
        "B": "KEY_DOWN",
        "C": "KEY_RIGHT",
        "D": "KEY_LEFT",
        "H": "KEY_HOME",
        "F": "KEY_END",
        "P": "F1",
        "Q": "F2",
        "R": "F3",
        "S": "F4",
    }

    def _decode_escape(self) -> int:
        """We got ESC (27) from getch: read the rest of the sequence and
        decode CSI/SS3 keys, Alt+<char>, or a plain Esc press.

        Returns a curses key code (int).  Alt-combos are dispatched
        immediately and a sentinel (-2) tells get_key to continue reading.
        """
        nxt = self._read_more(40)
        if nxt == -1:
            return 27  # plain Esc
        if nxt == ord("["):
            # CSI:  ESC [ params letter   or   ESC [ digits ~
            body = []
            while True:
                c = self._read_more(40)
                if c == -1:
                    break
                body.append(c)
                if chr(c).isalpha() or c == ord("~"):
                    break
                if len(body) > 8:
                    break
            s = "".join(chr(c) for c in body)
            return self._decode_csi(s)
        if nxt == ord("O"):
            # SS3:  ESC O letter  (application-mode F1-F4, arrows on some terms)
            c = self._read_more(40)
            if c == -1:
                return 27
            name = self._SS3_KEYS.get(chr(c))
            if name == "F1":
                return _F(1)
            if name == "F2":
                return _F(2)
            if name == "F3":
                return _F(3)
            if name == "F4":
                return _F(4)
            return getattr(curses, name, 27) if name else 27
        # ESC + printable char = Alt+char; dispatch directly
        self._alt_key(nxt)
        return self._ALT_HANDLED  # neutral: mainloop ignores it

    def _decode_csi(self, s: str) -> int:
        """Decode the body of a CSI sequence (without ESC [)."""
        if not s:
            return 27
        final = s[-1]
        params = s[:-1].rstrip("0123456789;")
        # plain letters: arrows/home/end
        if final.isalpha() and not s[:-1].isdigit() and ";" not in s[:-1]:
            if final == "Z":  # CSI Z = Shift+Tab (backtab)
                return curses.KEY_BTAB
            key = self._CSI_KEYS.get(final)
            if key:
                return getattr(curses, key, 27)
            return 27
        # <n>~ form (Home=1~/7~, End=4~/8~, PgUp=5~, PgDn=6~, Ins=2~, Del=3~)
        if final == "~":
            key = self._CSI_KEYS.get(s)
            if key:
                return getattr(curses, key, 27)
            if s[:-1].isdigit():
                n = int(s[:-1])
                if 11 <= n <= 15:  # F1-F5
                    return _F(n - 10)
                if 17 <= n <= 21:  # F6-F10
                    return _F(n - 11)
                if 23 <= n <= 24:  # F11-F12
                    return _F(n - 12)
            # modified ~: e.g. 3;2~ = Shift+Del
            parts = s[:-1].split(";")
            if len(parts) == 2 and parts[0].isdigit():
                base = self._CSI_KEYS.get(parts[0] + "~")
                if base and parts[1] == "2":  # Shift
                    mod = {"KEY_DC": "KEY_SDC", "KEY_IC": "KEY_SIC"}.get(base)
                    if mod:
                        return getattr(curses, mod, 27)
            return 27
        # <n>;<m><letter> form: e.g. 1;2C = Shift+Right
        m = re.match(r"^([0-9]+);([0-9]+)([A-Za-z])$", s)
        if m:
            base_num, mod, letter = m.group(1), m.group(2), m.group(3)
            base = self._CSI_KEYS.get(letter)
            if base and mod == "2":  # Shift modifier
                mod_map = {
                    "KEY_UP": "KEY_SR",
                    "KEY_DOWN": "KEY_SF",
                    "KEY_RIGHT": "KEY_SRIGHT",
                    "KEY_LEFT": "KEY_SLEFT",
                    "KEY_HOME": "KEY_SHOME",
                    "KEY_END": "KEY_SEND",
                }
                if base in mod_map:
                    return getattr(curses, mod_map[base], 27)
            if base:
                return getattr(curses, base, 27)
        # CSI 5;5~ etc (Ctrl+PgUp) fall through
        return 27

    def get_key(self) -> int:
        """Read one key; returns int code (unicode codepoint or curses constant).

        ESC sequences are decoded here because ncurses' keypad mode only
        matches application-mode (SS3) sequences; terminals that send CSI
        arrows anyway would otherwise leak ESC + letters into the buffer.
        """
        while True:
            try:
                ch = self.stdscr.getch()
            except KeyboardInterrupt:
                return 27  # Ctrl+C behaves as Esc in dialogs
            while ch == curses.KEY_RESIZE:
                self._handle_resize()
                ch = self.stdscr.getch()
            if ch == 27:
                return self._decode_escape()
            return ch

    def _handle_resize(self) -> None:
        self.resize_flag = True
        curses.update_lines_cols()
        self.screen_rows = curses.LINES
        self.screen_cols = curses.COLS
        for b in self.buffers:
            b.top = min(b.top, max(0, len(b.lines) - 1))
            b.left = 0

    # ------------------------------------------------------- menu logic
    def open_menu(self, idx: int) -> None:
        self.menu_open = idx
        self.menu_item = 0
        # skip separators on open
        items = self.MENUS[idx][2]
        while items[self.menu_item][0] == "-":
            self.menu_item += 1

    def menu_nav(self, ch: int) -> bool:
        """Handle keys while a menu is open. Returns True if handled."""
        if self.menu_open < 0:
            return False
        items = self.MENUS[self.menu_open][2]

        def skip_sep(d: int) -> None:
            for _ in range(len(items) + 1):
                if items[self.menu_item][0] != "-":
                    return
                self.menu_item = (self.menu_item + d) % len(items)

        if ch == 27 or ch == _F(10):
            self.menu_open = -1
            return True
        if ch == curses.KEY_LEFT:
            self.menu_open = (self.menu_open - 1) % len(self.MENUS)
            self.menu_item = 0
            skip_sep(1)
            return True
        if ch == curses.KEY_RIGHT:
            self.menu_open = (self.menu_open + 1) % len(self.MENUS)
            self.menu_item = 0
            skip_sep(1)
            return True
        if ch == curses.KEY_UP:
            self.menu_item = (self.menu_item - 1) % len(items)
            skip_sep(-1)
            return True
        if ch in (curses.KEY_DOWN, 10, 13, curses.KEY_ENTER):
            if ch in (10, 13, curses.KEY_ENTER):
                self.run_action(items[self.menu_item][2])
                self.menu_open = -1
            else:
                self.menu_item = (self.menu_item + 1) % len(items)
                skip_sep(1)
            return True
        # hotkey inside menu
        if isinstance(ch, int) and 0 < ch < 128:
            c = chr(ch).lower()
            for i, (label, hot, action) in enumerate(items):
                if hot and c == hot.lower() and label != "-":
                    self.menu_open = -1
                    self.run_action(action)
                    return True
        return False

    # ---------------------------------------------------------- actions
    def run_action(self, action: str) -> None:
        """Dispatch a named action (from menus or keybindings)."""
        b = self.buf
        if action == "new":
            self.buffers.insert(self.cur + 1, Buffer(None))
            self.cur += 1
            self.set_flash("New buffer created")
        elif action == "open":
            name = self.prompt("Open file", "File name:", "")
            if name:
                self.open_file(name)
        elif action == "save":
            self.save_current()
        elif action == "saveas":
            name = self.prompt("Save as", "Save as:", b.filename or b.name)
            if name:
                try:
                    n = b.save(name)
                    self.set_flash(f"Saved {n} bytes to {name}")
                except OSError as e:
                    self.message("Error", f"Cannot save {name}:\n{e.strerror or e}", err=True)
        elif action == "saveall":
            saved = 0
            for bb in self.buffers:
                if bb.filename:
                    try:
                        bb.save()
                        saved += 1
                    except OSError:
                        pass
            self.set_flash(f"Saved {saved} file(s)")
        elif action == "cd":
            d = self.prompt("Change directory", "Directory:", os.getcwd())
            if d:
                try:
                    os.chdir(d)
                    self.set_flash(f"Directory: {os.getcwd()}")
                except OSError as e:
                    self.message("Error", f"Cannot chdir:\n{e.strerror or e}", err=True)
        elif action == "shell":
            self.message(
                "DOS/Shell out",
                "Shell out is unavailable.\n\n"
                "turbo-text-editor is a single-file editor and never\n"
                "spawns subprocesses. Press any key to return.",
            )
        elif action == "quit":
            self.try_quit()
        elif action == "cut":
            if b.sel:
                self.clip = b.sel_text().split("\n")
                b.delete_selection()
                self.set_flash("Block cut")
        elif action == "copy":
            if b.sel:
                self.clip = b.sel_text().split("\n")
                self.set_flash("Block copied")
        elif action == "paste":
            if self.clip:
                b.insert_text("\n".join(self.clip))
                self.set_status_flash_off()
        elif action == "clear":
            if b.sel:
                b.delete_selection()  # menu Clear explicitly clears the block
        elif action == "showclip":
            txt = "\n".join(self.clip) if self.clip else "(clipboard empty)"
            self.message("Clipboard", txt)
        elif action == "find":
            self.cmd_find()
        elif action == "replace":
            self.cmd_replace()
        elif action == "search_again":
            self.search_step()
        elif action == "undo":
            if b.do_undo():
                self.set_flash("Undo")
            else:
                self.set_flash("Nothing to undo", err=True)
        elif action == "redo":
            if b.do_redo():
                self.set_flash("Redo")
            else:
                self.set_flash("Nothing to redo", err=True)
        elif action == "clearundo":
            b.undo.clear()
            b.redo.clear()
            self.set_flash("Undo history cleared")
        elif action == "goto_line":
            s = self.prompt("Go to line", "Line number:", "")
            if s and s.isdigit():
                b.cy = min(int(s) - 1, len(b.lines) - 1)
                b.cx = 0
                b.top = max(0, b.cy - self.text_height // 2)
                self.set_flash(f"Line {b.cy + 1}")
        elif action == "goto_col":
            s = self.prompt("Go to column", "Column number:", "")
            if s and s.isdigit():
                b.cx = min(int(s) - 1, len(b.lines[b.cy]))
                self.set_flash(f"Column {b.cx + 1}")
        elif action == "goto_top":
            b.cy = b.cx = b.top = b.left = 0
        elif action == "goto_bottom":
            b.cy = len(b.lines) - 1
            b.cx = len(b.lines[b.cy])
            self.scroll_into_view()
        elif action == "bm_toggle":
            s = self.prompt("Set bookmark", "Bookmark number (0-9):", "")
            if s and s.isdigit() and 0 <= int(s) <= 9:
                b.bookmarks[int(s)] = (b.cy, b.cx)
                self.set_flash(f"Bookmark {s} set at line {b.cy + 1}")
        elif action == "bm_goto":
            s = self.prompt("Go to bookmark", "Bookmark number (0-9):", "")
            if s and s.isdigit():
                p = b.bookmarks.get(int(s))
                if p:
                    b.cy, b.cx = p
                    self.scroll_into_view()
                else:
                    self.message("Bookmark", f"Bookmark {s} is not set", err=True)
        elif action == "buffers":
            self.buffer_list_dialog()
        elif action == "nextbuf":
            if len(self.buffers) > 1:
                self.cur = (self.cur + 1) % len(self.buffers)
        elif action == "closebuf":
            self.close_buffer()
        elif action == "split":
            self.split = not self.split
            self.set_flash("Split window " + ("on" if self.split else "off"))
        elif action == "zoom":
            self.zoomed = not self.zoomed
            self.set_flash("Zoom " + ("on" if self.zoomed else "off"))
        elif action == "help":
            self.help_screen()
        elif action == "about":
            self.message(
                "About",
                f"{APP_NAME} {__version__}\n\n"
                "A single-file Turbo-style text editor.\n"
                "Python 3.11+ / curses. No dependencies.",
            )
        self.status_flash_off_timer = 0

    def set_status_flash_off(self) -> None:
        self.status_flash = ""

    # -------------------------------------------------- file operations
    def open_file(self, name: str) -> None:
        try:
            nb = Buffer(name)
            nb.load(name)
            self.buffers.insert(self.cur + 1, nb)
            self.cur += 1
            self.set_flash(f"Loaded {name} ({len(nb.lines)} lines)")
        except (OSError, UnicodeError) as e:
            self.message("Error", f"Cannot open {name}:\n{e.strerror or e}", err=True)

    def save_current(self) -> None:
        b = self.buf
        if not b.filename:
            name = self.prompt("Save as", "Save as:", b.name)
            if not name:
                return
            b.filename = name
            b.name = os.path.basename(name)
        try:
            n = b.save()
            self.set_flash(f"Saved {n} bytes to {b.filename}")
        except OSError as e:
            self.message("Error", f"Cannot save:\n{e.strerror or e}", err=True)

    def close_buffer(self) -> None:
        b = self.buf
        if b.modified and self.confirm("Close buffer", f"{b.name} has been modified.\nSave before closing?"):
            self.save_current()
        if len(self.buffers) > 1:
            del self.buffers[self.cur]
            self.cur %= len(self.buffers)
        else:
            self.buffers = [Buffer(None)]
            self.cur = 0

    def try_quit(self) -> None:
        for i, b in enumerate(self.buffers):
            if b.modified:
                self.cur = i
                r = self.confirm("Quit", f"{b.name} is modified.\nSave before quitting?")
                if r:
                    self.save_current()
        self.running = False

    # ------------------------------------------------------ search cmds
    def cmd_find(self) -> None:
        b = self.buf
        s = self.prompt("Find", "Text to find:", b.last_search or "", self.search_hist)
        if s is None:
            return
        if not s:
            return
        b.last_search = s
        if s not in self.search_hist:
            self.search_hist.append(s)
        o = self.prompt("Find options", "Options (U/B/W/G, blank=none):", b.last_opts)
        if o is None:
            o = b.last_opts
        b.last_opts = o or ""
        self.search_step()

    def cmd_replace(self) -> None:
        b = self.buf
        s = self.prompt("Replace", "Text to find:", b.last_search or "", self.search_hist)
        if not s:
            return
        b.last_search = s
        r = self.prompt("Replace", f'Replace "{s}" with:', b.last_replace or "")
        if r is None:
            return
        b.last_replace = r
        o = self.prompt("Replace options", "Options (U/B/W/G/N):", b.last_opts)
        if o is None:
            o = b.last_opts
        b.last_opts = o or ""
        if "N" in (o or "").upper():
            n = b.replace_all(s, r, o)
            self.set_flash(f"Replaced {n} occurrence(s)")
            return
        self.replace_interactive(s, r, o)

    def search_step(self) -> None:
        b = self.buf
        if not b.last_search:
            self.cmd_find()
            return
        # continue from cursor + 1
        start = (b.cy, b.cx + 1) if "B" not in b.last_opts.upper() else (b.cy, b.cx - 1)
        hit = b.find(b.last_search, b.last_opts, start)
        if hit:
            b.cy, b.cx = hit
            b.sel = (hit[0], hit[1], hit[0], hit[1] + len(b.last_search))
            b.hidden_block = False
            self.scroll_into_view()
            self.set_flash(f"Found at {hit[0] + 1}:{hit[1] + 1}")
        else:
            self.set_flash(f'"{b.last_search}" not found', err=True)
            b.sel = None

    def replace_interactive(self, old: str, new: str, opts: str) -> None:
        b = self.buf
        pos = (0, 0) if "G" in opts.upper() else (b.cy, b.cx)
        while True:
            hit = b.find(old, opts, pos, wrap=False)
            if not hit:
                if pos != (0, 0):
                    # wrapped once
                    hit2 = b.find(old, opts, (0, 0), wrap=False)
                    if not hit2:
                        self.set_flash("No more occurrences")
                        return
                    hit = hit2
                else:
                    self.set_flash("No occurrences")
                    return
            l, c = hit
            b.cy, b.cx = l, c + len(old)
            b.sel = (l, c, l, c + len(old))
            self.scroll_into_view()
            self.draw()
            ans = self.prompt_replace()
            if ans == "stop":
                b.sel = None
                return
            if ans in ("yes", "all"):
                # replace this occurrence
                line = b.lines[l]
                pre, post = line[:c], line[c + len(old) :]
                self._replace_range(b, l, pre, new, post)
                b.cy, b.cx = l, c + len(new)
                b.sel = None
                b.modified = True
                if ans == "all":
                    n = b.replace_all(old, new, opts)
                    # replace_all already counted the rest; subtract this one? keep simple
                    self.set_flash(f"Replaced {n + 1} occurrence(s)")
                    return
                pos = (l, c + len(new))
            else:  # no
                pos = (l, c + len(old))

    @staticmethod
    def _replace_range(b: Buffer, l: int, pre: str, new: str, post: str) -> None:
        old_line = b.lines[l]
        b._push_undo([old_line], [pre + new + post])
        b.lines[l] = pre + new + post

    def prompt_replace(self) -> str:
        """Ask Replace? yes/no/all/stop. Returns 'yes','no','all' or 'stop'."""
        w, h = 40, 6
        y, x = self.dialog_frame(w, h, "Replace")
        self._put(y + 2, x + 2, "Replace this occurrence?", curses.color_pair(C_MENUTXT))
        choice = 0
        labels = ["Yes", "No", "All", "Stop"]
        while True:
            bx = x + 3
            for i, lab in enumerate(labels):
                a = curses.color_pair(C_INPUT) | curses.A_BOLD if i == choice else curses.color_pair(C_MENUTXT)
                self._put(y + 3, bx, f"[ {lab} ]", a)
                bx += len(lab) + 5
            self.stdscr.refresh()
            ch = self.get_key()
            if ch in (10, 13, curses.KEY_ENTER):
                return ["yes", "no", "all", "stop"][choice]
            if ch == 27:
                return "stop"
            if ch in (curses.KEY_LEFT, 9, curses.KEY_BTAB):
                choice = (choice - 1) % 4
            elif ch == curses.KEY_RIGHT:
                choice = (choice + 1) % 4
            elif isinstance(ch, int) and 0 < ch < 128:
                c = chr(ch).lower()
                m = {"y": "yes", "n": "no", "a": "all", "s": "stop", "q": "stop", ord("y"): "yes"}
                if c in m:
                    return m[c]

    # ------------------------------------------------- buffer list dialog
    def buffer_list_dialog(self) -> None:
        items = [
            f"{i + 1}. {b.name}{' *' if b.modified else ''}  ({len(b.lines)} lines)" for i, b in enumerate(self.buffers)
        ]
        sel = self.cur
        while True:
            w = min(self.screen_cols - 2, max(36, max(len(i) for i in items) + 6))
            h = len(items) + 5
            y, x = self.dialog_frame(w, h, "Buffer list")
            for i, it in enumerate(items):
                a = curses.color_pair(C_INPUT) | curses.A_BOLD if i == sel else curses.color_pair(C_MENUTXT)
                self._put(y + 2 + i, x + 2, it[: w - 4], a)
            self._put(y + h - 2, x + 2, "Enter=switch  D=close  Esc=cancel", curses.color_pair(C_MENUTXT))
            self.stdscr.refresh()
            ch = self.get_key()
            if ch == 27:
                return
            if ch in (10, 13, curses.KEY_ENTER):
                self.cur = sel
                return
            if ch == curses.KEY_UP:
                sel = (sel - 1) % len(items)
            elif ch == curses.KEY_DOWN:
                sel = (sel + 1) % len(items)
            elif ch in (ord("d"), ord("D")):
                self.cur = sel
                self.close_buffer()
                items = [
                    f"{i + 1}. {b.name}{' *' if b.modified else ''}  ({len(b.lines)} lines)"
                    for i, b in enumerate(self.buffers)
                ]
                sel = min(sel, len(items) - 1)

    # ------------------------------------------------------ key dispatch
    def handle_key(self, ch: int) -> None:
        """Main key dispatcher (no menu open)."""
        b = self.buf

        # ---- two-key prefixes
        if self.pending_key == "K":
            self.pending_key = None
            self._ctrl_k(ch)
            return
        if self.pending_key == "Q":
            self.pending_key = None
            self._ctrl_q(ch)
            return

        # ---- menus
        if ch == _F(10):
            self.open_menu(0)
            return
        if ch == _F(1):
            self.help_screen()
            return

        # ---- F-keys
        if ch == _F(2):
            self.save_current()
            return
        if ch == _F(3):
            self.search_step()
            return
        if ch == _F(6):
            self.run_action("nextbuf")
            return
        if ch == _F(5):
            self.run_action("zoom")
            return

        # ---- plain Esc (Alt-combos were dispatched in get_key/_decode_escape)
        if ch in (27, self._ALT_HANDLED):
            return

        # ---- arrows & movement
        # Shift+arrows extend the selection (terminfo kUP3 etc. are not
        # universal; curses decodes SLEFT/SRIGHT/SR/SF on xterm)
        if ch == getattr(curses, "KEY_SR", -1):  # shift+up
            self._move_v(-1, True)
            return
        if ch == getattr(curses, "KEY_SF", -1):  # shift+down
            self._move_v(1, True)
            return
        if ch == getattr(curses, "KEY_SLEFT", -1):  # shift+left
            self._move_h(-1, True)
            return
        if ch == getattr(curses, "KEY_SRIGHT", -1):  # shift+right
            self._move_h(1, True)
            return
        if ch == curses.KEY_UP:
            self._move_v(-1, False)
            return
        if ch == curses.KEY_DOWN:
            self._move_v(1, False)
            return
        if ch == curses.KEY_LEFT:
            self._move_h(-1, False)
            return
        if ch == curses.KEY_RIGHT:
            self._move_h(1, False)
            return
        if ch == getattr(curses, "KEY_SHOME", -1):
            self._move_line_edge(0, True)
            return
        if ch == getattr(curses, "KEY_SEND", -1):
            self._move_line_edge(1, True)
            return
        if ch in (curses.KEY_HOME, curses.KEY_BEG):
            self._move_line_edge(0, False)
            return
        if ch == curses.KEY_END:
            self._move_line_edge(1, False)
            return
        if ch == curses.KEY_PPAGE:
            self._page_up(False)
            return
        if ch == curses.KEY_NPAGE:
            self._page_down(False)
            return
        if ch == curses.KEY_SDC:  # Shift+Del = cut
            self.run_action("cut")
            return
        if ch == curses.KEY_SIC:  # Shift+Ins = paste
            self.run_action("paste")
            return
        if ch == curses.KEY_IC:  # Ins: insert/overwrite toggle
            b.insert_mode = not b.insert_mode
            return
        if ch == curses.KEY_DC:
            if b.sel and b.sel_shift:
                b.delete_selection()
            else:
                b.delete_forward()
            return
        if ch in (curses.KEY_BACKSPACE, 8, 127):
            b.delete_backward()
            return
        if ch == curses.KEY_BTAB:  # Shift+Tab
            b.indent_selection(outdent=True)
            return
        if ch == 9:  # Tab
            if b.sel:
                b.indent_selection(outdent=False)
            else:
                b.insert_text("\t")
            return
        if ch in (10, 13, curses.KEY_ENTER):
            b.newline()
            return
        if ch == curses.KEY_RESIZE:
            self._handle_resize()
            return

        # ---- Ctrl+key
        if 0 < ch < 27:
            self._ctrl_key(ch)
            return
        # ---- plain character (ignore leftover curses key constants:
        #      an unbound F-key must not insert its codepoint as a letter)
        if 32 <= ch < 0x110000 and ch not in _CURSES_KEYS:
            c = chr(ch)
            if c.isprintable():
                if b.sel and b.sel_shift:
                    b.delete_selection()
                b.insert_text(c)
            return

    # -------------------------------------------------- Alt-key decoding

    def _alt_key(self, nxt: int) -> None:
        # Alt+Backspace = undo (Alt+Shift+Backspace sends the same on most terms)
        if nxt == curses.KEY_BACKSPACE or nxt in (8, 127):
            self.run_action("undo")
            return
        # Alt+X = quit, Alt+F3 = close buffer
        if nxt in (ord("x"), ord("X")):
            self.try_quit()
            return
        if nxt == _F(3):
            self.close_buffer()
            return
        c = None
        if isinstance(nxt, int) and (ord("a") <= nxt <= ord("z") or ord("A") <= nxt <= ord("Z")):
            c = chr(nxt).upper()
        if c:
            for i, (name, hot, _items) in enumerate(self.MENUS):
                if hot == c:
                    self.open_menu(i)
                    return
            if c == "G":  # Alt+G quick goto-line
                self.run_action("goto_line")
                return
        self.set_flash(f"Alt+{chr(nxt) if 0 < nxt < 128 else '?'}: unassigned")

    # ------------------------------------------------------- Ctrl+K block
    def _ctrl_k(self, ch: int) -> None:
        b = self.buf
        if isinstance(ch, int) and 0 < ch < 128:
            c = chr(ch).upper()
        else:
            c = None
        if c == "B":
            b.mark_block_begin()
            self.set_flash("Block begin marked")
        elif c == "K":
            b.mark_block_end()
            self.set_flash("Block end marked")
        elif c == "C":
            if b.copy_block_to_cursor(move=False):
                self.set_flash("Block copied to cursor")
        elif c == "V":
            if b.copy_block_to_cursor(move=True):
                self.set_flash("Block moved to cursor")
        elif c == "Y":
            if b.sel:
                b.delete_selection()
                self.set_flash("Block deleted")
        elif c == "H":
            b.hidden_block = not b.hidden_block
        elif c == "T":
            b.mark_word()
            self.set_flash("Word marked")
        elif c == "R":
            name = self.prompt("Read block", "File to read into block:", "")
            if name:
                try:
                    n = b.read_block(name)
                    self.set_flash(f"Read {n} bytes")
                except OSError as e:
                    self.message("Error", f"Cannot read:\n{e.strerror or e}", err=True)
        elif c == "W":
            if not b.sel:
                self.set_flash("No block marked", err=True)
            else:
                name = self.prompt("Write block", "Write block to file:", "")
                if name:
                    try:
                        n = b.write_block(name)
                        self.set_flash(f"Wrote {n} bytes to {name}")
                    except OSError as e:
                        self.message("Error", f"Cannot write:\n{e.strerror or e}", err=True)
        elif c == "P":
            if not b.sel:
                self.set_flash("No block marked", err=True)
            else:
                try:
                    n = b.write_block("BLOCK.PRN")
                    self.set_flash(f"Printed block to BLOCK.PRN ({n} bytes)")
                except OSError as e:
                    self.message("Error", f"Cannot print:\n{e.strerror or e}", err=True)
        elif c == "I":
            b.indent_selection(False)
        elif c == "O":
            b.indent_selection(True)
        elif c and c.isdigit():
            b.bookmarks[int(c)] = (b.cy, b.cx)
            self.set_flash(f"Bookmark {c} set")
        else:
            self.set_flash("^K ?: unknown block command")

    # ------------------------------------------------------- Ctrl+Q misc
    def _ctrl_q(self, ch: int) -> None:
        b = self.buf
        c = chr(ch).upper() if isinstance(ch, int) and 0 < ch < 128 else None
        if c == "F":
            self.cmd_find()
        elif c == "A":
            self.cmd_replace()
        elif c == "S":
            b.cx = 0
        elif c == "D":
            b.cx = len(b.lines[b.cy])
        elif c == "E":
            b.cy = b.top
            b.cx = min(b.cx, len(b.lines[b.cy]))
        elif c == "X":
            b.cy = b.top + self.text_height - 1
            b.clamp_cursor()
        elif c == "R":
            b.cy = b.cx = b.top = b.left = 0
        elif c == "C":
            b.cy = len(b.lines) - 1
            b.cx = len(b.lines[b.cy])
            self.scroll_into_view()
        elif c == "Y":
            # delete to end of line
            line = b.lines[b.cy]
            if b.cx < len(line):
                b._push_undo([line], [line[: b.cx]])
                b.lines[b.cy] = line[: b.cx]
                b.modified = True
        elif c and c.isdigit():
            p = b.bookmarks.get(int(c))
            if p:
                b.cy, b.cx = p
                self.scroll_into_view()
            else:
                self.set_flash(f"Bookmark {c} not set", err=True)
        else:
            self.set_flash("^Q ?: unknown command")

    # ------------------------------------------------------- Ctrl+letter
    def _ctrl_key(self, ch: int) -> None:
        b = self.buf
        # ch is 1..26
        if ch == 11:  # ^K
            self.pending_key = "K"
            self.pending_label = "^K: B K C V Y R W P H T I O 0-9"
        elif ch == 17:  # ^Q
            self.pending_key = "Q"
            self.pending_label = "^Q: F A S D E X R C Y 0-9"
        elif ch == 25:  # ^Y delete line
            ln = b.cy
            b._splice(ln, 1, [], "del-line")
            if not b.lines:
                b.lines = [""]
            b.cy = min(ln, len(b.lines) - 1)
            b.cx = min(b.cx, len(b.lines[b.cy]))
        elif ch == 20:  # ^T delete word (right of cursor; at EOL, left)
            line = b.lines[b.cy]
            cx = b.cx
            n = len(line)
            end = cx
            while end < n and not _wordch(line[end]):
                end += 1
            while end < n and _wordch(line[end]):
                end += 1
            if end > cx:
                b._push_undo([line], [line[:cx] + line[end:]])
                b.lines[b.cy] = line[:cx] + line[end:]
                b.cx = cx
                b.modified = True
            elif cx > 0:  # at EOL: delete the word left
                start = cx
                while start > 0 and not _wordch(line[start - 1]):
                    start -= 1
                while start > 0 and _wordch(line[start - 1]):
                    start -= 1
                b._push_undo([line], [line[:start] + line[cx:]])
                b.lines[b.cy] = line[:start] + line[cx:]
                b.cx = start
                b.modified = True
        elif ch == 12:  # ^L repeat search
            self.search_step()
        elif ch == 22:  # ^V toggle insert (like Turbo)
            b.insert_mode = not b.insert_mode
        elif ch == 3:  # ^C copy (raw mode passes it through)
            self.run_action("copy")
        elif ch == 1:  # ^A toggle undo recording
            b.undo_on = not b.undo_on
            self.set_flash("Undo recording " + ("on" if b.undo_on else "off"))
        elif ch == 19:  # ^S save
            self.save_current()
        elif ch == 26:  # ^Z undo feel-alike
            self.run_action("undo")
        else:
            self.set_flash(f"^{chr(ch + 64)}: unassigned")

    # ------------------------------------------------------- movement
    _typing_replaces_sel = True

    def _anchor_sel(self) -> None:
        b = self.buf
        if not b.sel:
            b.sel = (b.cy, b.cx, b.cy, b.cx)
        b.sel_shift = True

    def _move_v(self, d: int, shift: bool) -> None:
        b = self.buf
        if shift:
            self._anchor_sel()
        b.cy += d
        b.clamp_cursor()
        if shift and b.sel:
            b.sel = (b.sel[0], b.sel[1], b.cy, b.cx)
        self.scroll_into_view()

    def _move_h(self, d: int, shift: bool) -> None:
        b = self.buf
        if shift:
            self._anchor_sel()
            b.cx += d
            if b.cx < 0:
                if b.cy > 0:
                    b.cy -= 1
                    b.cx = len(b.lines[b.cy])
                else:
                    b.cx = 0
            elif b.cx > len(b.lines[b.cy]):
                if b.cy < len(b.lines) - 1:
                    b.cy += 1
                    b.cx = 0
                else:
                    b.cx = len(b.lines[b.cy])
            b.sel = (b.sel[0], b.sel[1], b.cy, b.cx)
        elif d < 0:
            if b.cx > 0:
                b.cx -= 1
            elif b.cy > 0:
                b.cy -= 1
                b.cx = len(b.lines[b.cy])
        elif b.cx < len(b.lines[b.cy]):
            b.cx += 1
        elif b.cy < len(b.lines) - 1:
            b.cy += 1
            b.cx = 0
        self.scroll_into_view()

    def _move_line_edge(self, edge: int, shift: bool) -> None:
        b = self.buf
        if shift:
            self._anchor_sel()
        b.cx = 0 if edge == 0 else len(b.lines[b.cy])
        if shift and b.sel:
            b.sel = (b.sel[0], b.sel[1], b.cy, b.cx)
        self.scroll_into_view()

    def _page_up(self, shift: bool) -> None:
        b = self.buf
        if shift:
            self._anchor_sel()
        b.cy = max(0, b.cy - self.text_height)
        b.top = max(0, b.top - self.text_height)
        b.clamp_cursor()
        if shift and b.sel:
            b.sel = (b.sel[0], b.sel[1], b.cy, b.cx)

    def _page_down(self, shift: bool) -> None:
        b = self.buf
        if shift:
            self._anchor_sel()
        b.cy = min(len(b.lines) - 1, b.cy + self.text_height)
        b.top = min(max(0, len(b.lines) - self.text_height), b.top + self.text_height)
        if shift and b.sel:
            b.sel = (b.sel[0], b.sel[1], b.cy, b.cx)

    # ---------------------------------------------------------- mainloop
    def mainloop(self) -> int:
        while self.running:
            self.draw()
            ch = self.get_key()
            if ch == self._ALT_HANDLED:  # Alt-combo already dispatched
                continue  # (its flash must stay visible)
            self.status_flash = ""  # a flash shows for exactly one keypress
            try:
                if self.menu_open >= 0:
                    if not self.menu_nav(ch):
                        # any other key closes the menu, then is handled
                        self.menu_open = -1
                        if ch != 27:
                            self.handle_key(ch)
                else:
                    self.handle_key(ch)
            except PermissionError:
                self.set_flash("Buffer is read-only", err=True)
        return self.exit_code


# ------------------------------------------------------------------ main


def _init_colors() -> None:
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(C_MENU, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(C_MENUTXT, curses.COLOR_WHITE, curses.COLOR_BLUE)
    curses.init_pair(C_STATUS, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(C_BLOCK, curses.COLOR_YELLOW, curses.COLOR_BLUE)
    curses.init_pair(C_BLOCKBG, curses.COLOR_YELLOW, curses.COLOR_BLUE)
    curses.init_pair(C_SHADOW, curses.COLOR_BLACK, curses.COLOR_BLACK)
    curses.init_pair(C_DIALOG, curses.COLOR_WHITE, curses.COLOR_BLUE)
    curses.init_pair(C_INPUT, curses.COLOR_BLACK, curses.COLOR_WHITE)
    curses.init_pair(C_SEL, curses.COLOR_YELLOW, curses.COLOR_BLUE)
    curses.init_pair(C_TITLE, curses.COLOR_YELLOW, curses.COLOR_BLUE)
    curses.init_pair(C_ERROR, curses.COLOR_YELLOW, curses.COLOR_RED)
    curses.init_pair(C_SCROLL, curses.COLOR_CYAN, curses.COLOR_BLUE)
    curses.init_pair(C_HOT, curses.COLOR_RED, curses.COLOR_CYAN)
    curses.init_pair(C_HOT2, curses.COLOR_RED, curses.COLOR_WHITE)


def _run(stdscr: "curses.window", filenames: list[str], exit_code_box: list[int]) -> None:
    curses.raw()  # pass Ctrl+S/Ctrl+Q/Ctrl+C through (disables IXON)
    curses.curs_set(1)
    stdscr.keypad(False)  # we decode escape sequences ourselves (see get_key):
    # ncurses keypad mode only matches application-mode
    # (SS3) arrows and mangles CSI arrows on some terms
    curses.nonl()
    if curses.has_colors():
        _init_colors()
    else:
        msg = "terminal has no color support"
        raise RuntimeError(msg)
    os.environ.setdefault("ESCDELAY", "25")
    # ESCDELAY must be set before initscr to take effect; set via curses module
    with contextlib.suppress(AttributeError):
        curses.set_escdelay(25)
    editor = Editor(stdscr, filenames)
    editor.screen_rows = curses.LINES
    editor.screen_cols = curses.COLS
    exit_code_box[0] = editor.mainloop()


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog=APP_NAME,
        description="A single-file Turbo-style text editor (curses, stdlib only).",
        epilog="Happy editing — Alt+H or F1 for help inside the editor.",
    )
    ap.add_argument("files", nargs="*", help="file(s) to edit (each gets a buffer)")
    ap.add_argument("-V", "--version", action="version", version=f"{APP_NAME} {__version__}")
    args = ap.parse_args(argv)

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print(f"{APP_NAME}: this editor needs an interactive terminal (tty)", file=sys.stderr)
        return 3

    box: list[int] = [0]
    try:
        curses.wrapper(_run, args.files, box)
    except RuntimeError as e:
        print(f"{APP_NAME}: {e}", file=sys.stderr)
        return 3
    return box[0]


if __name__ == "__main__":
    raise SystemExit(main())
