#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: ledger-import.py - import bank CSVs into Beancount journals.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI named ledger-import (prog='ledger-import', no
  parser description; shebang '#!/data/data/com.termux/files/usr/bin/env python', 'from
  __future__ import annotations') with four subcommands: scan (identify CSV layouts), import
  (bank CSVs -> Beancount journal), reconcile (duplicates and transfer candidates) and learn
  (derive reviewable categorization rules from a journal).
- Beancount is an optional dependency ('pip install beancount'): journal loading falls back
  to a minimal built-in parser; validation degrades to a stderr note; learn requires it.
- Stdlib: argparse, collections.defaultdict, contextlib, csv, dataclasses, datetime (date,
  datetime), decimal (Decimal, InvalidOperation), difflib.SequenceMatcher, fnmatch.translate,
  json, os, pathlib.Path, re, sys, typing (TYPE_CHECKING, Any, Iterable); collections.abc
  Iterator only under TYPE_CHECKING; tomllib imported lazily in load_rules.

CLI SURFACE (build_parser(); subparsers dest='command', required=True)
- scan: paths nargs='*' default ['.']; dispatches to scan(paths).
- import: files nargs='*' default ['.']; -a/--account required; -o/--out required; -r/--rules
  (TOML rules path); -c/--currency default 'CAD'; -f/--format choices ('beancount',) default
  'beancount'.
- reconcile: -j/--journal required; -s/--since (ISO date); -F/--format choices ('table',
  'json') default 'table'; -w/--window type=int default 2.
- learn: -J/--journal required; -R/--from (dest='from_path') required; -O/--out default
  'learned-rules.toml'.
- main() -> int: parse and run args.func(args); OSError, ValueError and csv.Error are caught,
  printed as 'ledger-import: error: {exc}' to stderr, exit 2. __main__ guard:
  raise SystemExit(main()).

CSV LAYER
- ALIASES maps logical columns to accepted header names (heuristics, not bank-specific):
  date: date, transaction date, posted date, posting date, trans date, value date;
  description: description, details, memo, narrative, transaction, payee, merchant;
  amount: amount, transaction amount, net amount; debit: debit, withdrawal, money out,
  debits; credit: credit, deposit, money in, credits; currency: currency, ccy,
  currency code.
- DATE_FORMATS: '%Y-%m-%d', '%m/%d/%Y', '%d/%m/%Y', '%m/%d/%y', '%d/%m/%y', '%Y/%m/%d',
  '%d-%b-%Y', '%b %d, %Y'.
- normalize(value): collapse whitespace runs to single spaces, strip, lowercase.
- header_key(value): lowercase, replace every non-alphanumeric run with one space, strip.
- parse_date(value, formats=DATE_FORMATS) -> date: try strptime with each format, then
  datetime.fromisoformat; failure raises ValueError('unrecognized date: {value!r}').
