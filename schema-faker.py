#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: schema-faker.py, a deterministic JSON-Schema/OpenAPI
fixture-data generator that validates every row with jsonschema and writes JSON, JSONL,
CSV or SQL output.

PURPOSE & SCOPE
- Implement schema-faker.py, a single-file CLI that reads a JSON Schema / OpenAPI
  document (or a Pydantic model), generates a configurable number of rows per named
  entity, fills conventional foreign-key fields from generated id pools, validates
  every row against its schema with jsonschema, and writes per-entity files in one of
  four formats. Same seed -> identical output.
- Shebang: "#!/data/data/com.termux/files/usr/bin/env python" (Termux).
- Dependencies: jsonschema (validate_rows; required, guarded import raising
  RuntimeError "Validation requires jsonschema: pip install jsonschema" when missing);
  PyYAML (only for .yaml/.yml inputs; guarded import raising RuntimeError "YAML input
  requires PyYAML: pip install PyYAML"); faker (optional; when importable, seeded per
  instance with the CLI seed to produce realistic values); importlib, urllib.parse
  unquote, csv, decimal, uuid, random from stdlib.
- The argparse parser is built with description=__doc__, so the module docstring
  (this specification) is also the parser description shown in --help.
- Entry: "if __name__ == '__main__': raise SystemExit(main())".

