#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: inliner.py -- Pinliner, a package-to-single-file inliner CLI.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI, module inliner.py, __version__ "0.3.0", named
  Pinliner. It inlines one or more package directories into one runnable .py file that embeds
  every module's source (or compiled bytecode) plus a meta-path importer that reconstructs the
  package hierarchy at import time; the alternate output is a zip archive of the sources.
- Shebang: #!/data/data/com.termux/files/usr/bin/env python (Termux path). Stdlib only:
  argparse, base64, contextlib, fnmatch, json, marshal, os, sys, time, plus "from __future__
  import annotations"; tempfile and zipfile are imported lazily inside the functions that
  use them.

FUNCTIONAL REQUIREMENTS
- Build the CLI with argparse: description "Pinliner - Python Inliner (Version 0.3.0)",
  argument_default set to the empty string (unset optionals default to ""), formatter_class
  argparse.RawTextHelpFormatter.
- Positional packages: nargs="*", default ["."]. Positional outfile: nargs="?".
- --set-except / --no-except: shared dest "set_hook" (store_true / store_false, default None);
  force or suppress the embedded loader's excepthook; None means auto-detect.
- --tag (dest "tagging", store_true, default False): mark each embedded file with a
  "<tag:<relpath>>" line before its payload.
- --exclude PATTERN (dest "exclude", action "append", repeatable): fnmatch globs matched
  against the package-relative path and against its basename.
- --pyc (store_true): embed base64(marshal.dumps(compile(code, relpath, "exec"))) as payload.
- --check (store_true, py format only): exit 0 if the existing outfile equals the generated
  content, else write "Output differs: <path>" to stderr and exit 1.
- --format: choices ["py", "zip"], default "py". --version: prints "<prog> 0.3.0".
- The parser must subclass ArgumentParser and override error() to print the full help, then
  "\nERROR: <message>\n" to stderr, and exit with code 2.
- main(): cfg.outfile_path = cfg.outfile; if no outfile was given, len(packages) >= 2, and the
  last packages entry is not itself a package, pop it and use it as the output path.
- validate_args(): every packages entry must be a directory containing an __init__.py file;
  else write "ERROR: <package> is not a python package" per offender to stderr and exit 1;
  default cfg.exclude to [].
- Exit codes: 0 success or check passes; 1 invalid package or check differs; 2 argparse error,
  --check without an outfile ("ERROR: --check requires an output file"), --check with
  --format zip ("ERROR: --check is not supported with --format zip"), zip without an outfile
  ("ERROR: --format zip requires an output file").
- is_module(path): os.path.isfile(path) and path endswith ".py". is_package(path):
  os.path.isdir(path) and isfile of os.path.join(path, "__init__.py").

GENERATED FILE FORMAT (py mode)
- Order of writes: template prefix; a line holding only '''; concatenated module payloads
  (each optionally preceded by its tag line); a line holding only '''; two lineseps plus
  "inliner_packages = " (no trailing newline) then the JSON dict then one linesep; template
  postfix with no trailing newline. All writes go through output(), which appends os.linesep
  when newline is True.
- Template constants: _TEMPLATE holds the output skeleton with placeholders
  %{DEFAULT_PACKAGE}, %{LOADER_VERSION}, %{FORCE_EXC_HOOK}, %{LOADER_CODE} and the cut marker
  ${CONTENTS} (constant TEMPLATE_PATTERN). template(cfg) writes the prefix (text before the
  marker) with placeholders replaced by, respectively, cfg.default_module, __version__,
  str(cfg.set_hook) (renders None/True/False), and _embed_string of the rendered loader code;
  it returns the postfix text after the marker. _LOADER_CODE is a %-format template filled
  with {"version": __version__, "pyc_mode": repr(cfg.pyc)}.
- Prefix content: import os/sys/types; PINLINED_DEFAULT_PACKAGE = '<default package basename>';
  PINLINER_MODULE_NAME = 'pinliner_loader'; loader_version = '0.3.0'; FORCE_EXC_HOOK;
  inliner_importer_code = <embedded loader source>.
- Payload embedding (process_file): dotted module name = relpath without extension with
  os.path.sep replaced by "."; strip a trailing ".__init__" (9 chars) and record is_package as
  1/0. Capture start/end offsets with cfg.outfile.tell() around the payload and the int mtime
  of the source file. Source payload: file text (read encoding utf-8, newline "") with every
  ''' escaped to backslash + '''; a trailing newline is appended only in tag mode. pyc payload:
  the base64 text, same tag-mode newline rule.
