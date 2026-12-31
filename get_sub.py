#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: get_sub.py -- an interactive CLI that searches Chinese
subtitle sites (zimuku, zimuzu) for a video file or directory of videos, scores and picks the
best subtitle (or lets the user choose), extracts it from zip/rar/7z archives, and saves it
next to the video with an optional Plex-style language tag.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (Termux shebang) built on requests + loguru, with lazy imports
  of guessit, BeautifulSoup (bs4), rarfile, zipfile, and tempfile.
- Flow: identify videos -> build search keywords (guessit metadata) -> scrape the configured
  downloader sites -> rank subtitle candidates -> choose (auto-guess or interactive) ->
  download -> extract from archive if needed -> write "<video name><identifier><ext>" beside
  the video (or into a specified store path).
- Interactive TTY behavior throughout: numbered menus on stdout, prompts read via input().

MODULE CONSTANTS
- __version__ = "0.0.0".
- SUB_FORMATS = [".ass", ".srt", ".ssa", ".sub", ".sup"]; ARCHIVE_TYPES = [".zip", ".rar",
  ".7z"].
- VIDEO_FORMATS = [".webm", ".mkv", ".flv", ".vob", ".ogv", ".ogg", ".drc", ".gif", ".gifv",
  ".mng", ".avi", ".mov", ".qt", ".wmv", ".yuv", ".rm", ".rmvb", ".asf", ".amv", ".mp4",
  ".m4p", ".m4v", ".mpg", ".mp2", ".mpeg", ".mpe", ".mpv", ".m2v", ".svi", ".3gp", ".3g2",
  ".mxf", ".roq", ".nsv", ".f4v", ".f4p", ".f4a", ".f4b"].
- At import: loguru logger.remove() then logger.add(sys.stderr, level from $LOGURU_LEVEL
  default "INFO", format "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> |
  <level>{message}</level>").

PUBLIC INTERFACE - CLASSES
- class ProgressBar: __init__(self, prefix_info: str, title: str = "", total: int = 0,
  count_time: int = 0); refresh(cur_len: int) prints f"{prefix_info} '{title}'...  {cur_len /
  total * 100:.2f}%" with "\r" (final update uses "\n"), shrinking the title by 4 chars
  (appending "...") while the line exceeds terminal width minus 20 (shutil.get_terminal_size);
  point_wait(end: bool = False) cycles 1-3 dots: f"{prefix_info} '{title}'{dots}".
- class P7ZIP: minimal zipfile-like wrapper shelling out to the "7z" binary.
  __init__(self, file: BytesIO) reads all bytes then calls namelist(); _parse_list_output(
  output: str) -> list[str] splits on the column-header regex r"\s+Date\s+Time\s+Attr\s+Size
  \s+Compressed\s+Name\s+", takes the last chunk, skips the first line, stops at lines
  starting "-----", splits fields on whitespace, keeps parts[-1] only when it contains a
  directory component (Path(name).name != name); namelist() -> list[str] writes the bytes to
  a temp dir as "archive.7z", runs "7z l <path>" (shell), raises ValueError(stderr) on
  nonzero status; read(name: str) -> bytes runs "7z e <archive> -o<tmpdir> <name>" and reads
  back Path(name).name from the temp dir.
- class Video: classmethod sub_exists(video_name: str, store_path: str, identifier: str)
  -> bool checks any of name+identifier+SUB_FORMATS exists in store_path; __init__(self,
  video_path: str | Path, sub_store_path: str = "", identifier: str = "") splits
  name/extension, sets path (absolute parent), sub_store_path (absolute when given else the
  video directory), has_subtitle, extracted_name = extract_name(name), info = guessit(
  extracted_name + type); delete_existed_subtitles() removes every existing
  name+identifier+SUB_FORMATS file in the store path.
