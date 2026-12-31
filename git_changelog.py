#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: git_changelog.py - "git-changelog", a Typer-based CLI that
generates Markdown/JSON release notes from Conventional Commits in a git repository, detects
breaking changes and migration guidance, diffs the public Python API between two refs, checks
that breaking changes carry migration notes, and inserts rendered entries into CHANGELOG.md
below a marker line.

PURPOSE & SCOPE
- Implement a standalone Python 3.11+ module (Termux shebang
  #!/data/data/com.termux/files/usr/bin/env python) exposing both a library API and the CLI.
- Third-party requirements: typer (CLI framework), loguru (logging, disabled for this module
  until configure_logging enables it), rich (tables/console/markdown, imported lazily inside
  functions). Everything else is stdlib (ast, re, json, subprocess, dataclasses, enum, etc.).
- Module constants: __version__ "2.0.0"; APP_NAME "git-changelog"; EXIT_OK 0,
  EXIT_CHECK_FAILED 1, EXIT_ERROR 2; CHANGELOG_MARKER "<!-- changelog:next -->";
  UNRELEASED_TITLE "Unreleased"; UNRELEASED_ID "unreleased"; DEFAULT_MIGRATION_FILES
  ("MIGRATION.md", "UPGRADING.md"); DEFAULT_USER_BUDGET 25; DEFAULT_PR_LOOKUPS 30;
  SECTION_FLOOR 3; API_SECTION_LIMIT 25; CHECK_ADVICE (multi-line guidance string shown by
  --check when notes are missing).
- Enums (StrEnum): Audience {USERS="users", MAINTAINERS="maintainers"}; OutputFormat
  {MD="md", JSON="json", TERM="term"}; Category {BREAKING, SECURITY, FEATURE, FIX,
  PERFORMANCE, OTHER, DEPENDENCY, INTERNAL} with those exact values.
- __all__ must export: ApiChange, ApiSnapshot, Audience, Category, Change, Commit, GitError,
  PullRequest, PullRequestFetcher, ReleaseNotes, RevRange, Version, app,
  build_release_notes, diff_api, extract_api, extract_migration_section, insert_into_changelog,
  main, parse_commit, parse_version, render_json, render_markdown, resolve_range,
  snapshot_api.

CLI SURFACE (typer app; app = typer.Typer(add_completion=False, help="Release notes for the
people who use the software."); single @app.command() named changelog; main() -> app();
__main__ guard raises SystemExit(main()))
- --repo/-C PATH (default Path(), show_default "current directory"): repository to read.
- --from/-f TEXT (default None, show_default "previous version tag"): range start (exclusive).
- --to/-t TEXT (default None, show_default "HEAD"): range end (inclusive).
- --unreleased/-u flag: everything after the latest release tag; combining with --from or
  --to raises GitError("--unreleased cannot be combined with --from or --to").
- --audience/-a {users,maintainers} case-insensitive, default users.
- --format/-F {md,json,term} case-insensitive, default md.
- --check/-c flag: exit 1 when a breaking change lacks a migration note (for CI).
- --api-diff/-A OLD..NEW (metavar): skip release notes and only diff the public Python API.
- --write FILE (metavar FILE): insert the notes into FILE below the marker instead of
  printing; --replace flag allows regenerating an existing entry.
- --max-items INT (min 0, default None, show_default "25 for users, unlimited for
  maintainers"): noise budget, maximum number of bullets, 0 = unlimited.
- --offline flag with envvar GIT_CHANGELOG_OFFLINE: never call gh for PR descriptions.
- --pr-limit INT (min 0, default 30): read at most this many PR descriptions, most important
  changes first.
- --api/--no-api flag pair (default True): include the public API diff in the notes.
- --api-path PATH (repeatable): limit the API diff to PATH relative to the repository root.
- --migration-file NAME (repeatable, show_default "MIGRATION.md, UPGRADING.md"): files whose
  additions count as migration notes.
- --verbose/-v (count): -v info, -vv debug on stderr.
- --version flag (eager callback): prints "git-changelog 2.0.0" and exits 0.
- Command flow: configure_logging(verbose); resolve repository root; if --api-diff run only
  the API diff and return; resolve the revision range; build release notes with
  PullRequestFetcher(repo, enabled=not offline, limit=pr_limit); if --check exit with the
  check result; if --write insert into the changelog and print "{FILE}: {action} the entry
  for {title}"; otherwise print render_markdown (TERM renders via rich Markdown, MD echoes
  text) or render_json. GitError is reported as "error: {message}" in bold red on a stderr
  console and exits 2.

FUNCTIONAL REQUIREMENTS - GIT PLUMBING
- class GitError(RuntimeError).
- run_git(repo, args, *, check=True) -> CompletedProcess[str]: subprocess ["git", *args]
  with cwd=repo, stdin DEVNULL, capture_output, encoding utf-8 errors replace, env copy of
  os.environ plus LC_ALL=C and LANGUAGE=C; OSError raises GitError("cannot run git in {repo}:
  {exc}"); check=True with nonzero exit raises GitError("git {args joined} failed: {stderr or
  stdout or 'no output'}").
- repository_root(repo): error "{repo} is not a directory" when not a dir; git rev-parse
  --show-toplevel, falling back to git rev-parse --absolute-git-dir (error "{repo} is not
  inside a git repository" when both fail).
- resolve_commit(repo, ref): rejects empty refs or refs starting with "-" ("invalid revision
  {ref!r}"); git rev-parse --verify --quiet "{ref}^{commit}"; failure raises "unknown
  revision {ref!r}".
- detect_web_url(repo): parses git remote get-url origin with a regex accepting https, ssh
  and scp-like forms; returns None unless the host contains "github" (case-insensitive);
  otherwise "https://{host}/{path}".
- Version handling: parse_version(tag, commit="") parses an optional prefix (package-ish
  prefix ending in -, /, @ or _, optionally "@", then optional "v"), a dotted-numeric
  release, an optional pre/post label (dev, alpha, beta, preview, post, pre, rc, a, b, c)
  with optional number, and an optional +local suffix; phase mapping dev=0, a/alpha=1,
  b/beta=2, c/rc/pre/preview=3, final=4, post=5; single-component releases require an empty
  or "v" prefix; trailing zero components are dropped from multi-component releases; returns
  a frozen Version(tag, prefix, release tuple, phase, number, commit) or None. Version
  exposes is_final (phase >= 4) and sort_key (release, phase, number).
- list_versions(repo, merged_into=None): git for-each-ref --sort=-v:refname over refs/tags
  with a NUL-separated format (refname, objectname, *objectname), optional --merged=<resolved
  ref>; tags that parse as versions are returned sorted by sort_key descending.
- previous_version(repo, to_ref): newest tag older than to_ref; when to_ref is itself a
  version tag, candidates must share its prefix, sort strictly lower, and point at a
  different commit; final releases prefer final candidates; returns the tag name or None.
- resolve_range(repo, from_ref=None, to_ref=None, *, unreleased=False) -> RevRange:
  end = to_ref or "HEAD"; repository must have a HEAD ("the repository has no commits yet");
  start = from_ref or previous_version(repo, end); if end is a tag and not unreleased, the
  range is the release: title=end, date from git for-each-ref "%(creatordate:short)"; else
  title="Unreleased". RevRange (frozen) fields from_ref/to_ref/title/date with properties
  is_release (title != "Unreleased"), spec ("{from}..{to}" or "{to}"), since ("since {from}"
  or "since the first commit").
- read_commits(repo, rev_range): git log --no-merges with a record format joining %H %aI %aN
  %aE %s %b with chr(31) and records separated by chr(30); returns Commit dataclasses
  (frozen: sha, date, author, email, subject, body=""; property short = sha[:7]).

FUNCTIONAL REQUIREMENTS - COMMIT PARSING
- Conventional-commit header regex: type (letter then letters/digits/_/-), optional
  "(scope)", optional "!", ":", whitespace, description. Known types: feat, fix, perf,
  security, deps, docs, refactor, style, test, build, ci, chore, revert; TYPE_ALIASES maps
  plural/synonym forms (feature(s)->feat, bug/bugfix/hotfix/fixes/fixed->fix,
  performance->perf, sec->security, dep/dependencies->deps, doc/documentation->docs,
  refactoring->refactor, styles->style, tests/testing->test, chores->chore, reverts->revert).
- parse_commit(commit) -> Change: strips a trailing " (#N)" PR suffix from the subject
  (capturing the PR number); matches the header only when the resolved type is known;
  detects reverts either via type "revert" or a subject matching 'Revert "..."', extracting
  the reverted sha from "This reverts commit <7-40 hex>" and the reverted PR from a
  "Reverts ... #N" body line; autosquash subjects (fixup!/squash!/amend! ) become type
  "chore"; breaking = "!" or any BREAKING CHANGE footer (footer lines "breaking:" /
  "breaking change:" / "breaking changes:", case-insensitive, continued by indented
  non-trailer lines); refs = PR number plus every "#N" in subject or body not preceded by a
  word character, "&" or "/"; co_authors from "Co-authored-by: Name <email>" body lines;
  dependency detection (below); category assignment (below).
- detect_dependency(type_, scope, text): relevant when type is "deps" or the scope is one of
  deps/dep/dependencies/dependency/deps-dev/dev-deps/requirements, or when the text matches a
  bump pattern and the type is None/build/chore/ci; extracts "bump|update|upgrade NAME from X
  to Y" (major when the leading integers differ) or "... NAME to Y" (major when Y is a bare
  integer or the text mentions "major" not preceded by "non-"); returns a DependencyBump
  (frozen: name, old, new, major; label property renders "name old-major -> new-major" using
  chr(0x2192) for the arrow, falling back to "name -> new" or just name).
- Security: type "security" or scope security/sec; advisory IDs (CVE-YYYY-NNNN+ or GHSA
  triple-quad) in subject or body; for None/fix types the words "security" or
  "vulnerability/vulnerabilities" in the subject. Docs/test/ci/style types are never
  security.
- Categorization precedence: breaking > security > dependency > type mapping (feat->FEATURE,
  fix->FIX, perf->PERFORMANCE) > OTHER for None/revert > INTERNAL for everything else.
- cancel_reverts(changes) -> int: walks changes newest-first; a revert cancels its target
  (matched by reverted sha prefix, reverted PR among older commits, or the quoted subject);
  chains of reverts toggle cancellation; marks change.cancelled and target.reverted_by;
  returns the count of cancelled changes.
- Change (mutable dataclass): commit, type, scope, description, category, breaking,
  breaking_notes, pr, refs, dependency, reverts, reverts_pr, reverted_by, cancelled,
  migration, migration_source, detail, co_authors; to_dict() emits sha/date/author/subject/
  type/scope/description/category/breaking/breaking_notes/pr/refs/migration/
  migration_source/detail.

FUNCTIONAL REQUIREMENTS - MIGRATION NOTES AND PR ENRICHMENT
- extract_migration_section(text): strips HTML comments, then finds blocks introduced by a
  markdown heading or bold/labelled line matching migration words (migration, migrating,
  migrate, upgrade, upgrading, "how to upgrade/migrate", optionally followed by
  notes/guide/instructions/path/steps) with a ":" or as a heading; block body runs until the
  next heading, bold heading, or trailer line; code fences are masked out; returns the first
  non-empty block whose normalized text is not in the no-note set ("", none, n/a, na, no,
  nothing, tbd, todo, "no response", "not applicable") else None.
- _note_from_text(change, text, source): migration section first, else a BREAKING CHANGE
  footer containing an instruction cue (INSTRUCTION_CUES: use, instead, replace(d), rename(d),
  switch to, migrate, upgrade to, update your, moved to, in favor of, in favour of, pass,
  set, run, call, install, import, convert, must, should, need to, needs to, have to,
  require(s/d), "->", and the arrow glyph chr(0x2192)); records change.migration and
  change.migration_source ("commit message", "PR #N", or "BREAKING CHANGE footer (...)").
- Migration guide files: git log --no-merges --full-history --format=%H over pathspecs
  ":(top,icase,glob)**/{NAME}" for each configured file (default MIGRATION.md and
  UPGRADING.md); a breaking change takes its note from its own guide additions (git show
  --unified=0, "+" lines minus file headers and markdown headings) or from a follow-up
  non-breaking commit that touches a guide and documents the change (matching by PR number in
  refs or by sha tokens in the message); migration_source then is "migration guide" or
  "migration guide ({short sha})".
- PullRequestFetcher(repo, *, enabled=True, limit=30, timeout=15.0, workers=4): shells out to
  "gh pr view N --json number,title,body,url" with GH_PROMPT_DISABLED=1 and NO_COLOR=1;
  status strings: "disabled (--offline)", "unavailable (gh is not installed)", or
  "unavailable ({first stderr line})"; available property = no status and lookups < limit;
  fetch_many(numbers) dedupes, caps remaining lookups at limit - lookups, does the first
  lookup synchronously and the rest through a ThreadPoolExecutor(max_workers=workers),
  caches PullRequest (frozen: number, title, body, url) results, and returns only found PRs;
  gh errors mentioning "could not resolve to a pullrequest" / "no pull requests found/match"
  are silent misses; timeouts (message "gh did not answer within {timeout:g}s") and OS errors
  disable further lookups with a warning.
- enrich_changes: after guide-derived notes, when a fetcher is available, PR descriptions are
  fetched for changes carrying PR numbers, sorted by category rank, excluding dependency and
  internal categories; a PR body with BREAKING CHANGE footers upgrades the change to breaking
  (category BREAKING, logged), merges unseen notes, and supplies migration notes and a
  detail summary; summarize_description(body, limit=280) builds the first plain paragraph
  (skipping fenced code, migration blocks, headings, markdown structure lines, trailers, and
  indented lines unless a paragraph has started), truncating to limit-1 characters plus the
  ellipsis character chr(0x2026); detail is kept only when it differs from the description
  modulo case and trailing period.

FUNCTIONAL REQUIREMENTS - PUBLIC PYTHON API DIFF
- snapshot_api(repo, ref, paths=()) reads all "*.py" at ref via a streaming "git archive
  --format=tar" pipe parsed with tarfile (never materializing a checkout); module_name(path)
  maps file paths to dotted module names: strips a leading "src" component, strips a
  trailing "__init__", requires all parts to be identifiers, rejects docs/doc/examples/
  example/scripts/benchmarks/tools/build/dist top dirs, tests/test components, and
  setup/conftest/noxfile/fabfile or test_*/*_test module names; each file is ast-parsed
  (SyntaxError/ValueError/RecursionError are logged and recorded in snapshot.skipped);
  --api-path prefixes restrict the scan and are walked up past __init__.py directories to
  find the import root.
- _scan_module builds a module scan: top-level functions and classes (with params and a
  fingerprint), import/import-from bindings (targets resolved, star imports recorded,
  re-exports detected for packages importing from their own top-level package), and
  non-underscore constant assignments; _declared_all honors literal __all__ assignments,
  annotations, and += updates. Public names = __all__ when declared, else non-underscore
  names excluding plain imports unless re-exported.
- Classes: _scan_class collects method symbols (drop the first parameter unless staticmethod;
  underscore names and setter/deleter/getter decorators skipped; property/cached_property
  become attributes), public attributes, __init__ params, and dataclass-synthesized __init__
  params (respecting ClassVar, KW_ONLY sentinel, init=False, field(default/default_factory/
  init/kw_only)). _class_api walks base classes (resolved through imports) to include
  inherited members.
- Star imports are expanded recursively (cycle-safe); import chains are resolved to the
  underlying symbol; _public_api keeps public modules only (no component starting with "_")
  and flattens class members into qualified paths with origin tracking.
- diff_api(old, new) -> list[ApiChange]: computes removed/added/changed symbols; whole
  removed modules collapse into one ApiChange when their members all moved to one
  destination or none survived; renames are matched by (kind, unique top-level name), by
  (kind, parent, body fingerprint - sha1 of the joined ast.dump when >= 120 chars), and by
  difflib name similarity >= 0.6 with identical kind/module/parent/params; compare_params
  produces human strings for breaking changes (removed parameters, renamed parameter,
  now-required, now keyword-only, now positional-only, reordered positional parameters,
  dropped *args/**kwargs, new required parameter) and compatible ones (default value
  changed, new optional parameter); kind flips between method and attribute are breaking;
  identical entries merge with aliases; final sort key (not breaking, change order
  removed/renamed/changed/added, name). ApiChange (frozen): change, kind, name, new_name,
  old_signature, new_signature, detail, breaking=True, aliases; to_dict() with those keys.
- format_signature(params) renders "(a, b=1, /, *, c, **kw)"-style signatures with positional
  "/" and keyword-only "*" markers.

FUNCTIONAL REQUIREMENTS - NOTES ASSEMBLY AND RENDERING
- build_release_notes(repo, rev_range, *, audience=USERS, max_items=None, fetcher=None,
  api=True, api_paths=(), migration_files=DEFAULT_MIGRATION_FILES) -> ReleaseNotes: reads
  commits; subjects matching release patterns (chore/build/release (release|version), "...
  (release|version)!: ... N.N", "release: vN", bump/cut-release phrasing with a version
  number, or a bare version string) are counted in release_commits and excluded; the rest
  become Change objects; cancel_reverts; enrich_changes; API diff only when api and the range
  has a from_ref; max_items defaults to 25 for users and 0 (unlimited) for maintainers;
  sections and a DependencySummary when dependency changes exist.
- build_sections: user sections in fixed order - Breaking changes, Security, New features,
  Bug fixes, Performance, Other changes; the item budget (max_items) protects breaking and
  security sections and distributes the remainder over the other sections with a floor of 3
  per section (allocate_budget: first pass min(size, floor, remaining), second pass spreads
  leftovers); omitted counts are recorded; maintainers additionally get internal sections:
  Documentation (docs), Refactoring and style (refactor, style), Tests (test), Build and CI
  (build, ci), Chores (chore, plus any unclassified internal type).
- render_markdown(notes): "## {title} ({date})" heading, an intro sentence summarizing
  category counts ("{a}, {b} and {c} since {ref}."; "No changes since ..."; or the
  not-user-facing variant "No user-facing changes since ...."), the "### How do I upgrade?"
  API section (placed before the first non-breaking section or at the end; users see only
  breaking API changes capped at 25 with an "...and N more API change(s)" pointer to
  "{APP_NAME} --api-diff {from}..{to}", maintainers see all), per-section "### {title}" with
  bullets, a "### Dependencies" section with the headline "N dependency updates, including M
  major (name X -> Y)" (maintainers get per-change sub-bullets), a final italic
  "_Not listed: ..._" line, and a maintainer-only footer (Reverted before release,
  Contributors, .mailmap hints in a fenced block, and remarks about release commits left
  out, unused PR descriptions, and API files that failed to parse).
- Bullet rendering: "- {headline}{reference}" where the headline upper-cases the first plain
  word, escapes markdown specials outside code spans, and prefixes a bold "**scope:**" for
  non-dependency/non-security scopes; references are " ([#N]({web_url}/pull|issues/N))" or
  " (#{N})"; maintainers append " - {short sha or commit link}, {author}"; breaking and
  security and feature changes append an indented detail sub-bullet; breaking changes list
  their notes (indented, markdown blocks re-indented by four spaces) and either a
  "  - **Migration:** ..." note or the italic placeholder "  - **Migration:** _no migration
  note was provided (see {#pr or commit sha}{; ask author for maintainers})._".
- describe_api_change(change): "**Removed/Renamed/Changed/Added[ module]** `name(signature)`
  [ -> `new`] - detail (also `alias1`, `alias2` and N more)".
- render_json(notes): payload keys title, from, to, date, audience, summary, user_facing,
  counts (every category), reverted_before_release, sections (key/title/omitted/items of
  change dicts), dependencies (total/major/headline or null), api_changes,
  missing_migration_notes, contributors; json.dumps(indent=2, ensure_ascii=False).
- --api-diff OLD..NEW: resolves both refs; JSON output {"from", "to", "breaking",
  "changes", "skipped"}; TERM renders a rich table (columns Change/Kind/Symbol/Now/Details,
  colored red/yellow/yellow/green by change type when breaking, green otherwise); MD renders
  "## Public API changes: {old}..{new}" plus bullets ("No public API changes detected."
  when empty).
- --check: JSON mode emits {"ok", "range", "breaking_changes", "missing_migration_notes",
  "undeclared_api_breaks"} and exits 1 when notes are missing; otherwise prints a yellow
  warning when the API diff found breaking changes that no commit declared, a green "OK:
  ..." line when everything is fine, or a rich table of missing changes (Commit/Subject/PR/
  Author columns), a note when PR descriptions went unread, and the CHECK_ADVICE text; exit
  1 exactly when migration notes are missing.
- insert_into_changelog(path, block_id, markdown, *, replace=False) -> "created" |
  "replaced" | "inserted": wraps the markdown in "<!-- changelog:begin {block_id} -->" and
  "<!-- changelog:end {block_id} -->" markers (any literal "<!-- changelog:" inside the body
  is escaped to "&lt;!-- changelog:"); a missing file is created as "# Changelog\n\n" +
  CHANGELOG_MARKER + "\n\n" + block; an existing begin/end pair is replaced only with
  replace=True (else GitError "{path} already has an entry for {block_id}; pass --replace to
  regenerate it"; a begin without end is an error); new entries are inserted on the line
  after the CHANGELOG_MARKER, skipping past a pending unreleased block when inserting a
  release entry; CRLF files keep CRLF; unreadable or non-UTF-8 files raise GitError with
  "(nothing was written)".

PUBLIC INTERFACE (library functions beyond those above; exact signatures)
- _plural(count, noun) / _join(parts): "1 bug fix" / "2 bug fixes" style plurals and
  "a, b and c" joining, used across renderers.
- run_git, repository_root, resolve_commit, detect_web_url, parse_version, list_versions,
  previous_version, resolve_range, read_commits, is_release_commit, detect_dependency,
  has_instruction, parse_commit, cancel_reverts, extract_migration_section,
  migration_guide_commits, migration_file_entry, summarize_description, enrich_changes,
  format_signature, extract_api(module, source, *, is_package=False), module_name(path),
  read_python_sources(repo, ref) (iterator of (path, bytes)), snapshot_api, compare_params,
  diff_api, api_diff(repo, old_ref, new_ref, paths=()) -> (changes, skipped),
  allocate_budget(sizes, budget, floor=SECTION_FLOOR), build_sections, build_release_notes,
  mailmap_hints(changes), render_markdown, render_json,
  render_api_markdown(changes, old_ref, new_ref), api_table(...), check_table(missing),
  insert_into_changelog, configure_logging(verbosity), main().
- Dataclasses: Commit, DependencyBump, Change, PullRequest, Param (frozen: name, kind,
  required, default), Symbol (frozen: qualname, kind, module, parent, params, fingerprint,
  origin, target; properties name, definition, signature), ApiSnapshot (symbols, modules,
  skipped), ApiChange, Section (key, title, items, omitted), DependencySummary (changes;
  properties major, headline), ReleaseNotes (range, audience, changes, sections,
  dependencies, api_changes, api_skipped, release_commits, web_url, pr_status; properties
  active, cancelled, internal, missing_migrations, breaking_api_changes, user_facing;
  methods counts() -> Counter[Category], contributors() -> list[str] with "[bot]" authors
  excluded and co-authors counted, ordered by (-count, name)); RevRange, Version, GitError.
- PullRequestFetcher with __init__(repo, *, enabled=True, limit=DEFAULT_PR_LOOKUPS,
  timeout=15.0, workers=4), property available, fetch_many(numbers) -> dict[int,
  PullRequest], fetch(number) -> PullRequest | None.

ARCHITECTURE & ALGORITHMS
- Layered layout: constants and enums; git plumbing; version/range resolution; commit
  parsing; migration extraction; PR enrichment; API scanning and diffing; notes model and
  section budgeting; rendering (markdown, JSON, rich tables); changelog insertion; typer CLI.
- All git access goes through run_git (or the single streaming git-archive Popen in
  read_python_sources) so environment and error handling stay uniform; never clones or checks
  out; everything is read-only except --write to the changelog file.
- Commit log uses chr(31)/chr(30) field and record separators to survive any subject/body
  content; reverts are cancelled before rendering; category rank orders PR enrichment
  (breaking first).
- API diff is purely syntactic (ast) with no imports executed; fingerprints are sha1
  (usedforsecurity=False) of ast.dump text, empty when under 120 characters so trivial
  bodies never match.
- Determinism: every list rendered or returned is sorted by explicit keys; renames use
  bounded heuristics (unique-name, fingerprint, similarity >= 0.6) before falling back to
  removed/added reporting.

EDGE CASES & ERROR HANDLING
- Repositories without commits, unknown refs, refs starting with "-", non-directories, and
  missing git all raise GitError, surfaced by the CLI as exit 2 with "error: {message}".
- Empty ranges render "No changes since {ref}."; ranges with only internal/dependency
  changes render the not-user-facing variant; an empty API diff renders "No public API
  changes detected."
- Unparseable Python files in the API scan are skipped with a warning and listed in the
  maintainer remarks / --api-diff JSON "skipped" key.
- gh unavailability, timeouts, and missing PRs degrade gracefully (status recorded, notes
  still built); --offline and --pr-limit 0 disable lookups entirely.
- insert_into_changelog never writes partially: read errors and marker mismatches raise
  before any write; body text containing changelog markers is neutralized.
- Exit codes: 0 ok, 1 --check failed (missing migration notes), 2 error (GitError, bad
  --api-diff spec like "OLD..", "--write" failures).

NON-FUNCTIONAL
- Logging via loguru to stderr only, format "<level>{level: <7}</level> {message}",
  colorized when stderr is a TTY; module-level logger disabled by default and enabled by
  configure_logging (WARNING default, INFO at -v, DEBUG at -vv+).
- stdout carries only the rendered notes/API output; all diagnostics go to stderr.
- No network access except optional "gh pr view" subprocess calls, each with a 15 s timeout
  and capped by --pr-limit.
- Performance: git archive streams the tree once per ref; commit parsing is single-pass;
  PR lookups are bounded and thread-parallel (4 workers); API diff is O(symbols) after the
  scans with cheap fingerprint grouping.
- Portability: pure subprocess-based git usage (no dulwich), UTF-8 with errors="replace"
  everywhere git output is read, works on Termux/Linux."""

from __future__ import annotations
import ast
from collections import Counter
from dataclasses import dataclass, field
import difflib
from enum import StrEnum
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, Annotated, Any

from loguru import logger
from rich.table import Table
import typer


if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence


__all__: list[str] = [
    "ApiChange",
    "ApiSnapshot",
    "Audience",
    "Category",
    "Change",
    "Commit",
    "GitError",
    "PullRequest",
    "PullRequestFetcher",
    "ReleaseNotes",
    "RevRange",
    "Version",
    "app",
    "build_release_notes",
    "diff_api",
    "extract_api",
    "extract_migration_section",
    "insert_into_changelog",
    "main",
    "parse_commit",
    "parse_version",
    "render_json",
    "render_markdown",
    "resolve_range",
    "snapshot_api",
]

__version__: str = "2.0.0"
APP_NAME: str = "git-changelog"

EXIT_OK: int = 0
EXIT_CHECK_FAILED: int = 1
EXIT_ERROR: int = 2

CHANGELOG_MARKER: str = "<!-- changelog:next -->"
UNRELEASED_TITLE: str = "Unreleased"
UNRELEASED_ID: str = "unreleased"
DEFAULT_MIGRATION_FILES: tuple[str, ...] = ("MIGRATION.md", "UPGRADING.md")
DEFAULT_USER_BUDGET: int = 25
DEFAULT_PR_LOOKUPS: int = 30
SECTION_FLOOR: int = 3
API_SECTION_LIMIT: int = 25

INSTRUCTION_CUES: tuple[str, ...] = (
    "use",
    "instead",
    "replace",
    "replaced",
    "rename",
    "renamed",
    "switch to",
    "migrate",
    "upgrade to",
    "update your",
    "moved to",
    "in favor of",
    "in favour of",
    "pass",
    "set",
    "run",
    "call",
    "install",
    "import",
    "convert",
    "must",
    "should",
    "need to",
    "needs to",
    "have to",
    "require",
    "requires",
    "required",
    "->",
    "→",
)

logger.disable(__name__)


# ---------------------------------------------------------------------------
# Enums and constants
# ---------------------------------------------------------------------------


class Audience(StrEnum):
    USERS = "users"
    MAINTAINERS = "maintainers"


class OutputFormat(StrEnum):
    MD = "md"
    JSON = "json"
    TERM = "term"


class Category(StrEnum):
    BREAKING = "breaking"
    SECURITY = "security"
    FEATURE = "feature"
    FIX = "fix"
    PERFORMANCE = "performance"
    OTHER = "other"
    DEPENDENCY = "dependency"
    INTERNAL = "internal"


CATEGORY_RANK: dict[Category, int] = {category: rank for rank, category in enumerate(Category)}

USER_SECTIONS: tuple[tuple[Category, str], ...] = (
    (Category.BREAKING, "Breaking changes"),
    (Category.SECURITY, "Security"),
    (Category.FEATURE, "New features"),
    (Category.FIX, "Bug fixes"),
    (Category.PERFORMANCE, "Performance"),
    (Category.OTHER, "Other changes"),
)

INTERNAL_SECTIONS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("docs", "Documentation", frozenset({"docs"})),
    ("refactor", "Refactoring and style", frozenset({"refactor", "style"})),
    ("test", "Tests", frozenset({"test"})),
    ("build", "Build and CI", frozenset({"build", "ci"})),
    ("chore", "Chores", frozenset({"chore"})),
)

KNOWN_TYPES: frozenset[str] = frozenset({
    "feat",
    "fix",
    "perf",
    "security",
    "deps",
    "docs",
    "refactor",
    "style",
    "test",
    "build",
    "ci",
    "chore",
    "revert",
})

TYPE_ALIASES: dict[str, str] = {
    "feature": "feat",
    "features": "feat",
    "bug": "fix",
    "bugfix": "fix",
    "hotfix": "fix",
    "fixes": "fix",
    "fixed": "fix",
    "performance": "perf",
    "sec": "security",
    "dep": "deps",
    "dependencies": "deps",
    "doc": "docs",
    "documentation": "docs",
    "refactoring": "refactor",
    "styles": "style",
    "tests": "test",
    "testing": "test",
    "chores": "chore",
    "reverts": "revert",
}


def _plural(count: int, noun: str) -> str:
    if count == 1:
        return f"{count} {noun}"
    if noun.endswith(("s", "x", "ch", "sh")):
        return f"{count} {noun}es"
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        return f"{count} {noun[:-1]}ies"
    return f"{count} {noun}s"


def _join(parts: Sequence[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


# ---------------------------------------------------------------------------
# Git plumbing
# ---------------------------------------------------------------------------


class GitError(RuntimeError):
    pass


def _git_env() -> dict[str, str]:

    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANGUAGE"] = "C"
    return env


def run_git(repo: Path, args: Sequence[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    logger.debug("$ git {}", " ".join(args))
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=_git_env(),
            check=False,
        )
    except OSError as exc:
        msg = f"cannot run git in {repo}: {exc}"
        raise GitError(msg) from exc
    if check and proc.returncode != 0:
        message = proc.stderr.strip() or proc.stdout.strip() or "no output"
        msg = f"git {' '.join(args)} failed: {message}"
        raise GitError(msg)
    return proc


def repository_root(repo: Path) -> Path:
    if not repo.is_dir():
        msg = f"{repo} is not a directory"
        raise GitError(msg)
    top = run_git(repo, ["rev-parse", "--show-toplevel"], check=False)
    if top.returncode == 0 and top.stdout.strip("\n"):
        return Path(top.stdout.strip("\n"))
    git_dir = run_git(repo, ["rev-parse", "--absolute-git-dir"], check=False)
    if git_dir.returncode != 0:
        msg = f"{repo} is not inside a git repository"
        raise GitError(msg)
    return Path(git_dir.stdout.strip("\n"))


def resolve_commit(repo: Path, ref: str) -> str:
    if not ref or ref.startswith("-"):
        msg = f"invalid revision {ref!r}"
        raise GitError(msg)
    proc = run_git(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], check=False)
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        msg = f"unknown revision {ref!r}"
        raise GitError(msg)
    return sha


def detect_web_url(repo: Path) -> str | None:
    proc = run_git(repo, ["remote", "get-url", "origin"], check=False)
    match = re.match(
        r"^(?:https?://(?:[^@/]+@)?|ssh://(?:[^@/]+@)?|[^@/:]+@)"
        r"(?P<host>[^/:]+)(?::\d+)?[/:](?P<path>[^:]+?)(?:\.git)?/?$",
        proc.stdout.strip(),
    )
    if proc.returncode != 0 or not match or "github" not in match["host"].lower():
        return None
    return f"https://{match['host']}/{match['path']}"


# ---------------------------------------------------------------------------
# Versions and revision ranges
# ---------------------------------------------------------------------------

_VERSION_RE = re.compile(
    r"^(?P<prefix>(?:@?[A-Za-z][\w./-]*?[-/@_])?v?)"
    r"(?P<release>\d+(?:\.\d+)*)"
    r"(?:[-._]?(?P<label>dev|alpha|beta|preview|post|pre|rc|a|b|c)[-._]?(?P<number>\d*))?"
    r"(?:\+[\w.-]+)?$",
    re.IGNORECASE,
)
_FINAL_PHASE: int = 4
_PHASES: dict[str, int] = {
    "dev": 0,
    "a": 1,
    "alpha": 1,
    "b": 2,
    "beta": 2,
    "c": 3,
    "rc": 3,
    "pre": 3,
    "preview": 3,
    "post": 5,
}


@dataclass(frozen=True)
class Version:
    tag: str
    prefix: str
    release: tuple[int, ...]
    phase: int = _FINAL_PHASE
    number: int = 0
    commit: str = field(default="", compare=False)

    @property
    def is_final(self) -> bool:
        return self.phase >= _FINAL_PHASE

    @property
    def sort_key(self) -> tuple[tuple[int, ...], int, int]:
        return (self.release, self.phase, self.number)


def parse_version(tag: str, commit: str = "") -> Version | None:
    match = _VERSION_RE.match(tag)
    if not match:
        return None
    release = [int(part) for part in match["release"].split(".")]
    if len(release) == 1 and match["prefix"].lower() not in ("", "v"):
        return None
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    phase = _PHASES[match["label"].lower()] if match["label"] else _FINAL_PHASE
    return Version(tag, match["prefix"], tuple(release), phase, int(match["number"] or 0), commit)


def list_versions(repo: Path, merged_into: str | None = None) -> list[Version]:
    fields = "%(refname)%00%(objectname)%00%(*objectname)"
    args = ["for-each-ref", "--sort=-v:refname", f"--format={fields}"]
    if merged_into:
        args.append(f"--merged={resolve_commit(repo, merged_into)}")
    versions: list[Version] = []
    for line in run_git(repo, [*args, "refs/tags"]).stdout.splitlines():
        ref, _, objects = line.partition("\x00")
        tagged, _, peeled = objects.partition("\x00")
        version = parse_version(ref.removeprefix("refs/tags/"), peeled or tagged)
        if version is not None:
            versions.append(version)
    return sorted(versions, key=lambda version: version.sort_key, reverse=True)


@dataclass(frozen=True)
class RevRange:
    from_ref: str | None
    to_ref: str
    title: str
    date: str | None = None

    @property
    def is_release(self) -> bool:
        return self.title != UNRELEASED_TITLE

    @property
    def spec(self) -> str:
        return f"{self.from_ref}..{self.to_ref}" if self.from_ref else self.to_ref

    @property
    def since(self) -> str:
        return f"since {self.from_ref}" if self.from_ref else "since the first commit"


def _is_tag(repo: Path, name: str) -> bool:
    proc = run_git(repo, ["rev-parse", "--verify", "--quiet", f"refs/tags/{name}"], check=False)
    return proc.returncode == 0


def previous_version(repo: Path, to_ref: str) -> str | None:
    target = parse_version(to_ref) if _is_tag(repo, to_ref) else None
    candidates = list_versions(repo, merged_into=to_ref)
    if target is not None:
        end = resolve_commit(repo, to_ref)
        candidates = [
            version
            for version in candidates
            if version.prefix == target.prefix and version.sort_key < target.sort_key and version.commit != end
        ]
    if target is None or target.is_final:
        candidates = [v for v in candidates if v.is_final] or candidates
    return candidates[0].tag if candidates else None


def resolve_range(
    repo: Path, from_ref: str | None = None, to_ref: str | None = None, *, unreleased: bool = False
) -> RevRange:
    if unreleased and (from_ref or to_ref):
        msg = "--unreleased cannot be combined with --from or --to"
        raise GitError(msg)
    end = to_ref or "HEAD"
    if run_git(repo, ["rev-parse", "--verify", "--quiet", "HEAD"], check=False).returncode != 0:
        msg = "the repository has no commits yet"
        raise GitError(msg)
    resolve_commit(repo, end)
    start = from_ref or previous_version(repo, end)
    if start:
        resolve_commit(repo, start)
    if not unreleased and _is_tag(repo, end):
        created = run_git(repo, ["for-each-ref", "--format=%(creatordate:short)", f"refs/tags/{end}"]).stdout.strip()
        return RevRange(start, end, title=end, date=created or None)
    return RevRange(start, end, title=UNRELEASED_TITLE)


# ---------------------------------------------------------------------------
# Commit parsing
# ---------------------------------------------------------------------------

_FIELD: str = "\x1f"
_RECORD: str = "\x1e"
_LOG_FORMAT: str = _FIELD.join(["%H", "%aI", "%aN", "%aE", "%s", "%b"]) + _RECORD

_HEADER_RE = re.compile(
    r"^(?P<type>[A-Za-z][A-Za-z0-9_-]*)(?:\((?P<scope>[^()\n]*)\))?(?P<bang>!)?\s*:\s*" r"(?P<desc>\S.*)$"
)
_PR_SUFFIX_RE = re.compile(r"\s*\(#(?P<number>\d+)\)\s*$")
_REF_RE = re.compile(r"(?<![\w&/])#(\d+)\b")
_GIT_REVERT_RE = re.compile(r'^Revert\s+"(?P<subject>.+)"')
_REVERTED_SHA_RE = re.compile(r"\bThis reverts commit ([0-9a-f]{7,40})\b")
_REVERTED_PR_RE = re.compile(r"^Reverts\s+(?:[\w.-]+/[\w.-]+)?#(\d+)\b", re.MULTILINE)
_AUTOSQUASH_RE = re.compile(r"^(?:fixup|squash|amend)! ")
_BREAKING_RE = re.compile(r"^(?i:breaking(?:[ -]changes?)?)\s*:\s*(?P<value>.*)$")
_CO_AUTHOR_RE = re.compile(r"^(?i:co-authored-by):\s*(?P<name>[^<]+?)\s*(?:<[^>]*>)?\s*$")
_TRAILER_RE = re.compile(
    r"^(?:(?i:breaking(?:[ -]changes?)?)\s*:"
    r"|[A-Za-z]+(?:-[A-Za-z]+)+:(?:\s|$)"
    r"|(?i:fix(?:e[sd])?|close[sd]?|resolve[sd]?|refs?|see(?:\s+also)?|related(?:\s+to)?|cc)"
    r"(?::(?:\s|$)|(?:\s*(?:,|and|&)?\s*(?:(?:[\w.-]+/[\w.-]+)?#\d+|https?://\S+|@[\w-]+))+"
    r"\s*\.?\s*$))"
)

_RELEASE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:chore|build|release)\((?:release|version)\)!?:", re.IGNORECASE),
    re.compile(r"^\w+\((?:release|version)\)!?:.*\d+\.\d+", re.IGNORECASE),
    re.compile(r"^release(?:\([^)]*\))?!?:\s*v?\d", re.IGNORECASE),
    re.compile(
        r"^(?:\w+(?:\([^)]*\))?!?:\s*)?(?:prepare\s+(?:for\s+)?)?"
        r"(?:release|bump\s+version|version\s+bump|cut\s+release)"
        r"(?:\s+(?:of|to|for|from|version))*\s*:?\s*v?\d+(?:\.\d+)+",
        re.IGNORECASE,
    ),
    re.compile(r"^v?\d+\.\d+(?:\.\d+)*(?:[-+.]?[\w.]+)?$"),
)

_DEPENDENCY_SCOPES = frozenset({"deps", "dep", "dependencies", "dependency", "deps-dev", "dev-deps", "requirements"})

_BUMP_FROM_TO_RE = re.compile(
    r"\b(?:bump|update|upgrade)s?\s+(?:dependency\s+|the\s+)?(?P<name>[\w@/.\[\]-]+)\s+from\s+"
    r"v?(?P<old>\d[\w.+-]*)\s+to\s+v?(?P<new>\d[\w.+-]*)",
    re.IGNORECASE,
)
_BUMP_TO_RE = re.compile(
    r"\b(?:bump|update|upgrade)s?\s+(?:dependency\s+|the\s+)?(?P<name>[\w@/.\[\]-]+)\s+to\s+" r"v?(?P<new>\d[\w.+-]*)",
    re.IGNORECASE,
)
_ADVISORY_RE = re.compile(r"\bCVE-\d{4}-\d{4,}\b|\bGHSA(?:-[0-9a-z]{4}){3}\b", re.IGNORECASE)
_SECURITY_WORD_RE = re.compile(r"\bsecurity\b|\bvulnerabilit(?:y|ies)\b", re.IGNORECASE)
_INSTRUCTION_RE = re.compile(
    "|".join(
        rf"\b{re.escape(cue)}\b".replace(r"\ ", r"\s+") if cue[0].isalpha() else re.escape(cue)
        for cue in INSTRUCTION_CUES
    ),
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Commit:
    sha: str
    date: str
    author: str
    email: str
    subject: str
    body: str = ""

    @property
    def short(self) -> str:
        return self.sha[:7]


@dataclass(frozen=True)
class DependencyBump:
    name: str | None = None
    old: str | None = None
    new: str | None = None
    major: bool = False

    @property
    def label(self) -> str:
        name = self.name or "a dependency"
        if self.old and self.new:
            return f"{name} {_major_of(self.old)} → {_major_of(self.new)}"
        return f"{name} → {self.new}" if self.new else name


@dataclass
class Change:
    commit: Commit
    type: str | None
    scope: str | None
    description: str
    category: Category = Category.OTHER
    breaking: bool = False
    breaking_notes: list[str] = field(default_factory=list)
    pr: int | None = None
    refs: list[int] = field(default_factory=list)
    dependency: DependencyBump | None = None
    reverts: str | None = None
    reverts_pr: int | None = None
    reverted_by: str | None = None
    cancelled: bool = False
    migration: str | None = None
    migration_source: str | None = None
    detail: str | None = None
    co_authors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sha": self.commit.sha,
            "date": self.commit.date,
            "author": self.commit.author,
            "subject": self.commit.subject,
            "type": self.type,
            "scope": self.scope,
            "description": self.description,
            "category": self.category.value,
            "breaking": self.breaking,
            "breaking_notes": list(self.breaking_notes),
            "pr": self.pr,
            "refs": list(self.refs),
            "migration": self.migration,
            "migration_source": self.migration_source,
            "detail": self.detail,
        }


def _range_spec(repo: Path, rev_range: RevRange) -> str:
    end = resolve_commit(repo, rev_range.to_ref)
    return f"{resolve_commit(repo, rev_range.from_ref)}..{end}" if rev_range.from_ref else end


def read_commits(repo: Path, rev_range: RevRange) -> list[Commit]:
    spec = _range_spec(repo, rev_range)
    out = run_git(repo, ["log", "--no-merges", f"--format={_LOG_FORMAT}", spec, "--"])
    commits: list[Commit] = []
    for record in out.stdout.split(_RECORD):
        fields = record.lstrip("\n").split(_FIELD)
        if len(fields) != 6:
            continue
        sha, date, author, email, subject, body = fields
        commits.append(Commit(sha, date, author, email, subject.strip(), body.strip()))
    return commits


def is_release_commit(subject: str) -> bool:
    return any(pattern.search(subject.strip()) for pattern in _RELEASE_PATTERNS)


def _major_of(version: str) -> str:
    match = re.match(r"\d+", version)
    return match.group() if match else version


def detect_dependency(type_: str | None, scope: str | None, text: str) -> DependencyBump | None:
    scoped = type_ == "deps" or (scope or "").lower() in _DEPENDENCY_SCOPES
    full = _BUMP_FROM_TO_RE.search(text)
    partial = None if full else _BUMP_TO_RE.search(text)
    if not scoped and not ((full or partial) and type_ in (None, "build", "chore", "ci")):
        return None
    if full:
        major = _major_of(full["old"]) != _major_of(full["new"])
        return DependencyBump(full["name"], full["old"], full["new"], major)
    flagged = bool(re.search(r"(?<!non-)\bmajor\b", text, re.IGNORECASE))
    if partial:
        bare_major = re.fullmatch(r"\d+", partial["new"]) is not None
        return DependencyBump(partial["name"], None, partial["new"], bare_major or flagged)
    return DependencyBump(major=flagged)


def _is_security(type_: str | None, scope: str | None, subject: str, body: str) -> bool:
    if type_ == "security" or (scope or "").lower() in {"security", "sec"}:
        return True
    if type_ in {"docs", "test", "ci", "style"}:
        return False
    if _ADVISORY_RE.search(subject) or _ADVISORY_RE.search(body):
        return True
    return type_ in (None, "fix") and bool(_SECURITY_WORD_RE.search(subject))


def _breaking_notes(body: str) -> list[str]:
    notes: list[list[str]] = []
    current: list[str] | None = None
    for line in body.splitlines():
        match = _BREAKING_RE.match(line.strip())
        if match:
            current = [match["value"].strip()]
            notes.append(current)
        elif current is not None:
            if not line.strip() or _TRAILER_RE.match(line) or _is_migration_marker(line):
                current = None
            else:
                current.append(line.strip())
    return [text for note in notes if (text := " ".join(part for part in note if part))]


def has_instruction(text: str) -> bool:
    return bool(_INSTRUCTION_RE.search(text))


def _categorize(change: Change, *, security: bool) -> Category:
    if change.breaking:
        return Category.BREAKING
    if security:
        return Category.SECURITY
    if change.dependency is not None:
        return Category.DEPENDENCY
    by_type = {"feat": Category.FEATURE, "fix": Category.FIX, "perf": Category.PERFORMANCE}
    if change.type in by_type:
        return by_type[change.type]
    return Category.OTHER if change.type in (None, "revert") else Category.INTERNAL


def parse_commit(commit: Commit) -> Change:
    subject = commit.subject.strip()
    pr: int | None = None
    suffix = _PR_SUFFIX_RE.search(subject)
    if suffix:
        pr = int(suffix["number"])
        subject = subject[: suffix.start()].rstrip()
    type_: str | None = None
    scope: str | None = None
    description = subject
    bang = False
    header = _HEADER_RE.match(subject)
    if header:
        candidate = TYPE_ALIASES.get(header["type"].lower(), header["type"].lower())
        if candidate in KNOWN_TYPES:
            type_ = candidate
            scope = (header["scope"] or "").strip() or None
            description = header["desc"].strip()
            bang = bool(header["bang"])
    reverts: str | None = None
    reverts_pr: int | None = None
    if type_ == "revert" or _GIT_REVERT_RE.match(subject):
        type_ = "revert"
        by_sha = _REVERTED_SHA_RE.search(commit.body)
        by_pr = _REVERTED_PR_RE.search(commit.body)
        reverts = by_sha.group(1) if by_sha else None
        reverts_pr = int(by_pr.group(1)) if by_pr else None
    elif _AUTOSQUASH_RE.match(subject):
        type_ = "chore"
    notes = _breaking_notes(commit.body)
    refs: list[int] = [pr] if pr is not None else []
    for number in _REF_RE.findall(f"{subject}\n{commit.body}"):
        if int(number) not in refs:
            refs.append(int(number))
    co_authors = [
        match["name"].strip() for line in commit.body.splitlines() if (match := _CO_AUTHOR_RE.match(line.strip()))
    ]
    change = Change(
        commit=commit,
        type=type_,
        scope=scope,
        description=description,
        breaking=bang or bool(notes),
        breaking_notes=notes,
        pr=pr,
        refs=refs,
        dependency=detect_dependency(type_, scope, description),
        reverts=reverts,
        reverts_pr=reverts_pr,
        co_authors=co_authors,
    )
    change.category = _categorize(change, security=_is_security(type_, scope, subject, commit.body))
    if change.breaking:
        _note_from_text(change, commit.body, "commit message")
    return change


def cancel_reverts(changes: Sequence[Change]) -> int:
    position = {change.commit.sha: index for index, change in enumerate(changes)}

    def find(change: Change) -> Change | None:
        if change.type != "revert":
            return None
        if change.reverts:
            return next((c for c in changes if c.commit.sha.startswith(change.reverts)), None)
        older = changes[position[change.commit.sha] + 1 :]
        if change.reverts_pr is not None:
            return next((c for c in older if c.pr == change.reverts_pr), None)
        quoted = _GIT_REVERT_RE.match(change.commit.subject)
        if quoted is None:
            return None
        subject = quoted["subject"]
        return next((c for c in older if subject in (c.commit.subject, _PR_SUFFIX_RE.sub("", c.commit.subject))), None)

    for change in reversed(changes):
        target = find(change)
        if target is None:
            continue
        change.cancelled = True
        target.reverted_by = change.commit.sha
        reverted = True
        while (inner := find(target)) is not None:
            target = inner
            reverted = not reverted
        target.cancelled = reverted
    return sum(1 for change in changes if change.cancelled)


# ---------------------------------------------------------------------------
# Migration extraction
# ---------------------------------------------------------------------------

_MIGRATION_WORDS: str = (
    r"(?:migration|migrating|migrate|upgrade|upgrading|how\s+to\s+(?:upgrade|migrate))"
    r"(?:\s+(?:notes?|guide|instructions?|path|steps))?"
)
_MIGRATION_HEADING_RE = re.compile(
    rf"^\s{{0,3}}(?:#{{1,6}}\s+{_MIGRATION_WORDS}\s*:?" rf"|(?:\*\*|__){_MIGRATION_WORDS}\s*:?(?:\*\*|__)\s*:?)\s*$",
    re.IGNORECASE,
)
_MIGRATION_LABEL_RE = re.compile(
    rf"^\s{{0,3}}(?:\*\*|__)?{_MIGRATION_WORDS}\s*(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*(?P<inline>.*)$", re.IGNORECASE
)
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")
_BOLD_HEADING_RE = re.compile(r"^\s*(?:\*\*|__)[^*_]+(?:\*\*|__)\s*:?\s*$")
_MD_BLOCK_RE = re.compile(r"^\s*(?:[-*+>|#]\s|\d+[.)]\s|```|~~~|\||<|!\[)")
_MD_RULE_RE = re.compile(r"^(?:[-*_=]\s*){3,}$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_NO_NOTE = frozenset({"", "none", "n/a", "na", "no", "nothing", "tbd", "todo", "no response", "not applicable"})
_PR_MISSING_RE = re.compile(r"could not resolve to a pullrequest|no pull requests? (?:found|match)", re.IGNORECASE)
_SHA_TOKEN_RE = re.compile(r"\b[0-9a-f]{7,40}\b")


def _is_migration_marker(line: str) -> bool:
    return bool(_MIGRATION_LABEL_RE.match(line) or _MIGRATION_HEADING_RE.match(line))


def _fence_mask(lines: Sequence[str]) -> list[bool]:
    mask: list[bool] = []
    fence = ""
    for line in lines:
        stripped = line.lstrip()
        if fence:
            mask.append(True)
            if stripped.startswith(fence):
                fence = ""
        else:
            fence = stripped[:3] if stripped.startswith(("```", "~~~")) else ""
            mask.append(bool(fence))
    return mask


def _migration_blocks(lines: Sequence[str]) -> list[tuple[int, int, str]]:
    code = _fence_mask(lines)
    blocks: list[tuple[int, int, str]] = []
    index = 0
    while index < len(lines):
        label = None if code[index] else _MIGRATION_LABEL_RE.match(lines[index])
        if code[index] or not (label or _MIGRATION_HEADING_RE.match(lines[index])):
            index += 1
            continue
        inline = label["inline"].strip() if label else ""
        collected = [inline] if inline else []
        end = index + 1
        while end < len(lines):
            follower = lines[end]
            if not code[end] and (
                _MD_HEADING_RE.match(follower)
                or _BOLD_HEADING_RE.match(follower)
                or _TRAILER_RE.match(follower)
                or (inline and not follower.strip())
            ):
                break
            collected.append(follower.rstrip())
            end += 1
        blocks.append((index, end, "\n".join(collected).strip()))
        index = end
    return blocks


def extract_migration_section(text: str) -> str | None:
    lines = _HTML_COMMENT_RE.sub("", text).splitlines()
    for _, _, note in _migration_blocks(lines):
        if note.lower().strip(" \t_*-.") not in _NO_NOTE:
            return note
    return None


def _note_from_text(change: Change, text: str, source: str) -> bool:
    note = extract_migration_section(text)
    if note is None:
        note = next((n for n in _breaking_notes(text) if has_instruction(n)), None)
        source = f"BREAKING CHANGE footer ({source})" if note else source
    if note is None:
        return False
    change.migration = note
    change.migration_source = source
    return True


def _guide_pathspecs(names: Sequence[str]) -> list[str]:
    return [f":(top,icase,glob)**/{name}" for name in names]


def migration_guide_commits(repo: Path, rev_range: RevRange, names: Sequence[str]) -> set[str]:
    if not names:
        return set()
    spec = _range_spec(repo, rev_range)
    proc = run_git(
        repo, ["log", "--no-merges", "--full-history", "--format=%H", spec, "--", *_guide_pathspecs(names)], check=False
    )
    return set(proc.stdout.split()) if proc.returncode == 0 else set()


def migration_file_entry(repo: Path, sha: str, names: Sequence[str]) -> str | None:
    if not names:
        return None
    proc = run_git(
        repo,
        ["show", "--no-color", "--no-ext-diff", "--format=", "--unified=0", sha, "--", *_guide_pathspecs(names)],
        check=False,
    )
    if proc.returncode != 0:
        return None
    added = [
        line[1:].rstrip() for line in proc.stdout.splitlines() if line.startswith("+") and not line.startswith("+++")
    ]
    note = "\n".join(line for line in added if not _MD_HEADING_RE.match(line)).strip()
    return note or None


# ---------------------------------------------------------------------------
# Pull-request enrichment
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    body: str
    url: str = ""


class PullRequestFetcher:
    def __init__(
        self,
        repo: Path,
        *,
        enabled: bool = True,
        limit: int = DEFAULT_PR_LOOKUPS,
        timeout: float = 15.0,
        workers: int = 4,
    ) -> None:

        self._repo = repo
        self._limit = limit
        self._timeout = timeout
        self._workers = max(workers, 1)
        self._cache: dict[int, PullRequest | None] = {}
        self.lookups = 0
        self.status = ""
        if not enabled or limit <= 0:
            self.status = "disabled (--offline)"
        elif shutil.which("gh") is None:
            self.status = "unavailable (gh is not installed)"
        if self.status:
            logger.info("pull-request lookups {}", self.status)

    @property
    def available(self) -> bool:
        return not self.status and self.lookups < self._limit

    def _view(self, number: int) -> tuple[PullRequest | None, str]:

        command = ["gh", "pr", "view", str(number), "--json", "number,title,body,url"]
        logger.debug("$ {}", " ".join(command))
        try:
            proc = subprocess.run(
                command,
                cwd=self._repo,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"},
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None, f"gh did not answer within {self._timeout:g}s"
        except OSError as exc:
            return None, str(exc)
        if proc.returncode != 0:
            if _PR_MISSING_RE.search(proc.stderr):
                return None, ""
            lines = proc.stderr.strip().splitlines()
            return None, lines[0] if lines else f"gh exited with status {proc.returncode}"
        try:
            data = json.loads(proc.stdout)
            pull = PullRequest(
                number=int(data.get("number", number)),
                title=str(data.get("title") or ""),
                body=str(data.get("body") or ""),
                url=str(data.get("url") or ""),
            )
        except (ValueError, AttributeError, TypeError) as exc:
            return None, f"unexpected output from gh: {exc}"
        return pull, ""

    def _store(self, number: int, pull: PullRequest | None, error: str) -> None:
        self.lookups += 1
        self._cache[number] = pull
        if error and not self.status:
            self.status = f"unavailable ({error})"
            logger.warning("pull-request lookups {}; continuing without them", self.status)
        elif pull is None and not error:
            logger.debug("#{} is not a pull request", number)

    def fetch_many(self, numbers: Sequence[int]) -> dict[int, PullRequest]:

        from concurrent.futures import ThreadPoolExecutor

        wanted = [number for number in dict.fromkeys(numbers) if number not in self._cache]
        wanted = wanted[: max(self._limit - self.lookups, 0)]
        if wanted and not self.status:
            self._store(wanted[0], *self._view(wanted[0]))
        if len(wanted) > 1 and not self.status:
            with ThreadPoolExecutor(max_workers=self._workers) as pool:
                for number, outcome in zip(wanted[1:], pool.map(self._view, wanted[1:]), strict=True):
                    self._store(number, *outcome)
        return {n: pull for n in numbers if (pull := self._cache.get(n)) is not None}

    def fetch(self, number: int) -> PullRequest | None:
        return self.fetch_many([number]).get(number)


def summarize_description(body: str, *, limit: int = 280) -> str | None:
    lines = _HTML_COMMENT_RE.sub("", body).splitlines()
    hidden = _fence_mask(lines)
    for start, end, _ in _migration_blocks(lines):
        hidden[start:end] = [True] * (end - start)
    paragraph: list[str] = []
    in_block = False
    for line, skip in zip(lines, hidden, strict=True):
        text = line.strip()
        heading = _MD_HEADING_RE.match(line) or _BOLD_HEADING_RE.match(line)
        structure = not heading and (_MD_BLOCK_RE.match(line) or _MD_RULE_RE.match(text))
        if skip or not text or heading or structure or _TRAILER_RE.match(text):
            if paragraph:
                break
            in_block = bool(structure) and not skip
        elif not in_block and (paragraph or not line.startswith(("    ", "\t"))):
            paragraph.append(text)
    if not paragraph:
        return None
    summary = " ".join(paragraph)
    return summary if len(summary) <= limit else summary[: limit - 1].rstrip() + "…"


def _documents(commit: Change, target: Change) -> bool:
    if target.pr is not None and target.pr in commit.refs:
        return True
    message = f"{commit.commit.subject}\n{commit.commit.body}"
    return any(target.commit.sha.startswith(token) for token in _SHA_TOKEN_RE.findall(message))


def enrich_changes(
    repo: Path,
    rev_range: RevRange,
    changes: Sequence[Change],
    fetcher: PullRequestFetcher | None,
    migration_files: Sequence[str] = DEFAULT_MIGRATION_FILES,
) -> None:
    guides = migration_guide_commits(repo, rev_range, migration_files)
    entries: dict[str, str | None] = {}
    followups = [c for c in changes if c.commit.sha in guides and not c.cancelled and not c.breaking]

    def entry(sha: str) -> str | None:
        if sha not in entries:
            entries[sha] = migration_file_entry(repo, sha, migration_files)
        return entries[sha]

    def from_guide(change: Change) -> None:
        if not change.breaking or change.migration or change.cancelled:
            return
        if change.commit.sha in guides and (note := entry(change.commit.sha)):
            change.migration = note
            change.migration_source = "migration guide"
            return
        for other in followups:
            if _documents(other, change) and (note := entry(other.commit.sha)):
                change.migration = note
                change.migration_source = f"migration guide ({other.commit.short})"
                return

    for change in changes:
        from_guide(change)

    if fetcher is None or not fetcher.available:
        return
    background = (Category.DEPENDENCY, Category.INTERNAL)
    candidates = [
        change
        for change in sorted(changes, key=lambda c: CATEGORY_RANK[c.category])
        if change.pr is not None and not change.cancelled and change.category not in background
    ]
    pulls = fetcher.fetch_many([c.pr for c in candidates if c.pr is not None])
    for change in candidates:
        pull = pulls.get(change.pr) if change.pr is not None else None
        if pull is None:
            continue
        notes = _breaking_notes(pull.body)
        if notes and not change.breaking:
            logger.info("{} is breaking according to PR #{}", change.commit.short, pull.number)
            change.breaking = True
            change.category = Category.BREAKING
        change.breaking_notes.extend(note for note in notes if note not in change.breaking_notes)
        if change.breaking and not change.migration:
            _note_from_text(change, pull.body, f"PR #{pull.number}")
            from_guide(change)
        summary = summarize_description(pull.body)
        if summary and summary.lower().rstrip(".") != change.description.lower().rstrip("."):
            change.detail = summary


# ---------------------------------------------------------------------------
# Public Python API diff
# ---------------------------------------------------------------------------

_NON_API_TOP_DIRS = frozenset({"docs", "doc", "examples", "example", "scripts", "benchmarks", "tools", "build", "dist"})
_NON_API_DIRS = frozenset({"tests", "test"})
_NON_API_MODULES = frozenset({"setup", "conftest", "noxfile", "fabfile"})
_MOVABLE_KINDS = frozenset({"function", "class", "constant"})
_OPAQUE_KINDS = frozenset({"import", "name"})


@dataclass(frozen=True)
class Param:
    name: str
    kind: str
    required: bool
    default: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Symbol:
    qualname: str
    kind: str
    module: str
    parent: str | None = None
    params: tuple[Param, ...] | None = None
    fingerprint: str = ""
    origin: str = ""
    target: str | None = None

    @property
    def name(self) -> str:
        return self.qualname.rsplit(".", 1)[-1]

    @property
    def definition(self) -> str:
        return self.origin or self.qualname

    @property
    def signature(self) -> str:
        return format_signature(self.params) if self.params is not None else ""


@dataclass
class ApiSnapshot:
    symbols: dict[str, Symbol] = field(default_factory=dict)
    modules: set[str] = field(default_factory=set)
    skipped: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ApiChange:
    change: str
    kind: str
    name: str
    new_name: str | None = None
    old_signature: str = ""
    new_signature: str = ""
    detail: str = ""
    breaking: bool = True
    aliases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "change": self.change,
            "kind": self.kind,
            "name": self.name,
            "new_name": self.new_name,
            "old_signature": self.old_signature,
            "new_signature": self.new_signature,
            "detail": self.detail,
            "breaking": self.breaking,
            "aliases": list(self.aliases),
        }


@dataclass
class _ClassScan:
    members: dict[str, Symbol] = field(default_factory=dict)
    bases: list[str] = field(default_factory=list)
    init: tuple[Param, ...] | None = None


@dataclass
class _ModuleScan:
    name: str
    is_package: bool
    names: dict[str, Symbol] = field(default_factory=dict)
    classes: dict[str, _ClassScan] = field(default_factory=dict)
    exported: set[str] | None = None
    stars: list[tuple[str, bool]] = field(default_factory=list)
    reexports: set[str] = field(default_factory=set)


def format_signature(params: Sequence[Param]) -> str:
    parts: list[str] = []
    star_written = False
    for index, param in enumerate(params):
        text = param.name if param.default is None else f"{param.name}={param.default}"
        if param.kind == "var-positional":
            text = f"*{param.name}"
            star_written = True
        elif param.kind == "var-keyword":
            text = f"**{param.name}"
        elif param.kind == "keyword-only" and not star_written:
            parts.append("*")
            star_written = True
        parts.append(text)
        last_positional_only = param.kind == "positional-only" and (
            index + 1 == len(params) or params[index + 1].kind != "positional-only"
        )
        if last_positional_only:
            parts.append("/")
    return f"({', '.join(parts)})"


def _default_text(node: ast.expr | None) -> str | None:
    if node is None:
        return None
    text = ast.unparse(node)
    return text if len(text) <= 24 else "..."


def _params(args: ast.arguments, *, drop_first: bool) -> tuple[Param, ...]:
    positional = [*args.posonlyargs, *args.args]
    first_default = len(positional) - len(args.defaults)
    params: list[Param] = []
    for index, arg in enumerate(positional):
        kind = "positional-only" if index < len(args.posonlyargs) else "positional"
        default = args.defaults[index - first_default] if index >= first_default else None
        params.append(Param(arg.arg, kind, default is None, _default_text(default)))
    if drop_first and params:
        params = params[1:]
    if args.vararg:
        params.append(Param(args.vararg.arg, "var-positional", required=False))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        params.append(Param(arg.arg, "keyword-only", default is None, _default_text(default)))
    if args.kwarg:
        params.append(Param(args.kwarg.arg, "var-keyword", required=False))
    return tuple(params)


def _without_docstring(body: Sequence[ast.stmt]) -> Sequence[ast.stmt]:
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        return body[1:] if isinstance(body[0].value.value, str) else body
    return body


def _fingerprint(nodes: Iterable[ast.AST]) -> str:

    dump = "".join(ast.dump(node) for node in nodes)
    if len(dump) < 120:
        return ""
    return hashlib.sha1(dump.encode("utf-8"), usedforsecurity=False).hexdigest()


def _dotted_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    if isinstance(node, ast.Subscript):
        return _dotted_name(node.value)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else ""
    return ""


def _decorator_names(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> set[str]:
    names = {_dotted_name(decorator).rsplit(".", 1)[-1] for decorator in node.decorator_list}
    return names - {""}


def _statements(body: Sequence[ast.stmt]) -> Iterator[ast.stmt]:
    for node in body:
        if isinstance(node, ast.If):
            yield from _statements([*node.body, *node.orelse])
        elif isinstance(node, ast.Try):
            handlers = [stmt for handler in node.handlers for stmt in handler.body]
            yield from _statements([*node.body, *handlers, *node.orelse, *node.finalbody])
        else:
            yield node


def _assigned_names(node: ast.stmt) -> list[str]:
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    names: list[str] = []
    for target in targets:
        elements = target.elts if isinstance(target, ast.Tuple | ast.List) else [target]
        names.extend(element.id for element in elements if isinstance(element, ast.Name))
    return names


def _declared_all(tree: ast.Module) -> set[str] | None:
    exported: set[str] = set()
    found = False
    for node in _statements(tree.body):
        value: ast.expr | None = None
        if isinstance(node, ast.Assign | ast.AnnAssign) and "__all__" in _assigned_names(node):
            value = node.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            value = node.value if node.target.id == "__all__" else None
        if value is None:
            continue
        found = True
        for sequence in ast.walk(value):
            if isinstance(sequence, ast.List | ast.Tuple | ast.Set):
                exported.update(
                    element.value
                    for element in sequence.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                )
    return exported if found and exported else None


def _keyword_flag(call: ast.expr | None, name: str) -> bool | None:
    if not isinstance(call, ast.Call):
        return None
    for keyword in call.keywords:
        if keyword.arg == name and isinstance(keyword.value, ast.Constant):
            return keyword.value.value if isinstance(keyword.value.value, bool) else None
    return None


def _dataclass_params(node: ast.ClassDef) -> tuple[Param, ...] | None:
    decorator = next((d for d in node.decorator_list if _dotted_name(d).rsplit(".", 1)[-1] == "dataclass"), None)
    if decorator is None or node.bases or _keyword_flag(decorator, "init") is False:
        return None
    keyword_only = _keyword_flag(decorator, "kw_only") is True
    params: list[Param] = []
    for item in node.body:
        if not isinstance(item, ast.AnnAssign) or not isinstance(item.target, ast.Name):
            continue
        annotation = ast.unparse(item.annotation)
        if "ClassVar" in annotation:
            continue
        if annotation.endswith("KW_ONLY"):
            keyword_only = True
            continue
        value = item.value
        required = value is None
        default = _default_text(value)
        field_keyword_only = keyword_only
        if isinstance(value, ast.Call) and _dotted_name(value).rsplit(".", 1)[-1] == "field":
            if _keyword_flag(value, "init") is False:
                continue
            options = {keyword.arg: keyword.value for keyword in value.keywords if keyword.arg}
            required = "default" not in options and "default_factory" not in options
            default = None if required else _default_text(options.get("default")) or "..."
            flag = _keyword_flag(value, "kw_only")
            field_keyword_only = keyword_only if flag is None else flag
        kind = "keyword-only" if field_keyword_only else "positional"
        params.append(Param(item.target.id, kind, required, default))
    params.sort(key=lambda param: param.kind == "keyword-only")
    return tuple(params)


def _scan_class(node: ast.ClassDef, qualname: str, module: str) -> _ClassScan:
    scan = _ClassScan(bases=[name for base in node.bases if (name := _dotted_name(base))])
    for item in node.body:
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            decorators = _decorator_names(item)
            if item.name == "__init__":
                scan.init = _params(item.args, drop_first=True)
            if item.name.startswith("_") or decorators & {"setter", "deleter", "getter"}:
                continue
            path = f"{qualname}.{item.name}"
            if decorators & {"property", "cached_property"}:
                scan.members[item.name] = Symbol(path, "attribute", module, qualname)
            else:
                scan.members[item.name] = Symbol(
                    path,
                    "method",
                    module,
                    qualname,
                    _params(item.args, drop_first="staticmethod" not in decorators),
                    _fingerprint([item.args, *_without_docstring(item.body)]),
                )
        else:
            for name in _assigned_names(item):
                if not name.startswith("_"):
                    scan.members[name] = Symbol(f"{qualname}.{name}", "attribute", module, qualname)
    if scan.init is None:
        scan.init = _dataclass_params(node)
    return scan


def _import_source(package: str, level: int, module: str | None) -> str | None:
    if level == 0:
        return module
    parts = package.split(".") if package else []
    if level - 1 > len(parts):
        return None
    base = parts[: len(parts) - (level - 1)]
    return ".".join([*base, *([module] if module else [])]) or None


def _scan_module(module: str, source: str | bytes, *, is_package: bool) -> _ModuleScan:
    tree = ast.parse(source)
    scan = _ModuleScan(module, is_package, exported=_declared_all(tree))
    package = module if is_package else module.rpartition(".")[0]
    top_level = module.split(".", maxsplit=1)[0]
    for node in _statements(tree.body):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            scan.names[node.name] = Symbol(
                f"{module}.{node.name}",
                "function",
                module,
                params=_params(node.args, drop_first=False),
                fingerprint=_fingerprint([node.args, *_without_docstring(node.body)]),
            )
        elif isinstance(node, ast.ClassDef):
            qualname = f"{module}.{node.name}"
            details = _scan_class(node, qualname, module)
            scan.classes[node.name] = details
            scan.names[node.name] = Symbol(
                qualname, "class", module, params=details.init, fingerprint=_fingerprint(_without_docstring(node.body))
            )
        elif isinstance(node, ast.ImportFrom):
            origin = _import_source(package, node.level, node.module)
            if origin is None:
                continue
            publishes = is_package and (node.level > 0 or origin.split(".")[0] == top_level)
            for alias in node.names:
                if alias.name == "*":
                    scan.stars.append((origin, publishes))
                    continue
                local = alias.asname or alias.name
                scan.names[local] = Symbol(f"{module}.{local}", "import", module, target=f"{origin}.{alias.name}")
                if publishes:
                    scan.reexports.add(local)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                target = alias.name if alias.asname else local
                scan.names[local] = Symbol(f"{module}.{local}", "import", module, target=target)
        else:
            for name in _assigned_names(node):
                if name != "__all__":
                    scan.names[name] = Symbol(f"{module}.{name}", "constant", module)
    return scan


def _public_names(scan: _ModuleScan) -> set[str]:
    if scan.exported is not None:
        return set(scan.exported)
    return {
        name
        for name, symbol in scan.names.items()
        if not name.startswith("_") and (symbol.kind != "import" or name in scan.reexports)
    }


def _expand_star_imports(scans: dict[str, _ModuleScan]) -> None:
    done: set[str] = set()

    def expand(name: str, stack: tuple[str, ...]) -> None:
        if name in done or name in stack:
            return
        scan = scans[name]
        for source, publishes in scan.stars:
            if source not in scans:
                continue
            expand(source, (*stack, name))
            for local in sorted(_public_names(scans[source])):
                if local in scan.names or local not in scans[source].names:
                    continue
                scan.names[local] = Symbol(f"{name}.{local}", "import", name, target=f"{source}.{local}")
                if publishes:
                    scan.reexports.add(local)
        done.add(name)

    for name in list(scans):
        expand(name, ())


def _resolve(scans: dict[str, _ModuleScan], symbol: Symbol) -> Symbol | None:
    seen: set[str] = set()
    while symbol.kind == "import":
        target = symbol.target
        if not target or target in seen:
            return None
        seen.add(target)
        module, _, local = target.rpartition(".")
        scan = scans.get(module)
        if scan is not None and local in scan.names:
            symbol = scan.names[local]
        elif target in scans:
            return Symbol(target, "module", target)
        else:
            return None
    return symbol


def _lookup(scans: dict[str, _ModuleScan], module: str, dotted: str) -> Symbol | None:
    first, _, rest = dotted.partition(".")
    scan = scans.get(module)
    bound = scan.names.get(first) if scan else None
    found = _resolve(scans, bound) if bound else None
    if found is None or not rest:
        return found
    return _lookup(scans, found.qualname, rest) if found.kind == "module" else None


def _class_api(
    scans: dict[str, _ModuleScan], module: str, name: str, seen: frozenset[str] = frozenset()
) -> tuple[dict[str, Symbol], tuple[Param, ...] | None]:
    details = scans[module].classes.get(name)
    if details is None:
        return {}, None
    members = dict(details.members)
    init = details.init
    for base in details.bases:
        found = _lookup(scans, module, base)
        if found is None or found.kind != "class" or found.qualname in seen:
            continue
        inherited, inherited_init = _class_api(scans, found.module, found.name, seen | {f"{module}.{name}"})
        for member_name, member in inherited.items():
            members.setdefault(member_name, member)
        if init is None:
            init = inherited_init
    return members, init


def is_public_module(module: str) -> bool:
    return not any(part.startswith("_") for part in module.split("."))


def _public_api(scans: dict[str, _ModuleScan]) -> ApiSnapshot:

    import dataclasses

    snapshot = ApiSnapshot()
    for scan in scans.values():
        if not is_public_module(scan.name):
            continue
        snapshot.modules.add(scan.name)
        for local in _public_names(scan):
            path = f"{scan.name}.{local}"
            bound = scan.names.get(local)
            if bound is None:
                if path not in scans:
                    snapshot.symbols[path] = Symbol(path, "name", scan.name)
                continue
            found = _resolve(scans, bound)
            if found is None:
                snapshot.symbols[path] = Symbol(path, "import", scan.name)
                continue
            if found.kind == "module":
                continue
            members: dict[str, Symbol] = {}
            params = found.params
            if found.kind == "class":
                members, params = _class_api(scans, found.module, found.name)
            snapshot.symbols[path] = dataclasses.replace(
                found, qualname=path, module=scan.name, params=params, origin=found.qualname
            )
            for member_name, member in members.items():
                snapshot.symbols[f"{path}.{member_name}"] = dataclasses.replace(
                    member, qualname=f"{path}.{member_name}", module=scan.name, parent=path, origin=member.qualname
                )
    return snapshot


def extract_api(module: str, source: str, *, is_package: bool = False) -> dict[str, Symbol]:
    scan = _scan_module(module, source, is_package=is_package)
    return _public_api({module: scan}).symbols


def module_name(path: str) -> str | None:

    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or not all(part.isidentifier() for part in parts):
        return None
    if parts[0] in _NON_API_TOP_DIRS or any(part in _NON_API_DIRS for part in parts):
        return None
    last = parts[-1]
    if last in _NON_API_MODULES or last.startswith("test_") or last.endswith("_test"):
        return None
    return ".".join(parts)


def read_python_sources(repo: Path, ref: str) -> Iterator[tuple[str, bytes]]:

    import tarfile
    import tempfile

    repo = repository_root(repo)
    command = ["git", "archive", "--format=tar", resolve_commit(repo, ref), "--", "*.py"]
    logger.debug("$ {}", " ".join(command))
    with tempfile.TemporaryFile() as errors:
        try:
            proc = subprocess.Popen(command, cwd=repo, stdout=subprocess.PIPE, stderr=errors, env=_git_env())
        except OSError as exc:
            msg = f"cannot run git in {repo}: {exc}"
            raise GitError(msg) from exc
        assert proc.stdout is not None
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                for member in archive:
                    if member.isfile() and member.name.endswith(".py"):
                        handle = archive.extractfile(member)
                        if handle is not None:
                            yield member.name, handle.read()
        except tarfile.TarError as exc:
            logger.debug("git archive {} produced no usable tar stream: {}", ref, exc)
        finally:
            proc.stdout.close()
            status = proc.wait()
        if status != 0:
            errors.seek(0)
            message = errors.read().decode("utf-8", "replace").strip()
            if "did not match any files" not in message:
                msg = f"git archive {ref} failed: {message}"
                raise GitError(msg)


def _import_root(path: str, files: set[str]) -> str:
    root = path
    while root and f"{root}/__init__.py" in files:
        root = root.rpartition("/")[0]
    return root


def snapshot_api(repo: Path, ref: str, paths: Sequence[str] = ()) -> ApiSnapshot:
    sources = dict(read_python_sources(repo, ref))
    files = set(sources)
    prefixes = [path.strip("/") for path in paths if path.strip("/")] or [""]
    roots = [(prefix, _import_root(prefix, files)) for prefix in prefixes]
    scans: dict[str, _ModuleScan] = {}
    skipped: list[str] = []
    for path, content in sources.items():
        root = next((r for prefix, r in roots if not prefix or path.startswith(f"{prefix}/")), None)
        if root is None:
            continue
        module = module_name(path[len(root) + 1 :] if root else path)
        if module is None:
            continue
        try:
            scans[module] = _scan_module(module, content, is_package=path.endswith("__init__.py"))
        except (SyntaxError, ValueError, RecursionError) as exc:
            logger.warning("{}:{} cannot be parsed and is ignored: {}", ref, path, exc)
            skipped.append(path)
    _expand_star_imports(scans)
    snapshot = _public_api(scans)
    snapshot.skipped = skipped
    return snapshot


def _listed(names: Sequence[str], noun: str) -> str:
    quoted = ", ".join(f"`{name}`" for name in names)
    return f"{noun}{'s' if len(names) > 1 else ''} {quoted}"


def compare_params(old: Sequence[Param], new: Sequence[Param]) -> tuple[list[str], list[str]]:
    variadic = {"var-positional", "var-keyword"}
    positional = {"positional-only", "positional"}
    old_by = {p.name: p for p in old if p.kind not in variadic}
    new_by = {p.name: p for p in new if p.kind not in variadic}
    breaking: list[str] = []
    compatible: list[str] = []
    old_positional = [p.name for p in old if p.kind in positional]
    new_positional = [p.name for p in new if p.kind in positional]
    gone = [name for name in old_by if name not in new_by]
    fresh = [name for name in new_by if name not in old_by]
    renamed: dict[str, str] = {}
    if len(gone) == 1 and len(fresh) == 1 and gone[0] in old_positional:
        position = old_positional.index(gone[0])
        if position < len(new_positional) and new_positional[position] == fresh[0]:
            renamed[gone[0]] = fresh[0]
            breaking.append(f"parameter `{gone[0]}` renamed to `{fresh[0]}`")
    removed = [name for name in gone if name not in renamed]
    if removed:
        breaking.append(f"{_listed(removed, 'parameter')} removed")
    for name, before in old_by.items():
        after = new_by.get(name)
        if after is None:
            continue
        if after.required and not before.required:
            breaking.append(f"`{name}` is now required")
        if before.kind in positional and after.kind == "keyword-only":
            breaking.append(f"`{name}` is now keyword-only")
        if before.kind != "positional-only" and after.kind == "positional-only":
            breaking.append(f"`{name}` is now positional-only")
        defaults = (before.default, after.default)
        if None not in defaults and "..." not in defaults and before.default != after.default:
            compatible.append(f"default of `{name}` changed from `{before.default}` to `{after.default}`")
    additions = [name for name in fresh if name not in renamed.values()]
    required = [name for name in additions if new_by[name].required]
    optional = [name for name in additions if not new_by[name].required]
    if required:
        breaking.append(_listed(required, "new required parameter"))
    if optional:
        compatible.append(_listed(optional, "new optional parameter"))
    for kind, stars in (("var-positional", "*"), ("var-keyword", "**")):
        had = next((p.name for p in old if p.kind == kind), None)
        if had and not any(p.kind == kind for p in new):
            breaking.append(f"no longer accepts `{stars}{had}`")
    still_positional = [renamed.get(name, name) for name in old_positional]
    if set(still_positional) <= set(new_positional) and new_positional[: len(still_positional)] != still_positional:
        breaking.append("positional parameters changed order")
    return breaking, compatible


def _by_object(symbols: Iterable[Symbol]) -> dict[str, list[Symbol]]:
    groups: dict[str, list[Symbol]] = {}
    for symbol in sorted(symbols, key=lambda s: (s.qualname.count("."), s.qualname)):
        groups.setdefault(symbol.definition, []).append(symbol)
    return groups


def _match_renames(removed: dict[str, Symbol], added: dict[str, Symbol]) -> dict[str, str]:

    old_groups = _by_object(removed.values())
    new_groups = _by_object(added.values())
    old_heads = {origin: group[0] for origin, group in old_groups.items()}
    new_heads = {origin: group[0] for origin, group in new_groups.items()}
    pairs: dict[str, str] = {}
    taken: set[str] = set()

    def pair_unique(key_of: Callable[[Symbol], Hashable | None]) -> None:
        old_index: dict[Hashable, list[str]] = {}
        new_index: dict[Hashable, list[str]] = {}
        for origin, head in old_heads.items():
            if origin not in pairs and (key := key_of(head)) is not None:
                old_index.setdefault(key, []).append(origin)
        for origin, head in new_heads.items():
            if origin not in taken and (key := key_of(head)) is not None:
                new_index.setdefault(key, []).append(origin)
        for key, olds in old_index.items():
            news = new_index.get(key, [])
            if len(olds) == 1 and len(news) == 1:
                pairs[olds[0]] = news[0]
                taken.add(news[0])

    pair_unique(lambda s: (s.kind, s.name) if s.parent is None and s.kind in _MOVABLE_KINDS else None)
    pair_unique(lambda s: (s.kind, s.parent, s.fingerprint) if s.fingerprint else None)
    for origin, head in old_heads.items():
        if origin in pairs or not head.params:
            continue
        place = (head.kind, head.module, head.parent, head.params)
        scored = [
            (difflib.SequenceMatcher(None, head.name, other.name).ratio(), new_origin)
            for new_origin, other in new_heads.items()
            if new_origin not in taken and (other.kind, other.module, other.parent, other.params) == place
        ]
        best = max(scored, default=None)
        if best is not None and best[0] >= 0.6:
            pairs[origin] = best[1]
            taken.add(best[1])
    renames: dict[str, str] = {}
    for old_origin, new_origin in pairs.items():
        targets = new_groups[new_origin]
        for symbol in old_groups[old_origin]:
            same_place = [t for t in targets if (t.module, t.parent) == (symbol.module, symbol.parent)]
            renames[symbol.qualname] = (same_place or targets)[0].qualname
    return renames


def _names_preview(symbols: Sequence[Symbol], limit: int = 4) -> str:
    names = sorted(symbol.name for symbol in symbols)
    listed = ", ".join(names[:limit]) + (", ..." if len(names) > limit else "")
    return f"{_plural(len(names), 'public name')}: {listed}"


def _a(kind: str) -> str:
    return f"{'an' if kind[:1] in 'aeiou' else 'a'} {kind}"


def diff_api(old: ApiSnapshot, new: ApiSnapshot) -> list[ApiChange]:

    import dataclasses

    removed = {path: s for path, s in old.symbols.items() if path not in new.symbols}
    added = {path: s for path, s in new.symbols.items() if path not in old.symbols}
    still: dict[str, str] = {}
    for group in _by_object(s for s in old.symbols.values() if s.parent is None).values():
        alive = [s.qualname for s in group if s.qualname in new.symbols and new.symbols[s.qualname].kind == s.kind]
        if alive:
            still.update({s.qualname: alive[0] for s in group if s.qualname in removed})
    renames = _match_renames({p: s for p, s in removed.items() if p not in still}, added)
    renamed_to = set(renames.values())
    entries: list[tuple[tuple[str, ...], ApiChange]] = []
    collapsed: set[str] = set()
    for module in sorted(old.modules - new.modules):
        members = [s for s in removed.values() if s.module == module and s.parent is None]
        targets = [still.get(s.qualname) or renames.get(s.qualname) for s in members]
        destinations = {new.symbols[target].module for target in targets if target}
        count = _plural(len(members), "public name")
        if not members or (any(targets) and not (all(targets) and len(destinations) == 1)):
            continue
        if not any(targets):
            change = ApiChange("removed", "module", module, detail=_names_preview(members))
        elif all(s.qualname in still for s in members):
            destination = destinations.pop()
            verb = "is" if len(members) == 1 else "are"
            detail = f"its {count} {verb} still available from `{destination}`"
            change = ApiChange("removed", "module", module, destination, detail=detail)
        else:
            change = ApiChange("renamed", "module", module, destinations.pop(), detail=f"{count} moved")
        entries.append(((change.change, "module", module), change))
        collapsed.update(symbol.qualname for symbol in members)
    for path, symbol in sorted(removed.items()):
        if path in collapsed or (symbol.parent and symbol.parent in removed):
            continue
        if path in still:
            detail = f"still available as `{still[path]}`"
            change = ApiChange("removed", symbol.kind, path, still[path], symbol.signature, detail=detail)
        elif path in renames:
            successor = new.symbols[renames[path]]
            notes: list[str] = []
            if symbol.params is not None and successor.params is not None:
                breaking, compatible = compare_params(symbol.params, successor.params)
                notes = [*breaking, *compatible]
            change = ApiChange(
                "renamed",
                symbol.kind,
                path,
                successor.qualname,
                symbol.signature,
                successor.signature,
                "; ".join(notes),
            )
            entries.append((("renamed", symbol.definition, successor.definition), change))
            continue
        else:
            change = ApiChange("removed", symbol.kind, path, None, symbol.signature)
        entries.append((("removed", symbol.definition), change))
    for path in sorted(old.symbols.keys() & new.symbols.keys()):
        before, after = old.symbols[path], new.symbols[path]
        if before.kind in _OPAQUE_KINDS or after.kind in _OPAQUE_KINDS:
            continue
        if before.kind != after.kind:
            change = ApiChange(
                "changed",
                after.kind,
                path,
                detail=f"was {_a(before.kind)}, is now {_a(after.kind)}",
                breaking={before.kind, after.kind} == {"method", "attribute"},
            )
        elif before.params is not None and after.params is not None:
            breaking, compatible = compare_params(before.params, after.params)
            if not breaking and not compatible:
                continue
            change = ApiChange(
                "changed",
                after.kind,
                path,
                None,
                before.signature,
                after.signature,
                "; ".join([*breaking, *compatible]),
                breaking=bool(breaking),
            )
        else:
            continue
        entries.append((("changed", before.definition), change))
    new_modules = new.modules - old.modules
    for module in sorted(new_modules):
        members = [
            s for s in added.values() if s.module == module and s.parent is None and s.qualname not in renamed_to
        ]
        if members:
            change = ApiChange("added", "module", module, detail=_names_preview(members), breaking=False)
            entries.append((("added", "module", module), change))
    for path, symbol in sorted(added.items()):
        if path in renamed_to or symbol.module in new_modules:
            continue
        if symbol.parent and symbol.parent in added:
            continue
        change = ApiChange("added", symbol.kind, path, new_signature=symbol.signature, breaking=False)
        entries.append((("added", symbol.definition), change))
    merged: dict[tuple[str, ...], list[ApiChange]] = {}
    for key, change in entries:
        same = (*key, change.old_signature, change.new_signature, str(change.breaking))
        merged.setdefault(same, []).append(change)
    changes: list[ApiChange] = []
    for duplicates in merged.values():
        duplicates.sort(key=lambda c: (c.name.count("."), c.name))
        aliases = tuple(change.name for change in duplicates[1:])
        changes.append(dataclasses.replace(duplicates[0], aliases=aliases))
    order = {"removed": 0, "renamed": 1, "changed": 2, "added": 3}
    return sorted(changes, key=lambda c: (not c.breaking, order[c.change], c.name))


def api_diff(repo: Path, old_ref: str, new_ref: str, paths: Sequence[str] = ()) -> tuple[list[ApiChange], list[str]]:
    old = snapshot_api(repo, old_ref, paths)
    new = snapshot_api(repo, new_ref, paths)
    logger.info("public API: {} symbols at {}, {} at {}", len(old.symbols), old_ref, len(new.symbols), new_ref)
    return diff_api(old, new), sorted({*old.skipped, *new.skipped})


# ---------------------------------------------------------------------------
# Release notes model
# ---------------------------------------------------------------------------


@dataclass
class Section:
    key: str
    title: str
    items: list[Change] = field(default_factory=list)
    omitted: int = 0


@dataclass
class DependencySummary:
    changes: list[Change] = field(default_factory=list)

    @property
    def major(self) -> list[str]:
        bumps = [change.dependency for change in self.changes if change.dependency]
        return [bump.label for bump in bumps if bump.major]

    @property
    def headline(self) -> str:
        text = _plural(len(self.changes), "dependency update")
        if self.major:
            text += f", including {len(self.major)} major ({', '.join(self.major)})"
        return text


@dataclass
class ReleaseNotes:
    range: RevRange
    audience: Audience
    changes: list[Change] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    dependencies: DependencySummary | None = None
    api_changes: list[ApiChange] = field(default_factory=list)
    api_skipped: list[str] = field(default_factory=list)
    release_commits: int = 0
    web_url: str | None = None
    pr_status: str = ""

    @property
    def active(self) -> list[Change]:
        return [change for change in self.changes if not change.cancelled]

    @property
    def cancelled(self) -> list[Change]:
        return [change for change in self.changes if change.cancelled]

    @property
    def internal(self) -> list[Change]:
        return [change for change in self.active if change.category is Category.INTERNAL]

    @property
    def missing_migrations(self) -> list[Change]:
        return [change for change in self.active if change.breaking and not change.migration]

    @property
    def breaking_api_changes(self) -> list[ApiChange]:
        return [change for change in self.api_changes if change.breaking]

    @property
    def user_facing(self) -> bool:
        visible = {category for category, _ in USER_SECTIONS}
        return bool(self.breaking_api_changes) or any(change.category in visible for change in self.active)

    def counts(self) -> Counter[Category]:
        return Counter(change.category for change in self.active)

    def contributors(self) -> list[str]:
        tally: Counter[str] = Counter()
        for change in self.changes:
            tally[change.commit.author] += 1
            tally.update(change.co_authors)
        people = [item for item in tally.items() if not item[0].endswith("[bot]")]
        return [name for name, _ in sorted(people, key=lambda item: (-item[1], item[0]))]


def allocate_budget(sizes: Sequence[int], budget: int, floor: int = SECTION_FLOOR) -> list[int]:
    shown = [0] * len(sizes)
    remaining = max(budget, 0)
    for index, size in enumerate(sizes):
        shown[index] = min(size, floor, remaining)
        remaining -= shown[index]
    for index, size in enumerate(sizes):
        extra = min(size - shown[index], remaining)
        shown[index] += extra
        remaining -= extra
    return shown


def build_sections(changes: Sequence[Change], audience: Audience, max_items: int) -> list[Section]:
    grouped = {category: [c for c in changes if c.category is category] for category in Category}
    sections = [
        Section(category.value, title, grouped[category]) for category, title in USER_SECTIONS if grouped[category]
    ]
    if max_items > 0:
        protected = {Category.BREAKING.value, Category.SECURITY.value}
        fixed = sum(len(s.items) for s in sections if s.key in protected)
        flexible = [section for section in sections if section.key not in protected]
        shown = allocate_budget([len(s.items) for s in flexible], max_items - fixed)
        for section, count in zip(flexible, shown, strict=True):
            section.omitted = len(section.items) - count
            section.items = section.items[:count]
    if audience is Audience.MAINTAINERS:
        internal = grouped[Category.INTERNAL]
        known = frozenset().union(*(types for _, _, types in INTERNAL_SECTIONS))
        for key, title, types in INTERNAL_SECTIONS:
            catch_all = key == "chore"
            items = [c for c in internal if c.type in types or (catch_all and c.type not in known)]
            if items:
                sections.append(Section(key, title, items))
    return [section for section in sections if section.items or section.omitted]


def build_release_notes(
    repo: Path,
    rev_range: RevRange,
    *,
    audience: Audience = Audience.USERS,
    max_items: int | None = None,
    fetcher: PullRequestFetcher | None = None,
    api: bool = True,
    api_paths: Sequence[str] = (),
    migration_files: Sequence[str] = DEFAULT_MIGRATION_FILES,
) -> ReleaseNotes:
    notes = ReleaseNotes(range=rev_range, audience=audience, web_url=detect_web_url(repo))
    for commit in read_commits(repo, rev_range):
        if is_release_commit(commit.subject):
            notes.release_commits += 1
        else:
            notes.changes.append(parse_commit(commit))
    cancel_reverts(notes.changes)
    enrich_changes(repo, rev_range, notes.changes, fetcher, migration_files)
    if fetcher is not None:
        notes.pr_status = fetcher.status
    if api and rev_range.from_ref:
        notes.api_changes, notes.api_skipped = api_diff(repo, rev_range.from_ref, rev_range.to_ref, api_paths)
    if max_items is None:
        max_items = DEFAULT_USER_BUDGET if audience is Audience.USERS else 0
    notes.sections = build_sections(notes.active, audience, max_items)
    dependencies = [c for c in notes.active if c.category is Category.DEPENDENCY]
    notes.dependencies = DependencySummary(dependencies) if dependencies else None
    logger.info(
        "{}: {} commits, {} shown in {} sections",
        rev_range.spec,
        len(notes.changes),
        sum(len(section.items) for section in notes.sections),
        len(notes.sections),
    )
    return notes


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def mailmap_hints(changes: Sequence[Change]) -> list[str]:
    commits: Counter[tuple[str, str]] = Counter(
        (change.commit.author, change.commit.email.lower()) for change in changes
    )
    identities = list(commits)
    leader = list(range(len(identities)))

    def find(index: int) -> int:
        while leader[index] != index:
            leader[index] = leader[leader[index]]
            index = leader[index]
        return index

    first_seen: dict[tuple[str, str], int] = {}
    for index, (name, email) in enumerate(identities):
        for key in (("name", " ".join(name.lower().split())), ("email", email)):
            if key[1]:
                leader[find(index)] = find(first_seen.setdefault(key, index))
    people: dict[int, list[tuple[str, str]]] = {}
    for index, identity in enumerate(identities):
        people.setdefault(find(index), []).append(identity)
    hints: set[str] = set()
    for group in people.values():
        canonical = max(group, key=lambda identity: commits[identity])
        name, email = canonical
        for identity in group:
            if identity == canonical:
                continue
            if identity[1] == email:
                hints.add(f"{name} <{email}>")
            else:
                hints.add(f"{name} <{email}> <{identity[1]}>")
    return sorted(hints)


_CATEGORY_NOUNS: tuple[tuple[Category, str], ...] = (
    (Category.BREAKING, "breaking change"),
    (Category.SECURITY, "security fix"),
    (Category.FEATURE, "new feature"),
    (Category.FIX, "bug fix"),
    (Category.PERFORMANCE, "performance improvement"),
    (Category.OTHER, "other change"),
)
_API_VERBS: dict[str, str] = {"removed": "Removed", "renamed": "Renamed", "changed": "Changed", "added": "Added"}
_DETAILED_CATEGORIES: tuple[Any, ...] = (Category.BREAKING, Category.SECURITY, Category.FEATURE)
_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)")
_MD_SPECIAL_RE = re.compile(r"(?<!\\)(?:\*|(?<![^\W_])_|_(?![^\W_])|<(?=[A-Za-z/!?]))")
_PLAIN_WORD_RE = re.compile(r"[a-z]+(?![\w(.\-/])")


def _reference(change: Change, web_url: str | None) -> str:
    number = change.pr if change.pr is not None else (change.refs[0] if change.refs else None)
    if number is None:
        return ""
    if web_url:
        kind = "pull" if change.pr is not None else "issues"
        return f" ([#{number}]({web_url}/{kind}/{number}))"
    return f" (#{number})"


def _escape_markdown(text: str) -> str:
    parts: list[str] = []
    position = 0
    for span in _CODE_SPAN_RE.finditer(text):
        parts.append(_MD_SPECIAL_RE.sub(r"\\g<0>", text[position : span.start()]))
        parts.append(span.group())
        position = span.end()
    parts.append(_MD_SPECIAL_RE.sub(r"\\g<0>", text[position:]))
    return "".join(parts)


def _headline(change: Change) -> str:
    text = change.description.strip().rstrip(".")
    if _PLAIN_WORD_RE.match(text):
        text = text[0].upper() + text[1:]
    text = _escape_markdown(text)
    scope = change.scope or ""
    if not scope or scope.lower() in _DEPENDENCY_SCOPES | {"security", "sec"}:
        return text
    return f"**{_escape_markdown(scope)}:** {text}"


def _indent(text: str, prefix: str) -> list[str]:
    lines = text.splitlines() or [""]
    if not any(_MD_BLOCK_RE.match(line) for line in lines):
        return [prefix + " ".join(line.strip() for line in lines if line.strip())]
    return [prefix.rstrip(), "", *(f"    {line}" if line.strip() else "" for line in lines)]


def _bullet(change: Change, notes: ReleaseNotes) -> list[str]:
    maintainers = notes.audience is Audience.MAINTAINERS
    line = f"- {_headline(change)}{_reference(change, notes.web_url)}"
    if maintainers:
        sha = change.commit.short
        if notes.web_url:
            sha = f"[{sha}]({notes.web_url}/commit/{change.commit.sha})"
        line += f" - {sha}, {change.commit.author}"
    lines = [line]
    if change.detail and change.category in _DETAILED_CATEGORIES:
        lines.append(f"  - {change.detail}")
    if not change.breaking:
        return lines
    for note in change.breaking_notes:
        if note != change.migration:
            lines.extend(_indent(note, "  - "))
    if change.migration:
        lines.extend(_indent(change.migration, "  - **Migration:** "))
    else:
        where = f"#{change.pr}" if change.pr is not None else f"commit {change.commit.short}"
        who = f"; ask {change.commit.author}" if maintainers else ""
        lines.append(f"  - **Migration:** _no migration note was provided (see {where}{who})._")
    return lines


def _callable_name(name: str, kind: str, signature: str = "") -> str:
    if kind in {"function", "method"}:
        return f"`{name}{signature or '()'}`"
    return f"`{name}{signature}`" if signature else f"`{name}`"


def describe_api_change(change: ApiChange) -> str:
    verb = _API_VERBS[change.change] + (" module" if change.kind == "module" else "")
    if change.change == "renamed":
        new_name = _callable_name(change.new_name or "", change.kind)
        text = f"**{verb}** {_callable_name(change.name, change.kind)} → {new_name}"
    elif change.change == "changed" and change.old_signature != change.new_signature:
        before = _callable_name(change.name, change.kind, change.old_signature)
        after = _callable_name(change.name, change.kind, change.new_signature)
        text = f"**{verb}** {before} → {after}"
    else:
        signature = change.new_signature if change.change == "added" else ""
        text = f"**{verb}** {_callable_name(change.name, change.kind, signature)}"
    if change.detail:
        text += f" - {change.detail}"
    if change.aliases:
        shown = ", ".join(f"`{alias}`" for alias in change.aliases[:3])
        more = f" and {len(change.aliases) - 3} more" if len(change.aliases) > 3 else ""
        text += f" (also {shown}{more})"
    return text


def _api_lines(notes: ReleaseNotes) -> list[str]:
    everything = notes.audience is Audience.MAINTAINERS
    listed = notes.api_changes if everything else notes.breaking_api_changes
    if not listed:
        return []
    limit = len(listed) if everything else API_SECTION_LIMIT
    start = notes.range.from_ref or "the first commit"
    lines = [
        "### How do I upgrade?",
        "",
        f"Public Python API changes between {start} and {notes.range.to_ref}:",
        "",
        *(f"- {describe_api_change(change)}" for change in listed[:limit]),
    ]
    if len(listed) > limit:
        more = _plural(len(listed) - limit, "more API change")
        lines.append(f"- ...and {more} (`{APP_NAME} --api-diff {start}..{notes.range.to_ref}` lists all).")
    return [*lines, ""]


def _intro(notes: ReleaseNotes) -> str:
    since = notes.range.since
    counts = notes.counts()
    background = [
        _plural(counts[Category.INTERNAL], "internal change") if counts[Category.INTERNAL] else "",
        _plural(counts[Category.DEPENDENCY], "dependency update") if counts[Category.DEPENDENCY] else "",
    ]
    background = [part for part in background if part]
    if not notes.active:
        return f"No changes {since}."
    if not notes.user_facing:
        lead = "This release contains" if notes.range.is_release else "So far there are"
        rest = f" {lead} only {_join(background)}." if background else ""
        return f"No user-facing changes {since}.{rest}"
    parts = [_plural(counts[category], noun) for category, noun in _CATEGORY_NOUNS if counts[category]]
    if not parts:
        parts = [_plural(len(notes.breaking_api_changes), "breaking API change")]
    return f"{_join(parts)} {since}."


def render_markdown(notes: ReleaseNotes) -> str:
    maintainers = notes.audience is Audience.MAINTAINERS
    title = notes.range.title + (f" ({notes.range.date})" if notes.range.date else "")
    lines = [f"## {title}", "", _intro(notes), ""]
    nouns: dict[str, str] = {category.value: noun for category, noun in _CATEGORY_NOUNS}
    unlisted: list[str] = []
    api_written = False
    for section in notes.sections:
        noun = nouns.get(section.key, "change")
        if not section.items:
            unlisted.append(_plural(section.omitted, noun))
            continue
        if section.key != Category.BREAKING.value and not api_written:
            lines.extend(_api_lines(notes))
            api_written = True
        lines.extend([f"### {section.title}", ""])
        for change in section.items:
            lines.extend(_bullet(change, notes))
        if section.omitted:
            lines.append(f"- ...and {_plural(section.omitted, f'more {noun}')} not listed here.")
        lines.append("")
    if not api_written:
        lines.extend(_api_lines(notes))
    if notes.dependencies:
        lines.extend(["### Dependencies", "", f"- {notes.dependencies.headline}."])
        if maintainers:
            for change in notes.dependencies.changes:
                lines.extend(f"  {line}" for line in _bullet(change, notes))
        lines.append("")
    internal = notes.internal
    if internal and not maintainers and notes.user_facing:
        kinds = sorted({change.type or "chore" for change in internal})
        unlisted.append(f"{_plural(len(internal), 'internal change')} ({', '.join(kinds)})")
    if unlisted:
        lines.extend([f"_Not listed: {_join(unlisted)}._", ""])
    if maintainers:
        lines.extend(_maintainer_footer(notes))
    return "\n".join(lines).rstrip() + "\n"


def _maintainer_footer(notes: ReleaseNotes) -> list[str]:
    lines: list[str] = []
    reverted = [change for change in notes.cancelled if change.reverted_by]
    if reverted:
        lines.extend(["### Reverted before release", ""])
        lines.extend(
            f"- {_escape_markdown(change.commit.subject)} - {change.commit.short}, "
            f"reverted by {(change.reverted_by or '')[:7]}"
            for change in reverted
        )
        lines.append("")
    contributors = notes.contributors()
    if contributors:
        lines.extend(["### Contributors", "", ", ".join(contributors), ""])
    hints = mailmap_hints(notes.changes)
    if hints:
        lines.extend([
            "_Some people appear under several identities. Adding these lines to `.mailmap` merges them:_",
            "",
            "```",
            *hints,
            "```",
            "",
        ])
    remarks = []
    if notes.release_commits:
        remarks.append(f"{_plural(notes.release_commits, 'release commit')} left out")
    if notes.pr_status and any(change.pr is not None for change in notes.changes):
        remarks.append(f"pull-request descriptions were not used: {notes.pr_status}")
    if notes.api_skipped:
        remarks.append(f"not parsed for the API diff: {', '.join(notes.api_skipped)}")
    if remarks:
        text = "; ".join(remarks)
        lines.extend([f"_{text[:1].upper()}{text[1:]}._", ""])
    return lines


def render_json(notes: ReleaseNotes) -> str:

    counts = notes.counts()
    payload = {
        "title": notes.range.title,
        "from": notes.range.from_ref,
        "to": notes.range.to_ref,
        "date": notes.range.date,
        "audience": notes.audience.value,
        "summary": _intro(notes),
        "user_facing": notes.user_facing,
        "counts": {category.value: counts[category] for category in Category},
        "reverted_before_release": sum(1 for change in notes.cancelled if change.reverted_by),
        "sections": [
            {
                "key": section.key,
                "title": section.title,
                "omitted": section.omitted,
                "items": [change.to_dict() for change in section.items],
            }
            for section in notes.sections
        ],
        "dependencies": (
            {
                "total": len(notes.dependencies.changes),
                "major": notes.dependencies.major,
                "headline": notes.dependencies.headline,
            }
            if notes.dependencies
            else None
        ),
        "api_changes": [change.to_dict() for change in notes.api_changes],
        "missing_migration_notes": [change.to_dict() for change in notes.missing_migrations],
        "contributors": notes.contributors(),
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def render_api_markdown(changes: Sequence[ApiChange], old_ref: str, new_ref: str) -> str:
    lines = [f"## Public API changes: {old_ref}..{new_ref}", ""]
    if not changes:
        lines.append("No public API changes detected.")
    lines.extend(f"- {describe_api_change(change)}" for change in changes)
    return "\n".join(lines) + "\n"


def api_table(changes: Sequence[ApiChange], old_ref: str, new_ref: str) -> Table:

    from rich.text import Text

    table = Table(title=Text(f"Public API changes: {old_ref}..{new_ref}"), title_justify="left", header_style="bold")
    for column in ("Change", "Kind", "Symbol", "Now", "Details"):
        table.add_column(column, overflow="fold")
    styles = {"removed": "red", "renamed": "yellow", "changed": "yellow", "added": "green"}
    for change in changes:
        now = change.new_name or ""
        if change.new_signature:
            now = (change.new_name or change.name) + change.new_signature
        details = [change.detail.replace("`", "") or ("" if change.breaking else "compatible")]
        if change.aliases:
            details.append(f"also {', '.join(change.aliases)}")
        table.add_row(
            Text(change.change, style=styles[change.change] if change.breaking else "green"),
            Text(change.kind),
            Text(change.name + change.old_signature),
            Text(now or "-"),
            Text("; ".join(detail for detail in details if detail)),
        )
    return table


def check_table(missing: Sequence[Change]) -> Table:

    from rich.text import Text

    table = Table(title=Text("Breaking changes without a migration note"), title_justify="left", header_style="bold")
    for column in ("Commit", "Subject", "PR", "Author"):
        table.add_column(column, overflow="fold")
    for change in missing:
        table.add_row(
            Text(change.commit.short, style="red"),
            Text(change.commit.subject),
            Text(f"#{change.pr}" if change.pr is not None else "-"),
            Text(change.commit.author),
        )
    return table


CHECK_ADVICE: str = (
    "Say what users must do, in one of these places:\n"
    "  * a `BREAKING CHANGE:` footer that gives an instruction\n"
    '    (e.g. "BREAKING CHANGE: `--fast` is gone; use `--quick` instead"),\n'
    "  * a `Migration:` paragraph in the commit message or a `## Migration`\n"
    "    section in the pull-request description,\n"
    "  * an entry in MIGRATION.md in the same commit.\n"
    "Already merged? Edit the pull-request description, or add the MIGRATION.md\n"
    'entry in a new commit that names the change ("docs: migration note for #123").'
)


# ---------------------------------------------------------------------------
# CHANGELOG.md insertion
# ---------------------------------------------------------------------------


def _write_text(path: Path, text: str) -> None:
    try:
        path.write_bytes(text.encode("utf-8"))
    except OSError as exc:
        msg = f"cannot write {path}: {exc}"
        raise GitError(msg) from exc


def _marker_line(marker: str) -> re.Pattern[str]:
    return re.compile(rf"^[ \t]*{re.escape(marker)}[ \t]*\r?$", re.MULTILINE)


def _after_line_break(text: str, position: int) -> int:
    for newline in ("\r\n", "\n"):
        if text.startswith(newline, position):
            return position + len(newline)
    return position


def insert_into_changelog(path: Path, block_id: str, markdown: str, *, replace: bool = False) -> str:
    begin = f"<!-- changelog:begin {block_id} -->"
    end = f"<!-- changelog:end {block_id} -->"
    body = markdown.strip().replace("<!-- changelog:", "&lt;!-- changelog:")
    block = f"{begin}\n{body}\n{end}\n"
    if not path.exists():
        _write_text(path, f"# Changelog\n\n{CHANGELOG_MARKER}\n\n{block}")
        return "created"
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {path} as UTF-8 text: {exc} (nothing was written)"
        raise GitError(msg) from exc
    newline = "\r\n" if "\r\n" in text else "\n"
    block = block.replace("\n", newline)
    existing = _marker_line(begin).search(text)
    if existing:
        closing = _marker_line(end).search(text, existing.end())
        if closing is None:
            msg = f"{path} has '{begin}' without a matching end marker"
            raise GitError(msg)
        if not replace:
            msg = f"{path} already has an entry for {block_id}; pass --replace to regenerate it"
            raise GitError(msg)
        rest = text[_after_line_break(text, closing.end()) :]
        _write_text(path, text[: existing.start()] + block + rest)
        return "replaced"
    marker = _marker_line(CHANGELOG_MARKER).search(text)
    if marker is None:
        msg = (
            f"{path} has no '{CHANGELOG_MARKER}' line; add it where new releases "
            f"should be inserted (nothing was written)"
        )
        raise GitError(msg)
    position = _after_line_break(text, marker.end())
    if block_id != UNRELEASED_ID:
        pending = _marker_line(f"<!-- changelog:begin {UNRELEASED_ID} -->").search(text, position)
        closing = _marker_line(f"<!-- changelog:end {UNRELEASED_ID} -->").search(text, position)
        if pending and closing and pending.start() < closing.start() and not text[position : pending.start()].strip():
            position = _after_line_break(text, closing.end())
    before, after = text[:position], text[position:]
    if not before.endswith(newline):
        before += newline
    separator = "" if not after or after.startswith(newline) else newline
    _write_text(path, before + newline + block + separator + after)
    return "inserted"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(add_completion=False, help="Release notes for the people who use the software.")


def _stderr_sink(message: str) -> None:

    sys.stderr.write(message)


def configure_logging(verbosity: int) -> None:
    level = "WARNING" if verbosity <= 0 else "INFO" if verbosity == 1 else "DEBUG"
    logger.remove()
    logger.add(_stderr_sink, level=level, format="<level>{level: <7}</level> {message}", colorize=sys.stderr.isatty())
    logger.enable(__name__)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"{APP_NAME} {__version__}")
        raise typer.Exit(EXIT_OK)


def _fail(message: str) -> typer.Exit:

    from rich.console import Console
    from rich.text import Text

    Console(stderr=True).print(Text(f"error: {message}", style="bold red"), soft_wrap=True)
    return typer.Exit(EXIT_ERROR)


def _emit(text: str, output_format: OutputFormat) -> None:

    from rich.console import Console
    from rich.markdown import Markdown

    if output_format is OutputFormat.TERM:
        Console().print(Markdown(text))
    else:
        typer.echo(text.rstrip("\n"))


def _run_api_diff(repo: Path, spec: str, paths: Sequence[str], output_format: OutputFormat) -> None:

    from rich.console import Console

    old_ref, separator, new_ref = spec.partition("..")
    new_ref = new_ref.lstrip(".")
    if not separator or not old_ref or not new_ref:
        msg = f"--api-diff expects OLD..NEW, got {spec!r}"
        raise GitError(msg)
    resolve_commit(repo, old_ref)
    resolve_commit(repo, new_ref)
    changes, skipped = api_diff(repo, old_ref, new_ref, paths)
    if output_format is OutputFormat.JSON:
        payload = {
            "from": old_ref,
            "to": new_ref,
            "breaking": sum(1 for change in changes if change.breaking),
            "changes": [change.to_dict() for change in changes],
            "skipped": skipped,
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
    elif output_format is OutputFormat.TERM and changes:
        Console().print(api_table(changes, old_ref, new_ref))
    else:
        _emit(render_api_markdown(changes, old_ref, new_ref), output_format)


def _run_check(notes: ReleaseNotes, output_format: OutputFormat) -> int:

    from rich.console import Console
    from rich.text import Text

    missing = notes.missing_migrations
    breaking = [change for change in notes.active if change.breaking]
    undeclared = notes.breaking_api_changes if not breaking else []
    if output_format is OutputFormat.JSON:
        payload = {
            "ok": not missing,
            "range": notes.range.spec,
            "breaking_changes": len(breaking),
            "missing_migration_notes": [change.to_dict() for change in missing],
            "undeclared_api_breaks": [change.to_dict() for change in undeclared],
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return EXIT_CHECK_FAILED if missing else EXIT_OK
    console = Console()
    if undeclared:
        text = (
            f"warning: {_plural(len(undeclared), 'public API change')} can break callers, "
            f"but no commit in {notes.range.spec} is marked as breaking "
            f"(`{APP_NAME} --api-diff` shows them)."
        )
        console.print(Text(text, style="yellow"), soft_wrap=True)
    if not missing:
        if breaking:
            count = _plural(len(breaking), "breaking change")
            text = f"OK: {count} in {notes.range.spec}, all with migration notes."
        else:
            text = f"OK: no breaking changes in {notes.range.spec}."
        console.print(Text(text, style="green"), soft_wrap=True)
        return EXIT_OK
    console.print(check_table(missing))
    if notes.pr_status and any(change.pr is not None for change in missing):
        text = f"Pull-request descriptions were not consulted: {notes.pr_status}."
        console.print(Text(text, style="yellow"), soft_wrap=True)
    console.print(Text(CHECK_ADVICE), soft_wrap=True)
    return EXIT_CHECK_FAILED


@app.command()
def changelog(
    repo: Annotated[
        Path, typer.Option("--repo", "-C", help="Repository to read.", show_default="current directory")
    ] = Path(),
    from_ref: Annotated[
        str | None,
        typer.Option("--from", "-f", help="Start of the range (exclusive).", show_default="previous version tag"),
    ] = None,
    to_ref: Annotated[
        str | None, typer.Option("--to", "-t", help="End of the range (inclusive).", show_default="HEAD")
    ] = None,
    unreleased: Annotated[
        bool, typer.Option("--unreleased", "-u", help="Everything after the latest release tag.")
    ] = False,
    audience: Annotated[
        Audience, typer.Option("--audience", "-a", case_sensitive=False, help="Who the notes are for.")
    ] = Audience.USERS,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", "-F", case_sensitive=False, help="Output format.")
    ] = OutputFormat.MD,
    check: Annotated[
        bool, typer.Option("--check", "-c", help="Exit 1 when a breaking change lacks a migration note (for CI).")
    ] = False,
    api_diff_range: Annotated[
        str | None, typer.Option("--api-diff", "-A", metavar="OLD..NEW", help="Only diff the public Python API.")
    ] = None,
    write: Annotated[
        Path | None,
        typer.Option(
            "--write",
            metavar="FILE",
            help=f"Insert the notes into FILE below '{CHANGELOG_MARKER}' instead of printing them.",
        ),
    ] = None,
    replace: Annotated[
        bool, typer.Option("--replace", help="With --write: regenerate an entry that already exists.")
    ] = False,
    max_items: Annotated[
        int | None,
        typer.Option(
            "--max-items",
            min=0,
            help="Noise budget: maximum number of bullets (0 = unlimited).",
            show_default=f"{DEFAULT_USER_BUDGET} for users, unlimited for maintainers",
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline", envvar="GIT_CHANGELOG_OFFLINE", help="Never call `gh` for pull-request descriptions."
        ),
    ] = False,
    pr_limit: Annotated[
        int,
        typer.Option(
            "--pr-limit", min=0, help="Read at most this many pull-request descriptions, most important changes first."
        ),
    ] = DEFAULT_PR_LOOKUPS,
    api: Annotated[bool, typer.Option("--api/--no-api", help="Include the public API diff in the notes.")] = True,
    api_path: Annotated[
        list[str] | None,
        typer.Option(
            "--api-path",
            metavar="PATH",
            help="Limit the API diff to PATH, relative to the repository root (repeatable).",
        ),
    ] = None,
    migration_file: Annotated[
        list[str] | None,
        typer.Option(
            "--migration-file",
            metavar="NAME",
            help="File whose additions count as migration notes (repeatable).",
            show_default=", ".join(DEFAULT_MIGRATION_FILES),
        ),
    ] = None,
    verbose: Annotated[
        int, typer.Option("--verbose", "-v", count=True, help="Log to stderr (-v info, -vv debug).")
    ] = 0,
    version: Annotated[
        bool, typer.Option("--version", callback=_version_callback, is_eager=True, help="Show the version.")
    ] = False,
) -> None:

    from rich.console import Console
    from rich.text import Text

    del version
    configure_logging(verbose)
    try:
        repo = repository_root(repo)
        if api_diff_range:
            _run_api_diff(repo, api_diff_range, api_path or [], output_format)
            return
        rev_range = resolve_range(repo, from_ref, to_ref, unreleased=unreleased)
        notes = build_release_notes(
            repo,
            rev_range,
            audience=audience,
            max_items=max_items,
            fetcher=PullRequestFetcher(repo, enabled=not offline, limit=pr_limit),
            api=api,
            api_paths=api_path or [],
            migration_files=migration_file or DEFAULT_MIGRATION_FILES,
        )
        if check:
            raise typer.Exit(_run_check(notes, output_format))
        if write is not None:
            block_id = rev_range.title if rev_range.is_release else UNRELEASED_ID
            action = insert_into_changelog(write, block_id, render_markdown(notes), replace=replace)
            Console().print(Text(f"{write}: {action} the entry for {rev_range.title}"), soft_wrap=True)
            return
    except GitError as exc:
        raise _fail(str(exc)) from exc
    if output_format is OutputFormat.JSON:
        typer.echo(render_json(notes))
    else:
        _emit(render_markdown(notes), output_format)


def main() -> None:
    app()


if __name__ == "__main__":
    raise SystemExit(main())