FUNCTIONAL REQUIREMENTS
- CLI (main(argv: list[str] | None = None) -> int):
  - paths: nargs="*", type=Path, metavar "SCHEMA", help "Schema files or directories
    (default: collect *.json/*.yaml/*.yml recursively from '.')."
  - --pydantic: "Import model as module:ClassName".
  - --out: type=Path, default Path("fixtures").
  - --entities: type=int, default 10, help "Rows per named schema".
  - --seed: type=int, default 42.
  - --format: choices ("json", "jsonl", "csv", "sql"), default "json".
  - --attempts: type=int, default 20, help "Bounded generation attempts".
  - --use-examples: store_true, help "Prefer schema examples".
- Validation via parser.error (exit 2): --pydantic together with paths ("Provide
  either --pydantic or schema paths, not both."); no paths and no --pydantic with no
  schemas found under "." ("No schema files (*.json, *.yaml, *.yml) found under '.';
  give a path or --pydantic."); --entities < 0 or --attempts < 1 ("--entities must be
  non-negative and --attempts must be at least 1.").
- Input resolution: with no paths and no --pydantic, collect schema files recursively
  from "." (sorted, deduplicated by resolved path; missing paths warned as
  "schema-faker: warning: path not found: {p}" on stderr). A --pydantic spec loads a
  model from "package.module:ModelName" (ValueError "--pydantic must be in
  'module:ClassName' form." without a colon; Pydantic v2 via model_json_schema(), v1
  via schema(); otherwise TypeError "'{spec!r}' is not a Pydantic model.").
- Entity discovery (find_entities): OpenAPI "components.schemas" first, then Swagger 2
  "definitions", else the whole document as one entity keyed by its "title" or
  "data". No dict-valued entities -> ValueError "No schemas were found."
- Generation (generate): one random.Random(seed) shared by the Generator and relation
  assignment; per entity, per row index, up to --attempts GenerationError retries
  (final failure: "Unable to generate {entity}[{index}] after {attempts} attempts:
  {exc}"). After all rows: apply_relations, then validate_rows.
- Validation: Draft202012Validator with RefResolver.from_schema(document); errors
  sorted by path; first failure raises GenerationError "Validation failed for
  {entity}[{index}] at {location}: {message}. Retry limit: {attempts}." (location is
  dot-joined path or "<root>").
- Output (write_output to out dir, created with parents): single schema -> the --out
  directory itself; multiple schemas -> out/{schema stem}/ per document. Per entity:
  - json: {entity}.json with json_dumps(documents) + "\n".
  - jsonl: {entity}.jsonl, one json_dumps(item, indent=None) + "\n" per row.
  - csv: {entity}.csv via csv.DictWriter (newline=""), fieldnames = sorted union of
    row keys; dict/list/Decimal cell values serialized with json_dumps(indent=None);
    non-object rows -> ValueError "CSV output requires object rows ({entity}).".
  - sql: {entity}.sql with one INSERT per row: INSERT INTO "{table}" ("{col}", ...)
    VALUES (...); identifiers double-quote escaped; values via _sql_value (NULL /
    TRUE / FALSE, numbers verbatim, containers via compact JSON, strings single-quoted
    with '' escaping). Non-object rows -> ValueError "SQL output requires object
    rows ({entity}).".
- Console: per schema "Wrote {total} rows across {n} entities to {out_dir}" and
  "Validated {total} documents; 0 schema violations." on stdout; failures print
  "schema-faker: error: {label}{exc}" to stderr (label "{path}: " only when several
  schemas were given).
- Exit codes: 0 success; 2 when any schema failed (or the pydantic path raised);
  argparse errors exit 2.

PUBLIC INTERFACE
- _MISSING = object() sentinel; SCHEMA_EXTS = (".json", ".yaml", ".yml").
- class GenerationError(RuntimeError): "A schema could not be satisfied within the
  configured attempt limit."
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob()/Path.rglob() (same
  semantics: *, ?, [...], whole-component **, dotfiles matched, no descent into
  symlinked directories); NotImplementedError for patterns starting with "/",
  ValueError for an empty non-recursive pattern or a misplaced "**".
- def load_document(path: Path) -> dict[str, Any]: read utf-8 text; .yaml/.yml via
  yaml.safe_load, else json.loads; non-dict -> ValueError "The schema document must
  be a JSON/YAML object."
- def load_pydantic_model(spec: str) -> dict[str, Any].
- def json_pointer(document: Any, pointer: str) -> Any: only local pointers "#/..."
  (ValueError "Only local JSON Pointer references are supported: {pointer}");
  ~0/~1 unescaping and URL unquoting; list indices via int().
- def dereference(schema: dict[str, Any], document: dict[str, Any]) -> dict[str, Any]:
  resolve a local $ref and merge sibling keywords over the target (non-dict target ->
  ValueError "$ref does not point to a schema object: {ref}").
- def find_entities(document: dict[str, Any]) -> dict[str, dict[str, Any]].
- def semantic_value(name: str, schema: dict[str, Any], fake: Any) -> Any: normalized
  field name (lowercase alphanumerics only) mapped to faker providers: email, name,
  firstname/givenname -> first_name, lastname/surname -> last_name, username,
  phone/phonenumber, company, address (newlines replaced with ", "), street,
  city, zipcode/postalcode -> postcode, url, uuid, date, datetime (iso8601 UTC),
  country -> country_code, currency -> currency_code, slug (sentence lowercased,
  non-alphanumerics to "-", stripped). Without faker -> _MISSING; provider errors ->
  _MISSING.
- class Generator: __init__(document: dict[str, Any], rng: random.Random, seed: int,
  *, use_examples: bool = False, max_depth: int = 12, field_attempts: int = 100)
  creating faker.Faker() seeded with seed when importable (else self.fake = None);
  make(schema, field_name="", depth=0) -> Any implementing, in order: depth limit
  (GenerationError "Maximum recursion depth ({max_depth}) reached at {field_name or
  '<root>'}."), dereference, --use-examples ("example" then random choice of
  "examples" list or dict values), x-faker {"value": ...} constant, x-faker string
  shorthands (email/name/company/address/uuid via semantic_value), "const",
  "enum" (empty enum -> GenerationError), oneOf/anyOf (random branch, empty ->
  GenerationError), allOf (merge dereferenced parts plus siblings), nullability
  (type "null" or nullable: 10% None), type lists (choose a non-null member, 10% None
  when "null" present), inferred kind (properties -> object, items -> array, else
  string), then per kind: object (skip each non-required property with 25%
  probability), array (minItems..max( maxItems, min(minItems,3) ), count =
  rng.randint(minimum, min(maximum, 8)); uniqueItems dedupe plus backfill to
  minimum; maxItems < minItems -> GenerationError), string (_string), integer/number
  (_number), boolean (getrandbits(1)), null; unknown type -> GenerationError
  "Unsupported schema type {kind!r} at ...".
  - _string(schema, field_name): per format - date-time (datetime in years
    2020..2026 plus up to 365 days of seconds, isoformat with "+00:00" replaced by
    "Z"), date (isoformat), time ("HH:MM:SSZ"), uuid (uuid.UUID(int=
    rng.getrandbits(128), version=4)), email (semantic), else semantic by field name
    falling back to _plain_string; candidates are padded to minLength with "x",
    truncated to maxLength, and must re.search-match "pattern"; up to field_attempts
    tries then GenerationError "Could not generate a string satisfying constraints
    at {field_name!r} after {field_attempts} attempts (...)".
  - _plain_string(schema): random alphanumeric string, length rng.randint(minLength
    (default 1), min(maxLength (default max(minimum, 24)), 48)); maxLength <
    minLength -> GenerationError.
  - _number(schema, kind, field_name) -> int | decimal.Decimal: decimal-based bounds
    (minimum defaulting to exclusiveMinimum then 0; maximum defaulting to
    exclusiveMaximum then 1000); exclusive bounds tightened by 1 (integer) or 0.01
    (number); multipleOf honored (integer options list / Decimal step * randint);
    otherwise cents-granular Decimal (randint(low*100, high*100) / 100). Inverted
    ranges or unsatisfiable multiples -> GenerationError.
- def json_dumps(value: Any, *, indent: int | None = 2) -> str: hand-rolled serializer
  emitting Decimal as exact JSON numbers (format(value, "f"); non-finite ->
  ValueError "JSON does not support non-finite numbers."), floats via json.dumps
  (allow_nan=False), strings with ensure_ascii=False, and 2-space-per-level indented
  or compact (indent=None) containers; unknown types -> TypeError.
- def entity_id_property(schema, document) -> str | None: "id" when the (dereferenced)
  entity has an "id" property, else None.
- def infer_foreign_target(field_name, entities, pools) -> str | None: a field ending
  "_id" whose prefix matches an entity name or its singular (removesuffix "s") with a
  non-empty id pool.
- def apply_relations(rows, entities, document, rng) -> None: build id pools per
  entity; for every entity property, a dict x-faker {"foreignKey": "users.id"}
  names the target entity (text before the first "."), falling back to
  infer_foreign_target when that target has no pool; every matching row field is
  (re)assigned rng.choice(pool).
- def validate_rows(rows, entities, document, attempts) -> int: number of documents
  checked; raises GenerationError on the first invalid row.
- def generate(document, entities, count, seed, attempts, use_examples) ->
  dict[str, list[Any]].
- def write_output(rows: dict[str, list[Any]], out: Path, output_format: str) -> None;
  def _sql_value(value: Any) -> str; def collect_schema_paths(paths: "list[Path]") ->
  "list[Path]"; def main(argv: list[str] | None = None) -> int.

EDGE CASES & ERROR HANDLING
- Missing PyYAML/jsonschema/faker degrade with clear RuntimeErrors (faker optional:
  generation falls back to structural random values).
- Recursion-bounded generation (max_depth 12) prevents schema-cycle blowups; every
  generation path is bounded by --attempts at the row level and field_attempts (100)
  at the string level.
- Optional object properties are randomly omitted (25%); foreign keys may therefore
  be re-added by apply_relations even when the generator skipped them.
- Multiple schema documents each get their own output subdirectory and error
  isolation (one bad schema does not stop the others).
- CSV/SQL formats require object rows and raise ValueError otherwise.
- jsonschema validation is the final gate: no row is written before the whole
  entity set validates.

NON-FUNCTIONAL
- Determinism: single seeded random.Random(seed) (default 42) drives the generator,
  faker instance and relation assignment; identical inputs and seed produce byte-
  identical outputs.
- Exactness: numbers stay integers or Decimals end to end (no float rounding).
- Output files are written per entity; directories are created on demand."""

from __future__ import annotations
import argparse
import csv
import datetime as dt
import decimal
from fnmatch import translate
import json
import os
from pathlib import Path
import random
import re
import sys
from typing import TYPE_CHECKING, Any
import uuid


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


class GenerationError(RuntimeError):
    """A schema could not be satisfied within the configured attempt limit."""


def load_document(path: Path) -> dict[str, Any]:
    import yaml

    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            pass
        except ImportError as exc:
            msg = "YAML input requires PyYAML: pip install PyYAML"
            raise RuntimeError(msg) from exc
        document = yaml.safe_load(text)
    else:
        document = json.loads(text)

    if not isinstance(document, dict):
        msg = "The schema document must be a JSON/YAML object."
        raise ValueError(msg)
    return document


def load_pydantic_model(spec: str) -> dict[str, Any]:
    """Load a Pydantic model from 'package.module:ModelName'."""
    import importlib

    if ":" not in spec:
        msg = "--pydantic must be in 'module:ClassName' form."
        raise ValueError(msg)
    module_name, class_name = spec.split(":", 1)
    model = getattr(importlib.import_module(module_name), class_name)
    if hasattr(model, "model_json_schema"):  # Pydantic v2
        return model.model_json_schema()
    if hasattr(model, "schema"):  # Pydantic v1
        return model.schema()
    msg = f"{spec!r} is not a Pydantic model."
    raise TypeError(msg)


def json_pointer(document: Any, pointer: str) -> Any:
    from urllib.parse import unquote

    if not pointer.startswith("#/"):
        msg = f"Only local JSON Pointer references are supported: {pointer}"
        raise ValueError(msg)
    result = document
    for part in pointer[2:].split("/"):
        part = unquote(part.replace("~1", "/").replace("~0", "~"))
        if isinstance(result, list):
            result = result[int(part)]
        else:
            result = result[part]
    return result


def dereference(schema: dict[str, Any], document: dict[str, Any]) -> dict[str, Any]:
    """Resolve a local $ref for generation, retaining sibling keywords."""
    if "$ref" not in schema:
        return schema
    ref = schema["$ref"]
    target = json_pointer(document, ref)
    if not isinstance(target, dict):
        msg = f"$ref does not point to a schema object: {ref}"
        raise ValueError(msg)
    merged = dict(target)
    merged.update({key: value for key, value in schema.items() if key != "$ref"})
    return merged


def find_entities(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return named OpenAPI schemas, or treat a plain schema as one entity."""
    components = document.get("components", {}).get("schemas")
    if isinstance(components, dict) and components:
        return {str(name): schema for name, schema in components.items() if isinstance(schema, dict)}

    # Swagger 2 documents use definitions.
    definitions = document.get("definitions")
    if isinstance(definitions, dict) and definitions:
        return {str(name): schema for name, schema in definitions.items() if isinstance(schema, dict)}

    return {str(document.get("title") or "data"): document}


def semantic_value(name: str, schema: dict[str, Any], fake: Any) -> Any:
    """Return a likely value for familiar field names, or a sentinel."""
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    if fake is None:
        return _MISSING

    providers = {
        "email": fake.email,
        "name": fake.name,
        "firstname": fake.first_name,
        "givenname": fake.first_name,
        "lastname": fake.last_name,
        "surname": fake.last_name,
        "username": fake.user_name,
        "phone": fake.phone_number,
        "phonenumber": fake.phone_number,
        "company": fake.company,
        "address": lambda: fake.address().replace("\n", ", "),
        "street": fake.street_address,
        "city": fake.city,
        "zipcode": fake.postcode,
        "postalcode": fake.postcode,
        "url": fake.url,
        "uuid": fake.uuid4,
        "date": fake.date,
        "datetime": lambda: fake.iso8601(tzinfo=dt.timezone.utc),
        "country": fake.country_code,
        "currency": fake.currency_code,
        "slug": lambda: re.sub(r"[^a-z0-9]+", "-", fake.sentence().lower()).strip("-"),
    }
    provider = providers.get(key)
    if provider:
        try:
            return provider()
        except Exception:
            return _MISSING
    return _MISSING


_MISSING = object()


class Generator:
    def __init__(
        self,
        document: dict[str, Any],
        rng: random.Random,
        seed: int,
        *,
        use_examples: bool = False,
        max_depth: int = 12,
        field_attempts: int = 100,
    ) -> None:
        from faker import Faker

        self.document = document
        self.rng = rng
        self.use_examples = use_examples
        self.max_depth = max_depth
        self.field_attempts = field_attempts
        self.fake = None
        try:
            self.fake = Faker()
            self.fake.seed_instance(seed)
        except ImportError:
            pass

    def make(self, schema: dict[str, Any], field_name: str = "", depth: int = 0) -> Any:
        if depth > self.max_depth:
            msg = f"Maximum recursion depth ({self.max_depth}) reached at {field_name or '<root>'}."
            raise GenerationError(msg)

        schema = dereference(schema, self.document)

        if self.use_examples:
            if "example" in schema:
                return schema["example"]
            if schema.get("examples"):
                examples = schema["examples"]
                return self.rng.choice(examples if isinstance(examples, list) else list(examples.values()))

        extension = schema.get("x-faker")
        if isinstance(extension, dict) and "value" in extension:
            return extension["value"]
        if isinstance(extension, str):
            value = self._extension_value(extension)
            if value is not _MISSING:
                return value

        if "const" in schema:
            return schema["const"]
        if "enum" in schema:
            if not schema["enum"]:
                msg = f"Empty enum at {field_name or '<root>'}."
                raise GenerationError(msg)
            return self.rng.choice(schema["enum"])

        # Select one composition branch. The validator below checks the result.
        for keyword in ("oneOf", "anyOf"):
            if keyword in schema:
                options = schema[keyword]
                if not options:
                    msg = f"Empty {keyword} at {field_name or '<root>'}."
                    raise GenerationError(msg)
                return self.make(self.rng.choice(options), field_name, depth + 1)

        if "allOf" in schema:
            merged: dict[str, Any] = {}
            for part in schema["allOf"]:
                part = dereference(part, self.document)
                merged.update(part)
            merged.update({k: v for k, v in schema.items() if k != "allOf"})
            return self.make(merged, field_name, depth + 1)

        if schema.get("type") == "null" or schema.get("nullable") is True:
            if schema.get("type") == "null" or self.rng.random() < 0.1:
                return None

        if isinstance(schema.get("type"), list):
            possible = [t for t in schema["type"] if t != "null"]
            if "null" in schema["type"] and self.rng.random() < 0.1:
                return None
            if not possible:
                return None
            schema = dict(schema, type=self.rng.choice(possible))

        if "type" not in schema:
            if "properties" in schema:
                kind = "object"
            elif "items" in schema:
                kind = "array"
            else:
                kind = "string"
        else:
            kind = schema["type"]

        if kind == "object":
            properties = schema.get("properties", {})
            required = set(schema.get("required", []))
            result = {}
            for name, child in properties.items():
                if name not in required and self.rng.random() < 0.25:
                    continue
                result[name] = self.make(child, str(name), depth + 1)
            return result

        if kind == "array":
            items_schema = schema.get("items", {})
            minimum = max(0, int(schema.get("minItems", 0)))
            maximum = int(schema.get("maxItems", max(minimum, 3)))
            if maximum < minimum:
                msg = f"maxItems is less than minItems at {field_name}."
                raise GenerationError(msg)
            count = self.rng.randint(minimum, min(maximum, 8))
            values = [self.make(items_schema, field_name, depth + 1) for _ in range(count)]
            if schema.get("uniqueItems"):
                unique = []
                for item in values:
                    if item not in unique:
                        unique.append(item)
                values = unique
                while len(values) < minimum:
                    candidate = self.make(items_schema, field_name, depth + 1)
                    if candidate not in values:
                        values.append(candidate)
            return values

        if kind == "string":
            return self._string(schema, field_name)
        if kind in {"integer", "number"}:
            return self._number(schema, kind, field_name)
        if kind == "boolean":
            return bool(self.rng.getrandbits(1))
        if kind == "null":
            return None

        msg = f"Unsupported schema type {kind!r} at {field_name or '<root>'}."
        raise GenerationError(msg)

    def _extension_value(self, extension: str) -> Any:
        if extension in {"email", "name", "company", "address", "uuid"}:
            return semantic_value(extension, {}, self.fake)
        return _MISSING

    def _string(self, schema: dict[str, Any], field_name: str) -> str:
        fmt = schema.get("format")
        for _ in range(self.field_attempts):
            if fmt == "date-time":
                value = dt.datetime(2020 + self.rng.randrange(7), 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(
                    seconds=self.rng.randrange(365 * 24 * 3600)
                )
                candidate = value.isoformat().replace("+00:00", "Z")
            elif fmt == "date":
                candidate = dt.date(2020 + self.rng.randrange(7), 1, 1).isoformat()
            elif fmt == "time":
                candidate = f"{self.rng.randrange(24):02}:{self.rng.randrange(60):02}:{self.rng.randrange(60):02}Z"
            elif fmt == "uuid":
                candidate = str(uuid.UUID(int=self.rng.getrandbits(128), version=4))
            elif fmt == "email":
                candidate = semantic_value("email", schema, self.fake)
            else:
                candidate = semantic_value(field_name, schema, self.fake)
                if candidate is _MISSING:
                    candidate = self._plain_string(schema)

            if candidate is _MISSING:
                candidate = self._plain_string(schema)
            candidate = str(candidate)

            min_length = int(schema.get("minLength", 0))
            max_length = schema.get("maxLength")
            if len(candidate) < min_length:
                candidate += "x" * (min_length - len(candidate))
            if max_length is not None:
                candidate = candidate[: int(max_length)]
            pattern = schema.get("pattern")
            try:
                matches = not pattern or re.search(pattern, candidate) is not None
            except re.error as exc:
                msg = f"Invalid pattern at {field_name}: {exc}"
                raise GenerationError(msg) from exc
            if len(candidate) >= min_length and matches:
                return candidate

        msg = (
            f"Could not generate a string satisfying constraints at {field_name!r} "
            f"after {self.field_attempts} attempts (pattern={schema.get('pattern')!r}, "
            f"minLength={schema.get('minLength')!r}, maxLength={schema.get('maxLength')!r})."
        )
        raise GenerationError(msg)

    def _plain_string(self, schema: dict[str, Any]) -> str:
        minimum = max(0, int(schema.get("minLength", 1)))
        maximum = int(schema.get("maxLength", max(minimum, 24)))
        if maximum < minimum:
            msg = "maxLength is less than minLength."
            raise GenerationError(msg)
        length = self.rng.randint(minimum, min(maximum, 48))
        alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        return "".join(self.rng.choice(alphabet) for _ in range(length))

    def _number(self, schema: dict[str, Any], kind: str, field_name: str) -> int | decimal.Decimal:
        minimum = decimal.Decimal(str(schema.get("minimum", schema.get("exclusiveMinimum", 0))))
        maximum = decimal.Decimal(str(schema.get("maximum", schema.get("exclusiveMaximum", 1000))))
        if "exclusiveMinimum" in schema:
            minimum += decimal.Decimal(1) if kind == "integer" else decimal.Decimal("0.01")
        if "exclusiveMaximum" in schema:
            maximum -= decimal.Decimal(1) if kind == "integer" else decimal.Decimal("0.01")
        if maximum < minimum:
            msg = f"Invalid numeric range at {field_name!r}."
            raise GenerationError(msg)

        multiple = schema.get("multipleOf")
        if kind == "integer":
            low, high = (
                int(minimum.to_integral_value(rounding=decimal.ROUND_CEILING)),
                int(maximum.to_integral_value(rounding=decimal.ROUND_FLOOR)),
            )
            if multiple is not None:
                step = int(decimal.Decimal(str(multiple)))
                if step <= 0:
                    msg = f"Invalid multipleOf at {field_name!r}."
                    raise GenerationError(msg)
                first = ((low + step - 1) // step) * step
                options = list(range(first, high + 1, step))
                if not options:
                    msg = f"No integer satisfies constraints at {field_name!r}."
                    raise GenerationError(msg)
                return self.rng.choice(options)
            return self.rng.randint(low, high)

        low, high = minimum, maximum
        if multiple is not None:
            step = decimal.Decimal(str(multiple))
            if step <= 0:
                msg = f"Invalid multipleOf at {field_name!r}."
                raise GenerationError(msg)
            first_n = int((low / step).to_integral_value(rounding=decimal.ROUND_CEILING))
            last_n = int((high / step).to_integral_value(rounding=decimal.ROUND_FLOOR))
            if first_n > last_n:
                msg = f"No number satisfies constraints at {field_name!r}."
                raise GenerationError(msg)
            return step * self.rng.randint(first_n, last_n)

        # Keep numeric values exact; json_dumps emits Decimal as a JSON number.
        cents_low = int((low * 100).to_integral_value(rounding=decimal.ROUND_CEILING))
        cents_high = int((high * 100).to_integral_value(rounding=decimal.ROUND_FLOOR))
        return decimal.Decimal(self.rng.randint(cents_low, cents_high)) / 100


def json_dumps(value: Any, *, indent: int | None = 2) -> str:
    """JSON serializer that writes Decimal values as exact JSON numbers."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            msg = "JSON does not support non-finite numbers."
            raise ValueError(msg)
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not (float("-inf") < value < float("inf")):
            msg = "JSON does not support non-finite numbers."
            raise ValueError(msg)
        return json.dumps(value, allow_nan=False)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        if not value:
            return "[]"
        if indent is None:
            return "[" + ",".join(json_dumps(item, indent=None) for item in value) + "]"
        pad, child_pad = " " * indent, " " * (indent * 2)
        return "[\n" + ",\n".join(child_pad + json_dumps(item, indent=indent) for item in value) + "\n" + pad + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        if indent is None:
            return (
                "{"
                + ",".join(
                    json.dumps(str(key), ensure_ascii=False) + ":" + json_dumps(item, indent=None)
                    for key, item in value.items()
                )
                + "}"
            )
        pad, child_pad = " " * indent, " " * (indent * 2)
        return (
            "{\n"
            + ",\n".join(
                child_pad + json.dumps(str(key), ensure_ascii=False) + ": " + json_dumps(item, indent=indent)
                for key, item in value.items()
            )
            + "\n"
            + pad
            + "}"
        )
    msg = f"Cannot serialize {type(value).__name__} to JSON."
    raise TypeError(msg)


def entity_id_property(schema: dict[str, Any], document: dict[str, Any]) -> str | None:
    schema = dereference(schema, document)
    properties = schema.get("properties", {})
    if "id" in properties:
        return "id"
    return None


def infer_foreign_target(
    field_name: str, entities: dict[str, dict[str, Any]], pools: dict[str, list[Any]]
) -> str | None:
    normalized = field_name.lower()
    if not normalized.endswith("_id"):
        return None
    prefix = normalized[:-3]
    for entity in entities:
        name = entity.lower()
        singular = name.removesuffix("s")
        if prefix in {name, singular} and pools.get(entity):
            return entity
    return None


def apply_relations(
    rows: dict[str, list[Any]], entities: dict[str, dict[str, Any]], document: dict[str, Any], rng: random.Random
) -> None:
    """Fill conventional or x-faker-declared FK fields from generated ID pools."""
    pools: dict[str, list[Any]] = {}
    for entity, entity_rows in rows.items():
        id_key = entity_id_property(entities[entity], document)
        if id_key:
            pools[entity] = [row[id_key] for row in entity_rows if isinstance(row, dict) and id_key in row]

    for entity, entity_rows in rows.items():
        for row in entity_rows:
            if not isinstance(row, dict):
                continue
            props = dereference(entities[entity], document).get("properties", {})
            for field, field_schema in props.items():
                target = None
                extension = field_schema.get("x-faker") if isinstance(field_schema, dict) else None
                if isinstance(extension, dict) and isinstance(extension.get("foreignKey"), str):
                    target = extension["foreignKey"].split(".", 1)[0]
                if target not in pools or not pools[target]:
                    target = infer_foreign_target(field, entities, pools)
                if target and target in pools and pools[target]:
                    row[field] = rng.choice(pools[target])


def validate_rows(
    rows: dict[str, list[Any]], entities: dict[str, dict[str, Any]], document: dict[str, Any], attempts: int
) -> int:
    from jsonschema import Draft202012Validator, RefResolver

    try:
        pass
    except ImportError as exc:
        msg = "Validation requires jsonschema: pip install jsonschema"
        raise RuntimeError(msg) from exc

    checked = 0
    for entity, entity_rows in rows.items():
        schema = entities[entity]
        validator = Draft202012Validator(schema, resolver=RefResolver.from_schema(document))
        for index, row in enumerate(entity_rows):
            errors = sorted(validator.iter_errors(row), key=lambda error: list(error.path))
            checked += 1
            if errors:
                error = errors[0]
                location = ".".join(str(part) for part in error.path) or "<root>"
                msg = (
                    f"Validation failed for {entity}[{index}] at {location}: {error.message}. Retry limit: {attempts}."
                )
                raise GenerationError(msg)
    return checked


def generate(
    document: dict[str, Any],
    entities: dict[str, dict[str, Any]],
    count: int,
    seed: int,
    attempts: int,
    use_examples: bool,
) -> dict[str, list[Any]]:
    rng = random.Random(seed)
    generator = Generator(document, rng, seed, use_examples=use_examples)
    rows: dict[str, list[Any]] = {}

    for entity, schema in entities.items():
        entity_rows = []
        for index in range(count):
            for attempt in range(attempts):
                try:
                    row = generator.make(schema)
                    entity_rows.append(row)
                    break
                except GenerationError as exc:
                    if attempt + 1 == attempts:
                        msg = f"Unable to generate {entity}[{index}] after {attempts} attempts: {exc}"
                        raise GenerationError(msg) from exc
            else:
                msg = f"Unable to generate {entity}[{index}]."
                raise GenerationError(msg)
        rows[entity] = entity_rows

    apply_relations(rows, entities, document, rng)
    validate_rows(rows, entities, document, attempts)
    return rows


def write_output(rows: dict[str, list[Any]], out: Path, output_format: str) -> None:
    out.mkdir(parents=True, exist_ok=True)

    for entity, documents in rows.items():
        if output_format == "json":
            path = out / f"{entity}.json"
            path.write_text(json_dumps(documents) + "\n", encoding="utf-8")
        elif output_format == "jsonl":
            path = out / f"{entity}.jsonl"
            path.write_text("".join(json_dumps(item, indent=None) + "\n" for item in documents), encoding="utf-8")
        elif output_format == "csv":
            path = out / f"{entity}.csv"
            if not documents or not all(isinstance(item, dict) for item in documents):
                msg = f"CSV output requires object rows ({entity})."
                raise ValueError(msg)
            fieldnames = sorted({key for item in documents for key in item})
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames)
                writer.writeheader()
                for item in documents:
                    writer.writerow({
                        key: (
                            json_dumps(item.get(key), indent=None)
                            if isinstance(item.get(key), (dict, list, decimal.Decimal))
                            else item.get(key)
                        )
                        for key in fieldnames
                    })
        elif output_format == "sql":
            path = out / f"{entity}.sql"
            with path.open("w", encoding="utf-8") as stream:
                for item in documents:
                    if not isinstance(item, dict):
                        msg = f"SQL output requires object rows ({entity})."
                        raise ValueError(msg)
                    columns = ", ".join(f'"{key.replace(chr(34), chr(34) * 2)}"' for key in item)
                    values = ", ".join(_sql_value(value) for value in item.values())
                    table = entity.replace('"', '""')
                    stream.write(f'INSERT INTO "{table}" ({columns}) VALUES ({values});\n')


def _sql_value(value: Any) -> str:
    if value is None:
        return "NULL"
    if value is True:
        return "TRUE"
    if value is False:
        return "FALSE"
    if isinstance(value, (int, float, decimal.Decimal)):
        return str(value)
    if isinstance(value, (dict, list)):
        value = json_dumps(value, indent=None)
    return "'" + str(value).replace("'", "''") + "'"


SCHEMA_EXTS = (".json", ".yaml", ".yml")


def collect_schema_paths(paths: "list[Path]") -> "list[Path]":
    "Expand directories recursively into schema files; explicit files pass through."
    out: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        if p.is_dir():
            candidates: list[Path] = sorted(
                q for ext in SCHEMA_EXTS for q in _scandir_glob(p, f"*{ext}", recursive=True)
            )
        elif p.is_file():
            candidates = [p]
        else:
            print(f"schema-faker: warning: path not found: {p}", file=sys.stderr)
            continue
        for f in candidates:
            rp = f.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(f)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        metavar="SCHEMA",
        help="Schema files or directories (default: collect *.json/*.yaml/*.yml recursively from '.').",
    )
    parser.add_argument("--pydantic", help="Import model as module:ClassName")
    parser.add_argument("--out", type=Path, default=Path("fixtures"))
    parser.add_argument("--entities", type=int, default=10, help="Rows per named schema")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--format", choices=("json", "jsonl", "csv", "sql"), default="json")
    parser.add_argument("--attempts", type=int, default=20, help="Bounded generation attempts")
    parser.add_argument("--use-examples", action="store_true", help="Prefer schema examples")
    args = parser.parse_args(argv)

    if args.pydantic and args.paths:
        parser.error("Provide either --pydantic or schema paths, not both.")
    if not args.pydantic and not args.paths:
        args.paths = collect_schema_paths([Path()])
        if not args.paths:
            parser.error("No schema files (*.json, *.yaml, *.yml) found under '.'; give a path or --pydantic.")
    if args.entities < 0 or args.attempts < 1:
        parser.error("--entities must be non-negative and --attempts must be at least 1.")

    try:
        if args.pydantic:
            document = load_pydantic_model(args.pydantic)
            entities = find_entities(document)
            if not entities:
                msg = "No schemas were found."
                raise ValueError(msg)
            rows = generate(document, entities, args.entities, args.seed, args.attempts, args.use_examples)
            write_output(rows, args.out, args.format)
            total = sum(len(items) for items in rows.values())
            print(f"Wrote {total} rows across {len(rows)} entities to {args.out}")
            print(f"Validated {total} documents; 0 schema violations.")
            return 0
        failed = 0
        for schema_path in args.paths:
            out_dir = args.out if len(args.paths) == 1 else args.out / schema_path.stem
            try:
                document = load_document(schema_path)
                entities = find_entities(document)
                if not entities:
                    msg = "No schemas were found."
                    raise ValueError(msg)
                rows = generate(document, entities, args.entities, args.seed, args.attempts, args.use_examples)
                write_output(rows, out_dir, args.format)
                total = sum(len(items) for items in rows.values())
                print(f"Wrote {total} rows across {len(rows)} entities to {out_dir}")
                print(f"Validated {total} documents; 0 schema violations.")
            except Exception as exc:
                failed += 1
                label = f"{schema_path}: " if len(args.paths) > 1 else ""
                print(f"schema-faker: error: {label}{exc}", file=sys.stderr)
        return 2 if failed else 0
    except Exception as exc:
        print(f"schema-faker: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
