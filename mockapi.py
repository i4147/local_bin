#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: mockapi.py is a spec-driven mock API server CLI ("mockapi
serve ...") that builds a FastAPI application either from Pydantic model specs (module:Class)
with full CRUD routes, fixture seeding, scenarios, auth and optional persistence, or from an
OpenAPI file, and additionally supports record (reverse proxy) and replay modes.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI in a Linux/Termux bin repo; first line is the Termux env-python
  shebang (hash-bang followed by /data/data/com.termux/files/usr/bin/env python); begins with
  "from __future__ import annotations".
- Hard imports: fastapi (FastAPI, Request), fastapi.responses (JSONResponse, Response),
  pydantic (BaseModel, ValidationError). Lazy imports: importlib (import_model), faker
  (optional in SampleGenerator), asyncio, fastapi.middleware.cors.CORSMiddleware,
  fastapi.encoders.jsonable_encoder, yaml, httpx, uvicorn. Stdlib: argparse, base64,
  collections (defaultdict, deque), contextlib, datetime (date, datetime, time as
  datetime_time, timezone), enum.Enum, hashlib, json, pathlib.Path, random, re, sys, typing
  (Any, Union, get_args, get_origin), uuid.
- Module constant HOP_BY_HOP_HEADERS: set[str] = {"connection", "keep-alive",
  "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding",
  "upgrade", "host", "content-length"} (stripped from proxied requests and responses).