- inliner_packages dict: maps dotted name to [is_package, start, end, mtime, relpath];
  rendered via json.dumps then line-wrapped: replace "]," with "]," + linesep + 3 spaces,
  replace "[" with "[" + linesep + 8 spaces, then re-emit as first char + linesep + inner
  body + linesep + last char.
- Embedded loader class InlinerImporter (fields data, datafile, per-module source cache):
  constructor takes (data, datafile, set_excepthook=True) and, when set_excepthook, installs
  sys.excepthook = staticmethod that prints via traceback.print_exception. find_module /
  find_spec answer only names present in data. get_source (pyc mode returns '') re-opens the
  generated file (encoding utf-8, newline ""), seeks to start, reads end - start chars,
  unescapes backslash + ''' back to ''', and caches. get_code: pyc mode returns
  marshal.loads(base64.b64decode(range text)); else compile(source, filename, "exec").
  exec_module sets __package__ (fullname for packages, parent for plain modules), __path__ =
  [os.path.dirname(original relpath)] for packages, __file__ = original relpath, __loader__;
  in source mode populates linecache.cache[original_path] = (len, None, lines, original_path);
  registers in sys.modules before exec and pops it on failure if it was not already present;
  create_module returns None; load_module is a legacy shim.
- Postfix prepare_package(): build or reuse a module named "pinliner_loader_" + major version
  holding InlinerImporter by exec-ing the loader code into a fresh module; reuse an existing
  sys.meta_path finder that is an InlinerImporter with identical data; set_excepthook =
  FORCE_EXC_HOOK, or when None, sys.__excepthook__ == sys.excepthook; append the importer to
  sys.meta_path. Read the default package payload between its offsets, unescape ''', compile
  with filename "<pkg>/__init__.py", clear globals, restore the captured __name__, set
  __file__, __package__, __loader__ and __path__ = ["<pkg>"] (only when not run as __main__),
  then exec the compiled code. Call prepare_package() unconditionally at module bottom.
- run_py(cfg): render into a NamedTemporaryFile (mode "w", encoding "utf-8", newline="",
  delete=False, suffix ".py"), read it back with the same encoding/newline, unlink with
  contextlib.suppress(OSError), then: --check compares against the existing outfile (a
  missing file counts as differing); else write to cfg.outfile_path (utf-8, newline="") or
  sys.stdout.write(content); returns the exit code.
- run_zip(cfg): refuse --check and require an outfile (messages above); write a zipfile with
  compression ZIP_DEFLATED where each module is a ZipInfo named by its package-relative path
  with date_time from SOURCE_DATE_EPOCH (time.gmtime(int(env or 0))[:6]; 0 on ValueError) and
  compress_type ZIP_DEFLATED; recurse into subpackages; iterate sorted(os.listdir()); apply
  --exclude.

PUBLIC INTERFACE
- Constants: __version__ = "0.3.0"; TEMPLATE_PATTERN = "${CONTENTS}"; _LOADER_CODE; _TEMPLATE.
- _embed_string(s): render a Python string literal; empty -> "''"; single line -> repr(line);
  multi-line -> parenthesized per-line reprs, each on its own 4-space-indented line.
- output(cfg, what, newline=True): write to cfg.outfile; append os.linesep when newline.
- process_file(cfg, base_dir, package_path) -> (dotted, is_package, start, end, mtime,
  relpath). template(cfg) -> str postfix. _is_excluded(path, patterns) -> bool.
- process_directory(cfg, base_dir, package_path) -> list of process_file tuples (depth-first,
  sorted). generate_inlined(cfg): sets cfg.default_module to basename of packages[0] and
  writes the entire output.
- run_py(cfg) -> int; run_zip(cfg) -> int; _zip_timestamp(); _zip_directory(zf, cfg, base_dir,
  package_path, timestamp).
- parse_args() -> argparse.Namespace; validate_args(cfg) -> None (exits on bad input);
  main() -> int.
- Entry point: if __name__ == "__main__": sys.exit(main()).

EDGE CASES & ERROR HANDLING
- A non-package positional is a hard error (exit 1) unless consumed as the outfile by the
  trailing heuristic; the heuristic must not fire when the last entry is a package.
- Module payloads are concatenated without separators in non-tag mode; the recorded offsets
  delimit them, so no payload may contain an unescaped '''.
- The temp file is always removed, even when generation raises (finally + suppress(OSError)).

