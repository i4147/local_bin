#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: ax.py is the "auto_extract" library (version 0.1.3), a
web-article extraction and crawling toolkit with a one-argument CLI: fetch a URL and pretty-print
an Article whose lazily computed facets include title, lead image, publish date, article text,
links, headings, code, JSON-LD and microdata; it also provides robots.txt-respecting seed
crawlers (generic Crawler, MediumCrawler, SteemitCrawler) that persist new articles as JSONL.

PURPOSE & SCOPE
- Single-file Python 3.11+ module in a Linux/Termux bin repo; first line is the Termux env-python
  shebang (hash-bang followed by /data/data/com.termux/files/usr/bin/env python); the file begins
  with "from __future__ import annotations" and has no other module docstring content.
- Module-level third-party imports: diskcache, extruct, just, justext, loguru (logger), requests,
  requests_viewer (view_html, view_tree). Imported lazily inside functions: tldextract,
  langdetect, ujson, lxml.html, metadate.parse_date, pyxdameraulevenshtein,
  urllib.parse.urljoin, tempfile, webbrowser, pprint. Stdlib: contextlib, hashlib, html,
  json as j, os, pathlib.Path, re, sys, time, typing (TYPE_CHECKING, Any), urllib.request,
  urllib.robotparser; collections.abc Callable/Iterable under TYPE_CHECKING only.
- Logging setup at import: logger.remove() then logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"),
  format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>").
- Constants: __project__ = "auto_extract"; __version__: str = "0.1.3";
  CACHE = diskcache.Cache(Path("~/.auto_extract").expanduser()) created at import time.

FUNCTIONAL REQUIREMENTS
- Text helpers: normalize(s) replaces each whitespace run with "\n" when the run contains a
  newline else " ", then strips. fscore(x, y) returns the harmonic mean of the fraction of x's
  items present in y and the fraction of y's items present in x (token/list overlap), 0 on
  ZeroDivisionError. get_text_and_tail(node) = (node.text or "") + " " + (node.tail or "").
  get_full_text(tree) = normalize of all nodes' text+tail joined by "\n".
- extract_domain(url) lazily uses tldextract; name = ".".join of non-empty (subdomain, domain,
  suffix); protocol = url.split("//", 1)[0]; returns (name, protocol + "//" + name).
- extract_links(tree, domain, only_this_domain=True): xpath "//a/@href" resolved with
  urljoin(domain, href); when restricted, keep only URLs containing the domain string.
  extract_headings(tree): first non-empty list among //h1, //h2, //h3 text_content() values.
- get_language(tree, domain=None, lang_default="en"): prefer the root "lang" attribute, then
  langdetect.detect over "//p/text()" plus "//div/text()" (fallback text_content()) with
  LangDetectException suppressed, then domain TLD mapping com->en, nl->nl, fr->fr, de->de, else
  lang_default; always returns the first two characters.
- Title extraction: generate_rule_dictionary() builds a nested rank table for tags h1..h4,
  attributes id, class and "", each with a "title" and a plain entry, filled by an increasing
  counter so lower header numbers and id/title attributes rank better; the module constant
  rule_dc holds the result. get_score_from_title_dict(node, dc) returns (best rank capped at
  100, node.text_content()) when node.tag is in dc, preferring the "title" rank when an
  attribute value contains the substring "title", else (101, ""). sorted_title_candidates(tree,
  rule_dict) keeps non-empty candidates scored != 101, sorted by score. get_title(tree, url,
  rule_dict=rule_dc) additionally collects head titles via xpaths .//title/text(),
  .//meta[contains(@name, "title")]/@content and .//meta[contains(@property, "title")]/@content
  plus a proposal from the URL's last path segment (extension stripped, "-" to spaces, words
  title-cased unless already all caps); it picks the candidate maximizing fscore of lowercased
  word lists against any meta; when the best score is < 0.3 and metas exist it falls back to
  metas[0]; the result is the part before the first "|", stripped.
- get_title_index(tree, title): the last document-order node index whose normalized text+tail
  equals the title, else the first index with fscore(title words, node words) > 0.5 among nodes
  with text under 500 characters.
- Images: general_ok_img(img_candidate, original_url, wrong_imgs) accepts img/@src, meta/@content
  or a style background-image URL matched by regex background-image:[ ]*url\((http[^)]+);
  rejects absent links, links over 1000 chars, urljoin results not starting with "http", and any
  candidate having an attribute value containing a wrong_imgs substring. dimensions_ok rejects
  height or width integer attributes under 100 (ValueError ignored). get_images(tree,
  original_url, title_index, wrong_atts=None) returns None when title_index is None; default
  wrong_atts = ["adsense", "icon", "logo", "advert", "toolbar", "footer", "layout", "banner"];
  candidates from xpaths //img[string-length(@src) > 3], //meta[contains(@property, "image")]
  and //*[contains(@style, "background-image")]; img-tag candidates must also pass
  dimensions_ok; survivors are ranked by document-order distance to title_index, resolved with
  urljoin(original_url, value) and deduplicated preserving order.