FUNCTIONAL REQUIREMENTS
- CLI "mockapi" with a single required subcommand "serve":
  - positional model_specs nargs="*" (help "Pydantic models as module:Class"),
    --from-openapi (path to an OpenAPI YAML/JSON file), --host (default "127.0.0.1"),
    --port (int, default 8000), --seed (dest seed_dir; directory of resource JSON fixtures),
    --seed-value (int, default 1, help "Deterministic generator seed"), --refs (choices
    embedded/ids, default "embedded"), --stateful (flag), --persist (flag), --record (JSONL
    capture path), --proxy (upstream base URL), --replay (JSONL capture path), --auth
    (default "none", help "none, bearer, or header:X-Api-Key"), --cors (help "CORS origins,
    e.g. '*' or 'http://localhost:3000'"), --version (default "dev", help "X-Mock-Version
    value"), --slow-ms (int, default 1000, help "Delay for slow scenario").
  - Validation via parser.error: "provide model_specs or --from-openapi" when neither is
    given; "--record and --replay cannot be used together"; "--persist requires --stateful";
    "--auth must be none, bearer, or header:NAME" for anything not "none"/"bearer" and not
    starting with "header:".
  - main() imports uvicorn, builds MockServer(parse_args()) and runs
    uvicorn.run(server.app, host=args.host, port=args.port). __main__ guard calls main().
- Model mode: each spec imports a Pydantic BaseModel (import_model: "module:Class" split on
  the first colon; missing colon -> ValueError "Model must be specified as module:Class, got
  {spec!r}"; the attribute must be a BaseModel subclass else TypeError "{spec!r} is not a
  Pydantic BaseModel subclass"). The resource path segment is pluralize(model class name):
  CamelCase to snake_case lowercased, then "es" after s/x/z/ch/sh, trailing consonant-y
  becomes "ies", else "s".
- CRUD routes per resource (registered for GET/POST on /{resource} and GET/PATCH/DELETE on
  /{resource}/{item_id}):
  - GET list: query params limit (default 100, clamped with max(0, min(int(limit), 1000)))
    and offset (default 0, max 0); non-integer values -> 422 {"detail": "limit and offset
    must be integers"}; returns store rows[offset:offset+limit] through
    jsonable_encoder(..., by_alias=True).
  - GET one: 404 {"detail": "Not found"} for unknown ids, else the record.
  - POST: parse the JSON body; reject unknown fields (see below); when the id field is
    absent, generate one with the SampleGenerator using the field's annotation; validate;
    any ValueError/ValidationError/TypeError -> 422 {"detail": str(exc)}; store the record
    (model_dump(mode="json", by_alias=False), keyed by str(id)); 201 with the record
    (by_alias=True); saves state when persisting.
  - PATCH: 404 for unknown ids; merge the patch over the current record (dict update),
    reject unknown fields, validate; errors -> 422; replaces and returns the record.
  - DELETE: 404 for unknown ids; deletes and returns status 204 with empty body.
  - The id field is the first model field named "id" or ending "_id", else the first field,
    else the literal "id".
  - Unknown-field rejection: bodies must be JSON objects (TypeError "Request body must be a
    JSON object"); keys outside model_fields (plus declared aliases) -> ValueError
    "Unknown field(s): {sorted, comma-joined}".
- Fixtures: with --seed, the directory must exist (FileNotFoundError "Seed directory does not
  exist: {directory}"); per resource the file {resource}.json or {ModelName}.json (first
  existing) is loaded; a top-level list inserts many records, any other payload one record;
  records are validated and keyed by their id. With --stateful --persist, a prior
  .mockapi-state.json in the working directory is loaded per resource (records must be dicts
  keyed by id); unreadable/corrupt state prints "Warning: could not read persisted mock
  state" to stderr and is skipped. _save_state (after every mutation when stateful+persist)
  writes json.dumps(store, indent=2) to .mockapi-state.json.tmp then atomically replaces
  .mockapi-state.json.
- Admin routes: /_admin/reset (GET/POST) restores the post-fixture initial store (JSON deep
  copy), resets the scenario to "normal" and returns {"ok": true, "scenario": "normal"};
  /_admin/seed (POST) accepts a JSON object mapping resource names to a record or record
  list (unknown resource -> 422 {"detail": "Unknown resource: {name}"}; other
  value/validation errors -> 422 with str(exc)); /_admin/scenario (GET returns the current
  scenario; POST accepts {"scenario": name} restricted to normal, slow, error, empty, stale,
  else 422 {"detail": "Unknown scenario"}; malformed JSON -> 422 {"detail": "Expected JSON
  with a scenario field"}).
- Middleware (single http middleware; registered before routes are added):
  - Auth: when --auth is not "none" and the path is not /docs, /redoc or /openapi.json:
    "bearer" requires header authorization == "Bearer mock-token"; "header:NAME" requires
    header NAME == "mock-token"; failures return 401 {"detail": "Unauthorized; use the mock
    token"}.
  - Scenario: taken from the X-Mock-Scenario request header (defaulting to the server's
    current scenario), lowercased; "slow" sleeps --slow-ms / 1000 seconds before handling;
    responses are rewritten for "error" (503 {"detail": "Mock scenario: forced error"}),
    "empty" (JSON empty array) and "stale" (recursively replace dict keys named created_at,
    updated_at or timestamp, case-insensitively, with "2000-01-01T00:00:00+00:00", keeping
    status and headers).
  - Every response carries header X-Mock-Version set to --version.
  - CORS: with --cors, CORSMiddleware with allow_origins ["*"] or the comma-split list,
    allow_credentials = (cors != "*"), allow_methods/allow_headers ["*"].
- OpenAPI mode (--from-openapi): yaml.safe_load the file; it must be a dict with a dict
  "paths" (ValueError "OpenAPI file must contain a paths object"). Local "$ref" pointers
  ("#/..." only) are resolved by walking the raw spec by "/"-separated parts. For every
  path/method pair whose uppercased method is one of GET, POST, PUT, PATCH, DELETE, OPTIONS,
  HEAD, register a route (name "openapi_{METHOD}_{path}") that: picks the first 2xx response
  (default status 200, else the integer code); resolves the application/json media object
  (or the first media entry); honours the Prefer header ("example=NAME", regex
  example\s*=\s*['\"]?([^,'\";]+)) to select media.examples[NAME].value, else the media
  "example" key, else synthesizes a sample from the response schema. Sample synthesis
  (depth limit 6): "example" then "default" keys win; enums are randomly chosen; oneOf/anyOf
  picks a random variant; allOf merges dict results; objects emit their (required, when a
  required list exists) properties; arrays emit one sampled item; strings use format
  email/date-time/uuid special cases (generator email, current UTC isoformat, random UUID
  string) else the generator's plain string; integer/number/boolean delegate to the
  generator; anything else is None.
- Record mode (--record, requires --proxy else ValueError "--record requires --proxy"): a
  catch-all route /{path:path} (all methods) proxies to the upstream base URL (rstrip "/" +
  path + optional "?" + query) with hop-by-hop headers stripped from both directions, using
  httpx.AsyncClient(follow_redirects=False, timeout=30); each exchange appends one JSON line
  {"key", "method", "url", "request_body" (base64), "status", "headers", "body" (base64)}
  (compact separators) to the record file under an asyncio lock. The request key is
  "{METHOD} {url} {sha256(body).hexdigest()}".
- Replay mode (--replay): loads the JSONL capture into per-key deques and installs the same
  catch-all route; each request pops the earliest matching entry (under an asyncio lock) and
  returns its base64-decoded body, status and headers; no match -> 404 {"detail": "No
  matching recorded request", "key": key}.
- SampleGenerator (deterministic, seeded by --seed-value; faker used when importable and
  Faker.seed(seed) applied, else None):
  - value(annotation, field=None, *, name="", depth=0) with depth limit 5 returning None;
    Optional/Union picks a random non-None arg and recurses; list/tuple/set/frozenset
    annotations produce a one-element list of the item type; dict annotations produce
    {"sample": <value of the value type>}; Literal picks randomly; nested BaseModel either
    embeds a full generated model (--refs embedded) or just a random UUID string (--refs
    ids); Enums pick a random member. Field-name heuristics: names "id" or "*_id" map to
    random int in [1, 2**31-1] (int), random UUID (str renders the string form), or UUID
    object (uuid.UUID); "email" uses faker.email() or "user{1-99999}@example.test";
    "created_at"/"updated_at" use the current UTC datetime. Scalars honour annotated
    constraints (ge/gt/le/lt/min_length/max_length from field metadata): str length clamps
    into [max(min_length, 8), max_length (default max(min_length, 18))] with faker.word() or
    "sample-{n}" padded/truncated with "x"; int defaults to [0, 100], float to uniform
    [0.0, 100.0]; bool random bit; uuid.UUID random; datetime now UTC; date today;
    datetime_time time(12, 0); bytes b"mock-data"; Any -> "sample"; unknown -> None.
  - model(model, depth=0) generates values for required fields only and validates; on
    ValidationError it re-generates values for required fields still missing (in practice
    none) and validates again, letting a repeated failure propagate.

PUBLIC INTERFACE
- HOP_BY_HOP_HEADERS: set[str] (exact membership above).
- pluralize(name: str) -> str; import_model(spec: str) -> type[BaseModel].
- class SampleGenerator: __init__(seed: int, refs: str = "embedded") -> None; static
  _constraints(field: Any) -> dict[str, Any]; value(self, annotation: Any, field: Any = None,
  *, name: str = "", depth: int = 0) -> Any; model(self, model: type[BaseModel], *, depth:
  int = 0) -> BaseModel.
- class MockServer: __init__(args: argparse.Namespace) -> None (builds the FastAPI app titled
  "mockapi" with version=args.version, wires middleware, model/openapi/admin routes and the
  record/replay catch-all); static _all_methods() -> list[str] (GET, POST, PUT, PATCH,
  DELETE, OPTIONS, HEAD); _configure_middleware() -> None; static _make_stale(value: Any) ->
  None; _load_fixtures() -> None; _load_persisted_state() -> None; _save_state() -> None;
  _insert_records(resource: str, model: type[BaseModel], records: list[Any]) -> None; static
  _id_field(model: type[BaseModel]) -> str; _register_model_routes() -> None; static
  _reject_unknown_fields(model: type[BaseModel], payload: Any) -> None;
  _register_admin_routes() -> None; _register_openapi_routes(filename: str) -> None; static
  _request_key(method: str, url: str, body: bytes) -> str; _load_replay(filename: str) ->
  None; async _replay_request(request: Request, path: str) -> Response; async
  _proxy_request(request: Request, path: str) -> Response. State: generator, models
  (resource -> class), resources (class name -> resource), store (defaultdict of resource ->
  {id -> record}), initial_store, persist_path Path(".mockapi-state.json"), scenario,
  replay (defaultdict of key -> deque), replay_lock/record_lock (asyncio.Lock), app.
- parse_args() -> argparse.Namespace; main() -> None.

ARCHITECTURE & ALGORITHMS
- Route factories are closures (make_list/make_get/make_post/make_patch/make_delete and the
  OpenAPI endpoint factory) so each resource gets independent handlers with correct late
  binding.
- The store is a plain dict-of-dicts keyed by stringified ids; persistence snapshots are
  JSON round-trips; reset deep-copies initial_store through json.loads(json.dumps(...)).
- Record/replay matching is exact on (method, url-with-query, sha256 of body); replays
  consume entries in FIFO order per key.
- All randomness flows from random.Random(seed) (plus Faker seeded with the same value), so
  servers started with the same --seed-value serve identical data.

EDGE CASES & ERROR HANDLING
- Invalid CLI combinations fail fast via parser.error; --record without --proxy raises
  ValueError at server construction.
- Malformed request bodies, unknown fields and validation failures return 422 with the
  exception text; unknown ids return 404; scenario values are validated against a fixed set.
- Missing fixture files for a resource are skipped; a missing seed directory is fatal;
  corrupt persisted state warns on stderr and starts fresh.
- Faker is optional: every faker-backed path has a deterministic fallback.
- Hop-by-hop (and host/content-length) headers never leak through the proxy in either
  direction.

NON-FUNCTIONAL
- The server is stateless across restarts unless --stateful --persist is used, in which case
  mutations are written atomically (tmp file + replace) after every change.
- Deterministic sample data for a fixed seed; scenario behaviour is per-request via headers,
  global via /_admin/scenario.
- Binds 127.0.0.1:8000 by default (override with --host/--port); intended for local
  development and Termux use."""

from __future__ import annotations
import argparse
import base64
from collections import defaultdict, deque
import contextlib
from datetime import (
    date,
    datetime,
    time as datetime_time,
    timezone,
)
from enum import Enum
import hashlib
import json
from pathlib import Path
import random
import re
import sys
from typing import Any, Union, get_args, get_origin
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError


HOP_BY_HOP_HEADERS: set[str] = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}


def pluralize(name: str) -> str:
    """A deliberately small pluralizer suitable for typical model names."""
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    if name.endswith(("s", "x", "z", "ch", "sh")):
        return name + "es"
    if name.endswith("y") and len(name) > 1 and name[-2] not in "aeiou":
        return name[:-1] + "ies"
    return name + "s"


def import_model(spec: str) -> type[BaseModel]:
    """Import a Pydantic model from module:Class."""
    import importlib

    if ":" not in spec:
        msg = f"Model must be specified as module:Class, got {spec!r}"
        raise ValueError(msg)
    module_name, class_name = spec.split(":", 1)
    value = getattr(importlib.import_module(module_name), class_name)
    if not isinstance(value, type) or not issubclass(value, BaseModel):
        msg = f"{spec!r} is not a Pydantic BaseModel subclass"
        raise TypeError(msg)
    return value


class SampleGenerator:
    """Small deterministic Pydantic-aware sample-data generator."""

    def __init__(self, seed: int, refs: str = "embedded") -> None:
        from faker import Faker

        self.rng = random.Random(seed)
        self.refs = refs
        try:
            Faker.seed(seed)
            self.faker = Faker()
        except ImportError:
            self.faker = None

    @staticmethod
    def _constraints(field: Any) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for item in getattr(field, "metadata", ()):
            for key in ("ge", "gt", "le", "lt", "min_length", "max_length"):
                value = getattr(item, key, None)
                if value is not None:
                    found[key] = value
        return found

    def value(self, annotation: Any, field: Any = None, *, name: str = "", depth: int = 0) -> Any:
        if depth > 5:
            return None

        origin = get_origin(annotation)
        args = get_args(annotation)

        if origin is Union or (sys.version_info >= (3, 10) and str(origin) == "types.UnionType"):
            choices = [arg for arg in args if arg is not type(None)]
            if not choices:
                return None
            return self.value(self.rng.choice(choices), field, name=name, depth=depth + 1)

        if origin is not None and args:
            if origin in (list, tuple, set, frozenset):
                subtype = args[0]
                return [self.value(subtype, name=name, depth=depth + 1)]
            if origin is dict:
                return {"sample": self.value(args[-1], name=name, depth=depth + 1)}
            if str(origin).endswith("Literal"):
                return self.rng.choice(args)

        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if self.refs == "ids":
                return str(uuid.UUID(int=self.rng.getrandbits(128)))
            return self.model(annotation, depth=depth + 1)

        if isinstance(annotation, type) and issubclass(annotation, Enum):
            # Cycle the enum choices so repeated generated records exercise its states.
            members = list(annotation)
            return self.rng.choice(members) if members else None

        constraints = self._constraints(field) if field is not None else {}
        lname = name.lower()

        if lname == "id" or lname.endswith("_id"):
            if annotation is int:
                return self.rng.randint(1, 2**31 - 1)
            if annotation is str:
                return str(uuid.UUID(int=self.rng.getrandbits(128)))
            if annotation is uuid.UUID:
                return uuid.UUID(int=self.rng.getrandbits(128))

        if lname == "email":
            if self.faker:
                return self.faker.email()
            return f"user{self.rng.randint(1, 99999)}@example.test"

        if lname in {"created_at", "updated_at"}:
            return datetime.now(timezone.utc)

        if annotation is str:
            minimum = constraints.get("min_length", 1)
            maximum = constraints.get("max_length", max(minimum, 18))
            length = min(max(minimum, 8), maximum)
            if self.faker:
                text = self.faker.word()
            else:
                text = f"sample-{self.rng.randint(1, 99999)}"
            return (text + "x" * length)[:length]

        if annotation is int:
            low = int(constraints.get("ge", constraints.get("gt", 0)))
            high = int(constraints.get("le", constraints.get("lt", 100)))
            return self.rng.randint(low, max(low, high))

        if annotation is float:
            low = float(constraints.get("ge", constraints.get("gt", 0.0)))
            high = float(constraints.get("le", constraints.get("lt", 100.0)))
            return self.rng.uniform(low, max(low, high))

        if annotation is bool:
            return bool(self.rng.getrandbits(1))
        if annotation is uuid.UUID:
            return uuid.UUID(int=self.rng.getrandbits(128))
        if annotation is datetime:
            return datetime.now(timezone.utc)
        if annotation is date:
            return date.today()
        if annotation is datetime_time:
            return datetime_time(12, 0)
        if annotation is bytes:
            return b"mock-data"

        # Handle a few common JSON-compatible scalar annotations.
        if annotation is Any:
            return "sample"
        return None

    def model(self, model: type[BaseModel], *, depth: int = 0) -> BaseModel:
        values: dict[str, Any] = {}
        for name, field in model.model_fields.items():
            if field.is_required():
                values[name] = self.value(field.annotation, field, name=name, depth=depth + 1)
        try:
            return model.model_validate(values)
        except ValidationError:
            # A generated sample should never prevent the server from starting.
            # Keep trying with defaults, then report a useful error if impossible.
            for name, field in model.model_fields.items():
                if name not in values and not field.is_required():
                    continue
                if name not in values:
                    values[name] = self.value(field.annotation, field, name=name)
            return model.model_validate(values)


class MockServer:
    def __init__(self, args: argparse.Namespace) -> None:
        import asyncio

        self.args = args
        self.generator = SampleGenerator(args.seed_value, args.refs)
        self.models: dict[str, type[BaseModel]] = {}
        self.resources: dict[str, str] = {}
        self.store: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.model_ids: dict[str, str] = {}
        self.initial_store: dict[str, dict[str, dict[str, Any]]] = {}
        self.persist_path = Path(".mockapi-state.json")
        self.scenario = "normal"
        self.replay: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
        self.replay_lock = asyncio.Lock()
        self.record_lock = asyncio.Lock()

        self.app = FastAPI(title="mockapi", version=args.version)
        self._configure_middleware()

        if args.model_specs:
            for spec in args.model_specs:
                model = import_model(spec)
                resource = pluralize(model.__name__)
                self.models[resource] = model
                self.resources[model.__name__] = resource
            self._load_fixtures()
            self._load_persisted_state()
            self.initial_store = json.loads(json.dumps(self.store))
            self._register_model_routes()

        if args.from_openapi:
            self._register_openapi_routes(args.from_openapi)

        self._register_admin_routes()

        if args.replay:
            self._load_replay(args.replay)
            self.app.add_api_route("/{path:path}", self._replay_request, methods=self._all_methods())
        elif args.record:
            if not args.proxy:
                msg = "--record requires --proxy"
                raise ValueError(msg)
            self.app.add_api_route("/{path:path}", self._proxy_request, methods=self._all_methods())

    @staticmethod
    def _all_methods() -> list[str]:
        return ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]

    def _configure_middleware(self) -> None:
        import asyncio

        from fastapi.middleware.cors import CORSMiddleware

        args = self.args

        if args.cors:
            origins = ["*"] if args.cors == "*" else args.cors.split(",")
            self.app.add_middleware(
                CORSMiddleware,
                allow_origins=origins,
                allow_credentials=args.cors != "*",
                allow_methods=["*"],
                allow_headers=["*"],
            )

        @self.app.middleware("http")
        async def mock_middleware(request: Request, call_next: Any) -> Response:
            if args.auth != "none" and request.url.path not in {"/docs", "/redoc", "/openapi.json"}:
                if args.auth == "bearer":
                    authorized = request.headers.get("authorization") == "Bearer mock-token"
                else:
                    header_name = args.auth.split(":", 1)[1]
                    authorized = request.headers.get(header_name) == "mock-token"
                if not authorized:
                    return JSONResponse({"detail": "Unauthorized; use the mock token"}, status_code=401)

            scenario = request.headers.get("X-Mock-Scenario", self.scenario).lower()
            if scenario == "slow":
                await asyncio.sleep(args.slow_ms / 1000)

            response = await call_next(request)

            if scenario == "error":
                response = JSONResponse({"detail": "Mock scenario: forced error"}, status_code=503)
            elif scenario == "empty":
                response = JSONResponse([])
            elif scenario == "stale":
                body = getattr(response, "body", b"")
                if body:
                    try:
                        payload = json.loads(body)
                        self._make_stale(payload)
                        response = JSONResponse(
                            payload, status_code=response.status_code, headers=dict(response.headers)
                        )
                    except (ValueError, TypeError):
                        pass

            response.headers["X-Mock-Version"] = args.version
            return response

    @staticmethod
    def _make_stale(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key.lower() in {"created_at", "updated_at", "timestamp"}:
                    value[key] = "2000-01-01T00:00:00+00:00"
                else:
                    MockServer._make_stale(child)
        elif isinstance(value, list):
            for child in value:
                MockServer._make_stale(child)

    def _load_fixtures(self) -> None:
        if not self.args.seed_dir:
            return
        directory = Path(self.args.seed_dir)
        if not directory.exists():
            msg = f"Seed directory does not exist: {directory}"
            raise FileNotFoundError(msg)

        for resource, model in self.models.items():
            candidates = [directory / f"{resource}.json", directory / f"{model.__name__}.json"]
            file = next((path for path in candidates if path.exists()), None)
            if file is None:
                continue
            payload = json.loads(file.read_text(encoding="utf-8"))
            records = payload if isinstance(payload, list) else [payload]
            self._insert_records(resource, model, records)

    def _load_persisted_state(self) -> None:
        if not (self.args.stateful and self.args.persist):
            return
        if not self.persist_path.exists():
            return
        try:
            data = json.loads(self.persist_path.read_text(encoding="utf-8"))
            for resource, records in data.items():
                if resource in self.models and isinstance(records, dict):
                    self.store[resource] = records
        except (OSError, ValueError):
            print("Warning: could not read persisted mock state", file=sys.stderr)

    def _save_state(self) -> None:
        if not (self.args.stateful and self.args.persist):
            return
        temp = self.persist_path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.store, indent=2), encoding="utf-8")
        temp.replace(self.persist_path)

    def _insert_records(self, resource: str, model: type[BaseModel], records: list[Any]) -> None:
        id_name = self._id_field(model)
        for record in records:
            parsed = model.model_validate(record)
            plain = parsed.model_dump(mode="json", by_alias=False)
            key = str(plain[id_name])
            self.store[resource][key] = plain

    @staticmethod
    def _id_field(model: type[BaseModel]) -> str:
        for name in model.model_fields:
            if name == "id" or name.endswith("_id"):
                return name
        return next(iter(model.model_fields), "id")

    def _register_model_routes(self) -> None:
        from fastapi.encoders import jsonable_encoder

        for resource, model in self.models.items():
            id_field = self._id_field(model)

            def make_list(res: str) -> Any:
                async def endpoint(request: Request) -> Response:
                    try:
                        limit = max(0, min(int(request.query_params.get("limit", 100)), 1000))
                        offset = max(0, int(request.query_params.get("offset", 0)))
                    except ValueError:
                        return JSONResponse({"detail": "limit and offset must be integers"}, 422)
                    rows = list(self.store[res].values())[offset : offset + limit]
                    return JSONResponse(jsonable_encoder(rows, by_alias=True))

                return endpoint

            def make_get(res: str) -> Any:
                async def endpoint(item_id: str) -> Response:
                    item = self.store[res].get(item_id)
                    if item is None:
                        return JSONResponse({"detail": "Not found"}, 404)
                    return JSONResponse(jsonable_encoder(item, by_alias=True))

                return endpoint

            def make_post(res: str, mdl: type[BaseModel], id_key: str) -> Any:
                async def endpoint(request: Request) -> Response:
                    try:
                        payload = await request.json()
                        self._reject_unknown_fields(mdl, payload)
                        if id_key not in payload:
                            field_type = mdl.model_fields[id_key].annotation
                            payload[id_key] = self.generator.value(field_type, mdl.model_fields[id_key], name=id_key)
                        parsed = mdl.model_validate(payload)
                    except (ValueError, ValidationError, TypeError) as exc:
                        return JSONResponse({"detail": str(exc)}, 422)
                    item = parsed.model_dump(mode="json", by_alias=False)
                    key = str(item[id_key])
                    self.store[res][key] = item
                    self._save_state()
                    return JSONResponse(jsonable_encoder(item, by_alias=True), status_code=201)

                return endpoint

            def make_patch(res: str, mdl: type[BaseModel], id_key: str) -> Any:
                async def endpoint(item_id: str, request: Request) -> Response:
                    current = self.store[res].get(item_id)
                    if current is None:
                        return JSONResponse({"detail": "Not found"}, 404)
                    try:
                        patch = await request.json()
                        self._reject_unknown_fields(mdl, patch)
                        merged = {**current, **patch}
                        parsed = mdl.model_validate(merged)
                    except (ValueError, ValidationError, TypeError) as exc:
                        return JSONResponse({"detail": str(exc)}, 422)
                    item = parsed.model_dump(mode="json", by_alias=False)
                    self.store[res][str(item[id_key])] = item
                    self._save_state()
                    return JSONResponse(jsonable_encoder(item, by_alias=True))

                return endpoint

            def make_delete(res: str) -> Any:
                async def endpoint(item_id: str) -> Response:
                    if item_id not in self.store[res]:
                        return JSONResponse({"detail": "Not found"}, 404)
                    del self.store[res][item_id]
                    self._save_state()
                    return Response(status_code=204)

                return endpoint

            self.app.add_api_route(f"/{resource}", make_list(resource), methods=["GET"])
            self.app.add_api_route(f"/{resource}", make_post(resource, model, id_field), methods=["POST"])
            self.app.add_api_route(f"/{resource}/{{item_id}}", make_get(resource), methods=["GET"])
            self.app.add_api_route(f"/{resource}/{{item_id}}", make_patch(resource, model, id_field), methods=["PATCH"])
            self.app.add_api_route(f"/{resource}/{{item_id}}", make_delete(resource), methods=["DELETE"])

    @staticmethod
    def _reject_unknown_fields(model: type[BaseModel], payload: Any) -> None:
        if not isinstance(payload, dict):
            msg = "Request body must be a JSON object"
            raise TypeError(msg)
        allowed = set(model.model_fields)
        allowed.update(field.alias for field in model.model_fields.values() if field.alias)
        unknown = set(payload) - allowed
        if unknown:
            msg = f"Unknown field(s): {', '.join(sorted(unknown))}"
            raise ValueError(msg)

    def _register_admin_routes(self) -> None:
        async def reset() -> Response:
            self.store = defaultdict(dict, json.loads(json.dumps(self.initial_store)))
            self.scenario = "normal"
            self._save_state()
            return JSONResponse({"ok": True, "scenario": self.scenario})

        async def set_seed(request: Request) -> Response:
            try:
                payload = await request.json()
                if not isinstance(payload, dict):
                    msg = "Body must map resource names to arrays of records"
                    raise ValueError(msg)
                for resource, rows in payload.items():
                    if resource not in self.models:
                        msg = f"Unknown resource: {resource}"
                        raise ValueError(msg)
                    records = rows if isinstance(rows, list) else [rows]
                    self._insert_records(resource, self.models[resource], records)
                self._save_state()
                return JSONResponse({"ok": True})
            except (ValueError, ValidationError, TypeError) as exc:
                return JSONResponse({"detail": str(exc)}, 422)

        async def scenario(request: Request) -> Response:
            if request.method == "GET":
                return JSONResponse({"scenario": self.scenario})
            try:
                payload = await request.json()
                value = payload.get("scenario", "normal")
                if value not in {"normal", "slow", "error", "empty", "stale"}:
                    return JSONResponse({"detail": "Unknown scenario"}, 422)
                self.scenario = value
                return JSONResponse({"scenario": value})
            except (ValueError, AttributeError):
                return JSONResponse({"detail": "Expected JSON with a scenario field"}, 422)

        self.app.add_api_route("/_admin/reset", reset, methods=["GET", "POST"])
        self.app.add_api_route("/_admin/seed", set_seed, methods=["POST"])
        self.app.add_api_route("/_admin/scenario", scenario, methods=["GET", "POST"])

    def _register_openapi_routes(self, filename: str) -> None:
        from fastapi.encoders import jsonable_encoder
        import yaml

        spec = yaml.safe_load(Path(filename).read_text(encoding="utf-8"))
        if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
            msg = "OpenAPI file must contain a paths object"
            raise ValueError(msg)

        def resolve_schema(schema: Any) -> Any:
            if not isinstance(schema, dict):
                return {}
            ref = schema.get("$ref")
            if not ref:
                return schema
            if not ref.startswith("#/"):
                return {}
            value: Any = spec
            for part in ref[2:].split("/"):
                value = value.get(part, {}) if isinstance(value, dict) else {}
            return value

        def sample(schema: Any, depth: int = 0) -> Any:
            schema = resolve_schema(schema)
            if depth > 6:
                return None
            if "example" in schema:
                return schema["example"]
            if "default" in schema:
                return schema["default"]
            if schema.get("enum"):
                return self.generator.rng.choice(schema["enum"])
            if "oneOf" in schema or "anyOf" in schema:
                variants = schema.get("oneOf", schema.get("anyOf", []))
                return sample(self.generator.rng.choice(variants), depth + 1)
            if "allOf" in schema:
                merged: dict[str, Any] = {}
                for part in schema["allOf"]:
                    result = sample(part, depth + 1)
                    if isinstance(result, dict):
                        merged.update(result)
                return merged
            kind = schema.get("type")
            if kind == "object" or "properties" in schema:
                return {
                    key: sample(value, depth + 1)
                    for key, value in schema.get("properties", {}).items()
                    if not schema.get("required") or key in schema["required"]
                }
            if kind == "array":
                return [sample(schema.get("items", {}), depth + 1)]
            if kind == "string":
                fmt = schema.get("format")
                if fmt == "email":
                    return self.generator.value(str, name="email")
                if fmt == "date-time":
                    return datetime.now(timezone.utc).isoformat()
                if fmt == "uuid":
                    return str(uuid.UUID(int=self.generator.rng.getrandbits(128)))
                return self.generator.value(str)
            if kind == "integer":
                return self.generator.value(int)
            if kind == "number":
                return self.generator.value(float)
            if kind == "boolean":
                return self.generator.value(bool)
            return None

        for path, path_item in spec["paths"].items():
            if not isinstance(path_item, dict):
                continue
            for method, operation in path_item.items():
                method_upper = method.upper()
                if method_upper not in self._all_methods() or not isinstance(operation, dict):
                    continue

                responses = operation.get("responses", {})
                success = next(
                    (
                        value
                        for code, value in responses.items()
                        if str(code).startswith("2") and isinstance(value, dict)
                    ),
                    {},
                )
                content = success.get("content", {})
                media = content.get("application/json") or next(iter(content.values()), {})
                response_schema = media.get("schema", {}) if isinstance(media, dict) else {}

                def make_openapi_endpoint(
                    op: dict[str, Any], response_media: dict[str, Any], response_schema_value: Any
                ) -> Any:
                    async def endpoint(request: Request) -> Response:
                        prefer = request.headers.get("Prefer", "")
                        example_name = None
                        match = re.search(r"example\s*=\s*['\"]?([^,'\";]+)", prefer)
                        if match:
                            example_name = match.group(1).strip()

                        examples = response_media.get("examples", {})
                        if example_name and example_name in examples:
                            result = examples[example_name].get("value")
                        elif response_media.get("example") is not None:
                            result = response_media["example"]
                        else:
                            result = sample(response_schema_value)

                        status = 200
                        for code in op.get("responses", {}):
                            if str(code).startswith("2"):
                                with contextlib.suppress(ValueError):
                                    status = int(code)
                                break
                        return JSONResponse(jsonable_encoder(result), status_code=status)

                    return endpoint

                self.app.add_api_route(
                    path,
                    make_openapi_endpoint(operation, media, response_schema),
                    methods=[method_upper],
                    name=f"openapi_{method}_{path}",
                )

    @staticmethod
    def _request_key(method: str, url: str, body: bytes) -> str:
        digest = hashlib.sha256(body).hexdigest()
        return f"{method.upper()} {url} {digest}"

    def _load_replay(self, filename: str) -> None:
        for line in Path(filename).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            self.replay[entry["key"]].append(entry)

    async def _replay_request(self, request: Request, path: str) -> Response:
        body = await request.body()
        url = request.url.path
        if request.url.query:
            url += "?" + request.url.query
        key = self._request_key(request.method, url, body)
        async with self.replay_lock:
            if not self.replay[key]:
                return JSONResponse({"detail": "No matching recorded request", "key": key}, 404)
            entry = self.replay[key].popleft()

        headers = dict(entry.get("headers", {}))
        response_body = base64.b64decode(entry["body"])
        return Response(content=response_body, status_code=entry["status"], headers=headers)

    async def _proxy_request(self, request: Request, path: str) -> Response:
        import httpx

        body = await request.body()
        upstream = self.args.proxy.rstrip("/") + request.url.path
        if request.url.query:
            upstream += "?" + request.url.query

        headers = {key: value for key, value in request.headers.items() if key.lower() not in HOP_BY_HOP_HEADERS}

        async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
            upstream_response = await client.request(request.method, upstream, content=body, headers=headers)

        response_headers = {
            key: value for key, value in upstream_response.headers.items() if key.lower() not in HOP_BY_HOP_HEADERS
        }
        response_body = upstream_response.content
        request_url = request.url.path
        if request.url.query:
            request_url += "?" + request.url.query
        entry = {
            "key": self._request_key(request.method, request_url, body),
            "method": request.method,
            "url": request_url,
            "request_body": base64.b64encode(body).decode("ascii"),
            "status": upstream_response.status_code,
            "headers": response_headers,
            "body": base64.b64encode(response_body).decode("ascii"),
        }

        async with self.record_lock:
            with Path(self.args.record).open("a", encoding="utf-8") as file:
                file.write(json.dumps(entry, separators=(",", ":")) + "\n")

        return Response(content=response_body, status_code=upstream_response.status_code, headers=response_headers)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="mockapi")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="start the mock server")
    serve.add_argument("model_specs", nargs="*", help="Pydantic models as module:Class")
    serve.add_argument("--from-openapi", help="Path to an OpenAPI YAML/JSON file")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--seed", dest="seed_dir", help="Directory of resource JSON fixtures")
    serve.add_argument("--seed-value", type=int, default=1, help="Deterministic generator seed")
    serve.add_argument("--refs", choices=["embedded", "ids"], default="embedded")
    serve.add_argument("--stateful", action="store_true")
    serve.add_argument("--persist", action="store_true")
    serve.add_argument("--record", help="Append proxied requests/responses to JSONL")
    serve.add_argument("--proxy", help="Upstream base URL; required with --record")
    serve.add_argument("--replay", help="Replay a JSONL capture")
    serve.add_argument("--auth", default="none", help="none, bearer, or header:X-Api-Key")
    serve.add_argument("--cors", help="CORS origins, e.g. '*' or 'http://localhost:3000'")
    serve.add_argument("--version", default="dev", help="X-Mock-Version value")
    serve.add_argument("--slow-ms", type=int, default=1000, help="Delay for slow scenario")

    args = parser.parse_args()
    if args.command == "serve":
        if not args.model_specs and not args.from_openapi:
            parser.error("provide model_specs or --from-openapi")
        if args.record and args.replay:
            parser.error("--record and --replay cannot be used together")
        if args.persist and not args.stateful:
            parser.error("--persist requires --stateful")
        if args.auth not in {"none", "bearer"} and not args.auth.startswith("header:"):
            parser.error("--auth must be none, bearer, or header:NAME")
    return args


def main() -> None:
    import uvicorn

    args = parse_args()
    server = MockServer(args)
    uvicorn.run(server.app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