- class Downloader (base): class attrs name "", choice_prefix "", header = {"User-Agent":
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_9_5) AppleWebKit 537.36 (KHTML, like Gecko)
  Chrome", "Accept-Language": "zh-CN,zh;q=0.8", "Accept": "text/html,application/xhtml+xml,
  application/xml;q=0.9,image/webp,*/*;q=0.8"}, service_short_names = {"amazon prime":
  "amzn"}; classmethod get_keywords(cls, video: Video) -> list[str] builds URL-quoted
  keywords: title; f"s{season:02d}" when season; year only for type "movie"; f"e{episode:
  02d}"; source with "-" removed; release_group; mapped short streaming-service name;
  str(screen_size); get_subtitles / download_file raise NotImplementedError.
- class ZimukuDownloader(Downloader): name "zimuku", choice_prefix "[ZIMUKU]", site_url
  "http://www.zimuku.la", search_url "http://www.zimuku.la/search?q="; get_keywords returns
  [title, f"s{season:02d}"] for episodes else the base keywords; _parse_episode_page(
  session, link, info, match_episode: bool = True) scrapes div.subs.box.clearfix -> tbody
  rows: name = extract_name(a.text, en=True), score via compute_subtitle_score (skip -1),
  language bits from td.tac.lang img src attributes ("uk" +1, "hongkong" +2, "china" +4,
  "jollyroger" +8), follows the sub page -> a#down1 href -> download page -> a[rel=nofollow]
  href (both joined against site_url) for the real archive link, stores {"link", "lan",
  "session": copy.deepcopy(session) with headers["Referer"] = link, "score"} under key
  "[ZIMUKU]" + name; _parse_shooter_episode_page(session, title, link) scrapes
  ul.subinfo -> first li: language bits 1/2/4/8 when the text contains the single CJK chars
  for english/traditional/simplified/bilingual (U+82F1 / U+7E41 / U+7B80 / U+53CC U+8BED,
  tested in that elif order), takes a#down1 href; get_subtitles(video, sub_num: int = 10)
  progressively shortens the keyword list (joined with "." from len(keywords) down to 2
  terms), follows JS redirect pages matching r"url\s*=\s*'([^']*)'\s*\+\s*url" (parts
  reversed and joined, resolved against site_url), skips pages containing the CJK "no
  matching subtitles" marker (U+641C U+7D22 U+4E0D U+5230 U+76F8 U+5173 U+5B57 U+5E55),
  scrapes div.item entries (episode season must match: season parsed from the CJK season
  wrapper regex f"{U+7B2C}(.*){U+5B63}" in the title, falling back to guessit of the
  td.first link title, both converted with num_to_cn) and div.persub entries (h1 text after
  the last "/", scored, shooter pages), raises ValueError("zimuku downloader needs
  updates") for unrecognized layouts, stops once sub_num results collected, returns an
  OrderedDict sorted by score descending truncated to sub_num.
- class ZimuzuDownloader(Downloader): name "zimuzu", choice_prefix "[ZIMUZU]", site_url
  "http://www.rrys2020.com", search_url "http://www.rrys2020.com/search?keyword={0}&
  type=subtitle"; get_subtitles(video, sub_num: int = 5) joins keywords with " ", searches,
  and when div.article-tab text does not contain the CJK pair U+5B57 U+5E55 followed by
  "(0)": for each div.search-item takes strong.list_title text as "[ZIMUZU]" + title
  (skipping entries containing U+7F8E U+5267 U+5B57 U+5E55, the US-series marker, for
  movies), link from the first a,
  language bits (U+82F1 U+6587 *1, U+7E41 U+4F53 *2, U+7B80 U+4F53 *4,
  U+4E2D U+82F1 *8), {"lan", "link", "session": None}; retries with progressively
  shorter keywords (removing the last keyword from the joined string and list) until one
  keyword remains; if the first entry has lan < 8 the dict is re-sorted by lan descending;
  download_file(file_name, sub_url, session=None) fetches the page, takes the first a in
  div.subtitle-links, builds the AJAX url "http://got002.com/api/v1/static/subtitle/
  detail?" + download_link.rsplit("?", 1)[-1] with Referer set to the download link, parses
  json ["data"]["info"]["file"] as the real link, streams it (1024-byte chunks; ProgressBar
  refresh when content-length exists, else point_wait animation), detects the datatype from
  "rar"/"zip"/"7z" in the link (then in file_name) else "Unknown", returns (datatype, data,
  "") and (None, None, "") on requests.Timeout.
- class DownloaderManager: downloaders = (ZimukuDownloader(), ZimuzuDownloader());
  downloader_names from class .name; classmethods get_downloader_by_name(name) and
  get_downloader_by_choice_prefix(choice_prefix) -> Downloader | None.
- class GetSubtitles: orchestrator (below).

PUBLIC INTERFACE - FUNCTIONS (exact signatures)
- num_to_cn(number: str) -> str: asserts a 1..99 digit string; single digits map 1..9 through
  U+4E00..U+4E5D in order; teens are U+5341 alone; other two-digit numbers are
  trans_map[tens] + U+5341 + (units digit unless 0).
- extract_name(name: str, en: bool = False) -> str: splits off the extension; finds CJK
  char positions (regex covering U+4E00-U+9FFF) and ASCII letter positions; targets
  English when en or the CJK count <= the letter count, else CJK; returns "" with no
  targets; when the other script ends before the target starts, keeps the tail (or head)
  accordingly; otherwise finds the longest contiguous target run not interrupted by the
  other script; result stripped plus the original suffix.
- _print_and_choose(items: list[str]) -> int: prints "%3s) %s" rows, prompts " choose: "
  (with a preceding blank print), retries on ValueError (" only numbers accepted") and
  out-of-range indices ("choice %d not within the range").
- choose_archive(sub_dict: dict[str, Any], sub_num: int = 5, query: bool = True)
  -> tuple[bool, Any]: without query returns the first key; otherwise the menu is
  ["Exit. Not downloading any subtitles."] plus up to sub_num entries; each entry shows
  bracketed CJK tags for the lan bitmask bits 4/2/1/8 (simplified U+3010 U+7B80 U+3011,
  traditional U+3010 U+7E41 U+3011, english U+3010 U+82F1 U+3011, bilingual U+3010 U+53CC
  U+3011; absent tags are 6 spaces) then two spaces and the key; choice 0 -> (True, []);
  else (False, key at choice - 1).
- choose_subtitle(subtitles: list[str]) -> str: menu items display each name re-decoded
  cp437 -> gbk when possible (suppressed on failure); returns the ORIGINAL subtitle string
  at the chosen index.
- compute_subtitle_score(video_detail: dict[str, Any], subname: str, match_episode: bool =
  True) -> int: guessit-based scoring (below); -1 means hard reject.
- guess_subtitle(sublist: list[str], video_detail: dict[str, Any]) -> tuple[bool, str |
  None]: filters to SUB_FORMATS entries, scores each (name first re-decoded cp437 -> gbk
  when possible), returns (True, best) only when the max score is > 0.
- get_file_list(data: bytes, datatype: str) -> dict[str, Any]: opens the bytes as .7z
  (P7ZIP, falling back to .zip on failure), .zip (zipfile, falling back to .rar on
  failure), or .rar (rarfile.RarFile); maps every SUB_FORMATS entry to its handler and
  recurses into nested ARCHIVE_TYPES entries.
- run_command(cmd: str) -> tuple[str, str, int]: subprocess.Popen(shell=True) with stdout/
  stderr PIPE, communicate, decode; returns (output, error, returncode).
- _build_parser() -> argparse.ArgumentParser; main() -> None; guard "if __name__ ==
  '__main__': raise SystemExit(main())".

SCORING RULES (compute_subtitle_score)
- Lowercase both sides; run guessit on the subtitle name. Video detail keys come from
  Video.info: title, season, episode, year, type (str() applied to each).
- type "movie": year match +1; title match +1; different non-empty subtitle title -> -1.
- Same title (episode case): season mismatch, or episode mismatch with match_episode, ->
  -1; else +1.
- Season and episode both match but subtitle title non-empty -> -1.
- Anything else -> -1.
- Language bonuses: U+7B80 U+4F53 (simplified), "chs", or ".gb." in the name -> +2;
  U+7E41 U+4F53 / "cht" / ".big5." -> no bonus; "chs.eng" or "chs&eng" -> +2; any of
  U+4E2D U+82F1, U+7B80 U+82F1, U+53CC U+8BED, or U+7B80 U+4F53 + "&" + U+82F1 U+6587
  -> +4; "ass" or
  "ssa" in the name -> +2; "srt" -> +1.

GetSubtitles ORCHESTRATOR
- __init__(self, name: str, query: bool, single: bool, more: bool, both: bool, over: bool,
  plex: bool, debug: bool, sub_num: str | None, downloader: str | None, sub_path: str):
  sub_num int(... or 5); unknown --downloader prints "\nNO SUCH DOWNLOADER:", "PLEASE CHOOSE
  FROM", the names, then sys.exit(1); sub_identifier = ".zh" with --plex else ""; store
  path has quotes stripped and must be an existing dir (invalid non-empty path prints
  "store path is invalid: <path>" and resets to ""; valid prints "subtitles will be saved
  to: <path>"); failed_list accumulates per-video failures.
- get_videos(raw_path: str) -> list[Video]: quotes stripped; a directory is os.walk'ed for
  VIDEO_FORMATS files; an absolute path is used when it is a video; anything else is
  treated as a bare filename stored in the store path (or cwd when unset).
- get_search_results(video: Video) -> dict[str, Any]: queries each configured downloader's
  get_subtitles(video, sub_num); ValueError prints "error: <e>"; requests Timeout /
  ConnectionError prints "connect timeout, search next site." (the last downloader prints
  "PLEASE CHECK YOUR NETWORK STATUS" and sys.exit(0)); stops early at sub_num results.
- process_archive(video, archive_data: bytes, datatype: str): rejects non-ARCHIVE_TYPES
  ("unsupported file type <t>"), empty listings ("no subtitle in this archive"), and failed
  auto-guess ("no guess result in auto mode"); --single switches to interactive
  choose_subtitle; --both additionally extracts the sibling subtitle with the other of
  .ass/.srt when present ("no <ext> subtitles in this archive" otherwise); deletes existing
  subtitles then writes each pick as "<video name><identifier><ext>" into the store path.
- process_subtitle(video, sub_data: bytes, datatype: str): writes the raw subtitle bytes
  directly as "<video name><identifier><datatype>".
- process_result(video, chosen_sub: str, link: str, session): resolves the downloader by
  the "[...]" choice prefix (up to and including the first "]"), downloads, dispatches to
  process_archive / process_subtitle, prints "\nExtracted: <name>" per extracted file
  (names re-decoded cp437 -> gbk when possible; a UnicodeDecodeError prints the gbk bytes),
  and with --more saves the original archive as "<chosen_sub><datatype>" in the store path
  ("save original file.").
- process_video(video): loops choose_archive until an extraction succeeds or the dict is
  exhausted / the user exits; each attempt pops the chosen entry after processing (errors
  printed as "error: <e>"); returns ("", extract_subs) or ("no search results. ", []).
- start() -> dict: prints "- Video:", "- Video Path:", "- Subtitles Store Path:" headers;
  skips videos with existing subtitles unless --over ("subtitle already exists, add '-o' to
  replace it."); catches rarfile.RarCannotExec ("Unrar not installed?"), and any Exception
  into the error plus traceback (traceback shown only with --debug); auto-mode failures get
  " failed to guess one subtitle,use '-q' to try query mode."; non-debug errors append
  "add --debug to get more info of the error"; failures accumulate into failed_list
  ({"name", "path", "error", "trace_back"}) and print as "ERROR:<e>"; prints a "FAILED
  LIST" section ("%2s. name: %s", "%3s path: %s", "%3s info: %s", optional "%3s
  TRACE_BACK: %s") and the summary f"\ntotal: {t}  success: {s}  fail: {f}\n"; returns
  {"total", "success", "fail", "fail_videos"}.

CLI SURFACE (_build_parser; description "download subtitles easily")
- Positional name: "the video's name or full path or a dir with videos".
- -p/--directory (default ""): "set specified subtitle download path".
- -q/--query (store_true): "show search results and choose one to download".
- -s/--single (store_true): "show subtitles in the compacted file and choose one to
  download".
- -o/--over (store_true): "replace the subtitle already exists".
- -m/--more (store_true): "save original download file.".
- -n/--number (default None): "set max number of subtitles to be choosen when in query
  mode".
- -b/--both (store_true): "save .srt and .ass subtitles at the same time if two types
  exist in the same archive".
- -d/--downloader (default None): "choose downloader from zimuku, zimuzu" (dynamic help
  from DownloaderManager.downloader_names).
- -D/--debug (store_true): "show more info of the error".
- -P/--plex (store_true): "add .zh to the subtitle's name for plex to recognize".
- main(): with --over prints "\nThe script will replace the old subtitles if
  exist...\n" then constructs GetSubtitles(args.name, args.query, args.single, args.more,
  args.both, args.over, args.plex, args.debug, sub_num=args.number,
  downloader=args.downloader, sub_path=args.directory) and calls start().

EDGE CASES & ERROR HANDLING
- Archive filenames are mojibake-corrected cp437 -> gbk wherever displayed or scored.
- .7z archives fall back to the zip parser when the 7z tool fails; .zip falls back to
  rarfile; nested archives inside archives are expanded recursively.
- Existing subtitles are never overwritten unless -o; deleting them first uses the
  identifier-aware names.
- Network failures move on to the next site; exhausting the last site exits 0 with the
  network message.
- Extract failures never abort the whole run: they are recorded and shown in the FAILED
  LIST with an optional traceback.
- guessit is the authority for titles/seasons/episodes/years; CJK-aware name extraction
  (extract_name) feeds it cleaned names.

NON-FUNCTIONAL
- Downloads stream in 1024-byte chunks with a terminal-width-aware progress bar; the 7z
  path shells out to the system "7z" binary via run_command (shell=True).
- Sessions are per-site requests.Session objects with browser-like headers; zimuku
  download sessions are deep-copied per candidate with a Referer header.
- Ordering: search results sorted by score (zimuku) or language bits (zimuzu); OrderedDict
  used for stable presentation.
- Portability: Termux shebang; unrar/7z external tools are optional and their absence is
  reported, not fatal to the module import."""

from __future__ import annotations
import argparse
from collections import OrderedDict
from contextlib import closing, suppress
import copy
from io import BytesIO
import json
import os
from pathlib import Path
import re
from shutil import get_terminal_size
import subprocess
import sys
from traceback import format_exc
from typing import Any

from loguru import logger
import requests


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

__version__: str = "0.0.0"
SUB_FORMATS: list[str] = [".ass", ".srt", ".ssa", ".sub", ".sup"]
ARCHIVE_TYPES: list[str] = [".zip", ".rar", ".7z"]
VIDEO_FORMATS: list[str] = [
    ".webm",
    ".mkv",
    ".flv",
    ".vob",
    ".ogv",
    ".ogg",
    ".drc",
    ".gif",
    ".gifv",
    ".mng",
    ".avi",
    ".mov",
    ".qt",
    ".wmv",
    ".yuv",
    ".rm",
    ".rmvb",
    ".asf",
    ".amv",
    ".mp4",
    ".m4p",
    ".m4v",
    ".mpg",
    ".mp2",
    ".mpeg",
    ".mpe",
    ".mpv",
    ".m2v",
    ".svi",
    ".3gp",
    ".3g2",
    ".mxf",
    ".roq",
    ".nsv",
    ".f4v",
    ".f4p",
    ".f4a",
    ".f4b",
]


class ProgressBar:
    def __init__(self, prefix_info: str, title: str = "", total: int = 0, count_time: int = 0) -> None:
        "Initialize the instance state from the supplied arguments."
        self.title: str = title
        self.total: int = total
        self.prefix_info: str = prefix_info
        self._wait_dots: int = 0

    def refresh(self, cur_len: int) -> None:
        terminal_width: int = get_terminal_size().columns
        info: str = f"{self.prefix_info} '{self.title}'...  {cur_len / self.total * 100:.2f}%"
        while len(info) > terminal_width - 20:
            self.title = self.title[0:-4] + "..."
            info = f"{self.prefix_info} '{self.title}'...  {cur_len / self.total * 100:.2f}%"
        end_str: str = "\r" if cur_len < self.total else "\n"
        print(info, end=end_str)

    def point_wait(self, end: bool = False) -> None:
        self._wait_dots = (self._wait_dots % 3) + 1
        dots = "." * self._wait_dots
        end_str = "\n" if end else "\r"
        print(f"{self.prefix_info} '{self.title}'{dots}", end=end_str)


def num_to_cn(number: str) -> str:
    assert number.isdigit()
    assert 1 <= int(number) <= 99
    trans_map: dict[str, str] = dict(zip(("123456789"), ("一二三四五六七八九")))
    if len(number) == 1:
        return trans_map[number]
    part1: str = "十" if number[0] == "1" else trans_map[number[0]] + "十"
    part2: str = trans_map[number[1]] if number[1] != "0" else ""
    return part1 + part2


def extract_name(name: str, en: bool = False) -> str:
    "Extract name."
    name, suffix = (str(Path(name).with_suffix("")), Path(name).suffix)
    c_pattern: str = "[一-鿿]"
    e_pattern: str = "[a-zA-Z]"
    c_indices: list[int] = [m.start(0) for m in re.finditer(c_pattern, name)]
    e_indices: list[int] = [m.start(0) for m in re.finditer(e_pattern, name)]
    if en or len(c_indices) <= len(e_indices):
        target, discard = e_indices, c_indices
    else:
        target, discard = c_indices, e_indices
    if len(target) == 0:
        return ""
    first_target, last_target = target[0], target[-1]
    first_discard: int = discard[0] if discard else -1
    last_discard: int = discard[-1] if discard else -1
    if last_discard < first_target:
        new_name: str = name[first_target:]
    elif last_target < first_discard:
        new_name = name[:first_discard]
    else:
        result: list[int] = [0, 1]
        start: int = -1
        end: int = 0
        while end < len(name):
            while end not in e_indices and end < len(name):
                end += 1
            if end == len(name):
                break
            start = end
            while end not in c_indices and end < len(name):
                end += 1
            if end - start > result[1] - result[0]:
                result = [start, end]
            start = end
            end += 1
        new_name = name[result[0] : result[1]]
    new_name = new_name.strip() + suffix
    return new_name


def _print_and_choose(items: list[str]) -> int:
    for i, item in enumerate(items):
        print("%3s) %s" % (i, item))
    choice: int | None = None
    while choice is None:
        try:
            print()
            raw: str = input(" choose: ")
            choice = int(raw)
            assert choice < len(items)
        except ValueError:
            print(" only numbers accepted")
            choice = None
        except AssertionError:
            print(" ", end="\r")
            print("choice %d not within the range" % choice)
            choice = None
    print()
    return choice


def choose_archive(sub_dict: dict[str, Any], sub_num: int = 5, query: bool = True) -> tuple[bool, Any]:
    "Choose archive."
    should_exit: bool = False
    if not query:
        chosen_sub: str = next(iter(sub_dict.keys()))
        return should_exit, chosen_sub
    items: list[str] = ["Exit. Not downloading any subtitles."]
    for i, key in enumerate(sub_dict.keys()):
        if i == sub_num:
            break
        lang_info: str = ""
        lang_info += "【简】" if 4 & sub_dict[key]["lan"] else "      "
        lang_info += "【繁】" if 2 & sub_dict[key]["lan"] else "      "
        lang_info += "【英】" if 1 & sub_dict[key]["lan"] else "      "
        lang_info += "【双】" if 8 & sub_dict[key]["lan"] else "      "
        sub_info: str = f"{lang_info}  {key}"
        items.append(sub_info)
    choice: int = _print_and_choose(items)
    if choice == 0:
        should_exit = True
        return should_exit, []
    return should_exit, list(sub_dict.keys())[choice - 1]


def choose_subtitle(subtitles: list[str]) -> str:
    "Choose subtitle."
    items: list[str] = []
    for subtitle in subtitles:
        with suppress(Exception):
            subtitle = subtitle.encode("cp437").decode("gbk")
        items.append(subtitle)
    choice: int = _print_and_choose(items)
    return subtitles[choice]


def compute_subtitle_score(video_detail: dict[str, Any], subname: str, match_episode: bool = True) -> int:
    "Compute subtitle score."
    from guessit import guessit

    video_name: str = video_detail["title"].lower()
    season: str = str(video_detail.get("season"))
    episode: str = str(video_detail.get("episode"))
    year: str = str(video_detail.get("year"))
    vtype: str = str(video_detail.get("type"))
    subname = subname.lower()
    score: int = 0
    sub_name_info: dict[str, Any] = guessit(subname)
    if sub_name_info.get("title"):
        sub_title: str = sub_name_info["title"].lower()
    else:
        sub_title = ""
    sub_season: str = str(sub_name_info.get("season"))
    sub_episode: str = str(sub_name_info.get("episode"))
    sub_year: str = str(sub_name_info.get("year"))
    if vtype == "movie":
        if year == sub_year:
            score += 1
        if video_name == sub_title:
            score += 1
        elif sub_title != "":
            return -1
    elif video_name == sub_title:
        if season != sub_season or (episode != sub_episode and match_episode):
            return -1
        else:
            score += 1
    elif season == sub_season and episode == sub_episode:
        if sub_title != "":
            return -1
    else:
        return -1
    if "简体" in subname or "chs" in subname or ".gb." in subname:
        score += 2
    if "繁体" in subname or "cht" in subname or ".big5." in subname:
        pass
    if "chs.eng" in subname or "chs&eng" in subname:
        score += 2
    if "中英" in subname or "简英" in subname or "双语" in subname or "简体&英文" in subname:
        score += 4
    score += ("ass" in subname or "ssa" in subname) * 2
    score += ("srt" in subname) * 1
    return score


def guess_subtitle(sublist: list[str], video_detail: dict[str, Any]) -> tuple[bool, str | None]:
    if not sublist:
        return False, None
    scores: list[int] = []
    subs: list[str] = []
    for one_sub in sublist:
        _, ftype = (str(Path(one_sub).with_suffix("")), Path(one_sub).suffix)
        if ftype not in SUB_FORMATS:
            continue
        subs.append(one_sub)
        subname: str = (Path(one_sub).parent, Path(one_sub).name)[-1]
        with suppress(Exception):
            subname = subname.encode("cp437").decode("gbk")
        score: int = compute_subtitle_score(video_detail, subname)
        scores.append(score)
    max_score: int = max(scores)
    max_pos: int = scores.index(max_score)
    return max_score > 0, subs[max_pos]


def get_file_list(data: bytes, datatype: str) -> dict[str, Any]:
    "Return file list."
    import zipfile

    import rarfile

    sub_buff: BytesIO = BytesIO(data)
    file_handler: Any
    if datatype == ".7z":
        try:
            sub_buff.seek(0)
            file_handler = P7ZIP(sub_buff)
        except Exception:
            datatype = ".zip"
    if datatype == ".zip":
        try:
            sub_buff.seek(0)
            file_handler = zipfile.ZipFile(sub_buff, mode="r")
        except Exception:
            datatype = ".rar"
    if datatype == ".rar":
        sub_buff.seek(0)
        file_handler = rarfile.RarFile(sub_buff, mode="r")
    sub_lists_dict: dict[str, Any] = {}
    for one_file in file_handler.namelist():
        if (str(Path(one_file).with_suffix("")), Path(one_file).suffix)[-1] in SUB_FORMATS:
            sub_lists_dict[one_file] = file_handler
            continue
        if (str(Path(one_file).with_suffix("")), Path(one_file).suffix)[-1] in ARCHIVE_TYPES:
            data = file_handler.read(one_file)
            datatype = (str(Path(one_file).with_suffix("")), Path(one_file).suffix)[-1]
            sub_lists_dict.update(get_file_list(data, datatype))
    return sub_lists_dict


def run_command(cmd: str) -> tuple[str, str, int]:
    "Run command."
    process: subprocess.Popen = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=True)
    output, error = process.communicate()
    return output.decode(), error.decode(), process.returncode


class P7ZIP:
    def __init__(self, file: BytesIO) -> None:
        "Initialize the instance state from the supplied arguments."
        self.data: bytes = file.read()
        self.namelist()

    def _parse_list_output(self, output: str) -> list[str]:
        header_pattern: str = r"\s+Date\s+Time\s+Attr\s+Size\s+Compressed\s+Name\s+"
        body: str = re.split(header_pattern, output)[-1]
        file_names: list[str] = []
        for line in body.split("\n")[1:]:
            if line.startswith("-----"):
                break
            parts: list[str] = re.split(r"\s", line.strip())
            file_name: str = parts[-1].strip()
            if Path(file_name).name == file_name:
                continue
            file_names.append(file_name)
        return file_names

    def namelist(self) -> list[str]:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path: str = str(Path(tmp_dir).joinpath("archive.7z"))
            with open(file_path, "wb") as f:
                f.write(self.data)
            cmd: str = "7z l " + file_path
            output, err, status = run_command(cmd)
            if status != 0:
                raise ValueError(err)
            file_names: list[str] = self._parse_list_output(output)
        return file_names

    def read(self, name: str) -> bytes:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path: str = str(Path(tmp_dir).joinpath("archive.7z"))
            with open(file_path, "wb") as f:
                f.write(self.data)
            cmd_lists: list[str] = ["7z", "e", file_path, "-o" + tmp_dir, name]
            cmd: str = " ".join(cmd_lists)
            _output, err, status = run_command(cmd)
            if status != 0:
                raise ValueError(err)
            sub_file_path: str = str(Path(tmp_dir).joinpath(Path(name).name))
            with open(sub_file_path, "rb") as f:
                sub_data: bytes = f.read()
        return sub_data


class Video:
    @classmethod
    def sub_exists(cls, video_name: str, store_path: str, identifier: str) -> bool:
        """Return whether sub exists."""
        sub_types: list[str] = [identifier + sub_type for sub_type in SUB_FORMATS]
        return any(Path(Path(store_path).joinpath(video_name + sub_type)).exists() for sub_type in sub_types)

    def __init__(self, video_path: str | Path, sub_store_path: str = "", identifier: str = "") -> None:
        "Initialize the instance state from the supplied arguments."
        from guessit import guessit

        self.name: str
        self.type: str
        self.name, self.type = (str(Path(Path(video_path).name).with_suffix("")), Path(Path(video_path).name).suffix)
        self.path: str = str(Path(Path(video_path).parent).absolute())
        self.sub_store_path: str = str(Path(sub_store_path).absolute()) if sub_store_path else self.path
        self.sub_identifier: str = identifier
        self.has_subtitle: bool = Video.sub_exists(self.name, self.sub_store_path, self.sub_identifier)
        self.extracted_name: str = extract_name(self.name)
        self.info: dict[str, Any] = guessit(self.extracted_name + self.type)

    def delete_existed_subtitles(self) -> None:
        "Delete existed subtitles."
        if not self.has_subtitle:
            return
        for one_sub_type in SUB_FORMATS:
            delete_name: str = self.name + self.sub_identifier + one_sub_type
            delete_file: str = str(Path(self.sub_store_path).joinpath(delete_name))
            if Path(delete_file).exists():
                os.remove(delete_file)


class Downloader:
    name: str = ""
    choice_prefix: str = ""
    header: dict[str, str] = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_9_5) AppleWebKit 537.36 (KHTML, like Gecko) Chrome",
        "Accept-Language": "zh-CN,zh;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    }
    service_short_names: dict[str, str] = {"amazon prime": "amzn"}

    @classmethod
    def get_keywords(cls, video: Video) -> list[str]:
        "Return keywords."
        from urllib.parse import quote, urljoin

        keywords: list[str] = []
        info_dict: dict[str, Any] = video.info
        title: str = info_dict["title"]
        keywords.append(title)
        if info_dict.get("season"):
            keywords.append("s{}".format(str(info_dict["season"]).zfill(2)))
        if info_dict.get("year") and info_dict.get("type") == "movie":
            keywords.append(str(info_dict["year"]))
        if info_dict.get("episode"):
            keywords.append("e{}".format(str(info_dict["episode"]).zfill(2)))
        if info_dict.get("source"):
            keywords.append(info_dict["source"].replace("-", ""))
        if info_dict.get("release_group"):
            keywords.append(info_dict["release_group"])
        if info_dict.get("streaming_service"):
            service_name: str = info_dict["streaming_service"]
            short_names: str | None = cls.service_short_names.get(service_name.lower())
            if short_names:
                keywords.append(short_names)
        if info_dict.get("screen_size"):
            keywords.append(str(info_dict["screen_size"]))
        keywords = [quote(_keyword) for _keyword in keywords]
        return keywords

    def get_subtitles(self, video: Video, sub_num: int = 5) -> dict[str, Any]:
        "Return subtitles."
        raise NotImplementedError

    def download_file(
        self, file_name: str, sub_url: str, session: requests.Session | None = None
    ) -> tuple[str | None, bytes | None, str]:
        "Download file."
        raise NotImplementedError


class ZimukuDownloader(Downloader):
    name: str = "zimuku"
    choice_prefix: str = "[ZIMUKU]"
    site_url: str = "http://www.zimuku.la"
    search_url: str = "http://www.zimuku.la/search?q="

    def get_keywords(self, video: Video) -> list[str]:
        "Return keywords."
        if video.info["type"] == "episode":
            keywords: list[str] = [video.info["title"], "s{}".format(str(video.info["season"]).zfill(2))]
            return keywords
        else:
            return super().get_keywords(video)

    def _parse_episode_page(
        self, session: requests.Session, link: str, info: dict[str, Any], match_episode: bool = True
    ) -> dict[str, Any]:

        from urllib.parse import quote, urljoin

        from bs4 import BeautifulSoup, Tag

        def _get_archive_dowload_link(sub_page_link: str) -> str:
            r = session.get(sub_page_link)
            bs_obj = BeautifulSoup(r.text, "html.parser")
            down_tag = bs_obj.find("a", {"id": "down1"})
            assert isinstance(down_tag, Tag)
            down_page_link: str = str(down_tag.attrs["href"])
            down_page_link = urljoin(ZimukuDownloader.site_url, down_page_link)
            r = session.get(down_page_link)
            bs_obj = BeautifulSoup(r.text, "html.parser")
            dl_tag = bs_obj.find("a", {"rel": "nofollow"})
            assert isinstance(dl_tag, Tag)
            download_link: str = str(dl_tag.attrs["href"])
            download_link = urljoin(ZimukuDownloader.site_url, download_link)
            return download_link

        r = session.get(link)
        bs_obj = BeautifulSoup(r.text, "html.parser")
        subs_div = bs_obj.find("div", class_="subs box clearfix")
        assert isinstance(subs_div, Tag)
        subs_body = subs_div.find("tbody")
        assert isinstance(subs_body, Tag)
        subs: dict[str, Any] = {}
        for sub in subs_body.find_all("tr"):
            a = sub.find("a")
            name: str = extract_name(a.text, en=True)
            score: int = compute_subtitle_score(info, name, match_episode=match_episode)
            if score == -1:
                continue
            type_score: int = 0
            for img in sub.find("td", class_="tac lang").find_all("img"):
                if "uk" in img.attrs["src"]:
                    type_score += 1
                elif "hongkong" in img.attrs["src"]:
                    type_score += 2
                elif "china" in img.attrs["src"]:
                    type_score += 4
                elif "jollyroger" in img.attrs["src"]:
                    type_score += 8
            sub_page_link: str = urljoin(ZimukuDownloader.site_url, a.attrs["href"])
            download_link: str = _get_archive_dowload_link(sub_page_link)
            backup_session: requests.Session = copy.deepcopy(session)
            backup_session.headers["Referer"] = link
            subs[ZimukuDownloader.choice_prefix + name] = {
                "link": download_link,
                "lan": type_score,
                "session": backup_session,
                "score": score,
            }
        return subs

    def _parse_shooter_episode_page(self, session: requests.Session, title: str, link: str) -> dict[str, Any]:
        from bs4 import BeautifulSoup, Tag

        sub: dict[str, Any] = {}
        r = session.get(link)
        bs_obj = BeautifulSoup(r.text, "html.parser")
        subinfo = bs_obj.find("ul", {"class": "subinfo"})
        assert isinstance(subinfo, Tag)
        lang_box = subinfo.find("li")
        assert isinstance(lang_box, Tag)
        type_score: int = 0
        text: str = lang_box.text
        if "英" in text:
            type_score += 1
        elif "繁" in text:
            type_score += 2
        elif "简" in text:
            type_score += 4
        elif "双语" in text:
            type_score += 8
        down1 = bs_obj.find("a", {"id": "down1"})
        assert isinstance(down1, Tag)
        download_link: str = str(down1.attrs["href"])
        backup_session: requests.Session = copy.deepcopy(session)
        backup_session.headers["Referer"] = link
        sub[ZimukuDownloader.choice_prefix + title] = {
            "lan": type_score,
            "link": download_link,
            "session": backup_session,
        }
        return sub

    def get_subtitles(self, video: Video, sub_num: int = 10) -> dict[str, Any]:
        "Return subtitles."
        from urllib.parse import quote, urljoin

        from bs4 import BeautifulSoup, Tag
        from guessit import guessit

        print("Searching ZIMUKU...", end="\r")
        keywords: list[str] = self.get_keywords(video)
        info_dict: dict[str, Any] = video.info
        s: requests.Session = requests.session()
        s.headers.update(Downloader.header)
        sub_dict: dict[str, Any] = {}
        pattern: str = r"url\s*=\s*'([^']*)'\s*\+\s*url"
        for i in range(len(keywords), 1, -1):
            keyword: str = ".".join(keywords[:i])
            r = s.get(ZimukuDownloader.search_url + keyword, timeout=10)
            html: str = r.text
            parts: list[str] = re.findall(pattern, html)
            while parts:
                parts.reverse()
                redirect_url: str = urljoin(ZimukuDownloader.site_url, "".join(parts))
                r = s.get(redirect_url, timeout=10)
                html = r.text
                parts = re.findall(pattern, html)
            if "搜索不到相关字幕" in html:
                continue
            bs_obj = BeautifulSoup(r.text, "html.parser")
            if bs_obj.find("div", {"class": "item"}):
                for item in bs_obj.find_all("div", {"class": "item"}):
                    title_a = item.find("p", class_="tt clearfix").find("a")
                    if info_dict["type"] == "episode":
                        title: str = title_a.text
                        try:
                            m_season = re.search("第(.*)季", title)
                            if m_season is None:
                                raise AttributeError
                            season_cn1: str = m_season.group(1).strip()
                        except AttributeError:
                            sample_title: str = item.find("td", class_="first").find("a").get("title")
                            sample_dict: dict[str, Any] = guessit(extract_name(sample_title, en=True))
                            season_cn1 = num_to_cn(str(sample_dict["season"]))
                        season_cn2: str = num_to_cn(str(info_dict["season"]))
                        if season_cn1 != season_cn2:
                            continue
                    episode_link: str = ZimukuDownloader.site_url + title_a.attrs["href"]
                    new_subs: dict[str, Any] = self._parse_episode_page(s, episode_link, info_dict)
                    if not new_subs:
                        new_subs = self._parse_episode_page(s, episode_link, info_dict, match_episode=False)
                    sub_dict.update(new_subs)
            elif bs_obj.find("div", {"class": "persub"}):
                for persub in bs_obj.find_all("div", {"class": "persub"}):
                    title = persub.h1.text.split("/")[-1]
                    score: int = compute_subtitle_score(info_dict, title)
                    if score == -1:
                        continue
                    link: str = ZimukuDownloader.site_url + persub.h1.a.attrs["href"]
                    sub: dict[str, Any] = self._parse_shooter_episode_page(s, title, link)
                    sub[next(iter(sub.keys()))]["score"] = score
                    sub_dict.update(sub)
            else:
                msg = "zimuku downloader needs updates"
                raise ValueError(msg)
            if len(sub_dict) >= sub_num:
                del keywords[:]
                break
        sub_dict = OrderedDict(sorted(sub_dict.items(), key=lambda e: e[1]["score"], reverse=True))
        keys: list[str] = list(sub_dict.keys())[:sub_num]
        return {key: sub_dict[key] for key in keys}

    def download_file(
        self, file_name: str, sub_url: str, session: requests.Session | None = None
    ) -> tuple[str | None, bytes | None, str]:
        "Download file."
        try:
            if not session:
                session = requests.session()
            with closing(session.get(sub_url, stream=True)) as response:
                filename: str = response.headers["Content-Disposition"]
                chunk_size: int = 1024
                content_size: int = int(response.headers["content-length"])
                bar: ProgressBar = ProgressBar("Get", file_name.strip(), content_size)
                sub_data_bytes: bytes = b""
                for data in response.iter_content(chunk_size=chunk_size):
                    sub_data_bytes += data
                    bar.refresh(len(sub_data_bytes))
        except requests.Timeout:
            return None, None, "false"
        datatype: str
        if ".rar" in filename:
            datatype = ".rar"
        elif ".zip" in filename:
            datatype = ".zip"
        elif ".7z" in filename:
            datatype = ".7z"
        else:
            datatype = "Unknown"
            for sub_type in SUB_FORMATS:
                if sub_type in filename:
                    datatype = sub_type
                    break
        return datatype, sub_data_bytes, ""


class ZimuzuDownloader(Downloader):
    name: str = "zimuzu"
    choice_prefix: str = "[ZIMUZU]"
    site_url: str = "http://www.rrys2020.com"
    search_url: str = "http://www.rrys2020.com/search?keyword={0}&type=subtitle"

    def get_subtitles(self, video: Video, sub_num: int = 5) -> dict[str, Any]:
        "Return subtitles."
        from bs4 import BeautifulSoup, Tag

        print("Searching ZIMUZU...", end="\r")
        keywords: list[str] = Downloader.get_keywords(video)
        keyword: str = " ".join(keywords)
        sub_dict: dict[str, Any] = OrderedDict()
        s: requests.Session = requests.session()
        while True:
            r = s.get(ZimuzuDownloader.search_url.format(keyword), headers=Downloader.header, timeout=10)
            bs_obj = BeautifulSoup(r.text, "html.parser")
            tab = bs_obj.find("div", {"class": "article-tab"})
            assert isinstance(tab, Tag)
            tab_text: str = tab.text
            if "字幕(0)" not in tab_text:
                for one_box in bs_obj.find_all("div", {"class": "search-item"}):
                    sub_name: str = (
                        ZimuzuDownloader.choice_prefix + one_box.find("strong", {"class": "list_title"}).text
                    )
                    if video.info["type"] == "movie" and "美剧字幕" in sub_name:
                        continue
                    a = one_box.find("a")
                    text: str = a.text
                    sub_url: str = ZimuzuDownloader.site_url + a.attrs["href"]
                    type_score: int = 0
                    type_score += ("英文" in text) * 1
                    type_score += ("繁体" in text) * 2
                    type_score += ("简体" in text) * 4
                    type_score += ("中英" in text) * 8
                    sub_dict[sub_name] = {"lan": type_score, "link": sub_url, "session": None}
                    if len(sub_dict) >= sub_num:
                        del keywords[:]
                        break
            if len(keywords) > 1:
                keyword = keyword.replace(keywords[-1], "")
                keywords.pop(-1)
                continue
            break
        if len(sub_dict.items()) > 0 and next(iter(sub_dict.items()))[1]["lan"] < 8:
            sub_dict = OrderedDict(sorted(sub_dict.items(), key=lambda e: e[1]["lan"], reverse=True))
        return sub_dict

    def download_file(
        self, file_name: str, sub_url: str, session: requests.Session | None = None
    ) -> tuple[str | None, bytes | None, str]:
        "Download file."
        from bs4 import BeautifulSoup, Tag

        s: requests.Session = requests.session()
        header: dict[str, str] = Downloader.header.copy()
        r = s.get(sub_url, headers=Downloader.header)
        bs_obj = BeautifulSoup(r.text, "html.parser")
        links_div = bs_obj.find("div", {"class": "subtitle-links"})
        assert isinstance(links_div, Tag)
        a = links_div.a
        assert isinstance(a, Tag)
        download_link: str = str(a.attrs["href"])
        header["Referer"] = download_link
        ajax_url: str = "http://got002.com/api/v1/static/subtitle/detail?"
        ajax_url += download_link.rsplit("?", maxsplit=1)[-1]
        r = s.get(ajax_url, headers=header)
        json_obj: dict[str, Any] = json.loads(r.text)
        download_link = json_obj["data"]["info"]["file"]
        try:
            with closing(requests.get(download_link, stream=True)) as response:
                chunk_size: int = 1024
                if response.headers.get("content-length"):
                    content_size: int = int(response.headers["content-length"])
                    bar: ProgressBar = ProgressBar("Get", file_name.strip(), content_size)
                    sub_data_bytes: bytes = b""
                    for data in response.iter_content(chunk_size=chunk_size):
                        sub_data_bytes += data
                        bar.refresh(len(sub_data_bytes))
                else:
                    bar = ProgressBar("Get", file_name.strip())
                    sub_data_bytes = b""
                    for data in response.iter_content(chunk_size=chunk_size):
                        sub_data_bytes += data
                        bar.point_wait()
                    bar.point_wait(end=True)
        except requests.Timeout:
            return None, None, ""
        datatype: str
        if "rar" in download_link:
            datatype = ".rar"
        elif "zip" in download_link:
            datatype = ".zip"
        elif "7z" in download_link:
            datatype = ".7z"
        elif ".rar" in file_name:
            datatype = ".rar"
        elif ".zip" in file_name:
            datatype = ".zip"
        elif ".7z" in file_name:
            datatype = ".7z"
        else:
            datatype = "Unknown"
        return datatype, sub_data_bytes, ""


class DownloaderManager:
    downloaders: tuple[Downloader, ...] = (ZimukuDownloader(), ZimuzuDownloader())
    downloader_names: list[str] = [d.__class__.name for d in downloaders]

    @classmethod
    def get_downloader_by_name(cls, name: str) -> Downloader | None:
        "Return downloader by name."
        for downloader in DownloaderManager.downloaders:
            if downloader.__class__.name == name:
                return downloader
        return None

    @classmethod
    def get_downloader_by_choice_prefix(cls, choice_prefix: str) -> Downloader | None:
        "Return downloader by choice prefix."
        for downloader in DownloaderManager.downloaders:
            if downloader.__class__.choice_prefix == choice_prefix:
                return downloader
        return None


class GetSubtitles:
    def __init__(
        self,
        name: str,
        query: bool,
        single: bool,
        more: bool,
        both: bool,
        over: bool,
        plex: bool,
        debug: bool,
        sub_num: str | None,
        downloader: str | None,
        sub_path: str,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.arg_name: str = name
        self.both: bool = both
        self.query: bool = query
        self.single: bool = single
        self.more: bool = more
        self.over: bool = over
        if not sub_num:
            self.sub_num: int = 5
        else:
            self.sub_num = int(sub_num)
        self.plex: bool = plex
        self.debug: bool = debug
        self.s_error: str = ""
        self.f_error: str = ""
        if not downloader:
            self.downloader: tuple[Downloader, ...] = DownloaderManager.downloaders
        else:
            if downloader not in DownloaderManager.downloader_names:
                print(
                    "\nNO SUCH DOWNLOADER:", "PLEASE CHOOSE FROM", ", ".join(DownloaderManager.downloader_names), "\n"
                )
                sys.exit(1)
            found: Downloader | None = DownloaderManager.get_downloader_by_name(downloader)
            assert found is not None
            self.downloader = (found,)
        self.failed_list: list[dict[str, Any]] = []
        self.sub_identifier: str = "" if not self.plex else ".zh"
        self.sub_store_path: str = sub_path.replace('"', "")
        if not Path(self.sub_store_path).is_dir():
            if self.sub_store_path:
                print("store path is invalid: " + self.sub_store_path)
            self.sub_store_path = ""
        else:
            print("subtitles will be saved to: " + self.sub_store_path)

    def get_videos(self, raw_path: str) -> list[Video]:
        "Return videos."
        raw_path = raw_path.replace('"', "")
        videos: list[Video] = []
        if Path(raw_path).is_dir():
            for root, dirs, files in os.walk(raw_path):
                for file in files:
                    v_type: str = (str(Path(file).with_suffix("")), Path(file).suffix)[-1]
                    if v_type not in VIDEO_FORMATS:
                        continue
                    video: Video = Video(
                        Path(root).joinpath(file), sub_store_path=self.sub_store_path, identifier=self.sub_identifier
                    )
                    videos.append(video)
        elif Path(raw_path).is_absolute():
            v_type = (str(Path(raw_path).with_suffix("")), Path(raw_path).suffix)[-1]
            if v_type in VIDEO_FORMATS:
                video = Video(raw_path, sub_store_path=self.sub_store_path, identifier=self.sub_identifier)
                videos.append(video)
        else:
            s_path: str = os.getcwd() if not self.sub_store_path else self.sub_store_path
            video = Video(raw_path, sub_store_path=s_path, identifier=self.sub_identifier)
            videos.append(video)
        return videos

    def get_search_results(self, video: Video) -> dict[str, Any]:
        "Return search results."
        from requests import exceptions

        results: dict[str, Any] = OrderedDict()
        for i, downloader in enumerate(self.downloader):
            try:
                result: dict[str, Any] = downloader.get_subtitles(video, sub_num=self.sub_num)
                results.update(result)
            except ValueError as e:
                print("error: " + str(e))
            except (exceptions.Timeout, exceptions.ConnectionError):
                print("connect timeout, search next site.")
                if i == (len(self.downloader) - 1):
                    print("PLEASE CHECK YOUR NETWORK STATUS")
                    sys.exit(0)
                else:
                    continue
            if len(results) >= self.sub_num:
                break
        return results

    def process_archive(self, video: Video, archive_data: bytes, datatype: str) -> tuple[str, list[list[str]]]:
        "Process archive."
        error: str = ""
        if datatype not in ARCHIVE_TYPES:
            error = "unsupported file type " + datatype
            return error, []
        sub_lists_dict: dict[str, Any] = get_file_list(archive_data, datatype)
        if len(sub_lists_dict) == 0:
            error = "no subtitle in this archive"
            return error, []
        if not self.single:
            success: bool
            sub_name: str | None
            success, sub_name = guess_subtitle(list(sub_lists_dict.keys()), video.info)
            if not success or sub_name is None:
                error = "no guess result in auto mode"
                return error, []
        else:
            sub_name = choose_subtitle(list(sub_lists_dict.keys()))
        sub_title: str
        sub_type: str
        _sub_title, sub_type = (str(Path(sub_name).with_suffix("")), Path(sub_name).suffix)
        extract_subs: list[list[str]] = [[sub_name, sub_type]]
        if self.both:
            another_sub_type: str = ".srt" if sub_type == ".ass" else ".ass"
            another_sub: str = sub_name.replace(sub_type, another_sub_type)
            another_sub = Path(another_sub).name
            for subname in list(sub_lists_dict.keys()):
                if another_sub in subname:
                    extract_subs.append([subname, another_sub_type])
                    break
            if len(extract_subs) == 1:
                print(f"no {another_sub_type} subtitles in this archive")
        video.delete_existed_subtitles()
        for one_sub, one_sub_type in extract_subs:
            sub_new_name: str = video.name + video.sub_identifier + one_sub_type
            extract_path: str = str(Path(video.sub_store_path).joinpath(sub_new_name))
            with open(extract_path, "wb") as sub:
                file_handler = sub_lists_dict[one_sub]
                sub.write(file_handler.read(one_sub))
        return error, extract_subs

    def process_subtitle(self, video: Video, sub_data: bytes, datatype: str) -> tuple[str, list[list[str]]]:
        "Process subtitle."
        video.delete_existed_subtitles()
        sub_name: str = video.name + video.sub_identifier + datatype
        extract_path: str = str(Path(video.sub_store_path).joinpath(sub_name))
        with open(extract_path, "wb") as sub:
            sub.write(sub_data)
        extract_subs: list[list[str]] = [[sub_name, datatype]]
        return "", extract_subs

    def process_result(
        self, video: Video, chosen_sub: str, link: str, session: requests.Session | None
    ) -> tuple[str, list[list[str]]]:
        "Process result."
        choice_prefix: str = chosen_sub[: chosen_sub.find("]") + 1]
        downloader: Downloader | None = DownloaderManager.get_downloader_by_choice_prefix(choice_prefix)
        assert downloader is not None
        datatype: str | None
        data: bytes | None
        error: str
        datatype, data, error = downloader.download_file(chosen_sub, link, session=session)
        if error:
            return error, []
        extract_subs: list[list[str]] = []
        if datatype in ARCHIVE_TYPES:
            assert data is not None
            error, extract_subs = self.process_archive(video, data, datatype)
        elif datatype in SUB_FORMATS:
            assert data is not None
            error, extract_subs = self.process_subtitle(video, data, datatype)
        else:
            error = "unsupported file type " + str(datatype)
        if error:
            return error, []
        for extract_sub_name, extract_sub_type in extract_subs:
            extract_sub_name = extract_sub_name.split("/")[-1]
            with suppress(Exception):
                extract_sub_name = extract_sub_name.encode("cp437").decode("gbk")
            try:
                print("\nExtracted:", extract_sub_name)
            except UnicodeDecodeError:
                print("\nExtracted:".encode("gbk"), extract_sub_name.encode("gbk"))
        if self.more and datatype in ARCHIVE_TYPES:
            archive_path: str = str(Path(video.sub_store_path).joinpath(chosen_sub + datatype))
            with open(archive_path, "wb") as f:
                assert data is not None
                f.write(data)
            print("save original file.")
        return "", extract_subs

    def process_video(self, video: Video) -> tuple[str, list[list[str]]]:
        "Process video."
        extract_subs: list[list[str]] = []
        sub_dict: dict[str, Any] = self.get_search_results(video)
        if len(sub_dict) == 0:
            error: str = "no search results. "
            return error, []
        while not extract_subs and len(sub_dict) > 0:
            should_exit: bool
            chosen_sub: str
            should_exit, chosen_sub = choose_archive(sub_dict, sub_num=self.sub_num, query=self.query)
            if should_exit:
                break
            try:
                error, extract_subs = self.process_result(
                    video, chosen_sub, sub_dict[chosen_sub]["link"], sub_dict[chosen_sub]["session"]
                )
                if error:
                    print("error: " + error + "\n")
            except Exception as e:
                print("error:" + str(e))
            finally:
                sub_dict.pop(chosen_sub)
        return "", extract_subs

    def start(self) -> dict[str, Any]:
        import rarfile

        videos: list[Video] = self.get_videos(self.arg_name)
        for i, video in enumerate(videos):
            self.s_error = ""
            self.f_error = ""
            print("\n- Video:", video.name)
            print("- Video Path:", video.path)
            print("- Subtitles Store Path:", video.sub_store_path + "\n")
            if video.has_subtitle and not self.over:
                print("subtitle already exists, add '-o' to replace it.")
                continue
            try:
                extract_subs: list[list[str]] = []
                error: str = ""
                error, extract_subs = self.process_video(video)
                self.s_error = error
            except rarfile.RarCannotExec:
                self.s_error += "Unrar not installed?"
            except Exception as e:
                self.s_error += str(e) + ". "
                self.f_error += format_exc()
            if not extract_subs and not error:
                self.s_error += " failed to guess one subtitle,"
                self.s_error += "use '-q' to try query mode."
            if self.s_error and not self.debug:
                self.s_error += "add --debug to get more info of the error"
            if self.s_error:
                self.failed_list.append({
                    "name": video.name,
                    "path": video.path,
                    "error": self.s_error,
                    "trace_back": self.f_error,
                })
                print("ERROR:" + self.s_error)
            if i == len(videos) - 1:
                break
            print("\n========================================================")
        if len(self.failed_list):
            print("\n===============================", end="")
            print("FAILED LIST===============================\n")
            for i, one in enumerate(self.failed_list):
                print("%2s. name: %s" % (i + 1, one["name"]))
                print("%3s path: %s" % ("", one["path"]))
                print("%3s info: %s" % ("", one["error"]))
                if self.debug:
                    print("%3s TRACE_BACK: %s" % ("", one["trace_back"]))
        print(
            f"\ntotal: {len(videos)}  success: {len(videos) - len(self.failed_list)}  fail: {len(self.failed_list)}\n"
        )
        return {
            "total": len(videos),
            "success": len(videos) - len(self.failed_list),
            "fail": len(self.failed_list),
            "fail_videos": self.failed_list,
        }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="download subtitles easily")
    parser.add_argument("name", help="the video's name or full path or a dir with videos")
    parser.add_argument("-p", "--directory", default="", help="set specified subtitle download path")
    parser.add_argument(
        "-q", "--query", action="store_true", default=False, help="show search results and choose one to download"
    )
    parser.add_argument(
        "-s",
        "--single",
        action="store_true",
        default=False,
        help="show subtitles in the compacted file and choose one to download",
    )
    parser.add_argument("-o", "--over", action="store_true", default=False, help="replace the subtitle already exists")
    parser.add_argument("-m", "--more", action="store_true", default=False, help="save original download file.")
    parser.add_argument(
        "-n", "--number", default=None, help="set max number of subtitles to be choosen when in query mode"
    )
    parser.add_argument(
        "-b",
        "--both",
        action="store_true",
        default=False,
        help="save .srt and .ass subtitles at the same time if two types exist in the same archive",
    )
    parser.add_argument(
        "-d",
        "--downloader",
        default=None,
        help="choose downloader from " + ", ".join(DownloaderManager.downloader_names),
    )
    parser.add_argument("-D", "--debug", action="store_true", default=False, help="show more info of the error")
    parser.add_argument(
        "-P", "--plex", action="store_true", default=False, help="add .zh to the subtitle's name for plex to recognize"
    )
    return parser


def main() -> None:
    "Run the command-line interface."
    arg_parser = _build_parser()
    args = arg_parser.parse_args()
    if args.over:
        print("\nThe script will replace the old subtitles if exist...\n")
    GetSubtitles(
        args.name,
        args.query,
        args.single,
        args.more,
        args.both,
        args.over,
        args.plex,
        args.debug,
        sub_num=args.number,
        downloader=args.downloader,
        sub_path=args.directory,
    ).start()


if __name__ == "__main__":
    raise SystemExit(main())