- parse_money(value) -> Decimal: empty, '-', em dash chr(0x2014) or en dash chr(0x2013) give
  0; parenthesised values are negative; strip '(', ')' and commas and NBSP chr(0xa0); a
  trailing '-' also means negative; delete every character except digits, '.', '+', '-';
  empty or sign-only gives 0; Decimal parse failure raises ValueError('invalid amount:
  {value!r}'); negative inputs yield -abs(result).
- read_csv(path) -> (headers, rows, delimiter): read with encoding 'utf-8-sig' and
  errors='replace'; sniff the delimiter from the first 8192 chars among , ; tab | (fall back
  to ','); csv.DictReader over text.splitlines(); missing header raises ValueError('{path}:
  no CSV header found'); header names and cell keys/values are stripped, None keys dropped.
- find_column(headers, aliases): exact header_key match first, then headers whose key starts
  with an alias key plus a space (e.g. 'Transaction Date (local)').
- infer_date_format(rows, column): first (row, format) pair that strptime-parses wins;
  default '%Y-%m-%d'.

FINGERPRINTING (fingerprint(path) -> tuple[Fingerprint, list[dict[str, str]]])
- @dataclass(frozen=True) Fingerprint: name, date_column, description_column, amount_column,
  debit_column, credit_column, currency_column, date_format, delimiter, headers
  (tuple[str, ...]), confidence: float.
- Identify the six logical columns via ALIASES. date and description are mandatory
  (ValueError '{path}: could not identify date and description columns; headers were
  {headers!r}'); amount or debit/credit is mandatory (ValueError '{path}: no amount or
  debit/credit column identified').
- confidence starts 0.5; +0.2 with an amount column else +0.15; +0.1 with debit or credit;
  +0.1 with currency; +0.1 when at least one row date parses; capped at 0.99. name is always
  'Generic CSV'; date_format from infer_date_format.

RULES
- load_rules(path: Path | None) -> list[tuple[re.Pattern[str], str]]: None gives []; TOML
  file with a 'rules' array of tables, each needing 'pattern' and 'account' (ValueError
  'each [[rules]] entry needs pattern and account'); patterns compiled with re.IGNORECASE.
- categorize(description, rules) -> str | None: first rule whose pattern searches true.

IMPORT PIPELINE (import_files(args) -> int)
- Expand args.files: directories yield sorted recursive '*.csv' scans, files pass through.
- Per file: fingerprint, print '{path}: {name}; confidence={confidence:.0%}; date=
  {date_column!r} ({date_format}); amount={amount_column or 'debit/credit'}', then
  parse_rows.
- parse_rows(path, fp, rows, account, default_currency) -> list[Transaction]: row numbers
  start at 2 (header is line 1); rows whose date fails to parse (footer summaries, blanks)
  or whose description is empty are skipped; amount comes from the amount column, else
  -abs(debit) + abs(credit) (debit is always money out, credit money in); currency is the
  row value uppercased or default_currency.upper(); source_file is str(path.resolve()).
- @dataclass(frozen=True) Transaction: date: date; account: str; amount: Decimal; currency:
  str; description: str; source_file: str = ''; source_line: int = 0.
- transaction_key(tx) -> (date, account, amount, currency, normalize(description)); used to
  deduplicate within the supplied files (first wins).
- Output handling: if --out exists, load its transactions; when every imported transaction is
  already present print 'No new transactions; {out} already contains these imports.' and
  return 0; otherwise raise FileExistsError('{out} already exists and has new transactions
  to add. Choose a new --out path; this tool will not overwrite it.') (caught by main ->
  exit 2). No dated transactions at all: print 'No dated transactions found.', return 0.
- Journal content: first line '; Generated by ledger-import. Review uncertain (!) entries.'
  then one block per transaction via render_transaction; written UTF-8 after mkdir -p;
  then validate_beancount(out); print 'Wrote {n} transactions to {out}' and 'Add this to
  your main journal: include "{resolved out}"'. Return 0.
- render_transaction(tx, rules) -> str: category = categorize or 'Expenses:Uncategorized';
  flag '!' when uncategorized else '*'; description escapes backslash then double quote;
  amount_text formats Decimal.normalize() with 'f'; block lines (in order):
  '{date.isoformat()} {flag} "{escaped}"', '  source_file: {json-quoted source_file}',
  '  source_line: {source_line}', '  date_basis: "CSV transaction date (inferred)"',
  '  {account}  {amount} {currency}', '  {category}  {counterpart} {currency}'
  (counterpart = -amount), plus a trailing blank line. json quoting is json.dumps with
  ensure_ascii=False (helpers quote() and escape_beancount_string()).

JOURNAL READING (journal_transactions(path) -> list[Transaction])
- Preferred path: beancount.loader.load_file; load errors raise ValueError('{path}:
  Beancount reported errors: {first 5 joined by "; "}'); each Beancount Transaction entry
  contributes one Transaction per posting whose account starts with 'Assets:' or
  'Liabilities:' and has units: amount Decimal(str(number)), currency units.currency,
  description narration or payee or '', source_file/source_line from entry meta
  (source_line int(... or 0)).
- Fallback (beancount not installed) minimal parser over UTF-8 lines: a header line matching
  ISO-date, then ' * ' or ' ! ', then a quoted narration sets the current date/description
  and resets source meta; 'source_file:' lines parse the remainder after the first colon as
  JSON (errors suppressed); 'source_line:' lines parse an int (errors suppressed); indented
  postings matching (Assets:|Liabilities:) account, signed decimal amount and uppercase
  currency produce Transactions.

SCAN COMMAND (scan(paths) -> int)
- Per path: directories expand to sorted recursive '*.csv' files, else the path itself.
  Print '{candidate}: {name}, confidence={confidence:.0%}, columns={len(headers)},
  delimiter={delimiter!r}, date={date_column!r}, amount={amount_column or (debit_column,
  credit_column)!r}'; OSError/ValueError per candidate prints '{candidate}: unidentified
  ({exc})'. Return 0.

RECONCILE COMMAND (reconcile(args) -> int)
- Load journal transactions; keep those with date >= --since (ISO date, default date.min).
- Duplicates: sort by (date, source_file, source_line); any transaction_key seen before is
  reported as (first, duplicate).
- Transfer candidates: greedy scan in order; skip already-used and zero amounts; find the
  best later transaction on a different account with the same currency, exactly opposite
  amount and date distance <= --window days; score = SequenceMatcher ratio of the normalized
  descriptions minus 0.01 per day of distance; the best pair is consumed (used set).
- Unmatched payment candidates: unused transactions whose normalized description contains
  one of 'payment', 'autopay', 'auto pay', 'card payment', 'payment received',
  'credit card payment'.
- --format json prints json.dumps(result, indent=2, ensure_ascii=False) with keys
  'transfers' (amount, currency, left/right {date, account, description}), 'duplicates'
  (date, account, amount, currency, description, first_source, duplicate_source,
  first_line, duplicate_line) and 'unmatched_payment_candidates' (date, account, amount,
  currency, description); amounts use amount_text.
- Table format: 'TRANSFERS ({n}) candidate matches, amount/date +/-{window}d' with per pair
  '  {amount} {currency}  {a.date} {a.account} "{a.description}"  {chr(0x2194)}  {b.date}
  {b.account} "{b.description}"'; 'DUPLICATES ({n})' with '  {date} {account} {amount}
  {currency} "{description}" {chr(0x2014)} {first.source_file}:{first.source_line} and
  {dup.source_file}:{dup.source_line}'; 'UNMATCHED PAYMENT CANDIDATES ({n})' with '  {date}
  {account} {amount} {currency} "{description}"'. Return 0.

LEARN COMMAND (learn(args) -> int)
- Requires beancount; when it is missing print 'Learning requires Beancount: pip install
  beancount' to stderr and return 2. Journal load errors raise ValueError('Beancount journal
  has errors; cannot learn safely').
- Source set: --from is a directory (sorted recursive '*.csv') or a single file, resolved.
  Learn from journal entries NOT originating from those files: for every such entry with at
  least one Assets:/Liabilities: posting, at least one Expenses:/Income: posting and a
  narration, record (first Expenses:/Income: account, narration).
- No learned pairs: print 'No categorized journal transactions found to learn from.' to
  stderr, return 1.
- Write --out (default 'learned-rules.toml'): comment '# Review these exact-match rules
  before using them.', blank line, then per account (sorted) and narration (sorted) a
  '[[rules]]' table with 'pattern' = JSON-quoted '^' + re.escape(narration) + '$' and
  'account' = JSON-quoted account, separated by blank lines (joined with '\n'). Print
  'Wrote {output}'. Return 0.

VALIDATION (validate_beancount(path) -> None)
- With beancount installed: loader.load_file; any load error raises ValueError('Beancount
  validation failed:' plus the first 10 error strings joined by newlines).
- Without beancount: print 'Note: install beancount to validate output: pip install
  beancount' to stderr and return (non-fatal).

EDGE CASES & ERROR HANDLING
- CSV sniffing falls back to ','; BOM-stripped, malformed bytes replaced; footer rows and
  blank descriptions skipped during import.
- Existing output journals are never overwritten; a fully idempotent re-run is a no-op
  (exit 0), otherwise exit 2 with the FileExistsError message.
- Per-candidate failures in scan never abort the run; import/reconcile/learn errors surface
  through main as 'ledger-import: error: {exc}' with exit 2.

NON-FUNCTIONAL
- Decimal arithmetic throughout (no float money); deterministic output (sorted rules,
  stable ordering); whole CSVs in memory (fine for bank exports).
- _scandir_glob(root, pattern, *, recursive=False): os.scandir-backed drop-in for
  Path.glob/rglob used for '*.csv' discovery: fnmatch.translate per component, dotfiles
  matched, '**' whole-component only, symlinked directories not descended, absolute
  patterns raise NotImplementedError, empty non-recursive patterns raise ValueError."""

from __future__ import annotations
import argparse
from collections import defaultdict
import contextlib
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any, Iterable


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


# These aliases help identify common CSV layouts. They are heuristics, not
# institution-specific, verified bank fingerprints.
ALIASES: dict[str, Any] = {
    "date": ("date", "transaction date", "posted date", "posting date", "trans date", "value date"),
    "description": ("description", "details", "memo", "narrative", "transaction", "payee", "merchant"),
    "amount": ("amount", "transaction amount", "net amount"),
    "debit": ("debit", "withdrawal", "money out", "debits"),
    "credit": ("credit", "deposit", "money in", "credits"),
    "currency": ("currency", "ccy", "currency code"),
}

DATE_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%m/%d/%y",
    "%d/%m/%y",
    "%Y/%m/%d",
    "%d-%b-%Y",
    "%b %d, %Y",
)


@dataclass(frozen=True)
class Fingerprint:
    name: str
    date_column: str
    description_column: str
    amount_column: str | None
    debit_column: str | None
    credit_column: str | None
    currency_column: str | None
    date_format: str
    delimiter: str
    headers: tuple[str, ...]
    confidence: float


@dataclass(frozen=True)
class Transaction:
    date: date
    account: str
    amount: Decimal
    currency: str
    description: str
    source_file: str = ""
    source_line: int = 0


def normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def header_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.strip().lower()).strip()


def parse_date(value: str, formats: Iterable[str] = DATE_FORMATS) -> date:

    value = value.strip()
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    # ISO timestamps are common in exports.
    try:
        return datetime.fromisoformat(value).date()
    except ValueError as exc:
        msg = f"unrecognized date: {value!r}"
        raise ValueError(msg) from exc


def parse_money(value: str) -> Decimal:
    """Parse common money forms, including (12.34), -12.34, and 12.34-."""

    raw = value.strip()
    if not raw or raw in {"-", "—", "–"}:
        return Decimal(0)
    negative = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()").replace(",", "").replace("\u00a0", "").strip()
    if raw.endswith("-"):
        negative = True
        raw = raw[:-1]
    raw = re.sub(r"[^\d.+-]", "", raw)
    if not raw or raw in {"+", "-"}:
        return Decimal(0)
    try:
        result = Decimal(raw)
    except InvalidOperation as exc:
        msg = f"invalid amount: {value!r}"
        raise ValueError(msg) from exc
    return -abs(result) if negative else result


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]], str]:

    # utf-8-sig strips a UTF-8 BOM; replacement keeps a malformed byte from
    # making an otherwise readable statement unusable.
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    if not reader.fieldnames:
        msg = f"{path}: no CSV header found"
        raise ValueError(msg)
    headers = [str(h).strip() for h in reader.fieldnames if h is not None]
    rows = []
    for row in reader:
        rows.append({str(k).strip(): (v or "").strip() for k, v in row.items() if k is not None})
    return headers, rows, delimiter


def find_column(headers: list[str], aliases: Iterable[str]) -> str | None:
    normalized = {header_key(h): h for h in headers}
    for alias in aliases:
        if header_key(alias) in normalized:
            return normalized[header_key(alias)]
    # Permit header extensions such as "Transaction Date (local)".
    for h in headers:
        key = header_key(h)
        if any(key.startswith(header_key(alias) + " ") for alias in aliases):
            return h
    return None


def infer_date_format(rows: list[dict[str, str]], column: str) -> str:

    for row in rows:
        value = row.get(column, "").strip()
        for fmt in DATE_FORMATS:
            try:
                datetime.strptime(value, fmt)
                return fmt
            except ValueError:
                continue
    return "%Y-%m-%d"


def fingerprint(path: Path) -> tuple[Fingerprint, list[dict[str, str]]]:
    headers, rows, delimiter = read_csv(path)
    date_col = find_column(headers, ALIASES["date"])
    description_col = find_column(headers, ALIASES["description"])
    amount_col = find_column(headers, ALIASES["amount"])
    debit_col = find_column(headers, ALIASES["debit"])
    credit_col = find_column(headers, ALIASES["credit"])
    currency_col = find_column(headers, ALIASES["currency"])

    if not date_col or not description_col:
        msg = f"{path}: could not identify date and description columns; headers were {headers!r}"
        raise ValueError(msg)
    if not amount_col and not (debit_col or credit_col):
        msg = f"{path}: no amount or debit/credit column identified"
        raise ValueError(msg)

    usable_dates = 0
    for row in rows:
        try:
            parse_date(row.get(date_col, ""))
            usable_dates += 1
        except ValueError:
            pass  # Footer lines and blank rows are ignored during import.

    confidence = 0.5
    confidence += 0.2 if amount_col else 0.15
    confidence += 0.1 if debit_col or credit_col else 0
    confidence += 0.1 if currency_col else 0
    confidence += 0.1 if usable_dates else 0
    confidence = min(confidence, 0.99)

    fp = Fingerprint(
        name="Generic CSV",
        date_column=date_col,
        description_column=description_col,
        amount_column=amount_col,
        debit_column=debit_col,
        credit_column=credit_col,
        currency_column=currency_col,
        date_format=infer_date_format(rows, date_col),
        delimiter=delimiter,
        headers=tuple(headers),
        confidence=confidence,
    )
    return fp, rows


def load_rules(path: Path | None) -> list[tuple[re.Pattern[str], str]]:

    import tomllib

    if path is None:
        return []
    with path.open("rb") as f:
        data = tomllib.load(f)
    result = []
    for item in data.get("rules", []):
        pattern = item.get("pattern")
        account = item.get("account")
        if not pattern or not account:
            msg = "each [[rules]] entry needs pattern and account"
            raise ValueError(msg)
        result.append((re.compile(pattern, re.IGNORECASE), account))
    return result


def categorize(description: str, rules: list[tuple[re.Pattern[str], str]]) -> str | None:
    for pattern, account in rules:
        if pattern.search(description):
            return account
    return None


def parse_rows(
    path: Path, fp: Fingerprint, rows: list[dict[str, str]], account: str, default_currency: str
) -> list[Transaction]:
    transactions = []
    for line, row in enumerate(rows, start=2):
        try:
            when = parse_date(row.get(fp.date_column, ""))
        except ValueError:
            continue  # Empty rows and statement footer summaries.

        description = row.get(fp.description_column, "").strip()
        if not description:
            continue

        if fp.amount_column:
            amount = parse_money(row.get(fp.amount_column, ""))
        else:
            debit = parse_money(row.get(fp.debit_column, "")) if fp.debit_column else Decimal(0)
            credit = parse_money(row.get(fp.credit_column, "")) if fp.credit_column else Decimal(0)
            # Debit columns are treated as money out and credit columns as
            # money in, regardless of whether the export displays positives.
            amount = -abs(debit) + abs(credit)

        currency = (
            row.get(fp.currency_column, "").strip().upper() if fp.currency_column else ""
        ) or default_currency.upper()
        transactions.append(
            Transaction(
                date=when,
                account=account,
                amount=amount,
                currency=currency,
                description=description,
                source_file=str(path.resolve()),
                source_line=line,
            )
        )
    return transactions


def amount_text(amount: Decimal) -> str:
    return format(amount.normalize(), "f")


def quote(value: str) -> str:

    return json.dumps(value, ensure_ascii=False)


def transaction_key(tx: Transaction) -> tuple[Any, ...]:
    return (tx.date, tx.account, tx.amount, tx.currency, normalize(tx.description))


def render_transaction(tx: Transaction, rules: list[tuple[re.Pattern[str], str]]) -> str:
    category = categorize(tx.description, rules)
    uncertain = category is None
    category = category or "Expenses:Uncategorized"
    flag = "!" if uncertain else "*"
    escaped = tx.description.replace("\\", "\\\\").replace('"', '\\"')
    amount = amount_text(tx.amount)
    counterpart = amount_text(-tx.amount)

    # Every generated transaction balances by construction. The account amount
    # follows the CSV's sign; the categorized posting is its exact opposite.
    return "\n".join([
        f'{tx.date.isoformat()} {flag} "{escaped}"',
        f"  source_file: {quote(tx.source_file)}",
        f"  source_line: {tx.source_line}",
        f'  date_basis: "CSV transaction date (inferred)"',
        f"  {tx.account}  {amount} {tx.currency}",
        f"  {category}  {counterpart} {tx.currency}",
        "",
    ])


def journal_transactions(path: Path) -> list[Transaction]:
    """Read Beancount transactions, preferring Beancount's own loader."""

    from beancount import loader
    from beancount.core.data import Transaction as BeancountTransaction

    try:
        entries, errors, _ = loader.load_file(str(path))
        if errors:
            details = "; ".join(str(error) for error in errors[:5])
            msg = f"{path}: Beancount reported errors: {details}"
            raise ValueError(msg)
        found = []
        for entry in entries:
            if not isinstance(entry, BeancountTransaction):
                continue
            postings = [p for p in entry.postings if p.units and p.units.number is not None]
            # One record per posting in Assets/Liabilities; generated imports
            # have exactly one such source-account posting.
            for posting in postings:
                if not posting.account.startswith(("Assets:", "Liabilities:")):
                    continue
                meta = entry.meta or {}
                amount = Decimal(str(posting.units.number))
                found.append(
                    Transaction(
                        date=entry.date,
                        account=posting.account,
                        amount=amount,
                        currency=posting.units.currency,
                        description=entry.narration or entry.payee or "",
                        source_file=str(meta.get("source_file", "")),
                        source_line=int(meta.get("source_line", 0) or 0),
                    )
                )
        return found
    except ImportError:
        pass

    # Minimal fallback parser for files produced by this script.
    found: list[Transaction] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    current_date: date | None = None
    description = ""
    source_file = ""
    source_line = 0
    for line in lines:
        match = re.match(r'^(\d{4}-\d\d-\d\d)\s+[*!]\s+"(.*)"', line)
        if match:
            current_date = date.fromisoformat(match.group(1))
            description = match.group(2)
            source_file, source_line = "", 0
            continue
        if current_date is None:
            continue
        if "source_file:" in line:
            with contextlib.suppress(json.JSONDecodeError):
                source_file = json.loads(line.split(":", 1)[1].strip())
        elif "source_line:" in line:
            with contextlib.suppress(ValueError):
                source_line = int(line.split(":", 1)[1].strip())
        else:
            posting = re.match(
                r"^\s+(Assets:[\w:-]+|Liabilities:[\w:-]+)\s+" r"(-?\d+(?:\.\d+)?)\s+([A-Z][A-Z0-9]*)\s*$", line
            )
            if posting:
                found.append(
                    Transaction(
                        current_date,
                        posting.group(1),
                        Decimal(posting.group(2)),
                        posting.group(3),
                        description,
                        source_file,
                        source_line,
                    )
                )
    return found


def escape_beancount_string(value: str) -> str:

    return json.dumps(value, ensure_ascii=False)


def validate_beancount(path: Path) -> None:
    from beancount import loader

    try:
        pass
    except ImportError:
        print("Note: install beancount to validate output: pip install beancount", file=sys.stderr)
        return
    _, errors, _ = loader.load_file(str(path))
    if errors:
        raise ValueError("Beancount validation failed:\n" + "\n".join(str(error) for error in errors[:10]))


def import_files(args: argparse.Namespace) -> int:
    out = Path(args.out)
    rules = load_rules(Path(args.rules) if args.rules else None)
    all_transactions: list[Transaction] = []

    expanded: list[str] = []
    for filename in args.files:
        path = Path(filename)
        expanded.extend(
            sorted(str(p) for p in _scandir_glob(path, "*.csv", recursive=True)) if path.is_dir() else [filename]
        )
    for filename in expanded:
        path = Path(filename)
        fp, rows = fingerprint(path)
        print(
            f"{path}: {fp.name}; confidence={fp.confidence:.0%}; "
            f"date={fp.date_column!r} ({fp.date_format}); "
            f"amount={fp.amount_column or 'debit/credit'}"
        )
        all_transactions.extend(parse_rows(path, fp, rows, args.account, args.currency))

    # Remove repeated rows within the supplied files.
    unique: dict[tuple[Any, ...], Transaction] = {}
    for tx in all_transactions:
        unique.setdefault(transaction_key(tx), tx)
    all_transactions = list(unique.values())

    # Avoid overwriting an existing journal. If the requested output exists,
    # use it only to detect a fully idempotent re-run; otherwise ask for a new
    # output filename rather than changing the file.
    if out.exists():
        existing = journal_transactions(out)
        existing_keys = {transaction_key(tx) for tx in existing}
        new = [tx for tx in all_transactions if transaction_key(tx) not in existing_keys]
        if not new:
            print(f"No new transactions; {out} already contains these imports.")
            return 0
        msg = (
            f"{out} already exists and has new transactions to add. "
            "Choose a new --out path; this tool will not overwrite it."
        )
        raise FileExistsError(msg)

    if not all_transactions:
        print("No dated transactions found.")
        return 0

    content = "; Generated by ledger-import. Review uncertain (!) entries.\n"
    content += "".join(render_transaction(tx, rules) for tx in all_transactions)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    validate_beancount(out)
    print(f"Wrote {len(all_transactions)} transactions to {out}")
    print(f'Add this to your main journal: include "{out.resolve()}"')
    return 0


def scan(paths: list[str]) -> int:
    for item in paths:
        path = Path(item)
        candidates = sorted(_scandir_glob(path, "*.csv", recursive=True)) if path.is_dir() else [path]
        for candidate in candidates:
            try:
                fp, _ = fingerprint(candidate)
                print(
                    f"{candidate}: {fp.name}, confidence={fp.confidence:.0%}, "
                    f"columns={len(fp.headers)}, delimiter={fp.delimiter!r}, "
                    f"date={fp.date_column!r}, amount="
                    f"{fp.amount_column or (fp.debit_column, fp.credit_column)!r}"
                )
            except (OSError, ValueError) as exc:
                print(f"{candidate}: unidentified ({exc})")
    return 0


def reconcile(args: argparse.Namespace) -> int:

    transactions = journal_transactions(Path(args.journal))
    since = date.fromisoformat(args.since) if args.since else date.min
    transactions = [tx for tx in transactions if tx.date >= since]

    # Repeated postings with the same account/date/amount/description are
    # likely overlapping statement rows. Report later instances as duplicates.
    seen: dict[tuple[Any, ...], Transaction] = {}
    duplicates = []
    for tx in sorted(transactions, key=lambda x: (x.date, x.source_file, x.source_line)):
        key = transaction_key(tx)
        if key in seen:
            duplicates.append((seen[key], tx))
        else:
            seen[key] = tx

    # Pair opposite amounts on different accounts within the date window.
    # This is intentionally a candidate finder: review matches before treating
    # them as confirmed transfers.
    candidates = []
    used: set[int] = set()
    for i, left in enumerate(transactions):
        if i in used or left.amount == 0:
            continue
        best: tuple[float, int, Transaction] | None = None
        for j in range(i + 1, len(transactions)):
            right = transactions[j]
            if j in used or right.account == left.account:
                continue
            if right.currency != left.currency or right.amount != -left.amount:
                continue
            days = abs((right.date - left.date).days)
            if days > args.window:
                continue
            similarity = SequenceMatcher(None, normalize(left.description), normalize(right.description)).ratio()
            score = similarity - (days * 0.01)
            if best is None or score > best[0]:
                best = (score, j, right)
        if best:
            _, j, right = best
            used.update((i, j))
            candidates.append((left, right))

    unmatched_payments = []
    payment_words = ("payment", "autopay", "auto pay", "card payment", "payment received", "credit card payment")
    for i, tx in enumerate(transactions):
        if i in used:
            continue
        text = normalize(tx.description)
        if any(word in text for word in payment_words):
            unmatched_payments.append(tx)

    result = {
        "transfers": [
            {
                "amount": amount_text(a.amount),
                "currency": a.currency,
                "left": {"date": a.date.isoformat(), "account": a.account, "description": a.description},
                "right": {"date": b.date.isoformat(), "account": b.account, "description": b.description},
            }
            for a, b in candidates
        ],
        "duplicates": [
            {
                "date": b.date.isoformat(),
                "account": b.account,
                "amount": amount_text(b.amount),
                "currency": b.currency,
                "description": b.description,
                "first_source": a.source_file,
                "duplicate_source": b.source_file,
                "first_line": a.source_line,
                "duplicate_line": b.source_line,
            }
            for a, b in duplicates
        ],
        "unmatched_payment_candidates": [
            {
                "date": tx.date.isoformat(),
                "account": tx.account,
                "amount": amount_text(tx.amount),
                "currency": tx.currency,
                "description": tx.description,
            }
            for tx in unmatched_payments
        ],
    }

    if args.format == "json":
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    print(f"TRANSFERS ({len(candidates)}) candidate matches, amount/date ±{args.window}d")
    for a, b in candidates:
        print(
            f"  {amount_text(a.amount)} {a.currency}  {a.date} {a.account} "
            f'"{a.description}"  ↔  {b.date} {b.account} "{b.description}"'
        )
    print(f"DUPLICATES ({len(duplicates)})")
    for first, duplicate in duplicates:
        print(
            f"  {duplicate.date} {duplicate.account} "
            f"{amount_text(duplicate.amount)} {duplicate.currency} "
            f'"{duplicate.description}" — {first.source_file}:{first.source_line} '
            f"and {duplicate.source_file}:{duplicate.source_line}"
        )
    print(f"UNMATCHED PAYMENT CANDIDATES ({len(unmatched_payments)})")
    for tx in unmatched_payments:
        print(f'  {tx.date} {tx.account} {amount_text(tx.amount)} {tx.currency} "{tx.description}"')
    return 0


def learn(args: argparse.Namespace) -> int:

    from beancount import loader
    from beancount.core.data import Transaction as BeancountTransaction

    transactions = journal_transactions(Path(args.journal))
    source = Path(args.from_path)
    source_paths = {
        str(p.resolve())
        for p in (sorted(_scandir_glob(source, "*.csv", recursive=True)) if source.is_dir() else [source])
    }
    learned: dict[str, set[str]] = defaultdict(set)

    for tx in transactions:
        if tx.source_file and str(Path(tx.source_file).resolve()) in source_paths:
            continue
        # The fallback journal reader retains the source posting and narration.
        # Learn category assignments from matching narrations where possible
        # via Beancount's transaction postings.
        try:
            entries, errors, _ = loader.load_file(args.journal)
            if errors:
                msg = "Beancount journal has errors; cannot learn safely"
                raise ValueError(msg)
            for entry in entries:
                if not isinstance(entry, BeancountTransaction):
                    continue
                narration = entry.narration or entry.payee or ""
                if entry.meta and str(entry.meta.get("source_file", "")) in source_paths:
                    continue
                source_accounts = [p for p in entry.postings if p.account.startswith(("Assets:", "Liabilities:"))]
                categories = [p for p in entry.postings if p.account.startswith(("Expenses:", "Income:"))]
                if source_accounts and categories and narration:
                    learned[categories[0].account].add(narration)
        except ImportError:
            print("Learning requires Beancount: pip install beancount", file=sys.stderr)
            return 2

    if not learned:
        print("No categorized journal transactions found to learn from.", file=sys.stderr)
        return 1

    # Exact quoted narration patterns are conservative: users can broaden them
    # after reviewing the generated TOML.
    lines = ["# Review these exact-match rules before using them.", ""]
    for account, narrations in sorted(learned.items()):
        for narration in sorted(narrations):
            lines.extend([
                "[[rules]]",
                f"pattern = {json.dumps('^' + re.escape(narration) + '$')}",
                f"account = {json.dumps(account)}",
                "",
            ])
    output = Path(args.out)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {output}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ledger-import")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="identify CSV layouts")
    p_scan.add_argument("paths", nargs="*", default=["."])
    p_scan.set_defaults(func=lambda a: scan(a.paths))

    p_import = sub.add_parser("import", help="import CSV files to Beancount")
    p_import.add_argument("files", nargs="*", default=["."])
    p_import.add_argument("-a", "--account", required=True)
    p_import.add_argument("-o", "--out", required=True)
    p_import.add_argument("-r", "--rules")
    p_import.add_argument("-c", "--currency", default="CAD")
    p_import.add_argument("-f", "--format", choices=("beancount",), default="beancount")
    p_import.set_defaults(func=import_files)

    p_reconcile = sub.add_parser("reconcile", help="find duplicates and transfer candidates")
    p_reconcile.add_argument("-j", "--journal", required=True)
    p_reconcile.add_argument("-s", "--since")
    p_reconcile.add_argument("-F", "--format", choices=("table", "json"), default="table")
    p_reconcile.add_argument("-w", "--window", type=int, default=2)
    p_reconcile.set_defaults(func=reconcile)

    p_learn = sub.add_parser("learn", help="derive reviewable rules from a journal")
    p_learn.add_argument("-J", "--journal", required=True)
    p_learn.add_argument("-R", "--from", dest="from_path", required=True)
    p_learn.add_argument("-O", "--out", default="learned-rules.toml")
    p_learn.set_defaults(func=learn)

    return parser


def main() -> int:

    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"ledger-import: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
