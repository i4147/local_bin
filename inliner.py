#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


TEMPLATE_DATA = rf"""
import os
import sys
import types

PINLINED_DEFAULT_PACKAGE = '%{DEFAULT_PACKAGE}'
PINLINER_MODULE_NAME = 'pinliner_loader'
loader_version = '0.2.0'

FORCE_EXC_HOOK = %{FORCE_EXC_HOOK}

inliner_importer_code = '''
import importlib.util
import marshal
import os
import struct
import sys
import types


class InlinerImporter:
    version = '%(loader_version)s'

    def __init__(self, data, datafile, set_excepthook=True):
        self.data = data
        self.datafile = datafile
        if set_excepthook:
            sys.excepthook = self.excepthook

    @staticmethod
    def excepthook(type, value, traceback):
        import traceback as tb
        tb.print_exception(type, value, traceback)

    # --- Legacy finder API (kept for compatibility) ---
    def find_module(self, fullname, path=None):
        if fullname in self.data:
            return self
        return None

    # --- Modern finder API (PEP 451) ---
    def find_spec(self, fullname, path=None, target=None):
        if fullname not in self.data:
            return None
        return importlib.util.spec_from_loader(fullname, self)

    def get_source(self, fullname):
        __, start, end, ts = self.data[fullname]
        with open(self.datafile) as datafile:
            datafile.seek(start)
            return datafile.read(end - start)

    def get_code(self, fullname, filename):
        py_ts = self.data[fullname][3]
        pyc_path = filename + 'c'

        try:
            with open(pyc_path, 'rb') as pyc:
                pyc_magic = pyc.read(4)
                pyc_ts = struct.unpack('<I', pyc.read(4))[0]
                if pyc_magic == importlib.util.MAGIC_NUMBER and pyc_ts == py_ts:
                    return marshal.load(pyc)
        except OSError:
            pass

        code = self.get_source(fullname)
        compiled_code = compile(code, filename, 'exec')

        try:
            with open(pyc_path, 'wb') as pyc:
                pyc.write(importlib.util.MAGIC_NUMBER)
                pyc.write(struct.pack('<I', py_ts))
                marshal.dump(compiled_code, pyc)
        except OSError:
            pass
        return compiled_code

    def create_module(self, spec):
        # Let the default machinery create the module object.
        return None

    def exec_module(self, module):
        fullname = module.__name__
        # If the module is already in sys.modules we reload but won't remove
        # the entry if we fail.
        exists = fullname in sys.modules

        is_package = self.data[fullname][0]
        path = fullname.replace('.', os.path.sep)
        if is_package:
            module.__package__ = fullname
            module.__file__ = os.path.join(path, '__init__.py')
            module.__path__ = [path]
        else:
            module.__package__ = fullname.rsplit('.', 1)[0]
            module.__file__ = path + '.py'

        module.__loader__ = self
        sys.modules[fullname] = module

        try:
            compiled_code = self.get_code(fullname, module.__file__)
            exec(compiled_code, module.__dict__)
        except BaseException:
            if not exists:
                sys.modules.pop(fullname, None)
            raise

    def load_module(self, fullname):
        # Legacy loader API, kept for backwards compatibility.
        if fullname in sys.modules:
            return sys.modules[fullname]

        is_package = self.data[fullname][0]
        path = fullname.replace('.', os.path.sep)
        module = types.ModuleType(fullname)
        if is_package:
            module.__package__ = fullname
            module.__file__ = os.path.join(path, '__init__.py')
            module.__path__ = [path]
        else:
            module.__package__ = fullname.rsplit('.', 1)[0]
            module.__file__ = path + '.py'

        self.exec_module(module)
        return module
''' % {"loader_version": loader_version}

${CONTENTS}


def prepare_package():
    # Loader's module name changes with each major version to be able to have
    # different loaders working at the same time.
    module_name = PINLINER_MODULE_NAME + '_' + loader_version.split('.')[0]

    # If the loader code is not already loaded we create a specific module for
    # it. We need to do it this way so that the functions in there are not
    # compiled with a reference to this module's global dictionary in
    # __globals__.
    module = sys.modules.get(module_name)
    if not module:
        module = types.ModuleType(module_name)
        module.__package__ = ''
        module.__file__ = module_name + '.py'
        exec(inliner_importer_code, module.__dict__)
        sys.modules[module_name] = module

    # We cannot use __file__ directly because on the second run __file__ will
    # be the compiled file (.pyc) and that's not the file we want to read.
    filename = os.path.splitext(__file__)[0] + '.py'

    # Add our own finder and loader for this specific package if it's not
    # already there.
    # This must be done before we initialize the package, as it may import
    # packages and modules contained in the package itself.
    importer = None
    for finder in sys.meta_path:
        if (isinstance(finder, module.InlinerImporter) and
                finder.data == inliner_packages):
            importer = finder
            break

    if importer is None:
        # If we haven't forced the setting of the uncaught exception handler
        # we replace it only if it hasn't been replaced yet, this is because
        # CPython default handler does not use traceback or even linecache, so
        # it never calls get_source method to get the code, but for example
        # IPython does, so we don't need to replace the handler.
        if FORCE_EXC_HOOK is None:
            set_excepthook = sys.__excepthook__ == sys.excepthook
        else:
            set_excepthook = FORCE_EXC_HOOK

        importer = module.InlinerImporter(inliner_packages, filename,
                                          set_excepthook)
        sys.meta_path.append(importer)

    __, start, end, ts = inliner_packages[PINLINED_DEFAULT_PACKAGE]
    with open(filename) as datafile:
        datafile.seek(start)
        code = datafile.read(end - start)

    # We need everything to be local variables before we clear the global dict
    def_package = PINLINED_DEFAULT_PACKAGE
    name = __name__
    filename = def_package + '/__init__.py'
    compiled_code = compile(code, filename, 'exec')

    # Prepare globals to execute __init__ code
    globals().clear()
    # If we've been called directly we cannot set __path__
    if name != '__main__':
        globals()['__path__'] = [def_package]
    else:
        def_package = None
    globals().update(__file__=filename,
                     __package__=def_package,
                     __name__=name,
                     __loader__=importer)

    exec(compiled_code)


# Prepare loader's module and populate this namespace only with package's
# __init__
prepare_package()
"""
TEMPLATE_PATTERN = "${CONTENTS}"

