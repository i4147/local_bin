#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: docker-cleanup.py, a conservative Docker cleanup CLI.

PURPOSE & SCOPE
- Single-file CLI "docker-cleanup" for Linux and Termux/Android; shebang
  "#!/data/data/com.termux/files/usr/bin/env python"; Python 3.11+, standard library only
  (tomllib for config); shells out to the docker CLI for all inspection and mutation.
- Previews and removes Docker resources with compose-project attribution. Destructive
  actions are dry-run by default (--yes executes); volumes are only removed when explicitly
  selected via --project or --volume; the tool fails closed when it cannot verify resource
  references; image sizes are conservative (UniqueSize when available) and volume sizes are
  never estimated.

FUNCTIONAL REQUIREMENTS
- Subcommands (argparse, prog "docker-cleanup", description "Preview and safely remove
  Docker resources with compose attribution."; subparsers required):
  - preview [-j/--json]: report reclaimable/protected resources; -j emits the full data
    structure as JSON (indent=2, sort_keys=True).
  - config: show the keep-list configuration.
  - apply with a required mutually exclusive selector: -p/--project NAME (remove resources
    labeled with that compose project) or -v/--volume NAME (repeatable, exact volume name);
    plus -k/--keep-image (repeatable, protects an exact image name/tag) and -y/--yes
    (without it, commands are printed but not executed, with the line
    "  (dry run; pass --yes to execute)" after each).
- Exit codes: 0 success; 2 on CleanupError (stderr "docker-cleanup: error: {exc}");
  130 on KeyboardInterrupt (stderr "\nInterrupted.").
- All docker invocations run without a shell and with stdin=DEVNULL; a missing docker binary
  raises CleanupError("Docker CLI not found. Install Docker and ensure `docker` is on
  PATH."); failing commands raise CleanupError("{shlex-joined command} failed (exit {rc}):
  {stderr or stdout}") unless check=False.
- Inventory (snapshot): docker ps -a, docker image ls -a --no-trunc, docker volume ls,
  docker network ls (all with --format "{{json .}}", one JSON object per line, parse errors
  are CleanupError), then docker inspect (containers with --size) per object. Compose
  attribution reads the label "com.docker.compose.project" (PROJECT_LABEL). Containers
  record id/name (leading "/" stripped)/state/project/image id/image names (Config.Image
  split)/rw size (SizeRw) and referenced volumes/networks; images record id/tags (RepoTags
  minus "<none>:<none>")/project/size/size source/dangling flag/container protection;
  volumes record name/project/protection; networks record name/id/project/protection/builtin
  (bridge, host, none).
- Protection model: every container, including created and stopped ones, protects its image,
  mounted volumes and connected networks (intentionally stricter than only running
  containers); images referenced by any container are never candidates.
- Keep configuration: TOML at ~/.config/docker-cleanup/keep.toml (CONFIG_PATH) with
  [[keep]] tables {type = "image"|"project"|"volume", name, why}; unreadable or malformed
  config raises CleanupError; a type "project" entry protects all resources carrying that
  compose label; type "image" protects by displayed tag list or image id; type "volume"
  protects by exact name.
- preview output (text): "RECLAIMABLE {human bytes}"; then per non-empty group a line
  "  {group name:<34} {human bytes:>10}   {details}" where details join "{n} images",
  "{n} containers", "{n} volumes (size unknown)", "{n} networks"; groups are
  'compose project "{name}"', "dangling images" (untagged, unattributed) and "unattributed
  images", sorted by name; then "PROTECTED {human bytes}" with lines
  "  {type} {name}  [{size} ]({why})" (size omitted for volumes/networks); then a blank
  line and the fixed note: "Image sizes use UniqueSize where Docker provides it; container
  writable layer sizes are from inspect --size. Volumes and networks are not included in
  byte totals. macOS/Windows VM files may not shrink automatically after Docker reports
  reclaimed bytes."
- config output: "Config: {CONFIG_PATH}"; with no entries "No keep entries configured."
  plus "\nExample:" and the sample block '  [[keep]]', '  type = "image"', '  name =
  "postgres:16"', '  why = "needed offline"'; otherwise one line per entry
  "  {type}: {name}{why}" where why renders as " {EM} {why}" when set ({EM} = chr(8212)).
- apply --project: refuse when the project is config-protected ("Project {p!r} is protected
  by config: {why or 'excluded'}") or has a running container ("Refusing to remove running
  container {name!r}."); then remove the project's containers first with
  "docker container rm {id}" (never -f, never -v); remove project-labeled images that are
  not referenced by any container outside the project and whose tags/id do not match
  --keep-image or config ("docker image rm {id}"); remove project-labeled volumes not
  referenced by any container ("docker volume rm {name}"); remove project-labeled non-builtin
  networks not referenced by any container ("docker network rm {id}"); with --yes, print
  "\nAfter-action Docker disk usage:" followed by "docker system df" output (stdout or
  stderr, rstripped; check=False).
- apply --volume: refuse unknown names ("Unknown volume(s): {sorted, comma-joined}"),
  in-use volumes ("Refusing to remove in-use volume {name!r}.") and protected volumes
  ("Volume {name!r} is protected: {reason}"); otherwise "docker volume rm {name}" per
  volume, sorted.

PUBLIC INTERFACE
- Constants: PROJECT_LABEL: str = "com.docker.compose.project"; CONFIG_PATH = Path.home() /
  ".config" / "docker-cleanup" / "keep.toml"; _SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.
  [0-9]+)?)\s*([kmgtpe]?i?b)?\s*$", re.IGNORECASE).
- class CleanupError(RuntimeError).
- Functions (exact signatures):
  - run(args: list[str], *, check: bool = True, stdin: Any = subprocess.DEVNULL) ->
    subprocess.CompletedProcess[str]: subprocess.run with PIPEd stdout/stderr, text=True,
    check=False, then error handling as above.
  - json_lines(text: str, command: str) -> list[dict[str, Any]]: parse "{{json .}}" lines;
    blank lines skipped; non-dict values dropped; bad JSON -> CleanupError("Could not parse
    JSON output from {command}: {line!r}").
  - docker_list(*args: str) -> list[dict[str, Any]]: run ["docker", *args, "--format",
    "{{json .}}"] and parse.
  - inspect(kind: str, identifier: str, *, size: bool = False) -> dict[str, Any]: docker
    inspect [--size] kind identifier; returns the first object; CleanupError("Could not
    parse `{command}` output") on bad payloads.
  - bytes_value(value: Any) -> int: parse Docker size strings ("1.2GB") with binary
    multipliers (B, KB/KIB, MB/MIB, GB/GIB, TB/TIB, PB/PIB, EB/EIB -> powers 0..6 of 1024);
    ints/floats cast; unknown -> 0.
  - human_bytes(value: int) -> str: "{v} B" below 1024, else one decimal through
    KB/MB/GB/TB/PB (PB cap; "{value} B" fallback).
  - labels_from(inspected: dict[str, Any]) -> dict[str, str]: Config.Labels or {}.
  - project_of(inspected: dict[str, Any]) -> str | None: PROJECT_LABEL value or None.
  - load_config() -> list[dict[str, str]]: entries {"type", "name", "why"} for valid
    [[keep]] tables; missing file -> []; OSError/TOMLDecodeError -> CleanupError("Cannot
    read config {CONFIG_PATH}: {exc}"); non-array keep -> CleanupError("`keep` in
    {CONFIG_PATH} must be an array of tables").
  - keep_image_names(args: argparse.Namespace) -> set[str]: config image names union
    --keep-image values.
  - is_kept(kind: str, name: str, project: str | None, config: list[dict[str, str]],
    cli_images: set[str]) -> str | None: reason string or None; image names in cli_images
    -> "kept by --keep-image or config"; config matches -> why or "kept by config".
  - snapshot() -> dict[str, Any]: {"containers", "images", "volumes", "networks"} lists
    with the fields described above.
  - preview_data(args: argparse.Namespace) -> dict[str, Any]: {"reclaimable_bytes",
    "protected_bytes", "groups", "protected", "config_path", "config_entries", "note"}.
  - print_preview(data: dict[str, Any], as_json: bool) -> None; print_config() -> None;
    action(args: argparse.Namespace, command: list[str]) -> None (print the shlex-joined
    command, execute only with --yes); apply_project(args: argparse.Namespace) -> None;
    apply_volumes(args: argparse.Namespace) -> None; build_parser() ->
    argparse.ArgumentParser; main() -> int; guard "if __name__ == '__main__':
    raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- preview_data: builds groups (defaultdict with {"bytes": 0, "images": [], "containers":
  [], "volumes": [], "networks": []}) and a protected list. Containers with a kept project
  go to protected (bytes = rw size); otherwise they feed the project group's byte total.
  Images: protected when referenced by a container ("referenced by a container (including
  stopped/created)"), or project-kept, or kept by tag-list display (tags joined with ", "
  when present, else id[:12]) or by image id; otherwise grouped under their compose project,
  "dangling images" (no tags, no project) or "unattributed images", adding their size.
  Image size uses UniqueSize when non-zero (size_source "UniqueSize"), else falls back to
  Size with size_source "Size (fallback; not unique)". Volumes and networks join their
  project groups without byte contributions (no portable per-volume size exists in the
  CLI JSON); volume/network sizes in the protected list are None.
- apply ordering: containers, then images, then volumes, then networks; each removal goes
  through action() which prints the exact command line before running it.
- Sizing arithmetic uses binary (1024-based) multipliers even though Docker prints decimal
  units; keep that behavior.
- All docker JSON is read via "--format {{json .}}" list commands plus per-object
  "docker inspect"; no docker API client dependency.

EDGE CASES & ERROR HANDLING
- Empty/blank lines and non-dict JSON values in docker output are tolerated; malformed JSON
  lines are hard errors.
- Missing docker binary, failing docker commands, unreadable keep.toml, unknown volumes,
  running containers, in-use volumes and protected resources all raise CleanupError and
  exit 2; nothing is removed in those cases before the error is raised (checks run before
  the first destructive command per selector).
- Hard-linked semantics do not apply; the tool never uses rm -f or prune commands.
- Builtin networks (bridge, host, none) and any container-referenced resource are never
  removed.
- "--format {{json .}}" placement: the format flag is appended after the subcommand args.

NON-FUNCTIONAL
- Dry-run by default; every executed command is echoed first (shlex.join) so runs are
  auditable; no shell interpolation anywhere (shlex quoting only for display).
- Deterministic output: groups and config entries printed sorted; volumes processed sorted.
- Conservative reporting: UniqueSize preferred, no volume size estimates, explicit note
  about macOS/Windows VM disk shrinkage.
- Stdlib only; works anywhere the docker CLI is on PATH (Termux proot/chroot included)."""

from __future__ import annotations
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any


PROJECT_LABEL: str = "com.docker.compose.project"
CONFIG_PATH = Path.home() / ".config" / "docker-cleanup" / "keep.toml"


class CleanupError(RuntimeError):
    pass


def run(args: list[str], *, check: bool = True, stdin: Any = subprocess.DEVNULL) -> subprocess.CompletedProcess[str]:
    """Run Docker without a shell or inherited stdin."""
    try:
        result = subprocess.run(
            args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False
        )
    except FileNotFoundError as exc:
        msg = "Docker CLI not found. Install Docker and ensure `docker` is on PATH."
        raise CleanupError(msg) from exc

    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        msg = f"{shlex.join(args)} failed (exit {result.returncode}): {detail}"
        raise CleanupError(msg)
    return result


def json_lines(text: str, command: str) -> list[dict[str, Any]]:
    """Parse Docker's --format '{{json .}}' output, one JSON object per line."""
    objects = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            msg = f"Could not parse JSON output from {command}: {line!r}"
            raise CleanupError(msg) from exc
        if isinstance(item, dict):
            objects.append(item)
    return objects


def docker_list(*args: str) -> list[dict[str, Any]]:
    command = ["docker", *args, "--format", "{{json .}}"]
    result = run(command)
    return json_lines(result.stdout, shlex.join(command))


def inspect(kind: str, identifier: str, *, size: bool = False) -> dict[str, Any]:
    command = ["docker", "inspect"]
    if size:
        command.append("--size")
    command.extend([kind, identifier])
    result = run(command)
    try:
        data = json.loads(result.stdout)
        if not data or not isinstance(data[0], dict):
            msg = "unexpected inspect result"
            raise ValueError(msg)
        return data[0]
    except (json.JSONDecodeError, ValueError, IndexError) as exc:
        msg = f"Could not parse `{' '.join(command)}` output"
        raise CleanupError(msg) from exc


_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kmgtpe]?i?b)?\s*$", re.IGNORECASE)


def bytes_value(value: Any) -> int:
    """Parse Docker size strings such as 1.2GB; unknown values are zero."""
    if isinstance(value, (int, float)):
        return int(value)
    if not isinstance(value, str):
        return 0
    match = _SIZE_RE.match(value)
    if not match:
        return 0
    number = float(match.group(1))
    unit = (match.group(2) or "B").upper()
    powers = {
        "B": 0,
        "KB": 1,
        "KIB": 1,
        "MB": 2,
        "MIB": 2,
        "GB": 3,
        "GIB": 3,
        "TB": 4,
        "TIB": 4,
        "PB": 5,
        "PIB": 5,
        "EB": 6,
        "EIB": 6,
    }
    return int(number * (1024 ** powers.get(unit, 0)))


def human_bytes(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    amount = float(value)
    for unit in ("KB", "MB", "GB", "TB", "PB"):
        amount /= 1024
        if amount < 1024 or unit == "PB":
            return f"{amount:.1f} {unit}"
    return f"{value} B"


def labels_from(inspected: dict[str, Any]) -> dict[str, str]:
    labels = inspected.get("Config", {}).get("Labels") or {}
    return labels if isinstance(labels, dict) else {}


def project_of(inspected: dict[str, Any]) -> str | None:
    value = labels_from(inspected).get(PROJECT_LABEL)
    return str(value) if value else None


def load_config() -> list[dict[str, str]]:
    import tomllib

    if not CONFIG_PATH.exists():
        return []
    try:
        data = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        msg = f"Cannot read config {CONFIG_PATH}: {exc}"
        raise CleanupError(msg) from exc

    entries = data.get("keep", [])
    if not isinstance(entries, list):
        msg = f"`keep` in {CONFIG_PATH} must be an array of tables"
        raise CleanupError(msg)
    result = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kind, name = entry.get("type"), entry.get("name")
        if kind in {"image", "project", "volume"} and isinstance(name, str):
            result.append({"type": kind, "name": name, "why": str(entry.get("why", ""))})
    return result


def keep_image_names(args: argparse.Namespace) -> set[str]:
    configured = {entry["name"] for entry in load_config() if entry["type"] == "image"}
    configured.update(getattr(args, "keep_image", []) or [])
    return configured


def is_kept(
    kind: str, name: str, project: str | None, config: list[dict[str, str]], cli_images: set[str]
) -> str | None:
    if kind == "image" and name in cli_images:
        return "kept by --keep-image or config"
    for entry in config:
        if entry["type"] == kind and entry["name"] == name:
            return entry["why"] or "kept by config"
        if kind == "project" and entry["type"] == "project" and entry["name"] == project:
            return entry["why"] or "kept by config"
    return None


def snapshot() -> dict[str, Any]:
    containers_raw = docker_list("ps", "-a")
    images_raw = docker_list("image", "ls", "-a", "--no-trunc")
    volumes_raw = docker_list("volume", "ls")
    networks_raw = docker_list("network", "ls")

    containers: list[dict[str, Any]] = []
    for raw in containers_raw:
        cid = str(raw.get("ID") or raw.get("Id") or "")
        if not cid:
            continue
        info = inspect("container", cid, size=True)
        state = info.get("State", {}).get("Status", "unknown")
        refs = {"images": {str(info.get("Image", ""))}, "volumes": set(), "networks": set()}
        for mount in info.get("Mounts", []) or []:
            if mount.get("Type") == "volume" and mount.get("Name"):
                refs["volumes"].add(str(mount["Name"]))
        for network_name in info.get("NetworkSettings", {}).get("Networks", {}) or {}:
            refs["networks"].add(str(network_name))
        containers.append({
            "id": cid,
            "name": str(info.get("Name", "")).lstrip("/"),
            "state": state,
            "project": project_of(info),
            "image_id": str(info.get("Image", "")),
            "image_names": set(info.get("Config", {}).get("Image", "").split()),
            "rw_size": int(info.get("SizeRw") or 0),
            "refs": refs,
        })

    # All containers protect their referenced image/resources, including
    # `created` and stopped containers. This is intentionally stricter than
    # protecting only running containers.
    protected_images = {c["image_id"] for c in containers}
    protected_volumes = set().union(*(c["refs"]["volumes"] for c in containers)) if containers else set()
    protected_networks = set().union(*(c["refs"]["networks"] for c in containers)) if containers else set()

    images: list[dict[str, Any]] = []
    for raw in images_raw:
        iid = str(raw.get("ID") or raw.get("Id") or "")
        if not iid:
            continue
        info = inspect("image", iid)
        tags = info.get("RepoTags") or []
        tags = [str(tag) for tag in tags if tag and tag != "<none>:<none>"]
        unique_size = bytes_value(raw.get("UniqueSize"))
        size_source = "UniqueSize"
        if not unique_size:
            # Size is total image size, not guaranteed reclaimable. Use it only
            # as a conservative fallback indicator and label it accordingly.
            unique_size = bytes_value(raw.get("Size"))
            size_source = "Size (fallback; not unique)"
        images.append({
            "id": iid,
            "tags": tags,
            "project": project_of(info),
            "size": unique_size,
            "size_source": size_source,
            "dangling": not tags,
            "protected_by_container": iid in protected_images,
        })

    volumes: list[dict[str, Any]] = []
    for raw in volumes_raw:
        name = str(raw.get("Name") or "")
        if not name:
            continue
        info = inspect("volume", name)
        volumes.append({"name": name, "project": project_of(info), "protected_by_container": name in protected_volumes})

    networks: list[dict[str, Any]] = []
    for raw in networks_raw:
        name = str(raw.get("Name") or "")
        if not name:
            continue
        info = inspect("network", name)
        networks.append({
            "name": name,
            "id": str(info.get("Id") or raw.get("ID") or ""),
            "project": project_of(info),
            "protected_by_container": name in protected_networks,
            "builtin": name in {"bridge", "host", "none"},
        })

    return {"containers": containers, "images": images, "volumes": volumes, "networks": networks}


def preview_data(args: argparse.Namespace) -> dict[str, Any]:
    config = load_config()
    kept_images = keep_image_names(args)
    state = snapshot()
    groups: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"bytes": 0, "images": [], "containers": [], "volumes": [], "networks": []}
    )
    protected: list[dict[str, Any]] = []

    for container in state["containers"]:
        if container["project"]:
            reason = is_kept("project", container["project"], container["project"], config, kept_images)
            if reason:
                protected.append({
                    "type": "container",
                    "name": container["name"],
                    "bytes": container["rw_size"],
                    "why": reason,
                })
                continue
            group = groups[f'compose project "{container["project"]}"']
            group["containers"].append(container["name"])
            group["bytes"] += container["rw_size"]

    for image in state["images"]:
        display = ", ".join(image["tags"]) if image["tags"] else image["id"][:12]
        reason = None
        if image["protected_by_container"]:
            reason = "referenced by a container (including stopped/created)"
        elif image["project"]:
            reason = is_kept("project", image["project"], image["project"], config, kept_images)
        if not reason:
            reason = is_kept("image", display, image["project"], config, kept_images)
            if not reason:
                reason = is_kept("image", image["id"], image["project"], config, kept_images)
        if reason:
            protected.append({"type": "image", "name": display, "bytes": image["size"], "why": reason})
            continue

        category = (
            f'compose project "{image["project"]}"'
            if image["project"]
            else ("dangling images" if image["dangling"] else "unattributed images")
        )
        groups[category]["images"].append(display)
        groups[category]["bytes"] += image["size"]

    # Volumes are listed for visibility but not included in byte totals because
    # the CLI doesn't provide a portable per-volume size in JSON format.
    for volume in state["volumes"]:
        if volume["project"]:
            reason = is_kept("project", volume["project"], volume["project"], config, kept_images)
            if reason:
                protected.append({"type": "volume", "name": volume["name"], "bytes": None, "why": reason})
                continue
            groups[f'compose project "{volume["project"]}"']["volumes"].append(volume["name"])

    for network in state["networks"]:
        if network["project"] and not network["builtin"]:
            reason = is_kept("project", network["project"], network["project"], config, kept_images)
            if reason:
                protected.append({"type": "network", "name": network["name"], "bytes": None, "why": reason})
                continue
            groups[f'compose project "{network["project"]}"']["networks"].append(network["name"])

    projects = {entry["name"] for entry in config if entry["type"] == "project"}
    protected_projects = {item["name"] for item in protected if item["type"] == "container"}
    reclaimable = sum(item["bytes"] for item in groups.values())
    protected_bytes = sum(item["bytes"] or 0 for item in protected)

    return {
        "reclaimable_bytes": reclaimable,
        "protected_bytes": protected_bytes,
        "groups": dict(groups),
        "protected": protected,
        "config_path": str(CONFIG_PATH),
        "config_entries": config,
        "note": (
            "Image sizes use UniqueSize where Docker provides it; container writable "
            "layer sizes are from inspect --size. Volumes and networks are not "
            "included in byte totals. macOS/Windows VM files may not shrink "
            "automatically after Docker reports reclaimed bytes."
        ),
    }