NON-FUNCTIONAL
- Deterministic output for identical inputs and mtimes; zip mode honors SOURCE_DATE_EPOCH for
  reproducible archives. No network, no config files. Runs unchanged on Linux and Termux."""

from __future__ import annotations
import argparse
import base64
import contextlib
import fnmatch
import json
import marshal
import os
import sys
import time


__version__ = "0.3.0"
TEMPLATE_PATTERN = "${CONTENTS}"


_LOADER_CODE = r"""
import base64
import importlib.util
import linecache
import marshal
import os
import sys
import types


class InlinerImporter:
    version = '%(version)s'
    pyc_mode = %(pyc_mode)s

    def __init__(self, data, datafile, set_excepthook=True):
        self.data = data
        self.datafile = datafile
        self._source_cache = {}
        if set_excepthook:
            sys.excepthook = self.excepthook

    @staticmethod
    def excepthook(type, value, traceback):
        import traceback as tb
        tb.print_exception(type, value, traceback)

    def find_module(self, fullname, path=None):
        if fullname in self.data:
            return self
        return None

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in self.data:
            return None
        return importlib.util.spec_from_loader(fullname, self)

    def get_source(self, fullname):
        if self.pyc_mode:
            return ''
        cached = self._source_cache.get(fullname)
        if cached is not None:
            return cached
        info = self.data[fullname]
        start, end = info[1], info[2]
        with open(self.datafile, 'r', encoding='utf-8', newline='') as f:
            f.seek(start)
            raw = f.read(end - start)
        source = raw.replace(r"\'''", "'''")
        self._source_cache[fullname] = source
        return source

    def get_code(self, fullname, filename):
        if self.pyc_mode:
            info = self.data[fullname]
            start, end = info[1], info[2]
            with open(self.datafile, 'r', encoding='utf-8', newline='') as f:
                f.seek(start)
                raw = f.read(end - start)
            return marshal.loads(base64.b64decode(raw))
        source = self.get_source(fullname)
        return compile(source, filename, 'exec')

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        fullname = module.__name__
        info = self.data[fullname]
        is_package = info[0]
        original_path = info[4]
        exists = fullname in sys.modules

        if is_package:
            module.__package__ = fullname
            module.__path__ = [os.path.dirname(original_path)]
        else:
            module.__package__ = fullname.rsplit('.', 1)[0]

        module.__file__ = original_path
        module.__loader__ = self

        if not self.pyc_mode:
            source = self.get_source(fullname)
            lines = source.splitlines(keepends=True)
            linecache.cache[original_path] = (
                len(source), None, lines, original_path
            )

        sys.modules[fullname] = module

        try:
            code = self.get_code(fullname, original_path)
            exec(code, module.__dict__)
        except BaseException:
            if not exists:
                sys.modules.pop(fullname, None)
            raise

    def load_module(self, fullname):
        if fullname in sys.modules:
            return sys.modules[fullname]
        module = types.ModuleType(fullname)
        self.exec_module(module)
        return module
"""


_TEMPLATE = r"""import os
import sys
import types

PINLINED_DEFAULT_PACKAGE = '%{DEFAULT_PACKAGE}'
PINLINER_MODULE_NAME = 'pinliner_loader'
loader_version = '%{LOADER_VERSION}'

FORCE_EXC_HOOK = %{FORCE_EXC_HOOK}

inliner_importer_code = %{LOADER_CODE}

${CONTENTS}


def prepare_package():
    module_name = PINLINER_MODULE_NAME + '_' + loader_version.split('.')[0]

    module = sys.modules.get(module_name)
    if not module:
        module = types.ModuleType(module_name)
        module.__package__ = ''
        module.__file__ = module_name + '.py'
        exec(inliner_importer_code, module.__dict__)
        sys.modules[module_name] = module

    filename = os.path.splitext(__file__)[0] + '.py'

    importer = None
    for finder in sys.meta_path:
        if (isinstance(finder, module.InlinerImporter) and
                finder.data == inliner_packages):
            importer = finder
            break

    if importer is None:
        if FORCE_EXC_HOOK is None:
            set_excepthook = sys.__excepthook__ == sys.excepthook
        else:
            set_excepthook = FORCE_EXC_HOOK
        importer = module.InlinerImporter(
            inliner_packages, filename, set_excepthook
        )
        sys.meta_path.append(importer)

    __, start, end, ts, orig = inliner_packages[PINLINED_DEFAULT_PACKAGE]
    with open(filename, 'r', encoding='utf-8', newline='') as datafile:
        datafile.seek(start)
        code = datafile.read(end - start)

    def_package = PINLINED_DEFAULT_PACKAGE
    name = __name__
    filename = def_package + '/__init__.py'
    compiled_code = compile(
        code.replace(r"\'''", "'''"), filename, 'exec'
    )

    globals().clear()
    if name != '__main__':
        globals()['__path__'] = [def_package]
    else:
        def_package = None
    globals().update(__file__=filename,
                     __package__=def_package,
                     __name__=name,
                     __loader__=importer)
    exec(compiled_code)


