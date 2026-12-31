#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: pyproj.py, a Python project scaffold/rename CLI with GitHub push.

PURPOSE & SCOPE
- Implement 'scaffold': create a new Python project directory populated with pyproject.toml and
  supporting files (src package or single module, CLI stub, tests, license, pre-commit, CI, docs,
  Docker, repo templates), or rename an existing project (--rename).
- Scaffolding is a dry run by default; --dry-run prints what would be created; real writes happen
  unless --dry-run; git/GitHub side effects only with -g/--git.

CLI SURFACE (exact argparse; parser description exactly: "Scaffold a new Python project or rename
an existing one. Dry-run by default; use --apply / -g for side effects.")
- positional 'pkgname', nargs='?', default None, help "Package name (or old name for --rename)".
- '-V/--scaffold-version': action='version', version "scaffold 2.0.0".
- '-r/--rename NEW' (metavar NEW, default None): "Rename the current (or given) project to NEW".
- '-s/--single-file', '-c/--cython', '-C/--cython-package', '-l/--cli', '-n/--no-cli',
  '-t/--tests', '-N/--no-tests', '-p/--pre-commit', '-o/--no-pre-commit', '-g/--git',
  '-O/--docker', '-y/--py-typed', '-x/--executable', '-m/--module-vars',
  '-Y/--cython-annotate', '-U/--cython-pure-python', '-M/--repo-templates',
  '--ssh-remote', '-B/--no-scrub', '--public', '--no-dotenv', '--check-auth', '--dry-run',
  '-F/--force', '--check-pypi', '-Q/--require-git-clean', '-q/--quiet', '-v/--verbose',
  '-j/--json' (dest json_output), '--no-color', '--tree', '-X/--next-steps', '--interactive',
  '--save-config': all store_true, default False.
- Value options (all default None): '-a/--author', '-e/--email', '-d/--description',
  '-E/--version', '-P/--python', '-u/--url', '-k/--keywords' (help "Comma-separated"),
  '-R/--readme-format' (choices md|rst), '-b/--build-backend' (dest backend),
  '-A/--layout', '-i/--cli-framework', '-T/--tests-framework', '-D/--docs', '-I/--ci',
  '--cython-directives', '-H/--cython-include-dirs', '-G/--git-message', '--initial-tag',
  '-S/--git-user-name', '--git-user-email', '--github-description', '--github-topics',
  '--github-org', '-f/--env-file', '-K/--token-env', '--config', '--profile'.
- Choices constants: backends setuptools|hatchling|flit|poetry-core|pdm-backend; CI github|gitlab|
  none; docs mkdocs|sphinx|none; CLI typer|argparse|click|none; tests pytest|unittest; layouts
  package|single|cython; licenses MIT|Apache-2.0|BSD-3-Clause|GPL-3.0-only|proprietary.
- '-t/--tests', '-p/--pre-commit', '-v/--verbose', '--no-color', '--tree' and '-X/--next-steps'
  are parsed but never consulted by the build/flow logic (preserve: with_tests = not no_tests,
  pre_commit = not no_pre_commit).

CONFIG & ENVIRONMENT
- On import, reconfigure loguru: remove the default handler, add a sys.stderr sink with level
  from env LOGURU_LEVEL (default "INFO") and format
  "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>".
  No log calls are made afterwards.
- ENV_PATH = Path.home()/".env"; DEFAULT_CONFIG_PATH =
  $XDG_CONFIG_HOME (fallback ~/.config) / "scaffold" / "config.toml".
- main() imports load_dotenv (python-dotenv); unless --no-dotenv it calls
  load_dotenv(dotenv_path=args.env_file or ENV_PATH, override=False); with --no-dotenv it pops
  env key SCAFFOLD_NO_DOTENV instead (no-op semantics preserved).
- load_config_file(path, profile): tomllib; missing file -> {}; with profile return
  dict(data["profile"][profile]) (empty when absent); else all top-level non-dict entries.
- apply_config(args, config): for every key in CONFIG_KEYS, if args lacks the attribute or it is
  None, set it to config.get(key, default).
- save_config(args, path, profile): mkdir parents; if profile emit header "[profile.{profile}]";
  write "key = value" for each CONFIG_KEYS key whose getattr is not None and not an empty
  list/string; serialize via _toml_value (bool -> true/false, int -> str, list -> [a, b],
  other -> double-quoted with backslash and quote escaping); atomic_write with trailing newline;
  print "Wrote config to {path}".
- CONFIG_KEYS maps ~40 keys to defaults: author/email/description/license/url/git_message/
  git_user_name/git_user_email/initial_tag/github_description/github_org/token_env ("GITHUB_TOKEN")/
  env_file (str(ENV_PATH)) = ""; version "0.1.0"; python ">=3.12"; keywords/cython_directives/
  cython_include_dirs/github_topics = []; readme_format "md"; backend "setuptools";
  cli_framework "typer"; tests_framework "pytest"; docs "none"; ci "github"; pre_commit True;
  tests True; docker/py_typed/executable/module_vars/cython_annotate/cython_pure_python/
  cython_package/repo_templates/ssh_remote/no_scrub/public/no_dotenv/force/check_pypi/
  require_git_clean False.

FUNCTIONAL REQUIREMENTS - SCAFFOLD FLOW (main)
1. parse args; dotenv; load+apply config; if --interactive (and not --rename/--check-auth)
   prompt_missing() interactively fills author/email/description/license/backend; --save-config
   saves; --check-auth prints "Authenticated as GitHub user: {login}" and returns 0.
2. --rename delegates to do_rename(args) and returns its code.
3. pkgname required: else "Error: pkgname is required (or use --rename)" on stderr, return 1.
4. validate_name(pkgname) (identifier, not reserved when strict); --require-git-clean ->
   check_git_clean(cwd); --check-pypi warns "Warning: PyPI name {name!r} is already taken"
   (stderr) when the name is taken.
5. build ProjectConfig; hard errors (SystemExit): cython layout requires backend setuptools
   ("Error: cython layouts require --build-backend setuptools"); unknown backend; --initial-tag
   without -g ("Error: --initial-tag requires -g/--git").
6. Unless quiet: "Scaffolding {layout} layout for {name!r}"; run scaffold_project(force, dry_run,
   quiet); dry-run prints "[dry-run] Would create project at {root}" and "[dry-run]   + {rel}"
   per rendered file, then (with --json) dumps the result dict as JSON (indent=2) and returns 0.
7. Unless quiet: "Project root: {root}", "  created: {N} file(s)", "    + {rel}" per created file,
   "  skipped (already exist): {N} file(s)" when any skipped.
8. If do_git: get_github_token(cfg.token_env) (SystemExit
   "{env} not found. Add it to {ENV_PATH} or export it, e.g.\n    {env}=ghp_xxx" when unset);
   owner = github_org or authenticated user; get_or_create_github_repo(private=not public,
   description=github_description or description, org=github_org) - prints
   "Repo {owner}/{name} not found, creating ..." on 404; set_github_topics when topics given;
   remote_url = "https://{user}:{token}@github.com/{owner}/{name}.git"; git_init_and_push();
   scrub_remote_token() (always runs; cfg.no_scrub is stored but not consulted); github_url =
   repo["html_url"].
9. --json prints json.dumps(result, indent=2); elif not quiet print_next_steps(cfg, root,
   did_git, github_url) printing: blank line, "Next steps:", "  cd {root.name}",
   "  python -m venv .venv && source .venv/bin/activate", '  pip install -e ".[dev]"',
   "  pre-commit install" (pre_commit), "  pytest" (with_tests),
   "  git init -b main && git add . && git commit -m {git_message!r}" (no git) or
   "  open {github_url}". Return 0.

FUNCTIONAL REQUIREMENTS - RENDERED FILE SET (render_files(cfg) -> dict[Path, str], relative)
- Always: .gitignore (standard Python ignores: __pycache__/, *.py[codz], *$py.class, *.so,
  build/, dist/, eggs/, .eggs/, *.egg-info/, *.egg, MANIFEST, htmlcov/, .tox/, .nox/, .coverage,
  .coverage.*, coverage.xml, .hypothesis/, .pytest_cache/, .env, .envrc, .venv, uv.lock,
  .ruff_cache/, .mypy_cache/, .dmypy.json, dmypy.json, .pyre/, .pytype/, site/),
  README.{readme_format} (md: "# {name}\n\n{description}\n"; rst: title + '=' underline),
  pyproject.toml. backend setuptools adds setup.py (shim "from setuptools import setup\n\n
  setup()\n" for non-cython; full cythonize script otherwise) and setup.cfg.
- pyproject.toml template: [build-system] requires/backend per backend (setuptools ->
  ["setuptools"]/"setuptools.build_meta", hatchling -> ["hatchling"]/"hatchling.build",
  flit -> ["flit_core>=3.2,<4"]/"flit_core.buildapi", poetry-core -> ["poetry-core"]/
  "poetry.core.masonry.api", pdm-backend -> ["pdm-backend"]/"pdm.backend"); [project] with name,
  version, description (if set), readme = "README.{fmt}", requires-python = cfg.python,
  license = {{text = "{license}"}} (if set), authors (name/email/both, if any), keywords (one
  line); [project.urls] Homepage (if url); [project.scripts] {name} = "{name}.cli:main"
  (package layout) or "{name}:main" (other layouts) when with_cli; [project.optional-dependencies]
  dev = ["ruff", "mypy", "pytest"]; hatchling+package adds [tool.hatch.build.targets.wheel]
  packages = ["src/{name}"]; flit+package adds [tool.flit.module] name = "{name}";
  [tool.ruff] line-length = 120 plus target-version = "pyXY" from parse_py_version(cfg.python);
  [tool.mypy] strict = true, warn_unused_ignores/warn_redundant_casts/warn_unreachable = true,
  files = ["src"] (package) or ["{name}.py"]; [tool.pytest.ini_options] testpaths = ["tests"],
  addopts = "-ra -q". Blank line between sections; single trailing newline.
- layout "package": src/{name}/__init__.py ('__version__ = "{version}"'), src/{name}/cli.py when
  with_cli (typer: typer.Typer app + rich Console + @app.command() main printing
  "Hello from {name}" + 'if __name__ == "__main__": app()'; argparse: ArgumentParser(prog=name)
  + print; click: @click.command() + click.echo), src/{name}/py.typed (empty) when py_typed.
- layout "single": {name}.py - optional "#!/usr/bin/env python3" (executable), module docstring
  "{name} -- a single-file Python module.", __version__, then main() per cli_framework (argparse
  plain print; click/cython import their library; typer builds an app) or a bare main() when only
  module_vars, closed by 'if __name__ == "__main__": raise SystemExit(main())'.
- layout "cython": extension ".py" when cython_pure_python else ".pyx"; module content starts
  with "# cython: language_level=3", docstring "{name} -- a Cython extension module.",
  __version__ and a main() printing "Hello from {name}". cython_package puts __init__{ext} (and
  cli{ext} when with_cli) under src/{name}/ plus optional py.typed; otherwise a top-level
  {name}{ext}. setup.py (setuptools backend) becomes a cythonize script: extensions list with
  Extension entries for the module (and .cli when packaged+with_cli), include_dirs from
  cython_include_dirs, compiler_directives = {"language_level": "3", **cython_directives},
  annotate = cython_annotate.
- with_tests: tests/__init__.py (empty) and tests/test_{name}.py - imports {name}.cli (package +
  with_cli), else {name}; has_main = with_cli or module_vars for non-package layouts; pytest
  variant "from X import main" + test_main calling raise SystemExit(main()) or "import X" +
  test_import asserting not None; unittest variant wraps the same in a TestCase class.
- license: LICENSE - MIT or BSD-3-Clause canonical texts formatted with year = current year and
  author (or "The Authors"); any other license value yields a stub
  "Copyright (c) {year} {author}\n\n{license} License\n\n[Please add the license text here]\n".
- pre_commit: .pre-commit-config.yaml with ruff-pre-commit (rev v0.6.9; hooks ruff, ruff-format)
  and pre-commit-hooks (rev v4.6.0; trailing-whitespace, end-of-file-fixer, check-yaml,
  check-toml, check-added-large-files).
- ci github: .github/workflows/ci.yml (name CI; on [push, pull_request]; ubuntu-latest matrix
  python-version ["3.11", "3.12", "3.13"]; checkout@v4, setup-python@v5,
  'pip install -e ".[dev]"', ruff check ., mypy ., pytest); ci gitlab: .gitlab-ci.yml (test job,
  image python:3.12, same script).
- docker: Dockerfile (FROM python:3.12-slim; WORKDIR /app; COPY . .;
  RUN pip install --no-cache-dir -e .; CMD ["{name}"]) and .dockerignore.
- docs mkdocs: mkdocs.yml (site_name, nav Home: index.md, theme material) + docs/index.md
  ("# {name}\n\n{description}\n"); docs sphinx: docs/conf.py (project, release, empty
  extensions/templates_path/exclude_patterns, html_theme "alabaster") + docs/index.rst
  (capitalized title + '=' underline + description).
- repo_templates: .github/ISSUE_TEMPLATE/bug_report.md and feature_request.md (TOML-ish
  front-matter name/about + section prompts), .github/PULL_REQUEST_TEMPLATE.md
  (Summary/Testing/Checklist with unchecked boxes), CONTRIBUTING.md ("# Contributing to {name}"
  + "PRs welcome!"), CODE_OF_CONDUCT.md, SECURITY.md.

FUNCTIONAL REQUIREMENTS - SCAFFOLD WRITE (scaffold_project)
- root = Path.cwd()/cfg.name; render all files; dry-run path returns
  {"root": str(root), "created": [], "skipped": [], "github_url": None} after printing.
- mkdir root; per file mkdir parents; existing files are skipped unless force (recorded in
  "skipped"); new files written with dh.atomic_write(path, content, encoding="utf-8") (atomic
  temp-file + replace write that creates parent dirs); when cfg.executable and the file is the
  top-level {name}.py module, chmod it +x (mode | 0o111). Returns dict with root, created
  (paths relative to root), skipped, github_url None.

FUNCTIONAL REQUIREMENTS - RENAME FLOW (do_rename)
- root = cwd/pkgname (must exist, else stderr "Error: {root} does not exist", return 1) or cwd;
  require pyproject.toml ("Error: {pyproject} not found", 1); old name = [project].name
  ("Error: could not determine project name from {pyproject}", 1); validate_name(new).
- Unchanged name: "Project is already named {new!r}; nothing to do." return 0.
- --dry-run prints "[dry-run] Would rename {old!r} -> {new!r} in {root}", one
  "[dry-run]   mv {rel} -> {new_rel}" per path containing an {old} component, and for a root
  named {old} "[dry-run]   mv {root} -> {root.parent/new}"; return 0.
- Apply: rename_tree(root, old, new) renames (recursively, skipping SKIP_DIRS dirs) every entry
  whose name equals old or old+suffix; a busy target raises SystemExit
  "Error: cannot rename {entry} -> {target}: target exists". replace_content(root, old, new)
  rewrites whole-word occurrences (regex \b{old}\b, re-escaped) in files with suffix in TEXT_EXTS
  or named Dockerfile, skipping any path containing a SKIP_DIRS component and undecodable files,
  via atomic_write; returns the modified paths. If the root dir itself is named old, rename it to
  ../new (existing target -> stderr "Error: {new_root} already exists", return 1). Print
  "Renamed project {old!r} -> {new!r} in {root}" and "  modified {N} file(s)"; return 0.

PUBLIC INTERFACE (top-level API)
- ProjectConfig: dataclass holding all 40 scaffold options, fields (defaults): name: str;
  version "0.1.0"; author/email/description ""; python ">=3.12"; license/url "";
  keywords []; readme_format "md"; backend "setuptools"; layout "package"; with_cli True;
  cli_framework "typer"; with_tests True; tests_framework "pytest"; docs "none"; ci "github";
  pre_commit True; docker/py_typed/executable/module_vars/cython_annotate False;
  cython_directives {}; cython_include_dirs []; cython_pure_python/cython_package False;
  repo_templates False; git_message "Initial commit"; initial_tag/git_user_name/git_user_email "";
  ssh_remote/no_scrub/github_public False; github_description ""; github_topics [];
  github_org ""; token_env "GITHUB_TOKEN"; do_git False.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  os.scandir-based drop-in for Path.glob/rglob (same wildcard semantics, dotfiles matched,
  '**' whole-component only and never following symlinked dirs; NotImplementedError for
  absolute patterns, ValueError for empty non-recursive patterns).
- run(cmd: list[str], cwd: Path, *, quiet: bool = False) -> None: subprocess.run(check=True);
  prints "$ {cmd}" to stdout first unless quiet. git_quiet(cmd, cwd) -> str: same, captured,
  returns stripped stdout.
- github_request(method, url, token, payload=None) -> dict: urllib request with Bearer token,
  Accept "application/vnd.github+json", header "X-GitHub-Api-Version: 2022-11-28",
  Content-Type application/json when a JSON body is sent; returns decoded JSON ({} for empty
  body); HTTPError raises SystemExit("GitHub API error {code} on {method} {url}:\n{detail}").
- get_github_token(env_var) -> str; get_github_user(token) -> str (login from GET /user);
  set_github_topics(token, owner, name, topics) (PUT /repos/{owner}/{name}/topics
  {"names": [...]}, skipped when empty); create_github_repo(token, name, *, private=True,
  description="", org="") (POST /user/repos or /orgs/{org}/repos with auto_init False);
  get_or_create_github_repo(...): GET /repos/{owner}/{name}, on 404-flavored SystemExit create.
- parse_py_version(spec) -> str | None: regex r"(?:>=?|==|~=)?\s*(\d+)\.(\d+)" -> "py{maj}{min}".
- render_*(cfg) -> str (one per template: pyproject, setup_py, setup_cfg, init_py,
  cli_py_typer/argparse/click/cli_py, single_file_py, cython_pyx, test, license, pre_commit,
  ci_github, ci_gitlab, dockerfile, dockerignore, mkdocs_yml, docs_index_md, sphinx_conf,
  docs_index_rst, readme, and render_pre_commit/render_ci_gitlab/render_dockerignore/
  render_docs_index_rst ignoring cfg); render_repo_templates(cfg) -> dict[Path, str];
  render_files(cfg) -> dict[Path, str].
- validate_name(name, *, strict: bool = True) -> None (SystemExit on invalid/reserved);
  check_pypi_availability(name) -> bool (GET https://pypi.org/pypi/{name}/json, timeout 10;
  200 -> False; 404 or URLError -> True; other HTTPError re-raised); check_git_clean(cwd) -> None
  (SystemExit "Error: git not installed" / "Error: git working tree is not clean").
- scaffold_project(cfg, *, force: bool, dry_run: bool, quiet: bool) -> dict[str, Any];
  git_init_and_push(cfg, root, remote_url, quiet) (git config user.* if set, init -b main,
  add ., commit --allow-empty -m {git_message}, origin set-url/add, push -u origin main, and for
  initial_tag: tag -a + push); scrub_remote_token(cfg, root, owner, quiet) (set-url origin to
  git@github.com:{owner}/{name}.git when ssh_remote else https://github.com/{owner}/{name}.git);
  rename_tree(root, old, new) -> None; replace_content(root, old, new) -> list[Path];
  do_rename(args) -> int.
- prompt_missing(cfg) -> dict: input()-prompts "Author name", "Author email",
  "Project description", "License ({...})", "Build backend ({...})" for empty keys only;
  _toml_value(v) -> str; load_config_file(path, profile) -> dict; apply_config(args, config) ->
  None; save_config(args, path, profile) -> None.
- print_tree(path, prefix="", is_last=True, root=True) -> None: recursive tree printer using
  chr(0x251C)+'-- ', chr(0x9492)+'-- ', chr(0x9474)+'   ' and '    ' guides, '/' suffix for
  directories, children sorted by (is_file, name), SKIP_DIRS hidden (public helper; not called
  by the CLI); print_next_steps(cfg, root, *, did_git, github_url) -> None.
- build_config_from_args(args) -> ProjectConfig: layout = args.layout or ("single" if
  single_file else "cython" if cython else "package"); cython_package forces "cython";
  with_cli = not no_cli (package), bool(cli) (single), not no_cli if cython_package else
  bool(cli) (cython); keywords/topics/include_dirs are comma-split with blanks dropped;
  cython-directives parses "k=v" comma pairs; every string field falls back to its default.
- _build_parser() -> argparse.ArgumentParser; parse_args(argv) -> Namespace;
  main(argv: list[str] | None = None) -> int; 'if __name__ == "__main__": raise SystemExit(main())'.

ARCHITECTURE & ALGORITHMS
- Stdlib: argparse, dataclasses, datetime, fnmatch.translate, json, os, pathlib, re, sys,
  urllib.request/error, tomllib (lazy), subprocess (lazy). Third-party: loguru (stderr logging
  setup), python-dotenv (lazy load_dotenv in main), and a sibling helper module dh providing
  atomic_write(path, text, encoding=...) used for every config/project file write (atomic
  temp-file + os.replace; if dh is unavailable an equivalent local atomic write must be used).
- Constants: ENV_PATH, GITHUB_API "https://api.github.com", DEFAULT_BRANCH "main",
  SCAFFOLD_VERSION "2.0.0", DEFAULT_VERSION "0.1.0", DEFAULT_CONFIG_PATH,
  RESERVED_NAMES {test, tests, setup, src, main, __main__, conftest, pyproject, build, dist,
  wheel, site-packages}, TEXT_EXTS {.py .pyi .pyx .pxd .toml .cfg .ini .md .rst .txt .yaml .yml
  .json .in .j2 .jinja .dockerfile}, SKIP_DIRS {.git __pycache__ node_modules .venv venv .tox
  .pytest_cache .mypy_cache .ruff_cache build dist .eggs}, the VALID_* tuples, GITIGNORE,
  SETUP_PY_SHIM, MIT_LICENSE, BSD3_LICENSE (both parameterized by {year}/{author}), CONFIG_KEYS.
- Errors are surfaced as SystemExit(message) for user-facing failures and argparse-style return
  codes otherwise; network failures on PyPI check default to "available".

EDGE CASES & ERROR HANDLING
- Missing pkgname (no --rename) exits 1; invalid/reserved names exit via SystemExit; rename
  targets that exist abort with SystemExit; rename root conflict exits 1.
- Existing project files are never overwritten without --force (recorded as skipped).
- GitHub token absent -> SystemExit with a hint naming ENV_PATH; HTTP errors -> SystemExit with
  status code and body; a non-404 repo GET error is re-raised.
- --interactive only prompts for still-empty values and is skipped for --rename/--check-auth.
- get_or_create detects 404 by checking that "404" appears in the SystemExit text.

NON-FUNCTIONAL
- Preserve the Termux shebang '#!/data/data/com.termux/files/usr/bin/env python' as line 1.
- Deterministic rendering (same config -> byte-identical files); atomic writes for all project
  and config files; dry-run must not create anything; token never persists in the git remote
  after the flow (scrub always runs post-push).
- Python 3.11+ (tomllib, from __future__ import annotations); heavy imports (subprocess,
  tomllib, dotenv) are deferred into the functions that need them."""

from __future__ import annotations
import argparse
from dataclasses import dataclass, field
import datetime as dt
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any, Final
import urllib.error
import urllib.request

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterator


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

ENV_PATH: Final[Path] = Path.home() / ".env"
GITHUB_API: Final[str] = "https://api.github.com"
DEFAULT_BRANCH: Final[str] = "main"
SCAFFOLD_VERSION: Final[str] = "2.0.0"
DEFAULT_VERSION: Final[str] = "0.1.0"
DEFAULT_CONFIG_PATH: Final[Path] = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "scaffold" / "config.toml"
)
RESERVED_NAMES: Final[set[str]] = {
    "test",
    "tests",
    "setup",
    "src",
    "main",
    "__main__",
    "conftest",
    "pyproject",
    "build",
    "dist",
    "wheel",
    "site-packages",
}
TEXT_EXTS: Final[set[str]] = {
    ".py",
    ".pyi",
    ".pyx",
    ".pxd",
    ".toml",
    ".cfg",
    ".ini",
    ".md",
    ".rst",
    ".txt",
    ".yaml",
    ".yml",
    ".json",
    ".in",
    ".j2",
    ".jinja",
    ".dockerfile",
}
SKIP_DIRS: Final[set[str]] = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".tox",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "build",
    "dist",
    ".eggs",
}
VALID_BACKENDS: Final[tuple[str, ...]] = ("setuptools", "hatchling", "flit", "poetry-core", "pdm-backend")
VALID_CI: Final[tuple[str, ...]] = ("github", "gitlab", "none")
VALID_DOCS: Final[tuple[str, ...]] = ("mkdocs", "sphinx", "none")
VALID_CLI: Final[tuple[str, ...]] = ("typer", "argparse", "click", "none")
VALID_TEST_FRAMEWORKS: Final[tuple[str, ...]] = ("pytest", "unittest")
VALID_LAYOUTS: Final[tuple[str, ...]] = ("package", "single", "cython")
VALID_LICENSES: Final[tuple[str, ...]] = ("MIT", "Apache-2.0", "BSD-3-Clause", "GPL-3.0-only", "proprietary")

GITIGNORE: Final[str] = """\
__pycache__/
*.py[codz]
*$py.class
*.so
build/
dist/
eggs/
.eggs/
*.egg-info/
*.egg
MANIFEST
htmlcov/
.tox/
.nox/
.coverage
.coverage.*
coverage.xml
.hypothesis/
.pytest_cache/
.env
.envrc
.venv
uv.lock
.ruff_cache/
.mypy_cache/
.dmypy.json
dmypy.json
.pyre/
.pytype/
site/
"""

SETUP_PY_SHIM: Final[str] = """\
from setuptools import setup

setup()
"""

MIT_LICENSE: Final[str] = """MIT License

Copyright (c) {year} {author}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

BSD3_LICENSE: Final[str] = """BSD 3-Clause License

Copyright (c) {year} {author}
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""


@dataclass
class ProjectConfig:
    "Store name, version, author, email, description and related state."

    name: str
    version: str = DEFAULT_VERSION
    author: str = ""
    email: str = ""
    description: str = ""
    python: str = ">=3.12"
    license: str = ""
    url: str = ""
    keywords: list[str] = field(default_factory=list)
    readme_format: str = "md"
    backend: str = "setuptools"
    layout: str = "package"
    with_cli: bool = True
    cli_framework: str = "typer"
    with_tests: bool = True
    tests_framework: str = "pytest"
    docs: str = "none"
    ci: str = "github"
    pre_commit: bool = True
    docker: bool = False
    py_typed: bool = False
    executable: bool = False
    module_vars: bool = False
    cython_annotate: bool = False
    cython_directives: dict[str, str] = field(default_factory=dict)
    cython_include_dirs: list[str] = field(default_factory=list)
    cython_pure_python: bool = False
    cython_package: bool = False
    repo_templates: bool = False
    git_message: str = "Initial commit"
    initial_tag: str = ""
    git_user_name: str = ""
    git_user_email: str = ""
    ssh_remote: bool = False
    no_scrub: bool = False
    github_public: bool = False
    github_description: str = ""
    github_topics: list[str] = field(default_factory=list)
    github_org: str = ""
    token_env: str = "GITHUB_TOKEN"
    do_git: bool = False


def run(cmd: list[str], cwd: Path, *, quiet: bool = False) -> None:
    import subprocess

    if not quiet:
        print(f"$ {' '.join(cmd)}")
    subprocess.run(cmd, cwd=cwd, check=True)


def git_quiet(cmd: list[str], cwd: Path) -> str:
    import subprocess

    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def github_request(method: str, url: str, token: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data: bytes | None = json.dumps(payload).encode() if payload is not None else None
    req: urllib.request.Request = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as resp:
            body: str = resp.read().decode()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        detail: str = e.read().decode(errors="replace")
        msg = f"GitHub API error {e.code} on {method} {url}:\n{detail}"
        raise SystemExit(msg) from e


def get_github_token(env_var: str) -> str:
    "Return github token."
    token: str | None = os.environ.get(env_var)
    if not token:
        msg = f"{env_var} not found. Add it to {ENV_PATH} or export it, e.g.\n    {env_var}=ghp_xxx"
        raise SystemExit(msg)
    return token


def get_github_user(token: str) -> str:
    "Return github user."
    data: dict[str, Any] = github_request("GET", f"{GITHUB_API}/user", token)
    return str(data["login"])


def set_github_topics(token: str, owner: str, name: str, topics: list[str]) -> None:
    "Set github topics."
    if not topics:
        return
    github_request("PUT", f"{GITHUB_API}/repos/{owner}/{name}/topics", token, {"names": topics})


def create_github_repo(
    token: str, name: str, *, private: bool = True, description: str = "", org: str = ""
) -> dict[str, Any]:
    "Create github repo."
    if org:
        url = f"{GITHUB_API}/orgs/{org}/repos"
    else:
        url = f"{GITHUB_API}/user/repos"
    return github_request(
        "POST", url, token, {"name": name, "private": private, "description": description, "auto_init": False}
    )


def get_or_create_github_repo(
    token: str, owner: str, name: str, *, private: bool = True, description: str = "", org: str = ""
) -> dict[str, Any]:
    "Return or create github repo."
    try:
        return github_request("GET", f"{GITHUB_API}/repos/{owner}/{name}", token)
    except SystemExit as exc:
        if "404" not in str(exc):
            raise
    print(f"Repo {owner}/{name} not found, creating ...")
    return create_github_repo(token, name, private=private, description=description, org=org)


def parse_py_version(spec: str) -> str | None:
    "Parse py version."
    m = re.match(r"(?:>=?|==|~=)?\s*(\d+)\.(\d+)", spec)
    if m:
        return f"py{m.group(1)}{m.group(2)}"
    return None


def render_pyproject(cfg: ProjectConfig) -> str:
    "Render pyproject."
    lines: list[str] = []
    if cfg.backend == "setuptools":
        lines += ["[build-system]", 'requires = ["setuptools"]', 'build-backend = "setuptools.build_meta"']
    elif cfg.backend == "hatchling":
        lines += ["[build-system]", 'requires = ["hatchling"]', 'build-backend = "hatchling.build"']
    elif cfg.backend == "flit":
        lines += ["[build-system]", 'requires = ["flit_core>=3.2,<4"]', 'build-backend = "flit_core.buildapi"']
    elif cfg.backend == "poetry-core":
        lines += ["[build-system]", 'requires = ["poetry-core"]', 'build-backend = "poetry.core.masonry.api"']
    elif cfg.backend == "pdm-backend":
        lines += ["[build-system]", 'requires = ["pdm-backend"]', 'build-backend = "pdm.backend"']

    lines += ["", "[project]", f'name = "{cfg.name}"', f'version = "{cfg.version}"']
    if cfg.description:
        lines.append(f'description = "{cfg.description}"')
    lines.append(f'readme = "README.{cfg.readme_format}"')
    lines.append(f'requires-python = "{cfg.python}"')
    if cfg.license:
        lines.append(f'license = {{text = "{cfg.license}"}}')
    if cfg.author or cfg.email:
        lines.append("authors = [")
        if cfg.author and cfg.email:
            lines.append(f'  {{name = "{cfg.author}", email = "{cfg.email}"}}')
        elif cfg.author:
            lines.append(f'  {{name = "{cfg.author}"}}')
        else:
            lines.append(f'  {{email = "{cfg.email}"}}')
        lines.append("]")
    if cfg.keywords:
        lines.append("keywords = [" + ", ".join(f'"{k}"' for k in cfg.keywords) + "]")

    if cfg.url:
        lines += ["", "[project.urls]", f'Homepage = "{cfg.url}"']

    if cfg.with_cli:
        entry = f"{cfg.name}.cli:main" if cfg.layout == "package" else f"{cfg.name}:main"
        lines += ["", "[project.scripts]", f'{cfg.name} = "{entry}"']

    lines += ["", "[project.optional-dependencies]", 'dev = ["ruff", "mypy", "pytest"]']

    if cfg.backend == "hatchling" and cfg.layout == "package":
        lines += ["", "[tool.hatch.build.targets.wheel]", f'packages = ["src/{cfg.name}"]']

    if cfg.backend == "flit" and cfg.layout == "package":
        lines += ["", "[tool.flit.module]", f'name = "{cfg.name}"']

    lines += ["", "[tool.ruff]", "line-length = 120"]
    target = parse_py_version(cfg.python)
    if target:
        lines.append(f'target-version = "{target}"')

    lines += [
        "",
        "[tool.mypy]",
        "strict = true",
        "warn_unused_ignores = true",
        "warn_redundant_casts = true",
        "warn_unreachable = true",
    ]
    if cfg.layout == "package":
        lines.append('files = ["src"]')
    else:
        lines.append(f'files = ["{cfg.name}.py"]')

    lines += ["", "[tool.pytest.ini_options]", 'testpaths = ["tests"]', 'addopts = "-ra -q"']
    return "\n".join(lines) + "\n"


def render_setup_py(cfg: ProjectConfig) -> str:
    "Render setup py."
    if cfg.layout == "cython":
        directives = {"language_level": "3"}
        directives.update(cfg.cython_directives)
        d_str = ", ".join(f'"{k}": "{v}"' for k, v in directives.items())
        if cfg.cython_package:
            pkg = f"src/{cfg.name}"
            if cfg.cython_pure_python:
                ext_args = f'Extension("{cfg.name}", ["{pkg}/__init__.py"]'
            else:
                ext_args = f'Extension("{cfg.name}", ["{pkg}/__init__.pyx"]'
            exts = [
                ext_args
                + (
                    ", include_dirs=[" + ", ".join(f'"{d}"' for d in cfg.cython_include_dirs) + "]"
                    if cfg.cython_include_dirs
                    else ""
                )
                + ")"
            ]
            if cfg.with_cli:
                if cfg.cython_pure_python:
                    exts.append(f'Extension("{cfg.name}.cli", ["{pkg}/cli.py"])')
                else:
                    exts.append(f'Extension("{cfg.name}.cli", ["{pkg}/cli.pyx"])')
        else:
            if cfg.cython_pure_python:
                ext_args = f'Extension("{cfg.name}", ["{cfg.name}.py"]'
            else:
                ext_args = f'Extension("{cfg.name}", ["{cfg.name}.pyx"]'
            extra = (
                ", include_dirs=[" + ", ".join(f'"{d}"' for d in cfg.cython_include_dirs) + "]"
                if cfg.cython_include_dirs
                else ""
            )
            exts = [ext_args + extra + ")"]
        ext_lines = ",\n    ".join(exts)
        return (
            "from setuptools import Extension, setup\n"
            "from Cython.Build import cythonize\n\n"
            "extensions = [\n    " + ext_lines + ",\n]\n\n"
            "setup(\n"
            "    ext_modules=cythonize(\n"
            "        extensions,\n"
            f"        compiler_directives={{{d_str}}},\n"
            f"        annotate={cfg.cython_annotate},\n"
            "    ),\n"
            ")\n"
        )
    return SETUP_PY_SHIM


def render_setup_cfg(cfg: ProjectConfig) -> str:
    "Render setup cfg."
    if cfg.layout == "package":
        return (
            "[options]\n"
            "package_dir =\n    = src\n"
            "packages = find:\n"
            f"python_requires = {cfg.python}\n\n"
            "[options.packages.find]\n"
            "where = src\n"
        )
    if cfg.layout == "single":
        return f"[options]\npy_modules = {cfg.name}\npython_requires = {cfg.python}\n"
    return f"[options]\npython_requires = {cfg.python}\n"


def render_init_py(cfg: ProjectConfig) -> str:
    "Render init py."
    return f'__version__ = "{cfg.version}"\n'


def render_cli_py_typer(cfg: ProjectConfig) -> str:
    "Render cli py typer."
    return (
        "import typer\n"
        "from rich.console import Console\n\n"
        "app = typer.Typer()\n"
        "console = Console()\n\n\n"
        "@app.command()\n"
        "def main() -> None:\n"
        '    console.print("Hello from ' + cfg.name + '")\n\n\n'
        'if __name__ == "__main__":\n'
        "    app()\n"
    )


def render_cli_py_argparse(cfg: ProjectConfig) -> str:
    "Render cli py argparse."
    return (
        "import argparse\n\n\n"
        "def main() -> None:\n"
        '    parser = argparse.ArgumentParser(prog="' + cfg.name + '")\n'
        "    parser.parse_args()\n"
        '    print("Hello from ' + cfg.name + '")\n\n\n'
        'if __name__ == "__main__":\n'
        "        raise SystemExit(main())\n"
    )


def render_cli_py_click(cfg: ProjectConfig) -> str:
    "Render cli py click."
    return (
        "import click\n\n\n"
        "@click.command()\n"
        "def main() -> None:\n"
        '    click.echo("Hello from ' + cfg.name + '")\n\n\n'
        'if __name__ == "__main__":\n'
        "        raise SystemExit(main())\n"
    )


def render_cli_py(cfg: ProjectConfig) -> str:
    "Render cli py."
    if cfg.cli_framework == "argparse":
        return render_cli_py_argparse(cfg)
    if cfg.cli_framework == "click":
        return render_cli_py_click(cfg)
    return render_cli_py_typer(cfg)


def render_single_file_py(cfg: ProjectConfig) -> str:
    "Render single file py."
    lines: list[str] = []
    if cfg.executable:
        lines.append("#!/usr/bin/env python3")
    lines.append(f'"""{cfg.name} -- a single-file Python module."""')
    lines.append(f'__version__ = "{cfg.version}"')
    if cfg.with_cli or cfg.module_vars:
        if cfg.with_cli and cfg.cli_framework == "argparse":
            lines += ["", "", "def main() -> None:", '    print("Hello from ' + cfg.name + '")']
        elif cfg.with_cli and cfg.cli_framework == "click":
            lines += [
                "",
                "",
                "import click",
                "",
                "",
                "@click.command()",
                "def main() -> None:",
                '    click.echo("Hello from ' + cfg.name + '")',
            ]
        elif cfg.with_cli and cfg.cli_framework == "typer":
            lines += [
                "",
                "",
                "import typer",
                "",
                "",
                "app = typer.Typer()",
                "",
                "",
                "@app.command()",
                "def main() -> None:",
                '    print("Hello from ' + cfg.name + '")',
            ]
        else:
            lines += ["", "", "def main() -> None:", '    print("Hello from ' + cfg.name + '")']
        lines += ["", "", 'if __name__ == "__main__":', "        raise SystemExit(main())"]
    elif cfg.executable:
        pass
    return "\n".join(lines) + "\n"


def render_cython_pyx(cfg: ProjectConfig) -> str:
    "Render cython pyx."
    lines: list[str] = ["# cython: language_level=3"]
    lines.append(f'"""{cfg.name} -- a Cython extension module."""')
    lines.append(f'__version__ = "{cfg.version}"')
    if cfg.cython_package and cfg.with_cli:
        lines += ["", "", "def main() -> None:", '    print("Hello from ' + cfg.name + '")']
    else:
        lines += ["", "", "def main() -> None:", '    print("Hello from ' + cfg.name + '")']
    return "\n".join(lines) + "\n"


def render_test(cfg: ProjectConfig) -> str:
    "Render test."
    if cfg.layout == "package" and cfg.with_cli:
        import_target = f"{cfg.name}.cli"
        has_main = True
    elif cfg.layout == "package":
        import_target = cfg.name
        has_main = False
    else:
        import_target = cfg.name
        has_main = cfg.with_cli or cfg.module_vars
    if cfg.tests_framework == "unittest":
        if has_main:
            return (
                "import unittest\n\n"
                f"from {import_target} import main\n\n\n"
                "class TestMain(unittest.TestCase):\n"
                "    def test_main(self) -> None:\n"
                "            raise SystemExit(main())\n"
            )
        return (
            "import unittest\n\n"
            f"import {import_target}\n\n\n"
            "class TestImport(unittest.TestCase):\n"
            "    def test_import(self) -> None:\n"
            f"        self.assertIsNotNone({import_target})\n"
        )
    if has_main:
        return f"from {import_target} import main\n\n\ndef test_main() -> None:\n        raise SystemExit(main())\n"
    return f"import {import_target}\n\n\ndef test_import() -> None:\n    assert {import_target} is not None\n"


def render_license(cfg: ProjectConfig) -> str:
    "Render license."

    year = dt.date.today().year
    author = cfg.author or "The Authors"
    if cfg.license == "MIT":
        return MIT_LICENSE.format(year=year, author=author)
    if cfg.license == "BSD-3-Clause":
        return BSD3_LICENSE.format(year=year, author=author)
    return f"Copyright (c) {year} {author}\n\n{cfg.license} License\n\n[Please add the license text here]\n"


def render_pre_commit(_cfg: ProjectConfig) -> str:
    "Render pre commit."
    return (
        "repos:\n"
        "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
        "    rev: v0.6.9\n"
        "    hooks:\n"
        "      - id: ruff\n"
        "      - id: ruff-format\n"
        "  - repo: https://github.com/pre-commit/pre-commit-hooks\n"
        "    rev: v4.6.0\n"
        "    hooks:\n"
        "      - id: trailing-whitespace\n"
        "      - id: end-of-file-fixer\n"
        "      - id: check-yaml\n"
        "      - id: check-toml\n"
        "      - id: check-added-large-files\n"
    )


def render_ci_github(cfg: ProjectConfig) -> str:
    "Render ci github."
    return (
        "name: CI\n"
        "on: [push, pull_request]\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    strategy:\n"
        "      matrix:\n"
        '        python-version: ["3.11", "3.12", "3.13"]\n'
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - uses: actions/setup-python@v5\n"
        "        with:\n"
        "          python-version: ${{ matrix.python-version }}\n"
        '      - run: pip install -e ".[dev]"\n'
        "      - run: ruff check .\n"
        "      - run: mypy .\n"
        "      - run: pytest\n"
    )


def render_ci_gitlab(_cfg: ProjectConfig) -> str:
    "Render ci gitlab."
    return (
        "stages:\n"
        "  - test\n\n"
        "test:\n"
        "  image: python:3.12\n"
        "  stage: test\n"
        "  script:\n"
        '    - pip install -e ".[dev]"\n'
        "    - ruff check .\n"
        "    - mypy .\n"
        "    - pytest\n"
    )


def render_dockerfile(cfg: ProjectConfig) -> str:
    "Render dockerfile."
    return f'FROM python:3.12-slim\nWORKDIR /app\nCOPY . .\nRUN pip install --no-cache-dir -e .\nCMD ["{cfg.name}"]\n'


def render_dockerignore(_cfg: ProjectConfig) -> str:
    "Render dockerignore."
    return ".git\n.venv\n__pycache__\n*.pyc\n.pytest_cache\n.mypy_cache\n.ruff_cache\n"


def render_mkdocs_yml(cfg: ProjectConfig) -> str:
    "Render mkdocs yml."
    return f"site_name: {cfg.name}\nnav:\n  - Home: index.md\ntheme:\n  name: material\n"


def render_docs_index_md(cfg: ProjectConfig) -> str:
    "Render docs index md."
    return f"# {cfg.name}\n\n{cfg.description}\n"


def render_sphinx_conf(cfg: ProjectConfig) -> str:
    "Render sphinx conf."
    return (
        f'project = "{cfg.name}"\n'
        f'release = "{cfg.version}"\n'
        "extensions = []\n"
        "templates_path = []\n"
        "exclude_patterns = []\n"
        'html_theme = "alabaster"\n'
    )


def render_docs_index_rst(cfg: ProjectConfig) -> str:
    "Render docs index rst."
    title = cfg.name.capitalize()
    return f"{title}\n=" * len(title) + f"\n\n{cfg.description}\n"


def render_readme(cfg: ProjectConfig) -> str:
    "Render readme."
    if cfg.readme_format == "rst":
        title = cfg.name.capitalize()
        return f"{title}\n{'=' * len(title)}\n\n{cfg.description}\n"
    return f"# {cfg.name}\n\n{cfg.description}\n"


def render_repo_templates(cfg: ProjectConfig) -> dict[Path, str]:
    "Render repo templates."
    templates: dict[Path, str] = {}
    templates[Path(".github") / "ISSUE_TEMPLATE" / "bug_report.md"] = (
        "---\nname: Bug report\nabout: Report a bug\n---\n\n"
        "**Describe the bug**\n\n**To reproduce**\n\n**Expected behavior**\n"
    )
    templates[Path(".github") / "ISSUE_TEMPLATE" / "feature_request.md"] = (
        "---\nname: Feature request\nabout: Suggest an idea\n---\n\n**Describe the feature**\n\n**Use case**\n"
    )
    templates[Path(".github") / "PULL_REQUEST_TEMPLATE.md"] = (
        "## Summary\n\n## Testing\n\n## Checklist\n- [ ] Tests added\n- [ ] Docs updated\n"
    )
    templates[Path("CONTRIBUTING.md")] = f"# Contributing to {cfg.name}\n\nPRs welcome!\n"
    templates[Path("CODE_OF_CONDUCT.md")] = (
        "# Contributor Covenant Code of Conduct\n\nBe respectful and constructive.\n"
    )
    templates[Path("SECURITY.md")] = "# Security Policy\n\nPlease report vulnerabilities privately.\n"
    return templates


def render_files(cfg: ProjectConfig) -> dict[Path, str]:
    "Render files."
    files: dict[Path, str] = {}
    files[Path(".gitignore")] = GITIGNORE
    files[Path(f"README.{cfg.readme_format}")] = render_readme(cfg)
    files[Path("pyproject.toml")] = render_pyproject(cfg)

    if cfg.backend == "setuptools":
        files[Path("setup.py")] = render_setup_py(cfg)
        files[Path("setup.cfg")] = render_setup_cfg(cfg)

    if cfg.layout == "package":
        src = Path("src") / cfg.name
        files[src / "__init__.py"] = render_init_py(cfg)
        if cfg.with_cli:
            files[src / "cli.py"] = render_cli_py(cfg)
        if cfg.py_typed:
            files[src / "py.typed"] = ""
    elif cfg.layout == "single":
        files[Path(f"{cfg.name}.py")] = render_single_file_py(cfg)
    elif cfg.layout == "cython":
        if cfg.cython_package:
            src = Path("src") / cfg.name
            ext = ".py" if cfg.cython_pure_python else ".pyx"
            files[src / f"__init__{ext}"] = render_cython_pyx(cfg)
            if cfg.with_cli:
                files[src / f"cli{ext}"] = render_cython_pyx(cfg)
            if cfg.py_typed:
                files[src / "py.typed"] = ""
        else:
            ext = ".py" if cfg.cython_pure_python else ".pyx"
            files[Path(f"{cfg.name}{ext}")] = render_cython_pyx(cfg)

    if cfg.with_tests:
        files[Path("tests") / "__init__.py"] = ""
        files[Path("tests") / f"test_{cfg.name}.py"] = render_test(cfg)

    if cfg.license:
        files[Path("LICENSE")] = render_license(cfg)

    if cfg.pre_commit:
        files[Path(".pre-commit-config.yaml")] = render_pre_commit(cfg)

    if cfg.ci == "github":
        files[Path(".github") / "workflows" / "ci.yml"] = render_ci_github(cfg)
    elif cfg.ci == "gitlab":
        files[Path(".gitlab-ci.yml")] = render_ci_gitlab(cfg)

    if cfg.docker:
        files[Path("Dockerfile")] = render_dockerfile(cfg)
        files[Path(".dockerignore")] = render_dockerignore(cfg)

    if cfg.docs == "mkdocs":
        files[Path("mkdocs.yml")] = render_mkdocs_yml(cfg)
        files[Path("docs") / "index.md"] = render_docs_index_md(cfg)
    elif cfg.docs == "sphinx":
        files[Path("docs") / "conf.py"] = render_sphinx_conf(cfg)
        files[Path("docs") / "index.rst"] = render_docs_index_rst(cfg)

    if cfg.repo_templates:
        files.update(render_repo_templates(cfg))

    return files


def validate_name(name: str, *, strict: bool = True) -> None:
    "Validate name."
    if not name.isidentifier():
        msg = f"Error: {name!r} is not a valid Python identifier"
        raise SystemExit(msg)
    if strict and name.lower() in RESERVED_NAMES:
        msg = f"Error: {name!r} is a reserved name; choose another"
        raise SystemExit(msg)


def check_pypi_availability(name: str) -> bool:
    "Check pypi availability."
    url = f"https://pypi.org/pypi/{name}/json"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            if resp.status == 200:
                return False
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return True
        raise
    except urllib.error.URLError:
        return True
    return False


def check_git_clean(cwd: Path) -> None:
    "Check git clean."
    import subprocess

    try:
        out = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError:
        msg = "Error: git not installed"
        raise SystemExit(msg)
    if out.returncode == 0 and out.stdout.strip() == "true":
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout
        if status.strip():
            msg = "Error: git working tree is not clean"
            raise SystemExit(msg)


def scaffold_project(cfg: ProjectConfig, *, force: bool, dry_run: bool, quiet: bool) -> dict[str, Any]:
    root: Path = Path.cwd() / cfg.name
    files: dict[Path, str] = render_files(cfg)
    created: list[Path] = []
    skipped: list[Path] = []
    if dry_run:
        print(f"[dry-run] Would create project at {root}")
        for rel in files:
            print(f"[dry-run]   + {rel}")
        return {"root": str(root), "created": [], "skipped": [], "github_url": None}
    root.mkdir(parents=True, exist_ok=True)
    for rel_path, content in files.items():
        abs_path: Path = root / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        if abs_path.exists() and not force:
            skipped.append(abs_path)
            continue
        atomic_write(abs_path, content, encoding="utf-8")
        if cfg.executable and rel_path.suffix == ".py" and rel_path == Path(f"{cfg.name}.py"):
            mode = abs_path.stat().st_mode
            abs_path.chmod(mode | 0o111)
        created.append(abs_path)
    return {
        "root": str(root),
        "created": [str(p.relative_to(root)) for p in created],
        "skipped": [str(p.relative_to(root)) for p in skipped],
        "github_url": None,
    }


def git_init_and_push(cfg: ProjectConfig, root: Path, remote_url: str, quiet: bool) -> None:
    import subprocess

    if cfg.git_user_name:
        run(["git", "config", "user.name", cfg.git_user_name], cwd=root, quiet=quiet)
    if cfg.git_user_email:
        run(["git", "config", "user.email", cfg.git_user_email], cwd=root, quiet=quiet)
    run(["git", "init", "-b", DEFAULT_BRANCH], cwd=root, quiet=quiet)
    run(["git", "add", "."], cwd=root, quiet=quiet)
    run(["git", "commit", "--allow-empty", "-m", cfg.git_message], cwd=root, quiet=quiet)
    existing = subprocess.run(["git", "remote"], cwd=root, check=True, capture_output=True, text=True).stdout.split()
    if "origin" in existing:
        run(["git", "remote", "set-url", "origin", remote_url], cwd=root, quiet=quiet)
    else:
        run(["git", "remote", "add", "origin", remote_url], cwd=root, quiet=quiet)
    run(["git", "push", "-u", "origin", DEFAULT_BRANCH], cwd=root, quiet=quiet)
    if cfg.initial_tag:
        run(["git", "tag", "-a", cfg.initial_tag, "-m", cfg.initial_tag], cwd=root, quiet=quiet)
        run(["git", "push", "origin", cfg.initial_tag], cwd=root, quiet=quiet)


def scrub_remote_token(cfg: ProjectConfig, root: Path, owner: str, quiet: bool) -> None:
    if cfg.ssh_remote:
        clean_url: str = f"git@github.com:{owner}/{cfg.name}.git"
    else:
        clean_url = f"https://github.com/{owner}/{cfg.name}.git"
    run(["git", "remote", "set-url", "origin", clean_url], cwd=root, quiet=quiet)


def rename_tree(root: Path, old: str, new: str) -> None:
    "Rename tree."
    for entry in list(root.iterdir()):
        if entry.name in SKIP_DIRS:
            continue
        target: Path | None = None
        if entry.name == old:
            target = entry.with_name(new)
        elif entry.suffix and entry.name == f"{old}{entry.suffix}":
            target = entry.with_name(f"{new}{entry.suffix}")
        if target is not None:
            if target.exists():
                msg = f"Error: cannot rename {entry} -> {target}: target exists"
                raise SystemExit(msg)
            entry.rename(target)
            entry = target
        if entry.is_dir():
            rename_tree(entry, old, new)


def replace_content(root: Path, old: str, new: str) -> list[Path]:
    pattern = re.compile(r"\b" + re.escape(old) + r"\b")
    modified: list[Path] = []
    for path in _scandir_glob(root, "*", recursive=True):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_EXTS and path.name != "Dockerfile":
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        new_content = pattern.sub(new, content)
        if new_content != content:
            atomic_write(path, new_content, encoding="utf-8")
            modified.append(path)
    return modified


def do_rename(args: argparse.Namespace) -> int:
    import tomllib

    if args.pkgname:
        root = Path.cwd() / args.pkgname
        if not root.is_dir():
            print(f"Error: {root} does not exist", file=sys.stderr)
            return 1
    else:
        root = Path.cwd()
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        print(f"Error: {pyproject} not found", file=sys.stderr)
        return 1
    with pyproject.open("rb") as f:
        data = tomllib.load(f)
    old_name = data.get("project", {}).get("name")
    if not old_name:
        print(f"Error: could not determine project name from {pyproject}", file=sys.stderr)
        return 1
    new_name = args.rename
    validate_name(new_name)
    if old_name == new_name:
        print(f"Project is already named {new_name!r}; nothing to do.")
        return 0
    if args.dry_run:
        print(f"[dry-run] Would rename {old_name!r} -> {new_name!r} in {root}")
        for entry in _scandir_glob(root, "*", recursive=True):
            rel = entry.relative_to(root)
            if any(p == old_name for p in rel.parts):
                new_rel = Path(*[new_name if p == old_name else p for p in rel.parts])
                print(f"[dry-run]   mv {rel} -> {new_rel}")
        if root.name == old_name:
            print(f"[dry-run]   mv {root} -> {root.parent / new_name}")
        return 0
    rename_tree(root, old_name, new_name)
    modified = replace_content(root, old_name, new_name)
    if root.name == old_name:
        new_root = root.parent / new_name
        if new_root.exists():
            print(f"Error: {new_root} already exists", file=sys.stderr)
            return 1
        root.rename(new_root)
        root = new_root
    print(f"Renamed project {old_name!r} -> {new_name!r} in {root}")
    print(f"  modified {len(modified)} file(s)")
    return 0


def prompt_missing(cfg: dict[str, Any]) -> dict[str, Any]:
    prompts = [
        ("author", "Author name"),
        ("email", "Author email"),
        ("description", "Project description"),
        ("license", f"License ({'/'.join(VALID_LICENSES)})"),
        ("backend", f"Build backend ({'/'.join(VALID_BACKENDS)})"),
    ]
    for key, label in prompts:
        current = cfg.get(key) or ""
        if current:
            continue
        val = input(f"{label}: ").strip()
        if val:
            cfg[key] = val
    return cfg


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


CONFIG_KEYS: Final[dict[str, Any]] = {
    "author": "",
    "email": "",
    "description": "",
    "version": DEFAULT_VERSION,
    "python": ">=3.12",
    "license": "",
    "url": "",
    "keywords": [],
    "readme_format": "md",
    "backend": "setuptools",
    "cli_framework": "typer",
    "tests_framework": "pytest",
    "docs": "none",
    "ci": "github",
    "pre_commit": True,
    "tests": True,
    "docker": False,
    "py_typed": False,
    "executable": False,
    "module_vars": False,
    "cython_annotate": False,
    "cython_directives": [],
    "cython_include_dirs": [],
    "cython_pure_python": False,
    "cython_package": False,
    "repo_templates": False,
    "git_message": "Initial commit",
    "initial_tag": "",
    "git_user_name": "",
    "git_user_email": "",
    "ssh_remote": False,
    "no_scrub": False,
    "public": False,
    "github_description": "",
    "github_topics": [],
    "github_org": "",
    "token_env": "GITHUB_TOKEN",
    "env_file": str(ENV_PATH),
    "no_dotenv": False,
    "force": False,
    "check_pypi": False,
    "require_git_clean": False,
}


def load_config_file(path: Path, profile: str | None) -> dict[str, Any]:
    "Load config file."
    import tomllib

    if not path.exists():
        return {}
    with path.open("rb") as f:
        data = tomllib.load(f)
    if profile:
        return dict(data.get("profile", {}).get(profile, {}))
    return {k: v for k, v in data.items() if not isinstance(v, dict)}


def apply_config(args: argparse.Namespace, config: dict[str, Any]) -> None:
    "Apply config."
    for key, default in CONFIG_KEYS.items():
        if not hasattr(args, key) or getattr(args, key, None) is None:
            setattr(args, key, config.get(key, default))


def save_config(args: argparse.Namespace, path: Path, profile: str | None) -> None:
    "Save config."
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if profile:
        lines.append(f"[profile.{profile}]")
    for key in CONFIG_KEYS:
        value = getattr(args, key, None)
        if value is None:
            continue
        if isinstance(value, list) and not value:
            continue
        if isinstance(value, str) and not value:
            continue
        lines.append(f"{key} = {_toml_value(value)}")
    atomic_write(path, "\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote config to {path}")


def print_tree(path: Path, prefix: str = "", is_last: bool = True, root: bool = True) -> None:
    "Print tree."
    if path.is_dir() and path.name in SKIP_DIRS:
        return
    connector = "" if root else ("└── " if is_last else "├── ")
    label = path.name + ("/" if path.is_dir() else "")
    print(f"{prefix}{connector}{label}")
    if path.is_dir():
        children = sorted([c for c in path.iterdir() if c.name not in SKIP_DIRS], key=lambda p: (p.is_file(), p.name))
        for i, child in enumerate(children):
            extension = "" if root else ("    " if is_last else "│   ")
            print_tree(child, prefix + extension, i == len(children) - 1, root=False)


def print_next_steps(cfg: ProjectConfig, root: Path, *, did_git: bool, github_url: str | None) -> None:
    "Print next steps."
    print("\nNext steps:")
    print(f"  cd {root.name}")
    print("  python -m venv .venv && source .venv/bin/activate")
    print('  pip install -e ".[dev]"')
    if cfg.pre_commit:
        print("  pre-commit install")
    if cfg.with_tests:
        print("  pytest")
    if not did_git:
        print(f"  git init -b {DEFAULT_BRANCH} && git add . && git commit -m {cfg.git_message!r}")
    elif github_url:
        print(f"  open {github_url}")


def build_config_from_args(args: argparse.Namespace) -> ProjectConfig:
    "Build config from args."
    layout = args.layout or ("single" if args.single_file else "cython" if args.cython else "package")
    if args.cython_package:
        layout = "cython"
    with_cli = True
    if layout == "package":
        with_cli = not args.no_cli
    elif layout == "single":
        with_cli = bool(args.cli)
    elif layout == "cython":
        with_cli = bool(args.cli) if not args.cython_package else not args.no_cli
    keywords = [k.strip() for k in (args.keywords or "").split(",") if k.strip()]
    topics = [t.strip() for t in (args.github_topics or "").split(",") if t.strip()]
    directives: dict[str, str] = {}
    if args.cython_directives:
        for pair in args.cython_directives.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                directives[k.strip()] = v.strip()
    include_dirs = [d.strip() for d in (args.cython_include_dirs or "").split(",") if d.strip()]
    return ProjectConfig(
        name=args.pkgname or "",
        version=args.version or DEFAULT_VERSION,
        author=args.author or "",
        email=args.email or "",
        description=args.description or args.github_description or "",
        python=args.python or ">=3.12",
        license=args.license or "",
        url=args.url or "",
        keywords=keywords,
        readme_format=args.readme_format or "md",
        backend=args.backend or "setuptools",
        layout=layout,
        with_cli=with_cli,
        cli_framework=args.cli_framework or "typer",
        with_tests=not args.no_tests,
        tests_framework=args.tests_framework or "pytest",
        docs=args.docs or "none",
        ci=args.ci or "github",
        pre_commit=not args.no_pre_commit,
        docker=bool(args.docker),
        py_typed=bool(args.py_typed),
        executable=bool(args.executable),
        module_vars=bool(args.module_vars),
        cython_annotate=bool(args.cython_annotate),
        cython_directives=directives,
        cython_include_dirs=include_dirs,
        cython_pure_python=bool(args.cython_pure_python),
        cython_package=bool(args.cython_package),
        repo_templates=bool(args.repo_templates),
        git_message=args.git_message or "Initial commit",
        initial_tag=args.initial_tag or "",
        git_user_name=args.git_user_name or "",
        git_user_email=args.git_user_email or "",
        ssh_remote=bool(args.ssh_remote),
        no_scrub=bool(args.no_scrub),
        github_public=bool(args.public),
        github_description=args.github_description or "",
        github_topics=topics,
        github_org=args.github_org or "",
        token_env=args.token_env or "GITHUB_TOKEN",
        do_git=bool(args.git),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scaffold a new Python project or rename an existing one. Dry-run by default; use --apply / -g for side effects."
    )
    parser.add_argument("pkgname", nargs="?", default=None, help="Package name (or old name for --rename)")
    parser.add_argument(
        "-V",
        "--scaffold-version",
        action="version",
        version=f"scaffold {SCAFFOLD_VERSION}",
        help="show program's version number and exit",
    )
    parser.add_argument(
        "-r", "--rename", default=None, metavar="NEW", help="Rename the current (or given) project to NEW"
    )
    parser.add_argument("-s", "--single-file", action="store_true", default=False)
    parser.add_argument("-c", "--cython", action="store_true", default=False)
    parser.add_argument("-C", "--cython-package", action="store_true", default=False)
    parser.add_argument("-l", "--cli", action="store_true", default=False)
    parser.add_argument("-n", "--no-cli", action="store_true", default=False)
    parser.add_argument("-t", "--tests", action="store_true", default=False)
    parser.add_argument("-N", "--no-tests", action="store_true", default=False)
    parser.add_argument("-p", "--pre-commit", action="store_true", default=False)
    parser.add_argument("-o", "--no-pre-commit", action="store_true", default=False)
    parser.add_argument("-g", "--git", action="store_true", default=False)
    parser.add_argument("-a", "--author", default=None)
    parser.add_argument("-e", "--email", default=None)
    parser.add_argument("-d", "--description", default=None)
    parser.add_argument("-E", "--version", default=None)
    parser.add_argument("-P", "--python", default=None)
    parser.add_argument("-L", "--license", choices=VALID_LICENSES, default=None)
    parser.add_argument("-u", "--url", default=None)
    parser.add_argument("-k", "--keywords", default=None, help="Comma-separated")
    parser.add_argument("-R", "--readme-format", choices=["md", "rst"], default=None)
    parser.add_argument("-b", "--build-backend", dest="backend", choices=VALID_BACKENDS, default=None)
    parser.add_argument("-A", "--layout", choices=VALID_LAYOUTS, default=None)
    parser.add_argument("-i", "--cli-framework", choices=VALID_CLI, default=None)
    parser.add_argument("-T", "--tests-framework", choices=VALID_TEST_FRAMEWORKS, default=None)
    parser.add_argument("-D", "--docs", choices=VALID_DOCS, default=None)
    parser.add_argument("-I", "--ci", choices=VALID_CI, default=None)
    parser.add_argument("-O", "--docker", action="store_true", default=False)
    parser.add_argument("-y", "--py-typed", action="store_true", default=False)
    parser.add_argument("-x", "--executable", action="store_true", default=False)
    parser.add_argument("-m", "--module-vars", action="store_true", default=False)
    parser.add_argument("-Y", "--cython-annotate", action="store_true", default=False)
    parser.add_argument("--cython-directives", default=None)
    parser.add_argument("-H", "--cython-include-dirs", default=None)
    parser.add_argument("-U", "--cython-pure-python", action="store_true", default=False)
    parser.add_argument("-M", "--repo-templates", action="store_true", default=False)
    parser.add_argument("-G", "--git-message", default=None)
    parser.add_argument("--initial-tag", default=None)
    parser.add_argument("-S", "--git-user-name", default=None)
    parser.add_argument("--git-user-email", default=None)
    parser.add_argument("--ssh-remote", action="store_true", default=False)
    parser.add_argument("-B", "--no-scrub", action="store_true", default=False)
    parser.add_argument("--public", action="store_true", default=False)
    parser.add_argument("--github-description", default=None)
    parser.add_argument("--github-topics", default=None)
    parser.add_argument("--github-org", default=None)
    parser.add_argument("-f", "--env-file", default=None)
    parser.add_argument("-K", "--token-env", default=None)
    parser.add_argument("--no-dotenv", action="store_true", default=False)
    parser.add_argument("--check-auth", action="store_true", default=False)
    parser.add_argument("--dry-run", action="store_true", default=False)
    parser.add_argument("-F", "--force", action="store_true", default=False)
    parser.add_argument("--check-pypi", action="store_true", default=False)
    parser.add_argument("-Q", "--require-git-clean", action="store_true", default=False)
    parser.add_argument("-q", "--quiet", action="store_true", default=False)
    parser.add_argument("-v", "--verbose", action="store_true", default=False)
    parser.add_argument("-j", "--json", dest="json_output", action="store_true", default=False)
    parser.add_argument("--no-color", action="store_true", default=False)
    parser.add_argument("--tree", action="store_true", default=False)
    parser.add_argument("-X", "--next-steps", action="store_true", default=False)
    parser.add_argument("--interactive", action="store_true", default=False)
    parser.add_argument("--config", default=None)
    parser.add_argument("--save-config", action="store_true", default=False)
    parser.add_argument("--profile", default=None)
    return parser


def parse_args(argv: list[str]) -> argparse.Namespace:
    return _build_parser().parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    "Run the command-line interface."
    from dotenv import load_dotenv

    args: argparse.Namespace = parse_args(argv if argv is not None else sys.argv[1:])

    if args.no_dotenv:
        os.environ.pop("SCAFFOLD_NO_DOTENV", None)
    else:
        env_path = Path(args.env_file) if args.env_file else ENV_PATH
        load_dotenv(dotenv_path=env_path, override=False)

    config_path: Path = Path(args.config) if args.config else DEFAULT_CONFIG_PATH
    config: dict[str, Any] = load_config_file(config_path, args.profile)
    apply_config(args, config)

    if args.interactive and not args.rename and not args.check_auth:
        updated = prompt_missing({
            "author": args.author,
            "email": args.email,
            "description": args.description,
            "license": args.license,
            "backend": args.backend,
        })
        args.author = updated.get("author") or args.author
        args.email = updated.get("email") or args.email
        args.description = updated.get("description") or args.description
        args.license = updated.get("license") or args.license
        args.backend = updated.get("backend") or args.backend

    if args.save_config:
        save_config(args, config_path, args.profile)

    if args.check_auth:
        token = get_github_token(args.token_env or "GITHUB_TOKEN")
        user = get_github_user(token)
        print(f"Authenticated as GitHub user: {user}")
        return 0

    if args.rename:
        if args.dry_run:
            pass
        return do_rename(args)

    if not args.pkgname:
        print("Error: pkgname is required (or use --rename)", file=sys.stderr)
        return 1

    validate_name(args.pkgname)
    if args.require_git_clean:
        check_git_clean(Path.cwd())
    if args.check_pypi and not check_pypi_availability(args.pkgname):
        print(f"Warning: PyPI name {args.pkgname!r} is already taken", file=sys.stderr)

    cfg: ProjectConfig = build_config_from_args(args)

    if cfg.layout == "cython" and cfg.backend != "setuptools":
        msg = "Error: cython layouts require --build-backend setuptools"
        raise SystemExit(msg)
    if cfg.layout == "single" and cfg.backend not in VALID_BACKENDS:
        msg = f"Error: unknown backend {cfg.backend!r}"
        raise SystemExit(msg)
    if cfg.initial_tag and not cfg.do_git:
        msg = "Error: --initial-tag requires -g/--git"
        raise SystemExit(msg)

    if args.interactive and not cfg.do_git:
        pass

    if not args.quiet:
        print(f"Scaffolding {cfg.layout} layout for {cfg.name!r}")
    result: dict[str, Any] = scaffold_project(
        cfg, force=bool(args.force), dry_run=bool(args.dry_run), quiet=bool(args.quiet)
    )
    root: Path = Path(result["root"])

    if args.dry_run:
        if args.json_output:
            print(json.dumps(result, indent=2))
        return 0

    if not args.quiet:
        print(f"Project root: {root}")
        print(f"  created: {len(result['created'])} file(s)")
        for rel in result["created"]:
            print(f"    + {rel}")
        if result["skipped"]:
            print(f"  skipped (already exist): {len(result['skipped'])} file(s)")

    github_url: str | None = None
    if cfg.do_git:
        token = get_github_token(cfg.token_env)
        user = get_github_user(token)
        owner = cfg.github_org or user
        repo = get_or_create_github_repo(
            token,
            owner,
            cfg.name,
            private=not cfg.github_public,
            description=cfg.github_description or cfg.description,
            org=cfg.github_org,
        )
        if cfg.github_topics:
            set_github_topics(token, owner, cfg.name, cfg.github_topics)
        remote_url = f"https://{user}:{token}@github.com/{owner}/{cfg.name}.git"
        git_init_and_push(cfg, root, remote_url, bool(args.quiet))
        scrub_remote_token(cfg, root, owner, bool(args.quiet))
        github_url = repo.get("html_url")
        result["github_url"] = github_url
    if args.json_output:
        print(json.dumps(result, indent=2))
    elif not args.quiet:
        print_next_steps(cfg, root, did_git=cfg.do_git, github_url=github_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