def print_preview(data: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return
    print(f"RECLAIMABLE {human_bytes(data['reclaimable_bytes'])}")
    for name, group in sorted(data["groups"].items()):
        if not any(group.values()):
            continue
        details = []
        if group["images"]:
            details.append(f"{len(group['images'])} images")
        if group["containers"]:
            details.append(f"{len(group['containers'])} containers")
        if group["volumes"]:
            details.append(f"{len(group['volumes'])} volumes (size unknown)")
        if group["networks"]:
            details.append(f"{len(group['networks'])} networks")
        print(f"  {name:<34} {human_bytes(group['bytes']):>10}   {', '.join(details)}")

    if data["protected"]:
        print(f"PROTECTED {human_bytes(data['protected_bytes'])}")
        for item in data["protected"]:
            size = f"{human_bytes(item['bytes'])} " if item["bytes"] is not None else ""
            print(f"  {item['type']} {item['name']}  {size}({item['why']})")
    print(f"\n{data['note']}")


def print_config() -> None:
    entries = load_config()
    print(f"Config: {CONFIG_PATH}")
    if not entries:
        print("No keep entries configured.")
        print("\nExample:")
        print('  [[keep]]\n  type = "image"\n  name = "postgres:16"\n  why = "needed offline"')
        return
    for entry in entries:
        why = f" — {entry['why']}" if entry["why"] else ""
        print(f"  {entry['type']}: {entry['name']}{why}")


def action(args: argparse.Namespace, command: list[str]) -> None:
    print(shlex.join(command), flush=True)
    if not args.yes:
        print("  (dry run; pass --yes to execute)")
        return
    run(command)


def apply_project(args: argparse.Namespace) -> None:
    state = snapshot()
    config = load_config()
    kept_images = keep_image_names(args)
    project = args.project

    for entry in config:
        if entry["type"] == "project" and entry["name"] == project:
            msg = f"Project {project!r} is protected by config: {entry['why'] or 'excluded'}"
            raise CleanupError(msg)

    selected_containers = [c for c in state["containers"] if c["project"] == project]
    selected_ids = {c["id"] for c in selected_containers}
    for container in selected_containers:
        if container["state"] == "running":
            msg = f"Refusing to remove running container {container['name']!r}."
            raise CleanupError(msg)

    # Remove project containers first, without -f and without -v.
    for container in selected_containers:
        action(args, ["docker", "container", "rm", container["id"]])

    # Images get removed only if project-labeled, not kept, and not referenced
    # by any container outside the selected project.
    outside_image_refs = {c["image_id"] for c in state["containers"] if c["id"] not in selected_ids}
    for image in state["images"]:
        if image["project"] != project or image["id"] in outside_image_refs:
            continue
        display_names = set(image["tags"]) | {image["id"]}
        if display_names & kept_images:
            continue
        action(args, ["docker", "image", "rm", image["id"]])

    # Remove only project-labeled volumes and networks that are not in use.
    # Volume deletion is deliberately tied to the explicit --project selector.
    for volume in state["volumes"]:
        if volume["project"] == project and not volume["protected_by_container"]:
            action(args, ["docker", "volume", "rm", volume["name"]])

    for network in state["networks"]:
        if network["project"] == project and not network["builtin"] and not network["protected_by_container"]:
            action(args, ["docker", "network", "rm", network["id"]])

    if args.yes:
        print("\nAfter-action Docker disk usage:")
        result = run(["docker", "system", "df"], check=False)
        print(result.stdout.rstrip() or result.stderr.rstrip())


def apply_volumes(args: argparse.Namespace) -> None:
    state = snapshot()
    requested = set(args.volume)
    existing = {v["name"]: v for v in state["volumes"]}
    unknown = requested - existing.keys()
    if unknown:
        msg = f"Unknown volume(s): {', '.join(sorted(unknown))}"
        raise CleanupError(msg)

    config = load_config()
    for name in sorted(requested):
        volume = existing[name]
        if volume["protected_by_container"]:
            msg = f"Refusing to remove in-use volume {name!r}."
            raise CleanupError(msg)
        reason = is_kept("volume", name, volume["project"], config, set())
        if reason:
            msg = f"Volume {name!r} is protected: {reason}"
            raise CleanupError(msg)
        action(args, ["docker", "volume", "rm", name])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docker-cleanup", description="Preview and safely remove Docker resources with compose attribution."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preview = subparsers.add_parser("preview", help="show reclaimable resources")
    preview.add_argument("-j", "--json", action="store_true", help="emit JSON")

    subparsers.add_parser("config", help="show configured exclusions")

    apply_parser = subparsers.add_parser("apply", help="remove selected resources")
    selection = apply_parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("-p", "--project", help="remove resources labeled with this compose project")
    selection.add_argument("-v", "--volume", action="append", help="remove this exact volume (repeatable)")
    apply_parser.add_argument("-k", "--keep-image", action="append", default=[], help="protect exact image name/tag")
    apply_parser.add_argument(
        "-y", "--yes", action="store_true", help="execute actions; without this flag, print commands only"
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "config":
            print_config()
        elif args.command == "preview":
            print_preview(preview_data(args), args.json)
        elif args.command == "apply":
            if args.project:
                apply_project(args)
            else:
                apply_volumes(args)
        return 0
    except CleanupError as exc:
        print(f"docker-cleanup: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
