#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: pyocr.py -- "OCR CLI" v0.8.5, a single-file OCR front end
that embeds the pyocr library (Tesseract via shell, Tesseract via the ctypes C-API, and
Cuneiform via shell) behind an argparse CLI with subcommands tools/langs/orientation/ocr.

PURPOSE & SCOPE
- Implement one standalone Python module, Python 3.11+, shebang
  /data/data/com.termux/files/usr/bin/env python (Termux), starting with
  "from __future__ import annotations" and a module docstring of exactly "OCR CLI".
- Stdlib imports: argparse, contextlib, ctypes, locale, os, re, shutil, sys,
  fnmatch.translate, html.parser.HTMLParser, io.BytesIO, pathlib.Path,
  types.SimpleNamespace, typing (TYPE_CHECKING, Any, TextIO; Iterable/Iterator/Sequence
  imported from collections.abc only under TYPE_CHECKING). Third-party: loguru (logger),
  used at import time. Pillow is imported lazily inside _load_image via
  "from PIL import Image". subprocess and tempfile are imported inside the functions
  that use them.
- At import time configure loguru: logger.remove() then logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>"). The LOGURU_LEVEL environment
  variable controls verbosity.
- The module is both a library (pyocr API: exceptions, Box/LineBox, builders, three tool
  backends) and a CLI.

CLI CONTRACT (exact surface of _build_parser() -> argparse.ArgumentParser)
- Parser: argparse.ArgumentParser(description="OCR CLI") (a literal, not the docstring).
- -v/--version: action="version", version="pyocr " + __version__ (i.e. "pyocr 0.8.5"),
  help "show program's version number and exit".