_JSON_INDENT = 8


def output(cfg, what, newline=True):
    cfg.outfile.write(what)
    if newline:
        cfg.outfile.write(os.linesep)


def process_file(cfg, base_dir, package_path):
    if cfg.tagging:
        output(cfg, f"<tag:{package_path}>")

    path = os.path.splitext(package_path)[0].replace(os.path.sep, ".")
    package_start = cfg.outfile.tell()
    full_path = os.path.join(base_dir, package_path)

    with open(full_path, "r", encoding="utf-8") as f:
        code = f.read()
        output(cfg, code.replace("'''", r"\'''"), newline=cfg.tagging)

    package_end = cfg.outfile.tell()
    is_package = 1 if path.endswith("__init__") else 0
    if is_package:
        path = path[:-9]

    timestamp = int(os.path.getmtime(full_path))
    return path, is_package, package_start, package_end, timestamp


def template(cfg):
    template_data = TEMPLATE_DATA

    prefix_end = template_data.index(TEMPLATE_PATTERN)
    prefix_data = (
        template_data[:prefix_end]
        .replace("%{FORCE_EXC_HOOK}", str(cfg.set_hook))
        .replace("%{DEFAULT_PACKAGE}", cfg.default_module)
    )
    cfg.outfile.write(prefix_data)

    postfix_begin = prefix_end + len(TEMPLATE_PATTERN)
    return template_data[postfix_begin:]


def process_directory(cfg, base_dir, package_path):
    files = []
    contents_dir = os.path.join(base_dir, package_path)

    for content in os.listdir(contents_dir):
        next_path = os.path.join(package_path, content)
        full_path = os.path.join(base_dir, next_path)

        if is_module(full_path):
            files.append(process_file(cfg, base_dir, next_path))
        elif is_package(full_path):
            files.extend(process_directory(cfg, base_dir, next_path))

    return files


def process_files(cfg):
    cfg.default_module = os.path.split(cfg.packages[0])[1]
    postfix = template(cfg)

    files = []
    output(cfg, "'''")
    for package_path in cfg.packages:
        base_dir, module_name = os.path.split(package_path)
        files.extend(process_directory(cfg, base_dir, module_name))
    output(cfg, "'''")

    inliner_packages = {data[0]: data[1:] for data in files}

    # Pretty-print JSON with a custom, readable layout
    data = json.dumps(inliner_packages)
    data = data.replace("],", "]," + os.linesep + "   ")
    data = data.replace("[", "[" + os.linesep + _JSON_INDENT * " ")
    data = f"{data[0]}{os.linesep}{data[1:-1]}{os.linesep}{data[-1]}"

    output(cfg, 2 * os.linesep + "inliner_packages = ", newline=False)
    output(cfg, data)
    output(cfg, postfix, newline=False)
    cfg.outfile.close()


def parse_args():
    class MyParser(argparse.ArgumentParser):
        def error(self, message):
            self.print_help()
            sys.stderr.write(f"\nERROR: {message}\n")
            sys.exit(2)

    general_description = f"""Pinliner - Python Inliner (Version {__version__})

    This tool allows you to merge all files that comprise a Python package into
a single file and be able to use this single file as if it were a package.

    Imports will work as usual so if you have a package structure like:
        .
        └── [my_package]
             ├── file_a.py
             ├── [sub_package]
             │    ├── file_b.py
             │    └── __init__.py
             ├── __init__.py

    And you execute:
        $ mkdir test
        $ pinliner my_package test/my_package.py
        $ cd test
        $ python

    You'll be able to use this file as if it were the real package:
        >>> import my_package
        >>> from my_package import file_a as a_file
        >>> from my_package.sub_package import file_b

    And __init__.py contents will be executed as expected when importing
my_package and you'll be able to access its contents like you would with your
normal package.  Modules will also behave as usual.

    By default there is no visible separation between the different modules'
source code, but one can be enabled for clarity with option --tag, which will
include a newline and a <tag:file_path> tag before each of the source files.
"""

    parser = MyParser(
        description=general_description,
        epilog=None,
        argument_default="",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument("package", help="Package to inline.")
    parser.add_argument(
        "outfile",
        nargs="?",
        type=argparse.FileType("w", encoding="utf-8"),
        default=sys.stdout,
        help="Output file.",
    )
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
        "--tag",
        default=False,
        dest="tagging",
        action="store_true",
        help="Mark with <tag:file_path> each added file.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser.parse_args()


def is_module(path):
    return os.path.isfile(path) and path.endswith(".py")


def is_package(path):
    return os.path.isdir(path) and os.path.isfile(os.path.join(path, "__init__.py"))


def validate_args(cfg):
    missing = False
    cfg.packages = [cfg.package]
    for package in cfg.packages:
        if not is_package(package):
            sys.stderr.write(f"ERROR: {package} is not a python package\n")
            missing = True
    if missing:
        sys.exit(1)


def main():
    cfg = parse_args()
    validate_args(cfg)
    process_files(cfg)


if __name__ == "__main__":
    main()