- extract_jsonld(tree): for each //script[@type="application/ld+json"]/text(), parse with ujson;
  on ValueError retry after removing lines matching ^\s*(//.*|<!--.*-->); on ValueError retry
  with the stdlib json module; on JSONDecodeError retry stdlib json over html.unescape of the
  text after a no-op single-quote replace; append every parsed value.
- get_content(response_body, title, language, url) -> (date, body): lazily uses lxml.html and
  metadate.parse_date. Language falls back to "en" unless present in lang_to_stoplist
  ({"nl": justext.get_stoplist("Dutch"), "en": justext.get_stoplist("English")}). justext picks
  paragraphs that are not boilerplate or are headings (good indices). The publish date first
  tries parse_date(url) when it is a publish date (date = md.start_date, date_text = md.text[0]);
  otherwise scans paragraphs ordered by edge_distance from the good-index range with length under
  100 using parse_date(x.text, lang=language); for non-English pages an English re-parse with a
  lower min_level wins; first publish date found stops the scan. date_text falls back to the
  sentinel "NOTGONNAMATCH". body = "\n".join of good paragraphs that are not boilerplate, whose
  index follows the first good index, and that differ from the title and date text via
  different() (simple mode: text not in (title, date_str); non-simple mode:
  damerau_levenshtein_distance(text, title) > 3 and distance(text, date_str) > 3). date may be
  None and body may be None.
- Article (lazy facets computed once and cached on the instance): title = get_title(tree, url);
  image = first of get_images(tree, url, get_title_index(tree, title)) or ""; publish_date and
  article_text unpack get_content(response_body, title, language, url); domain = first element of
  extract_domain(url); language = get_language(tree); full_text = get_full_text(tree); code =
  text_content of all //code nodes; links = extract_links(tree, domain); heading =
  extract_headings(tree); extruct = extruct.extract(response_body) cached in CACHE under key
  (response_hash, "extruct"); jsonld = extract_jsonld(tree); response_hash = md5 hexdigest of the
  body bytes; microdata = extruct.w3cmicrodata.MicrodataExtractor().extract_items(tree, url).
  __init__(response_body: bytes, response_url: str) parses the tree with lxml.html.fromstring and
  sets url = id = response_url. __repr__ returns f"Article({obj})" with obj holding title,
  domain, url and publish_date. Classmethod from_url(url, session) GETs via the session and
  builds cls(response.content, url). to_dict(keys=("title", "publish_date", "url", "id",
  "article_text", "code", "links", "image"), skip_if_empty=False) includes a key iff its value is
  truthy or skip_if_empty is True (literal source semantics: skip_if_empty=True keeps all keys).
  view() renders response_body through the module-level view_html.
- URL gating: should_be_blocked(url) is True when any fragment of block_list matches via
  re.search, or when iso2_countries_re matches (a "/" followed by an alternation of two-letter
  country codes -- the ISO 3166-1 alpha-2 set used by the source, including duplicated entries
  plus "an" and "xh" -- followed by ([/.?_-]|$)). remove_hash_after_last_dash(article_url)
  strips a trailing "-<hash>" via re.sub(r"-[a-f]*[0-9]+[a-f]+[0-9]+[a-f0-9]+$", "", url).
  file_extensions = {".jpg", ".png", ".zip", ".dmg", ".exe", ".gz"} gate link collection.
- Storage (JSONL persistence under root "~/.tradex" by default): path = root/project_name;
  index_path = path/index.jsonl; articles_path = path/articles.jsonl. __init__(project_name,
  send_initially=False, root="~/.tradex", notify=None-default-noop) disables notify when
  send_initially is False and no index file exists yet. seen lazily loads
  just.iread(index_path, no_exist=[]) into a set; articles lazily loads the articles file as a
  list; __len__ = len(seen); __repr__ = class name, path and count. add_articles(articles)
  prints "{n} new articles in {project_name}" when non-empty, then either "handling new
  articles!" plus notify(articles) or "ignoring"; then for each article appends article.id to the
  index and article.to_dict() to both the in-memory list and the articles file via just.append;
  returns len(self.articles). clear() removes the directory recursively with
  just.remove(path, allow_recursive=True), resets both caches and prints "Removed {path}".
  drop_one() pops one id from seen and filters the cached article list by .id.
- UpfrontRobotFileParser subclasses urllib.robotparser.RobotFileParser; read(as_user_agent="*")
  GETs self.url with that User-Agent and timeout 1: 401/403 set disallow_all, other 4xx set
  allow_all, otherwise parse(r.text.splitlines()); any Exception sets allow_all.
- Crawler: user_agent "Upfrontbot/1.0 (+https://www.upfront.ai/)" on a requests.Session.
  setup_seeds skips empty seeds and seeds whose netloc (url.split("/")[2], only when the URL
  has more than two slash-separated parts) contains "tumblr" or "ink.one", recording
  extract_domain results and one robots parser per seed (robots.txt via urljoin(domain,
  "robots.txt"); on read failure a fallback object whose can_fetch always returns True).
  robots_can_fetch(url) = any parser allowing; within_domain(url) requires the netloc to contain
  a seed domain name; get(url) returns response content or None on exception or status > 399
  (timeout 3); pre_process_url strips the query string when remove_query_param.
  return_seed_url_with_query_nonce(seed_url) appends ("&" if "?" present else "?") +
  "additionals_param=" + str(int(time.time())). get_links() iterates zip(seed_urls, domains),
  optionally nonces the seed, fetches it (failures print "no content in seed_url {seed_url}",
  increment seed_error and continue), parses with lxml.html, calls make_links_absolute(domain)
  and xpath url_xpath; each link is pre-processed then skipped when empty, already seen (by
  get_id(link) id), outside the domain, blocked, equal to the seed, ending in a file extension,
  disallowed by robots, matching any any_exclude_regexes, not matching all
  all_required_regexes, or (when auto_detect_fn returned a pattern) not matching it; accepted
  links are recorded as {link_id: link} and marked seen. save_articles_from_links builds
  Article.from_url(link, session) objects with id = link_id and delegates to
  storage.add_articles. start() returns that count. invalid_seeds is True when every seed failed.
- MediumCrawler(pages, name, *args, **kwargs): seeds https://medium.com/{page}/latest, project
  name f"medium_{name}", any_exclude_regexes ["/about", "/archive", "/welcome", "/tagged",
  "/trending"], all_required_regexes [re_count("/", 4, 4)]. SteemitCrawler: seeds
  https://steemit.com/{page}, name f"medium_{name}", all_required_regexes [re_count("/", 5, 5)],
  any_exclude_regexes ["#"].
- Rendering helpers: VIEW_HTML is a module-level HTML template (triple-quoted string) formatted
  with five positional values -- {0} title, {1} date, {2} image, {3} body, {4} url used twice.
  Its body: an html/body document with a div styled "margin: 24px auto 12px; max-width:
  1055px;" holding an h1 ({0}), a paragraph "Published at: {1}", a centered img src {2} with
  width "400px", a paragraph {3}, the sentence "See at" plus an anchor labelled "original URL"
  pointing at {4}, followed by an iframe src {4} styled "width: 100%; height: 600px".
  article(title, date, image, body, url) returns VIEW_HTML.format(...). The module-level
  function view_html(x) shadows the requests_viewer import: it writes x to a
  tempfile.NamedTemporaryFile(mode="w", suffix=".html", delete=False), opens
  webbrowser.open("file://" + f.name) and sleeps 1 second.
- CLI: main() takes no arguments, lazily imports pprint, and pretty-prints test_url(sys.argv[1]);
  a missing argument raises IndexError. __main__ guard: raise SystemExit(main()).

PUBLIC INTERFACE
- class lazy_property: __init__(self, func: Callable[..., Any]) -> None copies func.__doc__ and
  stores func; __get__(self, obj, cls) returns self when obj is None, otherwise computes
  self.func(obj) once, stores it in obj.__dict__ under the function name and returns it.
- Functions: fscore(x: Any, y: Any) -> float; normalize(s: str) -> str; get_text_and_tail(node:
  Any) -> str; get_full_text(tree: Any) -> str; extract_domain(url: str) -> tuple[str, str];
  extract_links(tree: Any, domain: str, only_this_domain: bool = True) -> list[str];
  extract_headings(tree: Any) -> list[str]; get_language(tree: Any, domain: str | None = None,
  lang_default: str = "en") -> str; generate_rule_dictionary() -> dict;
  get_score_from_title_dict(node: Any, dc: dict) -> tuple[int, str]; get_meta_titles(tree: Any)
  -> list[str]; sorted_title_candidates(tree: Any, rule_dict: dict) -> list[str]; get_title(
  tree: Any, url: str | None, rule_dict: dict = rule_dc) -> str; get_title_index(tree: Any,
  title: str) -> int | None; general_ok_img(img_candidate: Any, original_url: str, wrong_imgs:
  list[str]) -> bool; dimensions_ok(img_candidate: Any) -> bool; get_images(tree: Any,
  original_url: str, title_index: int | None, wrong_atts: list[str] | None = None) ->
  list[str] | None; extract_jsonld(tree: Any) -> list[Any]; edge_distance(i: int, lower: int,
  upper: int) -> int (min of distances to both bounds); different(text: str, title: str,
  date_str: str, simple: bool = True) -> bool; get_content(response_body: bytes, title: str,
  language: str, url: str) -> tuple[Any, str | None]; parse_article(response_body: bytes,
  response_url: str) -> Article (thin constructor); extract_url(url: str) -> Article (plain
  requests.get, keeps response.url); test_url(url: str) -> Article (alias of extract_url);
  re_count(char: str, min_count: int, max_count: int) -> re.Pattern (regex requiring min..max
  occurrences of char: "^" + "([^c]*c[^c]*)"{min,max} + "$"); make_regex(x: Any) -> re.Pattern
  (compile strings, pass through others); should_be_blocked(url: str) -> bool;
  remove_hash_after_last_dash(article_url: str) -> str; article(title: str, date: str, image:
  str, body: str, url: str) -> str; view_html(x: str) -> None; main() -> None.
- class Article: attributes response_body, tree, url, id; lazy properties title, image,
  _date_and_article_text, domain, language, full_text, code, links, heading, extruct, jsonld,
  response_hash, microdata; plain properties publish_date, article_text; methods __repr__,
  from_url(cls, url: str, session: requests.Session) -> Article, to_dict(keys, skip_if_empty),
  view().
- class Storage: __init__(project_name: str, send_initially: bool = False, root: str =
  "~/.tradex", notify: Callable[[list[Article]], None] | None = no-op) -> None; __len__;
  __repr__; properties path, index_path, articles_path, index_path_exists, seen, articles;
  methods add_articles(articles: list[Article]) -> int, clear(), drop_one().
- class UpfrontRobotFileParser(urllib.robotparser.RobotFileParser): read(as_user_agent: str =
  "*") -> None.
- class Crawler: __init__(seed_urls: Any, name: str, info_type: str, all_required_regexes:
  list | None = None, any_exclude_regexes: list | None = None, url_xpath: str = "//a/@href",
  remove_query_param: bool = True, get_id: Callable[[str], str] =
  remove_hash_after_last_dash, notify: two-arg no-op, add_query_param_nonce: bool = False,
  auto_detect_fn: Callable | None = None) -> None; methods setup_seeds(seed_urls: list[str]),
  get_robo_parser_domain(domain: str), robots_can_fetch(url: str) -> bool, invalid_seeds
  (property) -> bool, within_domain(url: str) -> bool, get(url: str) -> bytes | None,
  pre_process_url(url: str) -> str, view_tree(), return_seed_url_with_query_nonce(seed_url:
  str) -> str, get_links() -> dict[str, str], save_articles_from_links(links: dict[str, str])
  -> int, start() -> int. Subclasses MediumCrawler and SteemitCrawler take (pages: Any, name:
  str, *args, **kwargs).
- Constants: rule_dc; HTML_OR_JS_COMMENTLINE = re.compile(r"^\s*(//.*|<!--.*-->)");
  lang_to_stoplist; CACHE; YYYYMMDD = re.compile(r"20\d{2}\d{2}\d{2}[/_-]"); YYYY_MM_DD =
  re.compile(r"20\d{2}[/_-]\d{2}[/_-]\d{2}[/_-]"); YYYY_MM = re.compile(r"20\d{2}[/_-]*\d{2}
  [/_-]"); YYYY = re.compile(r"[/_-]20\d{2}[/_-]"); iso2_countries (source string) and
  iso2_countries_re; file_extensions; block_list; VIEW_HTML.
- block_list entries (regex fragments, re.search semantics, order preserved): "#", "/@", "/#",
  "/tag", "/api", r"\.pdf", "/job", "/faq", "/.pdf", "/home", "/feed", "/devs", "/team",
  "[?]m=", "lang=", "/page", "/sign", "/terms", "/login", "/[?]m=", "/trend", "/about",
  "/stats", "/brand", "/logout", "/author", "/tagged", "/latest", "[?]cat=", "/people",
  "/upload", "/comment", "/careers", "careers[.]", "/welcome", "/support", "/privacy",
  "/keyword", "/sitemap", "/[?]cat=", "/contact", "irc:///", "/archive", "/tutorial",
  "/follower", "/support/", "/category", "/trending", "/register", "/download", "/newsfeed",
  "/wp-login", "/password", "/community", "/following", "/categories", "/docs/following",
  "/search", "/label", "{{", "/getting-started", "/profile", "/channel/", "/video/",
  "/videos/".

ARCHITECTURE & ALGORITHMS
- Extraction is heuristic and layered: rule-ranked DOM candidates for the title, fscore token
  overlap to reconcile with metadata, document-order distance to anchor images, justext
  boilerplate removal plus metadate for the body/date. Time complexity is linear in DOM size
  per facet except title matching which is O(candidates x metas).
- All expensive Article facets use lazy_property so nothing is computed until accessed; the
  extruct facet additionally persists across processes in the diskcache CACHE keyed by the md5
  of the response body.
- Heavy or rarely used libraries are imported inside the functions that need them; requests and
  lxml.html are the workhorses for fetching and parsing.
- The crawler pipeline is: fetch seeds -> absolutize links -> filter (seen, domain, blocklist,
  robots, regex gates) -> fetch each surviving link as an Article -> persist via just JSONL
  append; ids come from get_id (hash-stripping by default) and deduplicate across runs through
  the index file.

EDGE CASES & ERROR HANDLING
- Robots parsing failures, seed fetch failures and per-link fetch failures degrade gracefully
  (allow-all parser, skipped seeds with a printed message, None content).
- Malformed JSON-LD goes through a three-stage parse fallback; unparseable scripts raise.
- robots.txt HTTP 401/403 means disallow all; other 4xx and network errors mean allow all.
- get() swallows all request exceptions and returns None for status codes above 399.
- to_dict with skip_if_empty=False (default) omits empty-valued keys; True keeps every key.
- The CLI requires sys.argv[1]; without it the process dies with IndexError.

NON-FUNCTIONAL
- Network tool: performs HTTP requests (timeouts 1 s for robots.txt, 3 s for page fetches) and
  writes to ~/.auto_extract (diskcache), ~/.tradex (storage) and a temp .html file for viewing.
- Deterministic given identical remote content; caching makes repeated extraction cheap.
- Not tied to a specific platform beyond Python 3.11+ and the Termux shebang; no Windows-specific
  code paths."""

from __future__ import annotations
import contextlib
import hashlib
import html
import json as j
import os
from pathlib import Path
import re
import sys
import time
from typing import TYPE_CHECKING, Any
import urllib.request
import urllib.robotparser

import diskcache
import extruct
import just
import justext
from loguru import logger
import requests
from requests_viewer import view_html, view_tree


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

__project__ = "auto_extract"
__version__: str = "0.1.3"


class lazy_property:
    def __init__(self, func: Callable[..., Any]) -> None:
        "Initialize the instance state from the supplied arguments."
        self.__doc__ = func.__doc__
        self.func = func

    def __get__(self, obj: Any, cls: Any) -> Any:
        if obj is None:
            return self
        value = obj.__dict__[getattr(self.func, "__name__", "")] = self.func(obj)
        return value


def fscore(x: Any, y: Any) -> float:
    try:
        z = sum([w in y for w in x]) / len(x)
        z2 = sum([w in x for w in y]) / len(y)
        return (2 * z * z2) / (z + z2)
    except ZeroDivisionError:
        return 0


def normalize(s: str) -> str:
    "Normalize input."
    return re.sub(r"\s+", lambda x: "\n" if "\n" in x.group(0) else " ", s).strip()


def get_text_and_tail(node: Any) -> str:
    "Return text and tail."
    text = node.text or ""
    tail = node.tail or ""
    return text + " " + tail


def get_full_text(tree: Any) -> str:
    "Return full text."
    return normalize("\n".join([get_text_and_tail(x) for x in tree.iter()]))


def extract_domain(url: str) -> tuple[str, str]:
    "Extract domain."

    from tldextract import tldextract

    tld = tldextract.extract(url)
    name = ".".join([x for x in (tld.subdomain, tld.domain, tld.suffix) if x])
    protocol = url.split("//", 1)[0]
    return name, protocol + "//" + name


def extract_links(tree: Any, domain: str, only_this_domain: bool = True) -> list[str]:
    "Extract links."

    from urllib.parse import urljoin

    links = tree.xpath("//a/@href")
    links = [urljoin(domain, x) for x in links]
    if only_this_domain:
        links = list({x for x in links if domain in x})
    return links


def extract_headings(tree: Any) -> list[str]:
    "Extract headings."
    for h in ["//h1", "//h2", "//h3"]:
        headings = [x.text_content() for x in tree.xpath(h)]
        if headings:
            return headings
    return []


def get_language(tree: Any, domain: str | None = None, lang_default: str = "en") -> str:
    "Return language."

    import langdetect

    lang = None
    if lang is None and "lang" in tree.attrib:
        lang = tree.attrib["lang"]
    if lang is None:
        page_txt = " ".join(tree.xpath("//p/text()")) + " ".join(tree.xpath("//div/text()"))
        if not page_txt:
            page_txt = tree.text_content()
        with contextlib.suppress(langdetect.lang_detect_exception.LangDetectException):
            lang = langdetect.detect(page_txt)
    if lang is None and domain is not None:
        dom = domain.split(".")[-1]
        if dom == "com":
            return "en"
        elif dom == "nl":
            return "nl"
        elif dom == "fr":
            return "fr"
        elif dom == "de":
            return "de"
    if lang is None:
        return lang_default
    return lang[:2]


def generate_rule_dictionary() -> dict:
    "Generate rule dictionary."
    headers = [f"h{i}" for i in range(1, 5)]
    tags: list[str] = []
    atts = ["id", "class", ""]
    res = {k: {kk: {} for kk in atts} for k in headers + tags}
    it = 0
    for h in headers:
        for k in atts:
            it += 1
            res[h][k]["title"] = it
            it += 1
            res[h][k][""] = it
            it += 1
        res[h][""]["title"] = it
        it += 1
        res[h][""][""] = it
    return res


def get_score_from_title_dict(node: Any, dc: dict) -> tuple[int, str]:
    "Return score from title dict."
    tag_found = dc.get(node.tag, "")
    if tag_found:
        maxi = 100
        for attribute in node.attrib:
            key_found = dc[node.tag].get(attribute, "")
            if key_found:
                if "title" in node.attrib[attribute]:
                    maxi = min(maxi, dc[node.tag][attribute]["title"])
                else:
                    maxi = min(maxi, dc[node.tag][attribute][""])
        return maxi, node.text_content()
    else:
        return 101, ""


def get_meta_titles(tree: Any) -> list[str]:
    "Return meta titles."
    res: list[str] = []
    head = tree.find("head")
    if head is not None:
        for xp in [
            ".//title/text()",
            './/meta[contains(@name, "title")]/@content',
            './/meta[contains(@property, "title")]/@content',
        ]:
            res.extend(head.xpath(xp))
    return res


def sorted_title_candidates(tree: Any, rule_dict: dict) -> list[str]:
    mins = []
    for node in tree.iter():
        score, ele = get_score_from_title_dict(node, rule_dict)
        stripped_ele = ele.strip()
        if stripped_ele and score != 101:
            mins.append((score, stripped_ele))
    return [x[1] for x in sorted(mins)]


rule_dc = generate_rule_dictionary()


def get_title(tree: Any, url: str | None, rule_dict: dict = rule_dc) -> str:
    "Return title."
    texts = sorted_title_candidates(tree, rule_dict)
    metas = get_meta_titles(tree)
    url = url or "./"
    proposed = url.rstrip("/").split("/")[-1].split(".")[0]
    proposed = proposed.replace("-", " ").strip()
    proposed = " ".join([x if x.upper() == x else x.title() for x in proposed.split(" ")])
    if proposed:
        metas.append(proposed)
    maxs = 0
    title = ""
    for x in texts:
        xs = x.lower().split()
        for y in metas:
            ys = y.lower().split()
            newm = fscore(xs, ys)
            if newm > maxs:
                maxs = newm
                title = x
    if maxs < 0.3 and metas:
        title = metas[0]
    return title.split("|")[0].strip()


def get_title_index(tree: Any, title: str) -> int | None:
    "Return title index."
    title_index = None
    for num, node in enumerate(tree.iter()):
        if normalize(get_text_and_tail(node)) == title:
            title_index = num
    if title_index is None:
        title_set = set(title.split())
        for num, node in enumerate(tree.iter()):
            text_content = get_text_and_tail(node)
            if text_content and len(text_content) < 500:
                text_set = set(text_content.split())
                if fscore(title_set, text_set) > 0.5:
                    title_index = num
                    break
    return title_index


def general_ok_img(img_candidate: Any, original_url: str, wrong_imgs: list[str]) -> bool:
    """Return whether general ok img."""

    from urllib.parse import urljoin

    link = None
    if img_candidate.tag == "img":
        if "src" not in img_candidate.attrib:
            return False
        link = img_candidate.attrib["src"]
    elif "content" in img_candidate.attrib:
        link = img_candidate.attrib["content"]
    elif "style" in img_candidate.attrib:
        tmp = re.findall(r"background-image:[ ]*url\((http[^)]+)", img_candidate.attrib["style"])
        if tmp:
            link = tmp[0]
    if link is None:
        return False
    if len(link) > 1000:
        return False
    if not urljoin(original_url, link).startswith("http"):
        return False
    return not any(any(w in img_candidate.attrib[a] for w in wrong_imgs) for a in img_candidate.attrib)


def dimensions_ok(img_candidate: Any) -> bool:
    """Return whether dimensions ok."""
    try:
        if "height" in img_candidate.attrib and int(img_candidate.attrib["height"]) < 100:
            return False
        if "width" in img_candidate.attrib and int(img_candidate.attrib["width"]) < 100:
            return False
    except ValueError:
        pass
    return True


def get_images(
    tree: Any, original_url: str, title_index: int | None, wrong_atts: list[str] | None = None
) -> list[str] | None:
    "Return images."

    from urllib.parse import urljoin

    if title_index is None:
        return None
    if wrong_atts is None:
        wrong_atts = ["adsense", "icon", "logo", "advert", "toolbar", "footer", "layout", "banner"]
    img_candidates = tree.xpath("//img[string-length(@src) > 3]")
    img_candidates += tree.xpath('//meta[contains(@property, "image")]')
    img_candidates += tree.xpath('//*[contains(@style, "background-image")]')
    ok_images = []
    for img_candidate in img_candidates:
        if general_ok_img(img_candidate, original_url, wrong_atts):
            if img_candidate.tag == "img":
                if dimensions_ok(img_candidate):
                    ok_images.append(img_candidate)
            else:
                ok_images.append(img_candidate)
    images_and_indices = []
    for num, node in enumerate(tree.iter()):
        if node in ok_images:
            images_and_indices.append((node, num))
    ranked_images = sorted(images_and_indices, key=lambda x: abs(x[1] - title_index))
    images: list[str] = []
    for x in ranked_images:
        val = None
        if "src" in x[0].attrib:
            val = x[0].attrib["src"]
        elif "content" in x[0].attrib:
            val = x[0].attrib["content"]
        elif "style" in x[0].attrib:
            tmp = re.findall(r"background-image:[ ]*url\((http[^)]+)", x[0].attrib["style"])
            if tmp:
                val = tmp[0]
        if val is not None:
            val = urljoin(original_url, val)
            if val not in images:
                images.append(val)
    return images


HTML_OR_JS_COMMENTLINE = re.compile(r"^\s*(//.*|<!--.*-->)")


def extract_jsonld(tree: Any) -> list[Any]:
    "Extract jsonld."

    import ujson as json

    results = []
    for script in tree.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            data = json.loads(script)
        except ValueError:
            try:
                data = json.loads(HTML_OR_JS_COMMENTLINE.sub("", script))
            except ValueError:
                try:
                    data = j.loads(script)
                except j.JSONDecodeError:
                    data = j.loads(html.unescape(script.replace("'", "'")))
        results.append(data)
    return results


lang_to_stoplist: dict[str, Any] = {"nl": justext.get_stoplist("Dutch"), "en": justext.get_stoplist("English")}


def edge_distance(i: int, lower: int, upper: int) -> int:
    return min(abs(lower - i), abs(upper - i))


def different(text: str, title: str, date_str: str, simple: bool = True) -> bool:
    """Return whether different."""
    from pyxdameraulevenshtein import damerau_levenshtein_distance

    if not simple:
        return damerau_levenshtein_distance(text, title) > 3 and damerau_levenshtein_distance(text, date_str) > 3
    text = text.strip()
    title = title.strip()
    date_str.strip()
    return text not in (title, date_str)


def get_content(response_body: bytes, title: str, language: str, url: str) -> tuple[Any, str | None]:
    "Return content."

    import lxml.html
    from metadate import parse_date

    language = language if language in lang_to_stoplist else "en"
    stoplist = lang_to_stoplist[language]
    good_inds = []
    lxml.html.fromstring(response_body)
    texts = justext.justext(response_body, stoplist)
    for line_num, x in enumerate(texts):
        x.num_ = line_num
        if not x.is_boilerplate or x.is_heading:
            good_inds.append(line_num)
    date = None
    body = None
    date_text = None
    md = parse_date(url)
    if md is not None and md.is_publish_date:
        date = md.start_date
        date_text = md.text[0]
    if good_inds:
        if date_text is None:
            lower_index, upper_index = good_inds[0], good_inds[-1]
            date_candidates = sorted(range(len(texts)), key=lambda x: edge_distance(x, lower_index, upper_index))
            date_candidates = [texts[i] for i in date_candidates]
            date_candidates = [x for x in date_candidates if len(x) < 100]
            for x in date_candidates:
                md = parse_date(x.text, lang=language)
                if md is None:
                    continue
                if md.is_publish_date:
                    if language != "en":
                        emd = parse_date(x.text)
                        if emd is not None and emd.min_level < md.min_level:
                            md = emd
                    date = md.start_date
                    date_text = x.text
                    break
        date_text = date_text or "NOTGONNAMATCH"
        texts = [texts[x] for x in good_inds]
        first_ind = min(good_inds)
        body = "\n".join([
            x.text for x in texts if not x.is_boilerplate and x.num_ > first_ind and different(x.text, title, date_text)
        ])
    return date, body


CACHE = diskcache.Cache(Path("~/.auto_extract").expanduser())


class Article:
    def __init__(self, response_body: bytes, response_url: str) -> None:
        "Initialize the instance state from the supplied arguments."

        from lxml.html import fromstring

        self.response_body = response_body
        self.tree = fromstring(response_body)
        self.url = response_url
        self.id = response_url

    @lazy_property
    def title(self) -> str:
        return get_title(self.tree, self.url)

    @lazy_property
    def image(self) -> str:
        images = get_images(self.tree, self.url, get_title_index(self.tree, self.title))
        image = images[0] if images else ""
        return image

    @lazy_property
    def _date_and_article_text(self) -> tuple[Any, str | None]:
        return get_content(self.response_body, self.title, self.language, self.url)

    @property
    def publish_date(self) -> Any:
        """Return the publish date."""
        publish_date, _ = self._date_and_article_text
        return publish_date

    @property
    def article_text(self) -> str | None:
        """Return the article text."""
        _, article_text = self._date_and_article_text
        return article_text

    @lazy_property
    def domain(self) -> str:
        full_domain, _ = extract_domain(self.url)
        return full_domain

    @lazy_property
    def language(self) -> str:
        return get_language(self.tree)

    @lazy_property
    def full_text(self) -> str:
        return get_full_text(self.tree)

    @lazy_property
    def code(self) -> list[str]:
        return [x.text_content() for x in self.tree.xpath("//code")]

    @lazy_property
    def links(self) -> list[str]:
        return extract_links(self.tree, self.domain)

    @lazy_property
    def heading(self) -> list[str]:
        return extract_headings(self.tree)

    @lazy_property
    def extruct(self) -> Any:

        key = (self.response_hash, "extruct")
        if key in CACHE:
            return CACHE[key]
        result = extruct.extract(self.response_body)
        CACHE[key] = result
        return result

    @lazy_property
    def jsonld(self) -> list[Any]:
        return extract_jsonld(self.tree)

    @lazy_property
    def response_hash(self) -> str:

        body: bytes | str = self.response_body
        raw = body if isinstance(body, bytes) else body.encode("utf-8")
        return hashlib.md5(raw).hexdigest()

    @lazy_property
    def microdata(self) -> Any:

        from extruct.w3cmicrodata import MicrodataExtractor

        me = MicrodataExtractor()
        return me.extract_items(self.tree, self.url)

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        obj = {"title": self.title, "domain": self.domain, "url": self.url, "publish_date": self.publish_date}
        return f"Article({obj})"

    @classmethod
    def from_url(cls, url: str, session: requests.Session) -> Article:
        response = session.get(url)
        return cls(response.content, url)

    def to_dict(
        self,
        keys: Iterable[str] = ("title", "publish_date", "url", "id", "article_text", "code", "links", "image"),
        skip_if_empty: bool = False,
    ) -> dict:
        """Convert to dict."""
        return {x: getattr(self, x) for x in keys if getattr(self, x) or skip_if_empty}

    def view(self) -> None:

        view_html(self.response_body)


def parse_article(response_body: bytes, response_url: str) -> Article:
    "Parse article."
    return Article(response_body, response_url)


def extract_url(url: str) -> Article:
    "Extract url."
    response = requests.get(url)
    return parse_article(response.content, response.url)


def test_url(url: str) -> Article:
    "Test url."
    return extract_url(url)


YYYYMMDD = re.compile(r"20\d{2}\d{2}\d{2}[/_-]")
YYYY_MM_DD = re.compile(r"20\d{2}[/_-]\d{2}[/_-]\d{2}[/_-]")
YYYY_MM = re.compile(r"20\d{2}[/_-]*\d{2}[/_-]")
YYYY = re.compile(r"[/_-]20\d{2}[/_-]")


def re_count(char: str, min_count: int, max_count: int) -> re.Pattern:
    min_count_s = str(min_count)
    max_count_s = str(max_count)
    r = "^" + f"([^{char}]*{char}[^{char}]*)" + "{" + min_count_s + "," + max_count_s + "}" + "$"
    return re.compile(r)


def make_regex(x: Any) -> re.Pattern:
    "Create regex."
    if isinstance(x, str):
        return re.compile(x)
    return x


block_list: list[str] = [
    "#",
    "/@",
    "/#",
    "/tag",
    "/api",
    "\\.pdf",
    "/job",
    "/faq",
    "/.pdf",
    "/home",
    "/feed",
    "/devs",
    "/team",
    "[?]m=",
    "lang=",
    "/page",
    "/sign",
    "/terms",
    "/login",
    "/[?]m=",
    "/trend",
    "/about",
    "/stats",
    "/brand",
    "/logout",
    "/author",
    "/tagged",
    "/latest",
    "[?]cat=",
    "/people",
    "/upload",
    "/comment",
    "/careers",
    "careers[.]",
    "/welcome",
    "/support",
    "/privacy",
    "/keyword",
    "/sitemap",
    "/[?]cat=",
    "/contact",
    "irc:///",
    "/archive",
    "/tutorial",
    "/follower",
    "/support/",
    "/category",
    "/trending",
    "/register",
    "/download",
    "/newsfeed",
    "/wp-login",
    "/password",
    "/community",
    "/following",
    "/categories",
    "/docs/following",
    "/search",
    "/label",
    "{{",
    "/getting-started",
    "/profile",
    "/channel/",
    "/video/",
    "/videos/",
]
iso2_countries: str = r"/(af|ax|al|dz|as|ad|ao|aq|ag|ag|ar|am|aw|au|at|az|bs|bh|bd|bb|by|be|bz|bj|bm|bt|bo|ba|bw|bv|br|vg|bn|bg|bf|bi|ko|kh|cm|ca|cv|ky|cf|td|cl|cn|hk|mo|cx|cc|cc|co|km|ck|cr|ci|hr|cu|cy|cz|dk|dj|dm|do|ec|eg|sv|gq|er|ee|et|fk|fk|fo|fj|fi|fr|gf|pf|ga|gm|ge|de|gh|gi|gr|gl|gd|gp|gu|gt|gg|gn|gw|gy|ht|hm|va|va|hn|hu|is|in|id|ir|iq|ie|im|il|it|jm|jp|je|jo|kz|ke|ki|kr|kw|kg|la|lv|lb|ls|lr|ly|li|lt|lu|mk|mg|mw|my|mv|ml|mt|mh|mq|mr|mu|yt|mx|fm|md|mc|mn|me|ms|ma|mz|mm|nr|np|nl|an|nc|nz|ni|ne|ng|nu|nf|mp|no|om|pk|pw|ps|pa|pg|py|pe|ph|pn|pl|pt|pr|qa|ro|ru|rw|bl|sh|kn|lc|mf|pm|vc|ws|sm|st|sa|sn|rs|sc|sl|sg|sk|si|sb|so|za|gs|gs|ss|es|lk|sd|sr|sj|sj|sz|se|ch|sy|tw|tj|tz|th|tl|tg|tk|to|tt|tt|tn|tr|tm|tc|tv|tw|ug|ua|ae|uy|uz|vu|ve|vn|vn|vi|wf|wf|eh|xh|ye|zm|zw|zh)([/.?_-]|$)"
iso2_countries_re = re.compile(iso2_countries)


def should_be_blocked(url: str) -> bool:
    """Return whether should be blocked."""
    for b in block_list:
        if re.search(b, url):
            return True
    return bool(iso2_countries_re.search(url))


class Storage:
    def __init__(
        self,
        project_name: str,
        send_initially: bool = False,
        root: str = "~/.tradex",
        notify: Callable[[list[Article]], None] | None = lambda articles: None,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.root = root
        self.project_name = project_name
        self._articles = None
        self._seen = None
        self.send_initially = send_initially
        self.notify: Callable[[list[Article]], None] | None = notify
        if not send_initially and not self.index_path_exists:
            self.notify = None

    def __len__(self) -> int:
        "Return the number of items represented by the object."
        return len(self.seen)

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f'{self.__class__.__name__}(path="{self.path}", num_articles={len(self)})'

    @property
    def path(self) -> Path:
        """Return the path."""
        return Path(self.root).joinpath(self.project_name)

    @property
    def index_path(self) -> Path:
        """Return the index path."""
        return Path(self.path).joinpath("index.jsonl")

    @property
    def articles_path(self) -> Path:
        """Return the articles path."""
        return Path(self.path).joinpath("articles.jsonl")

    @property
    def index_path_exists(self) -> bool:
        """Return the index path exists."""
        return Path(Path(self.index_path).expanduser()).is_file()

    def add_articles(self, articles: list[Article]) -> int:
        "Add articles."

        if articles:
            print(f"{len(articles)} new articles in {self.project_name}")
            if self.notify:
                print("handling new articles!")
                self.notify(articles)
            else:
                print("ignoring")
        for article in articles:
            just.append(article.id, self.index_path)
            self.articles.append(article.to_dict())
            just.append(article.to_dict(), self.articles_path)
        return len(self.articles)

    @property
    def seen(self) -> set:
        """Return the seen."""

        if self._seen is None:
            self._seen = set(just.iread(self.index_path, no_exist=[]))
        return self._seen

    @property
    def articles(self) -> list:
        """Return the articles."""

        if self._articles is None:
            self._articles = list(just.iread(self.articles_path, no_exist=[]))
        return self._articles

    def clear(self) -> None:

        just.remove(self.path, allow_recursive=True)
        self._seen = None
        self._articles = None
        print(f"Removed {self.path}")

    def drop_one(self) -> None:
        article_id = self.seen.pop()
        if self._articles is not None:
            self._articles = [x for x in self._articles if x.id != article_id]


def remove_hash_after_last_dash(article_url: str) -> str:
    "Remove hash after last dash."
    return re.sub("-[a-f]*[0-9]+[a-f]+[0-9]+[a-f0-9]+$", "", article_url)


file_extensions: set[str] = {".jpg", ".png", ".zip", ".dmg", ".exe", ".gz"}


class UpfrontRobotFileParser(urllib.robotparser.RobotFileParser):
    url: str

    def read(self, as_user_agent: str = "*") -> None:
        try:
            r = requests.get(self.url, headers={"User-Agent": as_user_agent}, timeout=1)
            if r.status_code in (401, 403):
                self.disallow_all = True
            elif r.status_code >= 400 and r.status_code < 500:
                self.allow_all = True
            else:
                self.parse(r.text.splitlines())
        except Exception:
            self.allow_all = True


class Crawler:
    def __init__(
        self,
        seed_urls: Any,
        name: str,
        info_type: str,
        all_required_regexes: list | None = None,
        any_exclude_regexes: list | None = None,
        url_xpath: str = "//a/@href",
        remove_query_param: bool = True,
        get_id: Callable[[str], str] = remove_hash_after_last_dash,
        notify: Callable[[list[Article], Crawler], None] = lambda articles, crawler: None,
        add_query_param_nonce: bool = False,
        auto_detect_fn: Callable | None = None,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.user_agent = "Upfrontbot/1.0 (+https://www.upfront.ai/)"
        self.headers = {"User-Agent": self.user_agent}
        self.seed_urls = seed_urls if isinstance(seed_urls, list) else [seed_urls]
        self.storage = Storage(name, notify=lambda articles: notify(articles, self))
        self.name = name
        self.info_type = info_type
        self.domain_names: list[str] = []
        self.domains: list[str] = []
        self.robot_parsers: list = []
        self.setup_seeds(seed_urls)
        all_required_regexes = all_required_regexes or []
        self.all_required_regexes = [make_regex(x) for x in all_required_regexes]
        any_exclude_regexes = any_exclude_regexes or []
        self.any_exclude_regexes = [make_regex(x) for x in any_exclude_regexes]
        self.url_xpath = url_xpath
        self.remove_query_param = remove_query_param
        self.get_id = get_id
        self.s = requests.Session()
        self.s.headers.update(self.headers)
        self.add_query_param_nonce = add_query_param_nonce
        self.auto_detect_fn = auto_detect_fn
        self.seed_error = 0

    def setup_seeds(self, seed_urls: list[str]) -> None:
        "Set up seeds."
        for seed_url in seed_urls:
            if not seed_url:
                continue
            if any(x in seed_url.split("/")[2] for x in ["tumblr", "ink.one"] if len(seed_url.split("/")) > 2):
                continue
            domain_name, domain = extract_domain(seed_url)
            self.domain_names.append(domain_name)
            self.domains.append(domain)
            self.robot_parsers.append(self.get_robo_parser_domain(domain))

    def get_robo_parser_domain(self, domain: str) -> Any:
        "Return robo parser domain."

        from urllib.parse import urljoin

        rp = UpfrontRobotFileParser()
        robot_url = urljoin(domain, "robots.txt")
        rp.set_url(robot_url)
        try:
            rp.read(self.user_agent)
        except Exception as e:
            print(e)

            class rp:
                def can_fetch(self, user_agent: str, url: str) -> bool:
                    "Return whether fetch."
                    return True

        return rp

    def robots_can_fetch(self, url: str) -> bool:
        """Return whether robots can fetch."""
        return any(robot_parser.can_fetch(self.user_agent, url) for robot_parser in self.robot_parsers)

    @property
    def invalid_seeds(self) -> bool:
        """Return the invalid seeds."""
        return self.seed_error == len(self.seed_urls)

    def within_domain(self, url: str) -> bool:
        """Return whether within domain."""
        parts = url.split("/")
        if len(parts) < 3:
            return False
        return any(domain_name in url.split("/")[2] for domain_name in self.domain_names)

    def get(self, url: str) -> bytes | None:
        try:
            response = self.s.get(url, timeout=3)
        except Exception:
            return None
        if response.status_code > 399:
            return None
        return response.content

    def pre_process_url(self, url: str) -> str:
        if self.remove_query_param:
            url = url.split("?", maxsplit=1)[0]
        return url

    def view_tree(self) -> None:

        import lxml.html

        for seed_url in self.seed_urls:
            content = self.get(seed_url)
            if content is not None:
                view_tree(lxml.html.fromstring(content))

    def return_seed_url_with_query_nonce(self, seed_url: str) -> str:

        semi_random_nonce = str(int(time.time()))
        separator = "&" if "?" in seed_url else "?"
        return seed_url + separator + "additionals_param=" + semi_random_nonce

    def get_links(self) -> dict[str, str]:
        "Return links."

        import lxml.html

        links: dict[str, str] = {}
        self.seed_error = 0
        for seed_url, domain in zip(self.seed_urls, self.domains):
            if self.add_query_param_nonce:
                seed_url = self.return_seed_url_with_query_nonce(seed_url)
            content = self.get(seed_url)
            if content is None:
                print(f"no content in seed_url {seed_url}")
                self.seed_error += 1
                continue
            tree = lxml.html.fromstring(content)
            tree.make_links_absolute(domain)
            web_urls = tree.xpath(self.url_xpath)
            auto_pattern = None
            if self.auto_detect_fn:
                auto_pattern = self.auto_detect_fn(web_urls)
            for link in web_urls:
                link = self.pre_process_url(link)
                if not link:
                    continue
                link_id = self.get_id(link)
                if link_id in self.storage.seen:
                    continue
                if not self.within_domain(link):
                    continue
                if should_be_blocked(link):
                    continue
                if link == seed_url:
                    continue
                if any(link.endswith(x) for x in file_extensions):
                    continue
                if not self.robots_can_fetch(link):
                    continue
                if self.any_exclude_regexes and any(x.search(link) for x in self.any_exclude_regexes):
                    continue
                if self.all_required_regexes and not all(x.search(link) for x in self.all_required_regexes):
                    continue
                if self.auto_detect_fn and auto_pattern and not auto_pattern.search(link):
                    continue
                self.storage.seen.add(link_id)
                links[link_id] = link
        return links

    def save_articles_from_links(self, links: dict[str, str]) -> int:
        "Save articles from links."
        articles = []
        for link_id, link in list(links.items()):
            article = Article.from_url(link, self.s)
            article.id = link_id
            articles.append(article)
        return self.storage.add_articles(articles)

    def start(self) -> int:
        num_new = self.save_articles_from_links(self.get_links())
        return num_new


class MediumCrawler(Crawler):
    def __init__(self, pages: Any, name: str, *args: Any, **kwargs: Any) -> None:
        "Initialize the instance state from the supplied arguments."
        pages = pages if isinstance(pages, list) else [pages]
        seed_urls = [f"https://medium.com/{page}/latest" for page in pages]
        super().__init__(
            seed_urls=seed_urls,
            name=f"medium_{name}",
            any_exclude_regexes=["/about", "/archive", "/welcome", "/tagged", "/trending"],
            all_required_regexes=[re_count("/", 4, 4)],
            *args,
            **kwargs,
        )


class SteemitCrawler(Crawler):
    def __init__(self, pages: Any, name: str, *args: Any, **kwargs: Any) -> None:
        "Initialize the instance state from the supplied arguments."
        pages = pages if isinstance(pages, list) else [pages]
        seed_urls = [f"https://steemit.com/{page}" for page in pages]
        super().__init__(
            seed_urls=seed_urls,
            name=f"medium_{name}",
            all_required_regexes=[re_count("/", 5, 5)],
            any_exclude_regexes=["#"],
            *args,
            **kwargs,
        )


VIEW_HTML: str = """
<html>
<body>
<div style="margin: 24px auto 12px; max-width: 1055px;">
<h1>{0}</h1>
<p>Published at: {1}</p>
<center><img src="{2}" width="400px" /></center>
<p>{3}</p>
See at <a href="{4}">original URL</a>
</div>
<iframe src="{4}" style="width: 100%; height: 600px"></iframe>
</body>
</html>
"""


def article(title: str, date: str, image: str, body: str, url: str) -> str:
    return VIEW_HTML.format(title, date, image, body, url)


def view_html(x: str) -> None:

    import tempfile
    import webbrowser

    with tempfile.NamedTemporaryFile(mode="w", suffix=".html", delete=False) as f:
        f.write(x)
        f.flush()
        webbrowser.open("file://" + f.name)
        time.sleep(1)


def main() -> None:
    "Run the command-line interface."

    from pprint import pprint

    pprint(test_url(sys.argv[1]))


if __name__ == "__main__":
    raise SystemExit(main())