prepare_package()
"""


def _embed_string(s):
    lines = s.splitlines(keepends=True)
    if not lines:
        return "''"
    if len(lines) == 1:
        return repr(lines[0])
    parts = ["(\n"]
    for line in lines:
        parts.append(f"    {line!r}\n")
    parts.append(")")
    return "".join(parts)


def output(cfg, what, newline=True):
    cfg.outfile.write(what)
    if newline:
        cfg.outfile.write(os.linesep)


def process_file(cfg, base_dir, package_path):
    if cfg.tagging:
        output(cfg, f"<tag:{package_path}>")

    dotted = os.path.splitext(package_path)[0].replace(os.path.sep, ".")
    package_start = cfg.outfile.tell()
    full_path = os.path.join(base_dir, package_path)

    with open(full_path, "r", encoding="utf-8", newline="") as f:
        code = f.read()

    is_package = 1 if dotted.endswith("__init__") else 0
    if is_package:
        dotted = dotted[:-9]

    if cfg.pyc:
        compiled = compile(code, package_path, "exec")
        encoded = base64.b64encode(marshal.dumps(compiled)).decode("ascii")
        output(cfg, encoded, newline=cfg.tagging)
    else:
        output(cfg, code.replace("'''", r"\'''"), newline=cfg.tagging)

    package_end = cfg.outfile.tell()
    timestamp = int(os.path.getmtime(full_path))
    return dotted, is_package, package_start, package_end, timestamp, package_path


def template(cfg):
    prefix_end = _TEMPLATE.index(TEMPLATE_PATTERN)
    prefix = _TEMPLATE[:prefix_end]
    prefix = prefix.replace("%{FORCE_EXC_HOOK}", str(cfg.set_hook))
    prefix = prefix.replace("%{DEFAULT_PACKAGE}", cfg.default_module)
    prefix = prefix.replace("%{LOADER_VERSION}", __version__)
    loader_code = _LOADER_CODE % {"version": __version__, "pyc_mode": repr(cfg.pyc)}
    prefix = prefix.replace("%{LOADER_CODE}", _embed_string(loader_code))
    cfg.outfile.write(prefix)
    return _TEMPLATE[prefix_end + len(TEMPLATE_PATTERN) :]


def _is_excluded(path, patterns):
    for pattern in patterns:
        if fnmatch.fnmatch(path, pattern):
            return True
        if fnmatch.fnmatch(os.path.basename(path), pattern):
            return True
    return False


def process_directory(cfg, base_dir, package_path):
    files = []
    contents_dir = os.path.join(base_dir, package_path)
    for content in sorted(os.listdir(contents_dir)):
        next_path = os.path.join(package_path, content)
        full_path = os.path.join(base_dir, next_path)
        if cfg.exclude and _is_excluded(next_path, cfg.exclude):
            continue
        if is_module(full_path):
            files.append(process_file(cfg, base_dir, next_path))
        elif is_package(full_path):
            files.extend(process_directory(cfg, base_dir, next_path))
    return files


def generate_inlined(cfg):
    cfg.default_module = os.path.split(cfg.packages[0])[1]
    postfix = template(cfg)
    files = []
    output(cfg, "'''")
    for package_path in cfg.packages:
        base_dir, module_name = os.path.split(package_path)
        files.extend(process_directory(cfg, base_dir, module_name))
    output(cfg, "'''")
    inliner_packages = {d[0]: d[1:] for d in files}
    data = json.dumps(inliner_packages)
    data = data.replace("],", "]," + os.linesep + "   ")
    data = data.replace("[", "[" + os.linesep + 8 * " ")
    data = f"{data[0]}{os.linesep}{data[1:-1]}{os.linesep}{data[-1]}"
    output(cfg, 2 * os.linesep + "inliner_packages = ", newline=False)
    output(cfg, data)
    output(cfg, postfix, newline=False)


def run_py(cfg):
    import tempfile

    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", delete=False, suffix=".py")
    tmp_path = tmp.name
    cfg.outfile = tmp
    try:
        try:
            generate_inlined(cfg)
            tmp.flush()
        finally:
            tmp.close()
        with open(tmp_path, "r", encoding="utf-8", newline="") as f:
            content = f.read()
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)

    if cfg.check:
        if not cfg.outfile_path:
            sys.stderr.write("ERROR: --check requires an output file\n")
            return 2
        existing = ""
        if os.path.exists(cfg.outfile_path):
            with open(cfg.outfile_path, "r", encoding="utf-8", newline="") as f:
                existing = f.read()
        if existing == content:
            return 0
        sys.stderr.write(f"Output differs: {cfg.outfile_path}\n")
        return 1

    if cfg.outfile_path:
        with open(cfg.outfile_path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
    else:
        sys.stdout.write(content)
    return 0


def _zip_timestamp():
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        try:
            ts = int(epoch)
        except ValueError:
            ts = 0
    else:
        ts = 0
    return time.gmtime(ts)[:6]


def _zip_directory(zf, cfg, base_dir, package_path, timestamp):
    import zipfile

    contents_dir = os.path.join(base_dir, package_path)
    for content in sorted(os.listdir(contents_dir)):
        next_path = os.path.join(package_path, content)
        full_path = os.path.join(base_dir, next_path)
        if cfg.exclude and _is_excluded(next_path, cfg.exclude):
            continue
        if is_module(full_path):
            zi = zipfile.ZipInfo(next_path, date_time=timestamp)
            zi.compress_type = zipfile.ZIP_DEFLATED
            with open(full_path, "rb") as f:
                zf.writestr(zi, f.read())
        elif is_package(full_path):
            _zip_directory(zf, cfg, base_dir, next_path, timestamp)


def run_zip(cfg):
    import zipfile

    if cfg.check:
        sys.stderr.write("ERROR: --check is not supported with --format zip\n")
        return 2
    if not cfg.outfile_path:
        sys.stderr.write("ERROR: --format zip requires an output file\n")
        return 2
    timestamp = _zip_timestamp()
    with zipfile.ZipFile(cfg.outfile_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for package_path in cfg.packages:
            base_dir, module_name = os.path.split(package_path)
            _zip_directory(zf, cfg, base_dir, module_name, timestamp)
    return 0


def parse_args():
    class MyParser(argparse.ArgumentParser):
        def error(self, message):
            self.print_help()
            sys.stderr.write(f"\nERROR: {message}\n")
            sys.exit(2)

    parser = MyParser(
        description=f"Pinliner - Python Inliner (Version {__version__})",
        argument_default="",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "packages",
        nargs="*",
        default=["."],
        help="Package directory/directories to inline (default: current directory).",
    )
    parser.add_argument("outfile", nargs="?", help="Output file (default: stdout).")
    parser.add_argument(
        "--set-except",
        default=None,
        dest="set_hook",
        action="store_true",
        help="Force setting handler for uncaught exceptions.",
    )
    parser.add_argument(
        "--no-except",
        default=None,
        dest="set_hook",
        action="store_false",
        help="Don't set handler for uncaught exceptions.",
    )
    parser.add_argument(
        "--tag", default=False, dest="tagging", action="store_true", help="Mark with <tag:file_path> each added file."
    )
    parser.add_argument(
        "--exclude",
        default=None,
        dest="exclude",
        action="append",
        metavar="PATTERN",
        help="Exclude files matching glob pattern (repeatable).",
    )
    parser.add_argument(
        "--pyc", default=False, dest="pyc", action="store_true", help="Embed precompiled bytecode instead of source."
    )
    parser.add_argument(
        "--check",
        default=False,
        dest="check",
        action="store_true",
        help="Check if output is up-to-date; exit 1 if not.",
    )
    parser.add_argument(
        "--format", default="py", dest="format", choices=["py", "zip"], help="Output format (default: py)."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args()


def is_module(path):
    return os.path.isfile(path) and path.endswith(".py")


def is_package(path):
    return os.path.isdir(path) and os.path.isfile(os.path.join(path, "__init__.py"))


def validate_args(cfg):
    missing = False
    for package in cfg.packages:
        if not is_package(package):
            sys.stderr.write(f"ERROR: {package} is not a python package\n")
            missing = True
    if missing:
        sys.exit(1)
    cfg.exclude = cfg.exclude or []


def main():
    cfg = parse_args()
    cfg.outfile_path = cfg.outfile
    if not cfg.outfile_path and len(cfg.packages) >= 2 and not is_package(cfg.packages[-1]):
        # The trailing argument is an output file, not another package to inline.
        cfg.outfile_path = cfg.packages.pop()
    cfg.outfile = None
    validate_args(cfg)
    if cfg.format == "zip":
        return run_zip(cfg)
    return run_py(cfg)


if __name__ == "__main__":
    sys.exit(main())