- Subparsers via add_subparsers(dest="command") (not required): "tools" (help "list OCR
  tools", func=_cmd_tools), "langs" (help "list available languages", func=_cmd_langs),
  "orientation" (help "detect image orientation", func=_cmd_orientation), "ocr" (help
  "run OCR on image file(s)", func=_cmd_ocr).
- langs/orientation/ocr all take -t/--tool with choices=list(_TOOLS_BY_NAME)
  (tesseract, libtesseract, cuneiform), default "tesseract".
- orientation and ocr take paths: nargs="*", metavar="PATH", help "image files or
  directories (default: current directory, recursive)", plus -l/--lang default None.
- ocr additionally takes -b/--builder with choices=list(_BUILDERS) (text, digit, word,
  line, digit_line, char), default "text", help "output builder: text, digit, word,
  line, digit_line, char".
- main(argv: list[str] | None = None) -> int: parse; with no subcommand print help and
  return 1; run args.func(args); a PyocrException prints "error: {ex}" to stderr and
  returns 2; otherwise return 0.
- Guard: if __name__ == "__main__": raise SystemExit(main()).

FUNCTIONAL REQUIREMENTS (subcommands)
- tools: iterate TOOLS in the fixed order (tesseract, libtesseract, cuneiform
  namespaces); status = "available" if tool.is_available() else "unavailable"; version =
  tool.get_version() or None when it raises; print one line per tool:
  "{name}\t{status}\t{version}" where the version is "."-joined from its parts or "-"
  when unavailable (tab-separated fields).
- langs: resolve _TOOLS_BY_NAME[args.tool]; if not is_available() raise
  SystemExit(f"tool {args.tool} is not available"); print one language per line.
- orientation: availability check as above; additionally, if not
  tool.can_detect_orientation() raise SystemExit(f"tool {args.tool} cannot detect
  orientation"); images = _collect_images(args.paths or ["."]); for each image print the
  per-file protocol (below), load via _load_image, call
  tool.detect_orientation(image, lang=args.lang), then print "angle: {angle}" and
  "confidence: {confidence}".
- ocr: availability check as above; builder = _BUILDERS[args.builder]() -- a single
  instance created once and reused for every image (its accumulated state carries over
  between images; preserve this); images = _collect_images(args.paths or ["."]); for each
  image print the per-file protocol, load, call tool.image_to_string(image,
  lang=args.lang, builder=builder), then _print_result(result): strings go to stdout with
  a trailing newline added if missing; anything else prints one str(item) + newline per
  element.
- Per-file protocol for multiple images: a blank line before every image after the first
  and a header line "# --- {path} ---" before every image (only when len(images) > 1).
- _collect_images(paths: list[str]) -> list[Path]: for each path, a directory is walked
  recursively with _scandir_glob(path, "*", recursive=True) keeping files whose
  lowercased suffix is in _IMAGE_EXTS; a plain file passes through as-is; a nonexistent
  path prints "warning: path not found: {raw}" to stderr and is skipped; results are
  deduplicated by str(Path.resolve()) preserving first-seen order.
- _IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".jpe", ".bmp", ".gif", ".tif", ".tiff",
  ".webp", ".pnm", ".ppm", ".pgm", ".pbm"}.
- _scandir_glob(root, pattern, *, recursive=False) -> Iterator[Path]: a drop-in
  replacement for Path.glob()/Path.rglob() with identical pattern semantics (*, ?, [...]
  and whole-component **; dotfiles matched; ** does not follow symlinked dirs), driven by
  os.scandir; recursive=True prepends a "**" component (rglob behaviour); reject
  absolute patterns with NotImplementedError and misplaced "**" with ValueError.
- _load_image(path): lazy "from PIL import Image" then Image.open(path).

LIBRARY API -- EXCEPTIONS AND DATA TYPES
- PyocrException(Exception); TesseractError(PyocrException) and CuneiformError(
  PyocrException) each with __init__(self, status: Any, message: str) storing .status,
  .message and .args = (status, message).
- digits_only(string) -> int: re.match(r"\D*(?P<digits>\d+)") -> int(digits) else 0.
- Box(content: str, position, confidence: int = 0) where position is ((x1, y1), (x2,
  y2)): __str__ -> "{content} {x1} {y1} {x2} {y2}"; get_xml_tag(parent_doc) builds a
  minidom span (class "ocrx_word", title "bbox %d %d %d %d; x_wconf %d" from the corner
  coordinates and confidence, text child with the content); ordering compares
  (y1, y2, x1, x2) pairwise (objects without a position compare less); all six rich
  comparison operators delegate to that comparator; __hash__ = ((x1 & 0xFF) << 0) +
  ((y1 & 0xFF) << 8) + ((x2 & 0xFF) << 16) + ((y2 & 0xFF) << 24) XOR hash(content) XOR
  hash(content) (the two XOR terms cancel; keep the exact formula).
- LineBox(word_boxes, position): property content joins the word box contents with
  single spaces and strips; __str__ renders "[\n" then "  {word} {x1} {y1} {x2} {y2}\n"
  per word box then "] {x1} {y1} {x2} {y2}"; __repr__ = f"LineBox({self!s})";
  __contains__(text) -> text in self.content; get_xml_tag builds a span (class
  "ocr_line", title "bbox %d %d %d %d") nesting each word box tag separated by space
  text nodes; same comparison protocol as Box; __hash__ = position hash (same shift
  formula) XOR hash(content) (single XOR here).

LIBRARY API -- BUILDERS (output strategies; BaseBuilder(file_extensions,
tesseract_flags, tesseract_configs, cuneiform_args) stores them and sets
tesseract_layout = 3; its read_file/write_file/start_line/add_word(word, box,
confidence=0)/end_line/get_output all raise NotImplementedError("Implement in
subclasses"))
- TextBuilder(tesseract_layout=3, cuneiform_dotmatrix=False, cuneiform_fax=False,
  cuneiform_singlecolumn=False): tesseract_flags = [psm_parameter(),
  str(tesseract_layout)]; file_extensions ["txt"]; cuneiform_args ["-f", "text"] plus
  "--dotmatrix"/"--fax"/"--singlecolumn" for the true flags; start_line appends an empty
  line to built_text; add_word space-joins into the last line; get_output =
  "\n".join(built_text); static read_file returns fd.read().strip(); static write_file
  writes the text; __str__ "Raw text".
- DigitBuilder(TextBuilder)(tesseract_layout=3): appends "digits" to
  tesseract_configs; __str__ "Digits raw text".
- WordBoxBuilder(tesseract_layout=1): file_extensions ["html", "hocr"],
  tesseract_configs ["hocr"], cuneiform_args ["-f", "hocr"]; add_word appends
  Box(word, box, confidence) to word_boxes; get_output returns word_boxes; read_file
  feeds the HTML to _WordHTMLParser then _LineHTMLParser and returns the first parser's
  boxes when non-empty (dropping a trailing box whose content is ""); static write_file
  writes _XHTML_HEADER then "<body>\n", one "<p>" + box.get_xml_tag(doc).toxml() +
  "</p>\n" per box, then "</body>\n</html>\n"; __str__ "Word boxes".
- LineBoxBuilder(tesseract_layout=1): same extensions/configs as WordBoxBuilder;
  start_line(box) appends LineBox([], box) unless the last line's content is empty;
  add_word appends Box(word, box, confidence) to the last line's word_boxes; read_file
  prefers _WordHTMLParser.lines, falling back to
  [LineBox([box], box.position) for box in _LineHTMLParser.boxes] (same first-non-empty
  rule); write_file identical to WordBoxBuilder's; __str__ "Line boxes".
- DigitLineBoxBuilder(LineBoxBuilder)(tesseract_layout=1): appends "digits" to
  tesseract_configs; __str__ "Digit line boxes".
- CharBoxBuilder(): file_extensions ["box"], tesseract_flags [],
  tesseract_configs ["batch.nochop", "makebox"], cuneiform_args [],
  tesseract_layout = 1; static read_file parses hocr "box" files line by line (skip
  blank lines and lines with fewer than 6 space-separated elements; Box(elements[0],
  ((e1, e2), (e3, e4)))); static write_file writes str(box) + " 0\n" per box; __str__
  "Character boxes".
- _XHTML_HEADER: the XHTML 1.1 DOCTYPE line, an html tag with xmlns
  "http://www.w3.org/1999/xhtml", a head containing a tab (chr(9))-indented meta
  content-type "text/html; charset=utf-8" and the title "OCR output", each line
  newline-separated.
- _WordHTMLParser(HTMLParser): tracks span tags whose class is in WORD_TAG_TYPES
  {"ocr_word", "ocrx_word"} or LINE_TAG_TYPES {"ocr_header", "ocr_footer",
  "ocr_line"}; the title attribute supplies the position via "bbox x1 y1 x2 y2"
  (anything else raises Exception("Invalid hocr position: {title}")) and the confidence
  via an "x_wconf N" piece (missing -> debug log "OCR confidence measure not found.
  Assuming 0." and 0); word spans accumulate their text data and close into Box(content,
  position, confidence) appended to both .boxes and the current line; line spans close
  into LineBox(current_line_content, line_position) appended to .lines; a tag stack
  handles nesting; malformed word titles push an "ignore" tag type.
- _LineHTMLParser(HTMLParser): span class "ocr_line" starts a line (TAG_TYPE_CONTENT =
  0); span class "ocr_cinfo" (TAG_TYPE_POSITIONS = 1) supplies per-character positions
  from its title split on spaces (first element dropped, trailing empty dropped, every
  "-1" removed); on the closing line tag the accumulated line text is split on spaces
  and each non-empty word consumes 4 positions to build Box(word, ((min left, min top),
  (max right, max bottom))).

LIBRARY API -- TESSERACT SHELL BACKEND (namespace "tesseract")
- TESSERACT_CMD = "tesseract.exe" if os.name == "nt" else "tesseract";
  TESSDATA_EXTENSION = ".traineddata"; module globals g_subprocess_startup_info = None,
  g_creation_flags = 0, g_version = None.
- _set_environment(): on Windows set a hidden-window STARTUPINFO (SW_HIDE,
  STARTF_USESHOWWINDOW) and creation flags 0x08000000; when running frozen
  (sys.frozen with _MEIPASS, i.e. PyInstaller) and TESSDATA_PREFIX is not already set,
  prepend {_MEIPASS}/tesseract to PATH (warning when missing), and set TESSDATA_PREFIX
  to {_MEIPASS}/data, or {_MEIPASS}/data/tessdata when the detected tesseract major
  version is > 3 (info/warning loguru messages throughout).
- psm_parameter() -> str: "--psm" when tess_get_version()[0] > 3 else "-psm"; on any
  exception log a warning (with the exception) "psm_parameter(): failed to get Tesseract
  version. Assuming Tesseract >= 4 --> using option '--psm'" and return "--psm".
- tess_run_tesseract(input_filename, output_filename_base, cwd=None, lang=None,
  flags=None, configs=None) -> (returncode, combined stdout bytes): command
  [TESSERACT_CMD, input, output_base] + ["-l", lang] + flags + configs, run with
  stdout=PIPE and stderr=STDOUT.
- tess_cleanup(filename): os.remove with OSError suppressed.
- ReOpenableTempfile(suffix): NamedTemporaryFile(prefix="tess_", suffix=suffix,
  delete=False); context manager whose close() removes the file and resets .name.
- tess_image_to_string(image, lang=None, builder=None) -> builder output (default
  TextBuilder): convert the image to RGB, save as input.bmp in a temp dir, run
  tesseract there with the builder's flags/configs (non-zero status raises
  TesseractError(status, errors)), then try "{tmpdir}/output.{ext}" for each
  builder.file_extensions opened with encoding="utf-8", errors="replace" and return
  builder.read_file (FileNotFoundError falls through to the next extension, the file is
  cleaned up in a finally); when all extensions are exhausted raise TesseractError(-1,
  "Unable to find output file (tested [...])").
- tess_is_available(): _set_environment() then shutil.which(TESSERACT_CMD) is not None.
- tess_get_available_languages() -> list: run [TESSERACT_CMD, "--list-langs"]; non-zero
  exit raises TesseractError(ret, "unable to get languages"); keep lines that are
  non-empty and do not end with ":".
- tess_get_version(set_env=True) -> (major, minor, upd): result cached in g_version;
  run [TESSERACT_CMD, "-v"] (return codes 0 and 1 are both accepted); take the second
  whitespace-separated field, split on "." and digits_only each part (missing update
  part -> 0); (0, 0, 0) raises TesseractError "Unable to parse Tesseract version (not a
  number): [{s}]"; an IndexError raises TesseractError "Unable to parse Tesseract
  version (spliting failed): [{s}]" (keep the "spliting" spelling).
- tess_can_detect_orientation(): (major > 3 or (major == 3 and minor >= 3)) and "osd"
  in tess_get_available_languages().
- tess_detect_orientation(image, lang=None) -> {"angle": int, "confidence": float}: in
  a temp dir run [TESSERACT_CMD, "input.bmp", "stdout", psm_parameter(), "0"] plus
  ["-l", lang] for tesseract < 4 or ["-l", "osd"] for >= 4, after saving the
  RGB-converted image as input.bmp (cwd=tempdir); output containing "Could not
  initialize tesseract" raises TesseractError(-1, "Error initializing tesseract:
  {output}"); otherwise split "Key: value" lines into a dict, angle =
  int(dict.get("Rotate", dict["Orientation in degrees"])) then (360 - angle) % 360,
  confidence = float(dict["Orientation confidence"]); any parse failure raises
  TesseractError(-1, "No script found in image ({ex} - {output})").
- tess_get_name() "Tesseract (sh)"; tess_get_available_builders() = [LineBoxBuilder,
  TextBuilder, WordBoxBuilder, CharBoxBuilder, DigitBuilder, DigitLineBoxBuilder].

LIBRARY API -- LIBTESSERACT C-API BACKEND (namespace "libtesseract")
- Library discovery at import time: when frozen, try _MEIPASS libtesseract-4.dll and
  libtesseract-3.dll; on Windows try a list of DLL names/paths including
  libtesseract305/304/303/302/400.dll, libtesseract.dll and the Tesseract-OCR program
  directories; otherwise try libtesseract.so.5/.4/.3 and libtesseract.5/.4.dylib; the
  first ctypes.cdll.LoadLibrary success wins, failures are collected in lib_load_errors
  as (name, message) pairs; g_libtesseract stays None on total failure. TESSDATA_PREFIX
  starts as os.getenv("TESSDATA_PREFIX", None) (DPI_DEFAULT = 70) and is pointed at the
  frozen tessdata directory when packaged.
- Plain constant classes: PageSegMode (OSD_ONLY=0, AUTO_OSD=1, AUTO_ONLY=2, AUTO=3,
  SINGLE_COLUMN=4, SINGLE_BLOCK_VERT_TEXT=5, SINGLE_BLOCK=6, SINGLE_LINE=7,
  SINGLE_WORD=8, CIRCLE_WORD=9, SINGLE_CHAR=10, SPARSE_TEXT=11, SPARSE_TEXT_OSD=12,
  PSM_RAW_LINE=13, COUNT=14); Orientation (PAGE_UP=0, PAGE_RIGHT=1, PAGE_DOWN=2,
  PAGE_LEFT=3); PageIteratorLevel (BLOCK=0, PARA=1, TEXTLINE=2, WORD=3, SYMBOL=4);
  PolyBlockType (UNKNOWN=0 ... NOISE=12, COUNT=13).
- OSResults(ctypes.Structure) with fields: orientations c_float * 4; scripts_na
  c_float * 4 * (116 + 1 + 2 + 1); unicharset c_void_p; best_orientation_id c_int;
  best_script_id c_int; best_sconfidence c_float; best_oconfidence c_float; padding
  c_char * 512.
- When a library loaded, configure argtypes/restype for the full TessBaseAPI,
  TessPageIterator, TessResultIterator, TessPDFRenderer and TessDeleteText surface
  (c_void_p handles, c_char_p strings, c_int/c_bool/c_float scalars, pointer-to-pointer
  out-parameters); orientation detection binds TessBaseAPIDetectOrientationScript when
  the symbol exists, otherwise TessBaseAPIDetectOS with a pointer to OSResults.
- raw_* thin wrappers (every one asserts g_libtesseract is not None): raw_init(lang)
  creates the API handle, calls TessBaseAPIInit3 with the fsencoded TESSDATA_PREFIX and
  language, sets the variable tessedit_zero_rejection to "F" (and forces the C locale
  with locale.setlocale(locale.LC_ALL, "C") when TessVersion is "4.0.0"), deleting the
  handle and re-raising on failure; raw_cleanup, raw_is_available, raw_get_version
  (decoded TessVersion), raw_get_available_languages (walks the c_char_p vector),
  raw_set_is_numeric (tessedit_char_whitelist b"0123456789." or b""),
  raw_set_debug_file, raw_set_page_seg_mode, raw_init_for_analyse_page, raw_set_image
  (convert to RGB, image.tobytes("raw", "RGB"), SetImage with width, height, 3,
  width * 3, then SetSourceResolution with the dpi from
  image.info.get("dpi", [DPI_DEFAULT])[0]), raw_recognize, raw_analyse_layout,
  raw_get_utf8_text (cast, decode, TessDeleteText), raw_page_iterator_delete/next/
  is_at_beginning_of/is_at_final_element/block_type, raw_page_iterator_bounding_box
  ((True, (l, t, r, b)) or (False, (0, 0, 0, 0))), raw_page_iterator_orientation
  (dict with orientation, writing_direction, textline_order, deskew_angle),
  raw_get_iterator, raw_result_iterator_get_page_iterator,
  raw_result_iterator_get_utf8_text (None for a null pointer, else decode +
  TessDeleteText), raw_result_iterator_get_confidence, raw_detect_os (script variant ->
  {"orientation": round(degrees / 90), "confidence": float}; OSResults variant ->
  best_orientation_id / best_oconfidence; failures raise TesseractError(
  "detect_orientation failed", "TessBaseAPIDetectOrientationScript() failed") or
  "TessBaseAPIDetectOS() failed"), raw_set_input_name, raw_init_pdf_renderer (uses
  TessBaseAPIGetDatapath), raw_begin_document, raw_add_renderer_image,
  raw_end_document.
- libtess_can_detect_orientation(): "osd" in libtess_get_available_languages().
- libtess_detect_orientation(image, lang=None): raw_init(lang="osd"), PageSegMode
  OSD_ONLY, set the image, detect; confidence <= 0 raises TesseractError("no script",
  "no script detected"); map the orientation enum to an angle {PAGE_UP: 0, PAGE_RIGHT:
  90, PAGE_DOWN: 180, PAGE_LEFT: 270} and return {"angle", "confidence"};
  raw_cleanup in a finally block.
- libtess_get_name() "Tesseract (C-API)"; libtess_get_available_builders() =
  [TextBuilder, WordBoxBuilder, DigitBuilder, LineBoxBuilder, DigitLineBoxBuilder]
  (no CharBoxBuilder).
- _tess_box_to_pyocr_box(box) -> ((box[0], box[1]), (box[2], box[3])).
- libtess_image_to_string(image, lang=None, builder=None) (default TextBuilder):
  raw_init(lang); validate every "+"-separated item of lang or "eng" against the
  available languages, raising TesseractError("no lang", "language {x} is not
  available"); set the page seg mode from builder.tesseract_layout, the debug file to
  os.devnull and the image; numeric whitelist when "digits" is in
  builder.tesseract_configs; recognize (a null iterator raises TesseractError("no
  script", "no script detected")); iterate at PageIteratorLevel.WORD: at the beginning
  of each TEXTLINE call builder.start_line with the converted line box (bounding-box
  success asserted), fetch the word text and confidence, call builder.add_word for
  non-empty words and builder.end_line after the final word of a line, advance with
  raw_page_iterator_next until it returns false; raw_cleanup in a finally; return
  builder.get_output().
- libtess_image_to_pdf(image, output_file: Path, lang=None, input_file="stdin",
  textonly=False): delegate to LibtesseractPdfBuilder().set_lang(lang).
  set_output_file(output_file).set_text_only(textonly).add_image(image).build().
- LibtesseractPdfBuilder: fluent chainable set_lang/set_output_file/set_text_only/
  add_image (each returns self); __validate raises ValueError("At least one image is
  required to build the pdf!") / ValueError("An output-file is required to build the
  pdf!"); build() initialises the API, sets PageSegMode.AUTO_OSD, creates the PDF
  renderer with the API's datapath, begins a document with an empty name, feeds every
  image (set_image + recognize + add_renderer_image), ends the document, and cleans up
  both the handle and the renderer in a finally block.
- libtess_is_available(): the library loaded and the version is at least (3, 4),
  otherwise log "Unsupported version [{x.y.z}]" and return False.
- libtess_get_version() -> (major, minor, upd): the TessVersion string, first
  whitespace field, "dev" suffix stripped, split on "." with digits_only per part.

LIBRARY API -- CUNEIFORM BACKEND (namespace "cuneiform")
- CUNEIFORM_CMD = "cuneiform"; LANGUAGES_LINE_PREFIX = "Supported languages: ";
  LANGUAGES_SPLIT_RE = re.compile("[^a-z]"); VERSION_LINE_RE =
  re.compile(r"Cuneiform for \w+ (\d+).(\d+).(\d+)").
- cun_can_detect_orientation() always False; cun_get_name() "Cuneiform (sh)";
  cun_get_available_builders() = [TextBuilder, WordBoxBuilder, LineBoxBuilder].
- _cun_temp_file(suffix): NamedTemporaryFile(prefix="cuneiform_", suffix=suffix).
- cun_image_to_string(image, lang=None, builder=None) (default TextBuilder): raise
  NotImplementedError("Numerical only : This option is not available with Cuneiform")
  when "digits" is in builder.tesseract_configs; create a temp file with the builder's
  first extension, run [CUNEIFORM_CMD] + (["-l", lang] when given) +
  builder.cuneiform_args + ["-o", {tempfile}] + ["-"], writing the RGB-converted image
  as BMP bytes to stdin; a non-zero exit raises CuneiformError(retcode, output); read
  the output file with encoding="utf-8", errors="replace" through builder.read_file.
- cun_is_available(): shutil.which(CUNEIFORM_CMD) is not None.
- cun_get_available_languages(): run [CUNEIFORM_CMD, "-l"], take the text after
  LANGUAGES_LINE_PREFIX on matching lines, split on [^a-z] and keep non-empty pieces.
- cun_get_version() -> (int, int, int) | None: run bare [CUNEIFORM_CMD] and match
  VERSION_LINE_RE on each output line; None when no line matches.

TOOL REGISTRY
- Three SimpleNamespace objects expose the uniform tool API: can_detect_orientation,
  get_available_builders, get_available_languages, get_name, get_version,
  image_to_string, is_available, plus detect_orientation (tesseract and libtesseract
  only), image_to_pdf (libtesseract only) and the backend's exception class
  (TesseractError or CuneiformError).
- TOOLS = [tesseract_ns, libtesseract_ns, cuneiform_ns];
  get_available_tools() -> [tool for tool in TOOLS if tool.is_available()].
- _TOOLS_BY_NAME = {"tesseract": tesseract_ns, "libtesseract": libtesseract_ns,
  "cuneiform": cuneiform_ns}; _BUILDERS = {"text": TextBuilder, "digit": DigitBuilder,
  "word": WordBoxBuilder, "line": LineBoxBuilder, "digit_line": DigitLineBoxBuilder,
  "char": CharBoxBuilder}.
- VERSION = (0, 8, 5); __version__ = "0.8.5".

EDGE CASES & ERROR HANDLING
- No subcommand: help text on stdout, exit code 1. PyocrException from any command:
  "error: {ex}" on stderr, exit code 2. Availability/orientation guards raise
  SystemExit with a plain message (argparse prints it, exit code 1).
- Images are always converted to "RGB" before being handed to any backend; the shell
  backends round-trip through BMP files or streams; the C-API backend passes raw RGB
  bytes plus the image dpi (default 70).
- hOCR parsing tolerates malformed word tags (pushed as "ignore"), missing confidences
  (0 with a debug log) and trailing empty boxes (dropped); a missing bbox raises.
- Tesseract version strings are parsed defensively through digits_only; both exit codes
  0 and 1 from "tesseract -v" are accepted.
- Missing input paths are warnings, not errors; the run continues with the remaining
  images.
- Windows: tesseract.exe command name, hidden subprocess windows, DLL search list,
  OSResults layout; PyInstaller frozen builds: _MEIPASS library and tessdata discovery.

NON-FUNCTIONAL
- Exit codes: 0 success, 1 usage/help or guard failure, 2 OCR engine error.
- All engine interaction is via subprocess or ctypes; no network access; temporary
  files are removed by context managers or explicit cleanup helpers.
- Logging goes through loguru to stderr only; OCR results go to stdout so they can be
  piped; the per-image headers use the "# ---" comment convention for greppability.
- Builder state intentionally accumulates across images within one "ocr" invocation
  (single builder instance); do not reset it between images."""

from __future__ import annotations
import argparse
import contextlib
import ctypes
from fnmatch import translate
from html.parser import HTMLParser
from io import BytesIO
import locale
import os
from pathlib import Path
import re
import shutil
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, TextIO

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

VERSION: tuple[int, int, int] = (0, 8, 5)
__version__: str = "0.8.5"
_XHTML_HEADER: str = """<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN"
 "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
\t<meta http-equiv="content-type" content="text/html; charset=utf-8" />
\t<title>OCR output</title>
</head>
"""


class PyocrException(Exception):
    "Signal an error raised by this module."


class TesseractError(PyocrException):
    """Signal an error raised by this module."""

    def __init__(self, status: Any, message: str) -> None:
        "Initialize the instance state from the supplied arguments."
        PyocrException.__init__(self, message)
        self.status = status
        self.message = message
        self.args = (status, message)


class CuneiformError(PyocrException):
    """Signal an error raised by this module."""

    def __init__(self, status: Any, message: str) -> None:
        "Initialize the instance state from the supplied arguments."
        PyocrException.__init__(self, message)
        self.status = status
        self.message = message
        self.args = (status, message)


def digits_only(string: Any) -> int:
    match = re.match(r"\D*(?P<digits>\d+)", string)
    if match:
        return int(match.group("digits"))
    return 0


class Box:
    def __init__(self, content: str, position: Any, confidence: int = 0) -> None:
        "Initialize the instance state from the supplied arguments."
        self.content = content
        self.position = position
        self.confidence = confidence

    def get_xml_tag(self, parent_doc: Any):
        "Return xml tag."

        import xml.dom.minidom

        span_tag = parent_doc.createElement("span")
        span_tag.setAttribute("class", "ocrx_word")
        span_tag.setAttribute(
            "title",
            "bbox %d %d %d %d; x_wconf %d"
            % (self.position[0][0], self.position[0][1], self.position[1][0], self.position[1][1], self.confidence),
        )
        txt = xml.dom.minidom.Text()
        txt.data = self.content
        span_tag.appendChild(txt)
        return span_tag

    def __str__(self) -> str:
        "Return the object's display string."
        return f"{self.content} {self.position[0][0]} {self.position[0][1]} {self.position[1][0]} {self.position[1][1]}"

    def __box_cmp(self, other: object) -> int:
        other_pos = getattr(other, "position", None)
        if other is None or other_pos is None:
            return -1
        for x, y in (
            (self.position[0][1], other_pos[0][1]),
            (self.position[1][1], other_pos[1][1]),
            (self.position[0][0], other_pos[0][0]),
            (self.position[1][0], other_pos[1][0]),
        ):
            if x < y:
                return -1
            elif x > y:
                return 1
        return 0

    def __lt__(self, other: Any) -> bool:
        """Return whether this object sorts before the other operand."""
        return self.__box_cmp(other) < 0

    def __gt__(self, other: Any) -> bool:
        """Return whether this object sorts after the other operand."""
        return self.__box_cmp(other) > 0

    def __eq__(self, other: object) -> bool:
        """Return whether this object equals the other operand."""
        return self.__box_cmp(other) == 0

    def __le__(self, other: Any) -> bool:
        """Return whether this object sorts before or equal to the other operand."""
        return self.__box_cmp(other) <= 0

    def __ge__(self, other: Any) -> bool:
        """Return whether this object sorts after or equal to the other operand."""
        return self.__box_cmp(other) >= 0

    def __ne__(self, other: object) -> bool:
        return self.__box_cmp(other) != 0

    def __hash__(self) -> int:
        """Return the hash value consistent with equality."""
        position_hash = 0
        position_hash += (self.position[0][0] & 0xFF) << 0
        position_hash += (self.position[0][1] & 0xFF) << 8
        position_hash += (self.position[1][0] & 0xFF) << 16
        position_hash += (self.position[1][1] & 0xFF) << 24
        return position_hash ^ hash(self.content) ^ hash(self.content)


class LineBox:
    def __init__(self, word_boxes: Any, position: Any) -> None:
        "Initialize the instance state from the supplied arguments."
        self.word_boxes = word_boxes
        self.position = position

    @property
    def content(self) -> str:
        """Return the content."""
        txt = ""
        for box in self.word_boxes:
            txt += box.content + " "
        return txt.strip()

    def get_xml_tag(self, parent_doc: Any):
        "Return xml tag."

        import xml.dom.minidom

        span_tag = parent_doc.createElement("span")
        span_tag.setAttribute("class", "ocr_line")
        span_tag.setAttribute(
            "title",
            "bbox %d %d %d %d" % (self.position[0][0], self.position[0][1], self.position[1][0], self.position[1][1]),
        )
        for box_idx, box in enumerate(self.word_boxes):
            if box_idx:
                space = xml.dom.minidom.Text()
                space.data = " "
                span_tag.appendChild(space)
            span_tag.appendChild(box.get_xml_tag(parent_doc))
        return span_tag

    def __str__(self) -> str:
        "Return the object's display string."
        txt = "[\n"
        for box in self.word_boxes:
            txt += (
                f"  {box.content} {box.position[0][0]} {box.position[0][1]} {box.position[1][0]} {box.position[1][1]}\n"
            )
        return f"{txt}] {self.position[0][0]} {self.position[0][1]} {self.position[1][0]} {self.position[1][1]}"

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f"LineBox({self!s})"

    def __contains__(self, text: str) -> bool:
        """Return whether the supplied item is present."""
        return text in self.content

    def __box_cmp(self, other: object) -> int:
        other_pos = getattr(other, "position", None)
        if other is None or other_pos is None:
            return -1
        for x, y in (
            (self.position[0][1], other_pos[0][1]),
            (self.position[1][1], other_pos[1][1]),
            (self.position[0][0], other_pos[0][0]),
            (self.position[1][0], other_pos[1][0]),
        ):
            if x < y:
                return -1
            elif x > y:
                return 1
        return 0

    def __lt__(self, other: Any) -> bool:
        """Return whether this object sorts before the other operand."""
        return self.__box_cmp(other) < 0

    def __gt__(self, other: Any) -> bool:
        """Return whether this object sorts after the other operand."""
        return self.__box_cmp(other) > 0

    def __eq__(self, other: object) -> bool:
        """Return whether this object equals the other operand."""
        return self.__box_cmp(other) == 0

    def __le__(self, other: Any) -> bool:
        """Return whether this object sorts before or equal to the other operand."""
        return self.__box_cmp(other) <= 0

    def __ge__(self, other: Any) -> bool:
        """Return whether this object sorts after or equal to the other operand."""
        return self.__box_cmp(other) >= 0

    def __ne__(self, other: object) -> bool:
        return self.__box_cmp(other) != 0

    def __hash__(self) -> int:
        """Return the hash value consistent with equality."""
        content = self.content
        position_hash = 0
        position_hash += (self.position[0][0] & 0xFF) << 0
        position_hash += (self.position[0][1] & 0xFF) << 8
        position_hash += (self.position[1][0] & 0xFF) << 16
        position_hash += (self.position[1][1] & 0xFF) << 24
        return position_hash ^ hash(content)


class BaseBuilder:
    def __init__(self, file_extensions: Any, tesseract_flags: Any, tesseract_configs: Any, cuneiform_args: Any) -> None:
        "Initialize the instance state from the supplied arguments."
        self.file_extensions = file_extensions
        self.tesseract_flags = tesseract_flags
        self.tesseract_configs = tesseract_configs
        self.cuneiform_args = cuneiform_args
        self.tesseract_layout: int = 3

    def read_file(self, file_descriptor: TextIO) -> Any:
        "Read file."
        msg = "Implement in subclasses"
        raise NotImplementedError(msg)

    def write_file(self, file_descriptor: TextIO, output: Any, /) -> None:
        "Write file."
        msg = "Implement in subclasses"
        raise NotImplementedError(msg)

    def start_line(self, box: Any) -> None:
        msg = "Implement in subclasses"
        raise NotImplementedError(msg)

    def add_word(self, word: Any, box: Any, confidence: int = 0) -> None:
        "Add word."
        msg = "Implement in subclasses"
        raise NotImplementedError(msg)

    def end_line(self) -> None:
        msg = "Implement in subclasses"
        raise NotImplementedError(msg)

    def get_output(self) -> Any:
        "Return output."
        msg = "Implement in subclasses"
        raise NotImplementedError(msg)


class TextBuilder(BaseBuilder):
    def __init__(
        self,
        tesseract_layout: int = 3,
        cuneiform_dotmatrix: bool = False,
        cuneiform_fax: bool = False,
        cuneiform_singlecolumn: bool = False,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        tess_flags = [psm_parameter(), str(tesseract_layout)]
        file_ext = ["txt"]
        cun_args = ["-f", "text"]
        for par, arg in [
            (cuneiform_dotmatrix, "--dotmatrix"),
            (cuneiform_fax, "--fax"),
            (cuneiform_singlecolumn, "--singlecolumn"),
        ]:
            if par:
                cun_args.append(arg)
        super().__init__(file_ext, tess_flags, [], cun_args)
        self.tesseract_layout = tesseract_layout
        self.built_text = []

    @staticmethod
    def read_file(file_descriptor: TextIO) -> str:
        "Read file."
        return file_descriptor.read().strip()

    @staticmethod
    def write_file(file_descriptor: TextIO, text: str) -> None:
        "Write file."
        file_descriptor.write(text)

    def start_line(self, box: Any) -> None:
        self.built_text.append("")

    def add_word(self, word: Any, box: Any, confidence: int = 0) -> None:
        "Add word."
        if self.built_text[-1] != "":
            self.built_text[-1] += " "
        self.built_text[-1] += word

    def end_line(self) -> None:
        pass

    def get_output(self) -> str:
        "Return output."
        return "\n".join(self.built_text)

    def __str__(self) -> str:
        "Return the object's display string."
        return "Raw text"


class DigitBuilder(TextBuilder):
    def __init__(self, tesseract_layout: int = 3) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(tesseract_layout)
        self.tesseract_configs.append("digits")

    def __str__(self) -> str:
        "Return the object's display string."
        return "Digits raw text"


class _WordHTMLParser(HTMLParser):
    WORD_TAG_TYPES = {"ocr_word", "ocrx_word"}
    LINE_TAG_TYPES = {"ocr_header", "ocr_footer", "ocr_line"}

    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        HTMLParser.__init__(self)
        self.__tag_types = []
        self.__current_box_position = None
        self.__current_box_text = None
        self.__current_box_confidence = None
        self.boxes = []
        self.__current_line_position = None
        self.__current_line_content = []
        self.lines = []

    @staticmethod
    def __parse_confidence(title: str) -> int:
        for piece in title.split("; "):
            piece = piece.strip()
            if not piece.startswith("x_wconf"):
                continue
            return int(piece.split(" ")[1])
        logger.debug("OCR confidence measure not found. Assuming 0.")
        return 0

    @staticmethod
    def __parse_position(title: str) -> tuple:
        for piece in title.split("; "):
            piece = piece.strip()
            if not piece.startswith("bbox"):
                continue
            piece = piece.split(" ")
            return ((int(piece[1]), int(piece[2])), (int(piece[3]), int(piece[4])))
        msg = f"Invalid hocr position: {title}"
        raise Exception(msg)

    def handle_starttag(self, tag: str, attrs: Iterable[Any]) -> None:
        "Handle starttag."
        if tag != "span":
            return
        position = None
        tag_type = None
        for attr in attrs:
            if attr[0] == "class":
                tag_type = attr[1]
            if attr[0] == "title":
                position = attr[1]
        if position is None or tag_type is None:
            return
        if tag_type in self.WORD_TAG_TYPES:
            try:
                confidence = self.__parse_confidence(position)
                position = self.__parse_position(position)
                self.__current_box_confidence = confidence
                self.__current_box_position = position
            except Exception:
                self.__tag_types.append("ignore")
                return
            self.__current_box_text = ""
        elif tag_type in self.LINE_TAG_TYPES:
            self.__current_line_position = self.__parse_position(position)
            self.__current_line_content = []
        self.__tag_types.append(tag_type)

    def handle_data(self, data: Any) -> None:
        "Handle data."
        if self.__current_box_text is None:
            return
        self.__current_box_text += data

    def handle_endtag(self, tag: str) -> None:
        "Handle endtag."
        if tag != "span":
            return
        tag_type = self.__tag_types.pop()
        if tag_type in self.WORD_TAG_TYPES:
            if self.__current_box_text is None:
                return
            box = Box(self.__current_box_text, self.__current_box_position, self.__current_box_confidence or 0)
            self.boxes.append(box)
            self.__current_line_content.append(box)
            self.__current_box_text = None
            return
        elif tag_type in self.LINE_TAG_TYPES:
            line = LineBox(self.__current_line_content, self.__current_line_position)
            self.lines.append(line)
            self.__current_line_content = []
            return

    def __str__(self) -> str:
        "Return the object's display string."
        return "WordHTMLParser"


class _LineHTMLParser(HTMLParser):
    TAG_TYPE_CONTENT = 0
    TAG_TYPE_POSITIONS = 1

    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        HTMLParser.__init__(self)
        self.boxes = []
        self.__line_text = None
        self.__char_positions = None

    def handle_starttag(self, tag: str, attrs: Iterable[Any]) -> None:
        "Handle starttag."
        if tag != "span":
            return
        tag_type = -1
        for attr in attrs:
            if attr[0] == "class":
                if attr[1] == "ocr_line":
                    tag_type = self.TAG_TYPE_CONTENT
                elif attr[1] == "ocr_cinfo":
                    tag_type = self.TAG_TYPE_POSITIONS
        if tag_type == self.TAG_TYPE_CONTENT:
            self.__line_text = ""
            self.__char_positions = []
            return
        elif tag_type == self.TAG_TYPE_POSITIONS:
            for attr in attrs:
                if attr[0] == "title":
                    self.__char_positions = attr[1].split(" ")
            if self.__char_positions is None:
                return
            self.__char_positions = self.__char_positions[1:]
            if self.__char_positions and self.__char_positions[-1] == "":
                self.__char_positions = self.__char_positions[:-1]
            try:
                while True:
                    self.__char_positions.remove("-1")
            except ValueError:
                pass

    def handle_data(self, data: Any) -> None:
        "Handle data."
        if self.__line_text is None:
            return
        self.__line_text += data

    def handle_endtag(self, tag: str) -> None:
        "Handle endtag."
        if self.__line_text is None or not self.__char_positions:
            return
        words = self.__line_text.split(" ")
        for word in words:
            if word == "":
                continue
            positions = self.__char_positions[0 : 4 * len(word)]
            self.__char_positions = self.__char_positions[4 * len(word) :]
            left_pos = min([int(positions[x]) for x in range(0, 4 * len(word), 4)])
            top_pos = min([int(positions[x]) for x in range(1, 4 * len(word), 4)])
            right_pos = max([int(positions[x]) for x in range(2, 4 * len(word), 4)])
            bottom_pos = max([int(positions[x]) for x in range(3, 4 * len(word), 4)])
            self.boxes.append(Box(word, ((left_pos, top_pos), (right_pos, bottom_pos))))
        self.__line_text = None

    def __str__(self) -> str:
        "Return the object's display string."
        return "LineHTMLParser"


class WordBoxBuilder(BaseBuilder):
    def __init__(self, tesseract_layout: int = 1) -> None:
        "Initialize the instance state from the supplied arguments."
        tess_flags = [psm_parameter(), str(tesseract_layout)]
        super().__init__(["html", "hocr"], tess_flags, ["hocr"], ["-f", "hocr"])
        self.word_boxes = []
        self.tesseract_layout = tesseract_layout

    def read_file(self, file_descriptor: TextIO):
        "Read file."
        parsers = [_WordHTMLParser(), _LineHTMLParser()]
        html_str = file_descriptor.read()
        for p in parsers:
            p.feed(html_str)
            if len(p.boxes) > 0:
                if p.boxes[-1].content == "":
                    p.boxes.pop(-1)
                return p.boxes
        return []

    @staticmethod
    def write_file(file_descriptor: TextIO, boxes: Iterable[Any]) -> None:
        "Write file."

        import xml.dom.minidom

        impl = xml.dom.minidom.getDOMImplementation()
        newdoc = impl.createDocument(None, "root", None)
        file_descriptor.write(_XHTML_HEADER)
        file_descriptor.write("<body>\n")
        file_descriptor.writelines("<p>" + box.get_xml_tag(newdoc).toxml() + "</p>\n" for box in boxes)
        file_descriptor.write("</body>\n</html>\n")

    def start_line(self, box: Any) -> None:
        pass

    def add_word(self, word: Any, box: Any, confidence: int = 0) -> None:
        "Add word."
        self.word_boxes.append(Box(word, box, confidence))

    def end_line(self) -> None:
        pass

    def get_output(self):
        "Return output."
        return self.word_boxes

    def __str__(self) -> str:
        "Return the object's display string."
        return "Word boxes"


class LineBoxBuilder(BaseBuilder):
    def __init__(self, tesseract_layout: int = 1) -> None:
        "Initialize the instance state from the supplied arguments."
        tess_flags = [psm_parameter(), str(tesseract_layout)]
        super().__init__(["html", "hocr"], tess_flags, ["hocr"], ["-f", "hocr"])
        self.lines = []
        self.tesseract_layout = tesseract_layout

    def read_file(self, file_descriptor: TextIO):
        "Read file."
        parsers = [
            (_WordHTMLParser(), lambda parser: parser.lines),
            (_LineHTMLParser(), lambda parser: [LineBox([box], box.position) for box in parser.boxes]),
        ]
        html_str = file_descriptor.read()
        for parser, convertion in parsers:
            parser.feed(html_str)
            if len(parser.boxes) > 0:
                if parser.boxes[-1].content == "":
                    parser.boxes.pop(-1)
                return convertion(parser)
        return []

    @staticmethod
    def write_file(file_descriptor: TextIO, boxes: Iterable[Any]) -> None:
        "Write file."

        import xml.dom.minidom

        impl = xml.dom.minidom.getDOMImplementation()
        newdoc = impl.createDocument(None, "root", None)
        file_descriptor.write(_XHTML_HEADER)
        file_descriptor.write("<body>\n")
        file_descriptor.writelines("<p>" + box.get_xml_tag(newdoc).toxml() + "</p>\n" for box in boxes)
        file_descriptor.write("</body>\n</html>\n")

    def start_line(self, box: Any) -> None:
        if len(self.lines) > 0 and self.lines[-1].content == "":
            return
        self.lines.append(LineBox([], box))

    def add_word(self, word: Any, box: Any, confidence: int = 0) -> None:
        "Add word."
        self.lines[-1].word_boxes.append(Box(word, box, confidence))

    def end_line(self) -> None:
        pass

    def get_output(self):
        "Return output."
        return self.lines

    def __str__(self) -> str:
        "Return the object's display string."
        return "Line boxes"


class DigitLineBoxBuilder(LineBoxBuilder):
    def __init__(self, tesseract_layout: int = 1) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(tesseract_layout)
        self.tesseract_configs.append("digits")

    def __str__(self) -> str:
        "Return the object's display string."
        return "Digit line boxes"


class CharBoxBuilder(BaseBuilder):
    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(["box"], [], ["batch.nochop", "makebox"], [])
        self.tesseract_layout = 1

    @staticmethod
    def read_file(file_descriptor: TextIO):
        "Read file."
        boxes = []
        for line in file_descriptor:
            line = line.strip()
            if line == "":
                continue
            elements = line.split(" ")
            if len(elements) < 6:
                continue
            position = ((int(elements[1]), int(elements[2])), (int(elements[3]), int(elements[4])))
            boxes.append(Box(elements[0], position))
        return boxes

    @staticmethod
    def write_file(file_descriptor: TextIO, boxes: Iterable[Any]) -> None:
        "Write file."
        file_descriptor.writelines(str(box) + " 0\n" for box in boxes)

    def __str__(self) -> str:
        "Return the object's display string."
        return "Character boxes"


TESSERACT_CMD: str = "tesseract.exe" if os.name == "nt" else "tesseract"
TESSDATA_EXTENSION: str = ".traineddata"
g_subprocess_startup_info = None
g_creation_flags: int = 0
g_version = None


def _set_environment() -> None:
    import subprocess

    global g_subprocess_startup_info
    global g_creation_flags

    if os.name == "nt":
        g_subprocess_startup_info = subprocess.STARTUPINFO()
        g_subprocess_startup_info.wShowWindow = subprocess.SW_HIDE
        g_subprocess_startup_info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        g_creation_flags = 0x08000000
    if getattr(sys, "frozen", False):
        if "TESSDATA_PREFIX" in os.environ:
            return
        meipass = getattr(sys, "_MEIPASS", "")
        tesspath = Path(meipass).joinpath("tesseract")
        tessprefix = Path(meipass).joinpath("data")
        logger.info("Running in packaged environment")
        if not Path(tesspath).exists():
            logger.warning(f"Running from container, but no tesseract ({tesspath}) found !")
        else:
            logger.info(f"[{tesspath}] added to PATH")
            os.environ["PATH"] = str(tesspath) + os.pathsep + os.environ["PATH"]
        if not Path(Path(tessprefix).joinpath("tessdata")).exists():
            logger.warning(f"Running from container, but no tessdata ({tessprefix}) found !")
        else:
            version = tess_get_version(set_env=False)
            if version[0] > 3:
                tessprefix = Path(tessprefix).joinpath("tessdata")
            logger.info(f"TESSDATA_PREFIX set to [{tessprefix}]")
            os.environ["TESSDATA_PREFIX"] = str(tessprefix)


def psm_parameter() -> str:
    try:
        version = tess_get_version()
        return "--psm" if version[0] > 3 else "-psm"
    except Exception as exc:
        logger.opt(exception=exc).warning(
            "psm_parameter(): failed to get Tesseract version. Assuming Tesseract >= 4 --> using option '--psm'"
        )
        return "--psm"


def tess_can_detect_orientation() -> bool:
    """Return whether tess can detect orientation."""
    version = tess_get_version()
    langs = tess_get_available_languages()
    return (version[0] > 3 or (version[0] == 3 and version[1] >= 3)) and "osd" in langs


def tess_detect_orientation(image: Any, lang: str | None = None) -> dict:

    import subprocess
    import tempfile

    _set_environment()
    with tempfile.TemporaryDirectory() as tmpdir:
        command = [TESSERACT_CMD, "input.bmp", "stdout", psm_parameter(), "0"]
        version = tess_get_version()
        if lang is not None:
            if version[0] < 4:
                command += ["-l", lang]
            else:
                command += ["-l", "osd"]
        if image.mode != "RGB":
            image = image.convert("RGB")
        image.save(Path(tmpdir).joinpath("input.bmp"))
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            shell=False,
            startupinfo=g_subprocess_startup_info,
            creationflags=g_creation_flags,
            cwd=tmpdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        with proc:
            assert proc.stdin is not None
            assert proc.stdout is not None
            proc.stdin.close()
            original_output = proc.stdout.read()
            proc.wait()
        original_output = original_output.decode("utf-8").strip()
        if "Could not initialize tesseract" in original_output:
            raise TesseractError(-1, f"Error initializing tesseract: {original_output}")
        try:
            output = original_output.split("\n")
            output = [line.split(": ", 1) for line in output if (": " in line)]
            output = dict(output)
            angle = int(output.get("Rotate", output["Orientation in degrees"]))
            angle = (360 - angle) % 360
            return {"angle": angle, "confidence": float(output["Orientation confidence"])}
        except Exception as ex:
            raise TesseractError(-1, f"No script found in image ({ex!s} - {original_output})")


def tess_get_name() -> str:
    return "Tesseract (sh)"


def tess_get_available_builders() -> list:
    return [LineBoxBuilder, TextBuilder, WordBoxBuilder, CharBoxBuilder, DigitBuilder, DigitLineBoxBuilder]


def tess_run_tesseract(
    input_filename: Any,
    output_filename_base: Any,
    cwd: str | Path | None = None,
    lang: str | None = None,
    flags: list[str] | None = None,
    configs: list[str] | None = None,
) -> tuple:

    import subprocess

    _set_environment()
    command = [TESSERACT_CMD, input_filename, output_filename_base]
    if lang is not None:
        command += ["-l", lang]
    if flags is not None:
        command += flags
    if configs is not None:
        command += configs
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        startupinfo=g_subprocess_startup_info,
        creationflags=g_creation_flags,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    with proc:
        assert proc.stdout is not None
        errors = proc.stdout.read()
        ret = proc.wait()
    return (ret, errors)


def tess_cleanup(filename: str) -> None:

    with contextlib.suppress(OSError):
        os.remove(filename)


class ReOpenableTempfile:
    def __init__(self, suffix: str) -> None:
        "Initialize the instance state from the supplied arguments."

        import tempfile

        self.name = None
        with tempfile.NamedTemporaryFile(prefix="tess_", suffix=suffix, delete=False) as fp:
            self.name = fp.name

    def __enter__(self):
        "Enter the managed context and return its resource."
        return self

    def __exit__(self, type: Any, value: Any, traceback: Any) -> None:
        "Release resources acquired by the managed context."
        self.close()

    def close(self) -> None:
        if self.name is not None:
            os.remove(self.name)
            self.name = None


def tess_image_to_string(image: Any, lang: str | None = None, builder: BaseBuilder | None = None) -> Any:

    import tempfile

    if builder is None:
        builder = TextBuilder()
    with tempfile.TemporaryDirectory() as tmpdir:
        if image.mode != "RGB":
            image = image.convert("RGB")
        image.save(Path(tmpdir).joinpath("input.bmp"))
        status, errors = tess_run_tesseract(
            "input.bmp",
            "output",
            cwd=tmpdir,
            lang=lang,
            flags=builder.tesseract_flags,
            configs=builder.tesseract_configs,
        )
        if status:
            raise TesseractError(status, errors)
        tested_files = []
        for file_extension in builder.file_extensions:
            output_file_name = "{}.{}".format(Path(tmpdir).joinpath("output"), file_extension)
            tested_files.append(output_file_name)
            try:
                with open(output_file_name, encoding="utf-8", errors="replace") as file_desc:
                    return builder.read_file(file_desc)
            except FileNotFoundError:
                continue
            finally:
                tess_cleanup(output_file_name)
        raise TesseractError(-1, f"Unable to find output file (tested {tested_files})")


def tess_is_available() -> bool:
    """Return whether tess is available."""

    _set_environment()
    return shutil.which(TESSERACT_CMD) is not None


def tess_get_available_languages() -> list:

    import subprocess

    _set_environment()
    proc = subprocess.Popen(
        [TESSERACT_CMD, "--list-langs"],
        startupinfo=g_subprocess_startup_info,
        creationflags=g_creation_flags,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    with proc:
        assert proc.stdout is not None
        langs = proc.stdout.read().decode("utf-8").splitlines(False)
        ret = proc.wait()
        if ret != 0:
            raise TesseractError(ret, "unable to get languages")
    return [lang for lang in langs if lang and lang[-1] != ":"]


def tess_get_version(set_env: bool = True) -> tuple[int, int, int]:
    import subprocess

    global g_version

    if g_version is not None:
        return g_version
    if set_env:
        _set_environment()
    proc = subprocess.Popen(
        [TESSERACT_CMD, "-v"],
        startupinfo=g_subprocess_startup_info,
        creationflags=g_creation_flags,
        stdout=subprocess.PIPE,
    )
    with proc:
        assert proc.stdout is not None
        ver_string = proc.stdout.read().decode("utf-8")
        ret = proc.wait()
        if ret not in (0, 1):
            raise TesseractError(ret, ver_string)
    try:
        ver_string = ver_string.split(" ")[1]
        els = [digits_only(x) for x in ver_string.split(".")]
        major = els[0]
        minor = els[1]
        upd = 0
        if len(els) >= 3:
            upd = els[2]
        version = (major, minor, upd)
        if version == (0, 0, 0):
            raise TesseractError(ret, (f"Unable to parse Tesseract version (not a number): [{ver_string}]"))
        g_version = version
        return version
    except IndexError:
        raise TesseractError(ret, (f"Unable to parse Tesseract version (spliting failed): [{ver_string}]"))


TESSDATA_PREFIX = os.getenv("TESSDATA_PREFIX", None)
DPI_DEFAULT: int = 70
libnames: list[Any] = []
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    libnames += [Path(sys._MEIPASS).joinpath("libtesseract-4.dll")]
    libnames += [Path(sys._MEIPASS).joinpath("libtesseract-3.dll")]
    tessdata = Path(sys._MEIPASS).joinpath("data")
    if not Path(Path(tessdata).joinpath("tessdata")).exists():
        logger.warning(f"Running from container, but no tessdata ({tessdata}) found !")
    else:
        TESSDATA_PREFIX = Path(tessdata).joinpath("tessdata")
if sys.platform[:3] == "win":
    libnames += [
        "../vs2010/DLL_Release/libtesseract302.dll",
        "libtesseract305.dll",
        "libtesseract304.dll",
        "libtesseract303.dll",
        "libtesseract302.dll",
        "libtesseract400.dll",
        "libtesseract.dll",
        "C:\\Program Files (x86)\\Tesseract-OCR\\libtesseract-4.dll",
        "C:\\Program Files (x86)\\Tesseract-OCR\\libtesseract-3.dll",
    ]
else:
    libnames += [
        "libtesseract.so.5",
        "libtesseract.so.4",
        "libtesseract.so.3",
        "libtesseract.5.dylib",
        "libtesseract.4.dylib",
    ]
g_libtesseract = None
lib_load_errors: list[Any] = []
for libname in libnames:
    try:
        g_libtesseract = ctypes.cdll.LoadLibrary(libname)
        lib_load_errors = []
        break
    except OSError as ex:
        if hasattr(ex, "message"):
            lib_load_errors.append((libname, ex.message))
        else:
            lib_load_errors.append((libname, str(ex)))


class PageSegMode:
    OSD_ONLY = 0
    AUTO_OSD = 1
    AUTO_ONLY = 2
    AUTO = 3
    SINGLE_COLUMN = 4
    SINGLE_BLOCK_VERT_TEXT = 5
    SINGLE_BLOCK = 6
    SINGLE_LINE = 7
    SINGLE_WORD = 8
    CIRCLE_WORD = 9
    SINGLE_CHAR = 10
    SPARSE_TEXT = 11
    SPARSE_TEXT_OSD = 12
    PSM_RAW_LINE = 13
    COUNT = 14


class Orientation:
    PAGE_UP = 0
    PAGE_RIGHT = 1
    PAGE_DOWN = 2
    PAGE_LEFT = 3


class PageIteratorLevel:
    BLOCK = 0
    PARA = 1
    TEXTLINE = 2
    WORD = 3
    SYMBOL = 4


class PolyBlockType:
    UNKNOWN = 0
    FLOWING_TEXT = 1
    HEADING_TEXT = 2
    PULLOUT_TEXT = 3
    TABLE = 4
    VERTICAL_TEXT = 5
    CAPTION_TEXT = 6
    FLOWING_IMAGE = 7
    HEADING_IMAGE = 8
    PULLOUT_IMAGE = 9
    HORZ_LINE = 10
    VERT_LINE = 11
    NOISE = 12
    COUNT = 13


class OSResults(ctypes.Structure):
    _fields_ = [
        ("orientations", ctypes.c_float * 4),
        ("scripts_na", ctypes.c_float * 4 * (116 + 1 + 2 + 1)),
        ("unicharset", ctypes.c_void_p),
        ("best_orientation_id", ctypes.c_int),
        ("best_script_id", ctypes.c_int),
        ("best_sconfidence", ctypes.c_float),
        ("best_oconfidence", ctypes.c_float),
        ("padding", ctypes.c_char * 512),
    ]


if g_libtesseract:
    g_libtesseract.TessVersion.argtypes = []
    g_libtesseract.TessVersion.restype = ctypes.c_char_p
    g_libtesseract.TessBaseAPICreate.argtypes = []
    g_libtesseract.TessBaseAPICreate.restype = ctypes.c_void_p
    g_libtesseract.TessBaseAPIDelete.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessBaseAPIDelete.restype = None
    g_libtesseract.TessBaseAPIGetDatapath.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessBaseAPIGetDatapath.restype = ctypes.POINTER(ctypes.c_char)
    g_libtesseract.TessBaseAPIInit1.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_char_p),
        ctypes.c_int,
    ]
    g_libtesseract.TessBaseAPIInit1.restype = ctypes.c_int
    g_libtesseract.TessBaseAPIInit3.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    g_libtesseract.TessBaseAPIInit3.restype = ctypes.c_int
    g_libtesseract.TessBaseAPISetSourceResolution.argtypes = [ctypes.c_void_p, ctypes.c_int]
    g_libtesseract.TessBaseAPISetSourceResolution.restype = None
    g_libtesseract.TessBaseAPISetVariable.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    g_libtesseract.TessBaseAPISetVariable.restype = ctypes.c_bool
    g_libtesseract.TessBaseAPIGetAvailableLanguagesAsVector.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessBaseAPIGetAvailableLanguagesAsVector.restype = ctypes.POINTER(ctypes.c_char_p)
    g_libtesseract.TessBaseAPISetPageSegMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    g_libtesseract.TessBaseAPISetPageSegMode.restype = None
    g_libtesseract.TessBaseAPIInitForAnalysePage.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessBaseAPIInitForAnalysePage.restype = None
    g_libtesseract.TessBaseAPISetImage.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_char),
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    g_libtesseract.TessBaseAPISetImage.restype = None
    g_libtesseract.TessResultRendererAddImage.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g_libtesseract.TessResultRendererAddImage.restype = ctypes.c_bool
    g_libtesseract.TessBaseAPISetInputName.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    g_libtesseract.TessBaseAPISetInputName.restype = None
    g_libtesseract.TessResultRendererBeginDocument.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    g_libtesseract.TessResultRendererBeginDocument.restype = ctypes.c_bool
    g_libtesseract.TessResultRendererEndDocument.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessResultRendererEndDocument.restype = ctypes.c_bool
    g_libtesseract.TessPDFRendererCreate.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_bool]
    g_libtesseract.TessPDFRendererCreate.restype = ctypes.c_void_p
    g_libtesseract.TessBaseAPIRecognize.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g_libtesseract.TessBaseAPIRecognize.restype = ctypes.c_int
    g_libtesseract.TessBaseAPIGetIterator.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessBaseAPIGetIterator.restype = ctypes.c_void_p
    g_libtesseract.TessBaseAPIAnalyseLayout.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessBaseAPIAnalyseLayout.restype = ctypes.c_void_p
    g_libtesseract.TessBaseAPIGetUTF8Text.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessBaseAPIGetUTF8Text.restype = ctypes.c_void_p
    g_libtesseract.TessPageIteratorDelete.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessPageIteratorDelete.restype = None
    g_libtesseract.TessPageIteratorOrientation.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_float),
    ]
    g_libtesseract.TessPageIteratorOrientation.restype = None
    g_libtesseract.TessPageIteratorNext.argtypes = [ctypes.c_void_p, ctypes.c_int]
    g_libtesseract.TessPageIteratorNext.restype = ctypes.c_bool
    g_libtesseract.TessPageIteratorIsAtBeginningOf.argtypes = [ctypes.c_void_p, ctypes.c_int]
    g_libtesseract.TessPageIteratorIsAtBeginningOf.restype = ctypes.c_bool
    g_libtesseract.TessPageIteratorIsAtFinalElement.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    g_libtesseract.TessPageIteratorIsAtFinalElement.restype = ctypes.c_bool
    g_libtesseract.TessPageIteratorBlockType.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessPageIteratorBlockType.restype = ctypes.c_int
    g_libtesseract.TessPageIteratorBoundingBox.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
    ]
    g_libtesseract.TessPageIteratorBoundingBox.restype = ctypes.c_bool
    g_libtesseract.TessResultIteratorGetPageIterator.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessResultIteratorGetPageIterator.restype = ctypes.c_void_p
    g_libtesseract.TessResultIteratorGetUTF8Text.argtypes = [ctypes.c_void_p, ctypes.c_int]
    g_libtesseract.TessResultIteratorGetUTF8Text.restype = ctypes.c_void_p
    g_libtesseract.TessResultIteratorConfidence.argtypes = [ctypes.c_void_p, ctypes.c_int]
    g_libtesseract.TessResultIteratorConfidence.restype = ctypes.c_float
    g_libtesseract.TessDeleteText.argtypes = [ctypes.c_void_p]
    g_libtesseract.TessDeleteText.restype = None
    if hasattr(g_libtesseract, "TessBaseAPIDetectOrientationScript"):
        g_libtesseract.TessBaseAPIDetectOrientationScript.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_char_p),
            ctypes.POINTER(ctypes.c_float),
        ]
        g_libtesseract.TessBaseAPIDetectOrientationScript.restype = ctypes.c_bool
    else:
        g_libtesseract.TessBaseAPIDetectOS.argtypes = [ctypes.c_void_p, ctypes.POINTER(OSResults)]
        g_libtesseract.TessBaseAPIDetectOS.restype = ctypes.c_bool


def raw_init(lang: str | None = None):

    assert g_libtesseract
    if raw_get_version() == "4.0.0":
        locale.setlocale(locale.LC_ALL, "C")
    handle = g_libtesseract.TessBaseAPICreate()
    try:
        lang_bytes = lang.encode("utf-8") if lang else None
        prefix = os.fsencode(TESSDATA_PREFIX) if TESSDATA_PREFIX else None
        g_libtesseract.TessBaseAPIInit3(ctypes.c_void_p(handle), ctypes.c_char_p(prefix), ctypes.c_char_p(lang_bytes))
        g_libtesseract.TessBaseAPISetVariable(ctypes.c_void_p(handle), b"tessedit_zero_rejection", b"F")
    except Exception:
        g_libtesseract.TessBaseAPIDelete(ctypes.c_void_p(handle))
        raise
    return handle


def raw_cleanup(handle: Any) -> None:
    assert g_libtesseract is not None
    g_libtesseract.TessBaseAPIDelete(ctypes.c_void_p(handle))


def raw_is_available() -> bool:
    """Return whether raw is available."""
    return g_libtesseract is not None


def raw_get_version() -> str:
    assert g_libtesseract is not None
    return g_libtesseract.TessVersion().decode("utf-8")


def raw_get_available_languages(handle: Any):
    assert g_libtesseract is not None
    langs = []
    c_langs = g_libtesseract.TessBaseAPIGetAvailableLanguagesAsVector(ctypes.c_void_p(handle))
    i = 0
    while c_langs[i]:
        langs.append(c_langs[i].decode("utf-8"))
        i += 1
    return langs


def raw_set_is_numeric(handle: Any, mode: bool) -> None:
    assert g_libtesseract is not None
    wl = b"0123456789." if mode else b""
    g_libtesseract.TessBaseAPISetVariable(ctypes.c_void_p(handle), b"tessedit_char_whitelist", wl)


def raw_set_debug_file(handle: Any, filename: str | bytes) -> None:
    assert g_libtesseract is not None
    filename_bytes = filename if isinstance(filename, bytes) else filename.encode("utf-8")
    g_libtesseract.TessBaseAPISetVariable(ctypes.c_void_p(handle), b"debug_file", filename_bytes)


def raw_set_page_seg_mode(handle: Any, mode: int) -> None:
    assert g_libtesseract is not None
    g_libtesseract.TessBaseAPISetPageSegMode(ctypes.c_void_p(handle), ctypes.c_int(mode))


def raw_init_for_analyse_page(handle: Any) -> None:
    assert g_libtesseract is not None
    g_libtesseract.TessBaseAPIInitForAnalysePage(ctypes.c_void_p(handle))


def raw_set_image(handle: Any, image: Any) -> None:
    assert g_libtesseract is not None
    image = image.convert("RGB")
    image.load()
    imgdata = image.tobytes("raw", "RGB")
    g_libtesseract.TessBaseAPISetImage(
        ctypes.c_void_p(handle),
        imgdata,
        ctypes.c_int(image.width),
        ctypes.c_int(image.height),
        ctypes.c_int(3),
        ctypes.c_int(image.width * 3),
    )
    dpi = image.info.get("dpi", [DPI_DEFAULT])[0]
    g_libtesseract.TessBaseAPISetSourceResolution(ctypes.c_void_p(handle), dpi)


def raw_recognize(handle: Any):
    assert g_libtesseract is not None
    return g_libtesseract.TessBaseAPIRecognize(ctypes.c_void_p(handle), ctypes.c_void_p(None))


def raw_analyse_layout(handle: Any):
    assert g_libtesseract is not None
    return g_libtesseract.TessBaseAPIAnalyseLayout(ctypes.c_void_p(handle))


def raw_get_utf8_text(handle: Any) -> str:
    assert g_libtesseract is not None
    ptr = g_libtesseract.TessBaseAPIGetUTF8Text(ctypes.c_void_p(handle))
    raw_val = ctypes.cast(ptr, ctypes.c_char_p).value
    val = raw_val.decode("utf-8") if raw_val is not None else ""
    g_libtesseract.TessDeleteText(ptr)
    return val


def raw_page_iterator_delete(iterator: Any):
    assert g_libtesseract is not None
    return g_libtesseract.TessPageIteratorDelete(ctypes.c_void_p(iterator))


def raw_page_iterator_next(iterator: Any, level: int):
    assert g_libtesseract is not None
    return g_libtesseract.TessPageIteratorNext(ctypes.c_void_p(iterator), level)


def raw_page_iterator_is_at_beginning_of(iterator: Any, level: int):
    assert g_libtesseract is not None
    return g_libtesseract.TessPageIteratorIsAtBeginningOf(ctypes.c_void_p(iterator), level)


def raw_page_iterator_is_at_final_element(iterator: Any, level: int, element: Any):
    assert g_libtesseract is not None
    return g_libtesseract.TessPageIteratorIsAtFinalElement(ctypes.c_void_p(iterator), level, element)


def raw_page_iterator_block_type(iterator: Any):
    assert g_libtesseract is not None
    return g_libtesseract.TessPageIteratorBlockType(ctypes.c_void_p(iterator))


def raw_page_iterator_bounding_box(iterator: Any, level: int) -> tuple:
    assert g_libtesseract is not None
    left = ctypes.c_int(0)
    top = ctypes.c_int(0)
    right = ctypes.c_int(0)
    bottom = ctypes.c_int(0)
    r = g_libtesseract.TessPageIteratorBoundingBox(
        ctypes.c_void_p(iterator),
        level,
        ctypes.pointer(left),
        ctypes.pointer(top),
        ctypes.pointer(right),
        ctypes.pointer(bottom),
    )
    if not r:
        return (False, (0, 0, 0, 0))
    return (True, (left.value, top.value, right.value, bottom.value))


def raw_page_iterator_orientation(iterator: Any) -> dict:
    assert g_libtesseract is not None
    orientation = ctypes.c_int(0)
    writing_direction = ctypes.c_int(0)
    textline_order = ctypes.c_int(0)
    deskew_angle = ctypes.c_float(0.0)
    g_libtesseract.TessPageIteratorOrientation(
        ctypes.c_void_p(iterator),
        ctypes.pointer(orientation),
        ctypes.pointer(writing_direction),
        ctypes.pointer(textline_order),
        ctypes.pointer(deskew_angle),
    )
    return {
        "orientation": orientation.value,
        "writing_direction": writing_direction.value,
        "textline_order": textline_order.value,
        "deskew_angle": deskew_angle.value,
    }


def raw_get_iterator(handle: Any):
    assert g_libtesseract is not None
    return g_libtesseract.TessBaseAPIGetIterator(ctypes.c_void_p(handle))


def raw_result_iterator_get_page_iterator(res_iterator: Any):
    assert g_libtesseract is not None
    return g_libtesseract.TessResultIteratorGetPageIterator(ctypes.c_void_p(res_iterator))


def raw_result_iterator_get_utf8_text(iterator: Any, level: int) -> str | None:
    assert g_libtesseract is not None
    ptr = g_libtesseract.TessResultIteratorGetUTF8Text(ctypes.c_void_p(iterator), level)
    if ptr is None:
        return None
    raw_val = ctypes.cast(ptr, ctypes.c_char_p).value
    val = raw_val.decode("utf-8") if raw_val is not None else ""
    g_libtesseract.TessDeleteText(ptr)
    return val


def raw_result_iterator_get_confidence(iterator: Any, level: int):
    assert g_libtesseract is not None
    ptr = g_libtesseract.TessResultIteratorConfidence(ctypes.c_void_p(iterator), level)
    if ptr is None:
        return None
    return ctypes.c_float(ptr).value


def raw_detect_os(handle: Any) -> dict:
    assert g_libtesseract is not None
    if hasattr(g_libtesseract, "TessBaseAPIDetectOrientationScript"):
        orientation_deg = ctypes.c_int(0)
        orientation_confidence = ctypes.c_float(0.0)
        r = g_libtesseract.TessBaseAPIDetectOrientationScript(
            ctypes.c_void_p(handle), ctypes.byref(orientation_deg), ctypes.byref(orientation_confidence), None, None
        )
        if not r:
            msg = "detect_orientation failed"
            raise TesseractError(msg, "TessBaseAPIDetectOrientationScript() failed")
        return {"orientation": round(orientation_deg.value / 90), "confidence": orientation_confidence.value}
    else:
        results = OSResults()
        r = g_libtesseract.TessBaseAPIDetectOS(ctypes.c_void_p(handle), ctypes.pointer(results))
        if not r:
            msg = "detect_orientation failed"
            raise TesseractError(msg, "TessBaseAPIDetectOS() failed")
        return {"orientation": results.best_orientation_id, "confidence": results.best_oconfidence}


def raw_set_input_name(handle: Any, input_file: str | Path) -> None:
    assert g_libtesseract is not None
    g_libtesseract.TessBaseAPISetInputName(ctypes.c_void_p(handle), os.fsencode(input_file))


def raw_init_pdf_renderer(handle: Any, output_file: str | Path, textonly: Any):
    assert g_libtesseract is not None
    tessdata_dir = g_libtesseract.TessBaseAPIGetDatapath(handle)
    return g_libtesseract.TessPDFRendererCreate(os.fsencode(output_file), tessdata_dir, ctypes.c_bool(textonly))


def raw_begin_document(renderer: Any, doc_name: str) -> None:
    assert g_libtesseract is not None
    g_libtesseract.TessResultRendererBeginDocument(ctypes.c_void_p(renderer), doc_name.encode())


def raw_add_renderer_image(handle: Any, renderer: Any) -> None:
    assert g_libtesseract is not None
    g_libtesseract.TessResultRendererAddImage(ctypes.c_void_p(renderer), ctypes.c_void_p(handle))


def raw_end_document(renderer: Any) -> None:
    assert g_libtesseract is not None
    g_libtesseract.TessResultRendererEndDocument(ctypes.c_void_p(renderer))


def libtess_can_detect_orientation() -> bool:
    """Return whether libtess can detect orientation."""
    return "osd" in libtess_get_available_languages()


def libtess_detect_orientation(image: Any, lang: str | None = None) -> dict:
    handle = raw_init(lang="osd")
    try:
        raw_set_page_seg_mode(handle, PageSegMode.OSD_ONLY)
        raw_set_image(handle, image)
        os_result = raw_detect_os(handle)
        if os_result["confidence"] <= 0:
            msg = "no script"
            raise TesseractError(msg, "no script detected")
        orientation = {
            Orientation.PAGE_UP: 0,
            Orientation.PAGE_RIGHT: 90,
            Orientation.PAGE_DOWN: 180,
            Orientation.PAGE_LEFT: 270,
        }[os_result["orientation"]]
        return {"angle": orientation, "confidence": os_result["confidence"]}
    finally:
        raw_cleanup(handle)


def libtess_get_name() -> str:
    return "Tesseract (C-API)"


def libtess_get_available_builders() -> list:
    return [TextBuilder, WordBoxBuilder, DigitBuilder, LineBoxBuilder, DigitLineBoxBuilder]


def _tess_box_to_pyocr_box(box: Sequence[Any]) -> tuple:
    return ((box[0], box[1]), (box[2], box[3]))


def libtess_image_to_string(image: Any, lang: str | None = None, builder: BaseBuilder | None = None) -> Any:
    if builder is None:
        builder = TextBuilder()
    handle = raw_init(lang=lang)
    lvl_line = PageIteratorLevel.TEXTLINE
    lvl_word = PageIteratorLevel.WORD
    try:
        clang = lang or "eng"
        for lang_item in clang.split("+"):
            if lang_item not in raw_get_available_languages(handle):
                msg = "no lang"
                raise TesseractError(msg, f"language {lang_item} is not available")
        raw_set_page_seg_mode(handle, builder.tesseract_layout)
        raw_set_debug_file(handle, os.devnull)
        raw_set_image(handle, image)
        if "digits" in builder.tesseract_configs:
            raw_set_is_numeric(handle, True)
        raw_recognize(handle)
        res_iterator = raw_get_iterator(handle)
        if res_iterator is None:
            msg = "no script"
            raise TesseractError(msg, "no script detected")
        page_iterator = raw_result_iterator_get_page_iterator(res_iterator)
        while True:
            if raw_page_iterator_is_at_beginning_of(page_iterator, lvl_line):
                r, box = raw_page_iterator_bounding_box(page_iterator, lvl_line)
                assert r
                builder.start_line(_tess_box_to_pyocr_box(box))
            last_word_in_line = raw_page_iterator_is_at_final_element(page_iterator, lvl_line, lvl_word)
            word = raw_result_iterator_get_utf8_text(res_iterator, lvl_word)
            confidence = raw_result_iterator_get_confidence(res_iterator, lvl_word)
            if word is not None and confidence is not None and word != "":
                r, box = raw_page_iterator_bounding_box(page_iterator, lvl_word)
                assert r
                builder.add_word(word, _tess_box_to_pyocr_box(box), confidence)
                if last_word_in_line:
                    builder.end_line()
            if not raw_page_iterator_next(page_iterator, lvl_word):
                break
    finally:
        raw_cleanup(handle)
    return builder.get_output()


def libtess_image_to_pdf(
    image: Any, output_file: Path, lang: str | None = None, input_file: str = "stdin", textonly: bool = False
) -> None:
    LibtesseractPdfBuilder().set_lang(lang).set_output_file(output_file).set_text_only(textonly).add_image(
        image
    ).build()


class LibtesseractPdfBuilder:
    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        self.images = []
        self.output_file = None
        self.lang = None
        self.text_only = False

    def set_lang(self, lang: str | None):
        "Set lang."
        self.lang = lang
        return self

    def set_output_file(self, output_file: str | Path):
        "Set output file."
        self.output_file = output_file
        return self

    def set_text_only(self, text_only: Any):
        "Set text only."
        self.text_only = text_only
        return self

    def add_image(self, img: Any):
        "Add image."
        self.images.append(img)
        return self

    def __validate(self) -> None:
        if len(self.images) < 1:
            msg = "At least one image is required to build the pdf!"
            raise ValueError(msg)
        if self.output_file is None:
            msg = "An output-file is required to build the pdf!"
            raise ValueError(msg)

    def build(self) -> None:
        self.__validate()
        assert self.output_file is not None
        handle = raw_init(lang=self.lang)
        renderer = None
        try:
            raw_set_page_seg_mode(handle, PageSegMode.AUTO_OSD)
            renderer = raw_init_pdf_renderer(handle, self.output_file, self.text_only)
            assert renderer
            raw_begin_document(renderer, "")
            for image in self.images:
                raw_set_image(handle, image)
                raw_recognize(handle)
                raw_add_renderer_image(handle, renderer)
            raw_end_document(renderer)
        finally:
            raw_cleanup(handle)
            if renderer:
                raw_cleanup(renderer)


def libtess_is_available() -> bool:
    """Return whether libtess is available."""
    if not raw_is_available():
        return False
    version = libtess_get_version()
    if version[0] < 3 or (version[0] == 3 and version[1] < 4):
        logger.warning("Unsupported version [{}]".format(".".join([str(r) for r in version])))
        return False
    return True


def libtess_get_available_languages():
    handle = raw_init()
    try:
        return raw_get_available_languages(handle)
    finally:
        raw_cleanup(handle)


def libtess_get_version() -> tuple:
    version = raw_get_version()
    version = version.split(" ", 1)[0]
    index = version.find("dev")
    if index != -1:
        version = version[:index]
    version = version.split(".")
    major = digits_only(version[0])
    minor = digits_only(version[1])
    upd = 0
    if len(version) >= 3:
        upd = digits_only(version[2])
    return (major, minor, upd)


CUNEIFORM_CMD: str = "cuneiform"
LANGUAGES_LINE_PREFIX: str = "Supported languages: "
LANGUAGES_SPLIT_RE = re.compile("[^a-z]")
VERSION_LINE_RE = re.compile(r"Cuneiform for \w+ (\d+).(\d+).(\d+)")


def cun_can_detect_orientation() -> bool:
    """Return whether cun can detect orientation."""
    return False


def cun_get_name() -> str:
    return "Cuneiform (sh)"


def cun_get_available_builders() -> list:
    return [TextBuilder, WordBoxBuilder, LineBoxBuilder]


def _cun_temp_file(suffix: str):

    import tempfile

    return tempfile.NamedTemporaryFile(prefix="cuneiform_", suffix=suffix)


def cun_image_to_string(image: Any, lang: str | None = None, builder: BaseBuilder | None = None) -> Any:

    import subprocess

    if builder is None:
        builder = TextBuilder()
    if "digits" in builder.tesseract_configs:
        msg = "Numerical only : This option is not available with Cuneiform"
        raise NotImplementedError(msg)
    with _cun_temp_file(builder.file_extensions[0]) as output_file:
        cmd = [CUNEIFORM_CMD]
        if lang is not None:
            cmd += ["-l", lang]
        cmd += builder.cuneiform_args
        cmd += ["-o", output_file.name]
        cmd += ["-"]
        if image.mode != "RGB":
            image = image.convert("RGB")
        img_data = BytesIO()
        image.save(img_data, format="BMP")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert proc.stdin is not None
        assert proc.stdout is not None
        proc.stdin.write(img_data.getvalue())
        proc.stdin.close()
        output = proc.stdout.read().decode("utf-8")
        retcode = proc.wait()
        if retcode:
            raise CuneiformError(retcode, output)
        with open(output_file.name, encoding="utf-8", errors="replace") as file_desc:
            return builder.read_file(file_desc)


def cun_is_available() -> bool:
    """Return whether cun is available."""

    return shutil.which(CUNEIFORM_CMD) is not None


def cun_get_available_languages():

    import subprocess

    proc = subprocess.Popen([CUNEIFORM_CMD, "-l"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdout is not None
    output = proc.stdout.read().decode("utf-8")
    proc.wait()
    languages = []
    for line in output.split("\n"):
        if not line.startswith(LANGUAGES_LINE_PREFIX):
            continue
        line = line[len(LANGUAGES_LINE_PREFIX) :]
        for language in LANGUAGES_SPLIT_RE.split(line):
            if language == "":
                continue
            languages.append(language)
    return languages


def cun_get_version() -> tuple[int, int, int] | None:

    import subprocess

    proc = subprocess.Popen([CUNEIFORM_CMD], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdout is not None
    output = proc.stdout.read().decode("utf-8")
    proc.wait()
    for line in output.split("\n"):
        m = VERSION_LINE_RE.match(line)
        if m is not None:
            g = m.groups()
            return (int(g[0]), int(g[1]), int(g[2]))
    return None


tesseract_ns = SimpleNamespace(
    can_detect_orientation=tess_can_detect_orientation,
    detect_orientation=tess_detect_orientation,
    get_available_builders=tess_get_available_builders,
    get_available_languages=tess_get_available_languages,
    get_name=tess_get_name,
    get_version=tess_get_version,
    image_to_string=tess_image_to_string,
    is_available=tess_is_available,
    TesseractError=TesseractError,
)
libtesseract_ns = SimpleNamespace(
    can_detect_orientation=libtess_can_detect_orientation,
    detect_orientation=libtess_detect_orientation,
    get_available_builders=libtess_get_available_builders,
    get_available_languages=libtess_get_available_languages,
    get_name=libtess_get_name,
    get_version=libtess_get_version,
    image_to_string=libtess_image_to_string,
    image_to_pdf=libtess_image_to_pdf,
    is_available=libtess_is_available,
    TesseractError=TesseractError,
)
cuneiform_ns = SimpleNamespace(
    can_detect_orientation=cun_can_detect_orientation,
    get_available_builders=cun_get_available_builders,
    get_available_languages=cun_get_available_languages,
    get_name=cun_get_name,
    get_version=cun_get_version,
    image_to_string=cun_image_to_string,
    is_available=cun_is_available,
    CuneiformError=CuneiformError,
)
TOOLS: list[Any] = [tesseract_ns, libtesseract_ns, cuneiform_ns]


def get_available_tools() -> list:
    "Return available tools."
    return [tool for tool in TOOLS if tool.is_available()]


_BUILDERS: dict[str, Any] = {
    "text": TextBuilder,
    "digit": DigitBuilder,
    "word": WordBoxBuilder,
    "line": LineBoxBuilder,
    "digit_line": DigitLineBoxBuilder,
    "char": CharBoxBuilder,
}
_TOOLS_BY_NAME: dict[str, Any] = {"tesseract": tesseract_ns, "libtesseract": libtesseract_ns, "cuneiform": cuneiform_ns}


_IMAGE_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".jpe",
    ".bmp",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
    ".pnm",
    ".ppm",
    ".pgm",
    ".pbm",
}


def _collect_images(paths: list[str]) -> list[Path]:
    "Expand input paths into a unique list of image files (directories walked recursively)."
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates: list[Path] = [
                p
                for p in sorted(_scandir_glob(path, "*", recursive=True))
                if p.is_file() and p.suffix.lower() in _IMAGE_EXTS
            ]
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = str(candidate.resolve())
            if key not in seen:
                seen.add(key)
                out.append(candidate)
    return out


def _load_image(path: str | Path) -> Any:
    from PIL import Image

    try:
        pass
    except ImportError:
        msg = "Pillow is required: pip install Pillow"
        raise SystemExit(msg)
    return Image.open(path)


def _print_result(result: Any) -> None:
    if isinstance(result, str):
        sys.stdout.write(result)
        if not result.endswith("\n"):
            sys.stdout.write("\n")
        return
    for item in result:
        sys.stdout.write(str(item) + "\n")


def _cmd_tools(args: argparse.Namespace) -> None:
    for tool in TOOLS:
        status = "available" if tool.is_available() else "unavailable"
        try:
            version = tool.get_version()
        except Exception:
            version = None
        name = tool.get_name()
        ver = ".".join(str(v) for v in version) if version else "-"
        print(f"{name}\t{status}\t{ver}")


def _cmd_langs(args: argparse.Namespace) -> None:
    tool = _TOOLS_BY_NAME[args.tool]
    if not tool.is_available():
        msg = f"tool {args.tool} is not available"
        raise SystemExit(msg)
    for lang in tool.get_available_languages():
        print(lang)


def _cmd_orientation(args: argparse.Namespace) -> None:
    tool = _TOOLS_BY_NAME[args.tool]
    if not tool.is_available():
        msg = f"tool {args.tool} is not available"
        raise SystemExit(msg)
    if not tool.can_detect_orientation():
        msg = f"tool {args.tool} cannot detect orientation"
        raise SystemExit(msg)
    images = _collect_images(args.paths or ["."])
    for index, path in enumerate(images):
        if len(images) > 1:
            if index:
                print()
            print(f"# --- {path} ---")
        image = _load_image(path)
        result = tool.detect_orientation(image, lang=args.lang)
        print(f"angle: {result['angle']}")
        print(f"confidence: {result['confidence']}")


def _cmd_ocr(args: argparse.Namespace) -> None:
    tool = _TOOLS_BY_NAME[args.tool]
    if not tool.is_available():
        msg = f"tool {args.tool} is not available"
        raise SystemExit(msg)
    builder = _BUILDERS[args.builder]()
    images = _collect_images(args.paths or ["."])
    for index, path in enumerate(images):
        if len(images) > 1:
            if index:
                print()
            print(f"# --- {path} ---")
        image = _load_image(path)
        result = tool.image_to_string(image, lang=args.lang, builder=builder)
        _print_result(result)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OCR CLI")
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version="pyocr " + __version__,
        help="show program's version number and exit",
    )
    subparsers = parser.add_subparsers(dest="command")
    sub_0 = subparsers.add_parser("tools", help="list OCR tools")
    sub_0.set_defaults(func=_cmd_tools)
    sub_1 = subparsers.add_parser("langs", help="list available languages")
    sub_1.add_argument("-t", "--tool", choices=list(_TOOLS_BY_NAME), default="tesseract")
    sub_1.set_defaults(func=_cmd_langs)
    sub_2 = subparsers.add_parser("orientation", help="detect image orientation")
    sub_2.add_argument(
        "paths", nargs="*", metavar="PATH", help="image files or directories (default: current directory, recursive)"
    )
    sub_2.add_argument("-t", "--tool", choices=list(_TOOLS_BY_NAME), default="tesseract")
    sub_2.add_argument("-l", "--lang", default=None)
    sub_2.set_defaults(func=_cmd_orientation)
    sub_3 = subparsers.add_parser("ocr", help="run OCR on image file(s)")
    sub_3.add_argument(
        "paths", nargs="*", metavar="PATH", help="image files or directories (default: current directory, recursive)"
    )
    sub_3.add_argument("-t", "--tool", choices=list(_TOOLS_BY_NAME), default="tesseract")
    sub_3.add_argument("-l", "--lang", default=None)
    sub_3.add_argument(
        "-b",
        "--builder",
        choices=list(_BUILDERS),
        default="text",
        help="output builder: text, digit, word, line, digit_line, char",
    )
    sub_3.set_defaults(func=_cmd_ocr)
    return parser


def main(argv: list[str] | None = None) -> int:
    "Run the command-line interface."
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 1
    try:
        args.func(args)
    except PyocrException as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
