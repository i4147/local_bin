#!/data/data/com.termux/files/usr/bin/env python
"""
Compare dependency licences between lockfiles and evaluate a policy.

Examples:
    python licence_diff.py --from old.lock --to uv.lock --policy
    licences.toml python licence_diff.py --from requirements-old.txt
    --to requirements.txt --policy licences.toml python
    licence_diff.py --from poetry-old.lock --to poetry.lock --policy
    licences.toml --installed Policy format (licences.toml):
    distribution = "wheel" # "wheel", "saas", or "internal" allow =
    ["MIT", "BSD-3-Clause", "Apache-2.0"] deny = ["AGPL-3.0-only",
    "AGPL-3.0-or-later"]

"""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass, field
import importlib.metadata
import json
from pathlib import Path
import re
import sys
from typing import Any


ALIASES: dict[str, str] = {
    "apache license 2.0": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "bsd": "BSD-3-Clause",
    "bsd license": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "gpl-2.0": "GPL-2.0-only",
    "gpl-2.0+": "GPL-2.0-or-later",
    "gpl-2.0-or-later": "GPL-2.0-or-later",
    "gpl-2.0-only": "GPL-2.0-only",
    "gpl-3.0": "GPL-3.0-only",
    "gpl-3.0+": "GPL-3.0-or-later",
    "gpl-3.0-or-later": "GPL-3.0-or-later",
    "gpl-3.0-only": "GPL-3.0-only",
    "lgpl-2.1": "LGPL-2.1-only",
    "lgpl-2.1-or-later": "LGPL-2.1-or-later",
    "lgpl-3.0": "LGPL-3.0-only",
    "mit license": "MIT",
    "mit": "MIT",
    "mpl-2.0": "MPL-2.0",
    "mozilla public license 2.0": "MPL-2.0",
    "isc license": "ISC",
    "isc": "ISC",
    "unlicense": "Unlicense",
    "public domain": "Unlicense",
    "python software foundation license": "PSF-2.0",
    "psf": "PSF-2.0",
    "artistic license 2.0": "Artistic-2.0",
    "cc0 1.0 universal": "CC0-1.0",
    "eclipse public license 2.0": "EPL-2.0",
    "epl-2.0": "EPL-2.0",
    "agpl-3.0": "AGPL-3.0-only",
    "agpl-3.0-or-later": "AGPL-3.0-or-later",
}

# Used for conservative licence-text detection. This is intentionally not a
# substitute for a complete SPDX database or human/legal review.
TEXT_LICENSES: dict[str, tuple[Any, ...]] = {
    "MIT": ("permission is hereby granted, free of charge",),
    "Apache-2.0": ("apache license", "version 2.0"),
    "BSD-3-Clause": ("neither the name of", "may be used to endorse"),
    "BSD-2-Clause": ("redistribution and use in source and binary forms",),
    "GPL-2.0-only": ("gnu general public license", "version 2"),
    "GPL-3.0-only": ("gnu general public license", "version 3"),
    "LGPL-2.1-only": ("gnu lesser general public license", "version 2.1"),
    "MPL-2.0": ("mozilla public license", "version 2.0"),
    "ISC": ("permission to use, copy, modify, and/or distribute",),
    "Unlicense": ("this is free and unencumbered software",),
}


def canonical_name(value: str) -> str:
    """Normalise distribution names according to Python packaging conventions."""
    return re.sub(r"[-_.]+", "-", value).lower()


def normalize_license(value: str | None) -> str:
    """Normalise common licence names and SPDX expressions.

    Unknown/custom values become UNKNOWN rather than being treated as allowed.
    """
    if not value or value.strip().casefold() in {"unknown", "none", "n/a"}:
        return "UNKNOWN"

    text = value.strip()
    # Map common display names before tokenising expressions.
    direct = ALIASES.get(text.casefold())
    if direct:
        return direct

    # Convert SPDX-like expressions while preserving operators and grouping.
    tokens = re.findall(r"\(|\)|\bAND\b|\bOR\b|\bWITH\b|[A-Za-z0-9.+-]+", text, re.IGNORECASE)
    if not tokens:
        return "UNKNOWN"

    result: list[str] = []
    for token in tokens:
        upper = token.upper()
        if upper in {"AND", "OR", "WITH", "(", ")"}:
            result.append(upper)
            continue
        mapped = ALIASES.get(token.casefold())
        if mapped:
            result.append(mapped)
        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", token):
            # Preserve plausible SPDX identifiers, including uncommon ones.
            result.append(token)
        else:
            return "UNKNOWN"

    expression = " ".join(result)
    # Display-name fragments and malformed metadata should not look like IDs.
    if len(result) == 1 and " " in text.strip():
        return "UNKNOWN"
    if re.search(r"\b(?:AND|OR|WITH)\s*(?:AND|OR|WITH)\b", expression):
        return "UNKNOWN"
    return expression


@dataclass
class Package:
    name: str
    version: str
    license: str = "UNKNOWN"
    confidence: float = 0.0
    evidence_source: str = "none"
    evidence_location: str = ""
    conflicting_evidence: list[str] = field(default_factory=list)


def extract_name_version(line: str) -> tuple[str, str] | None:
    """Parse a pinned requirement line without requiring third-party packages."""
    line = line.strip()
    if not line or line.startswith(("#", "-", "--")):
        return None

    egg = re.search(r"[#&]egg=([^&]+)", line)
    if egg:
        name = re.split(r"[<=>!~\[]", egg.group(1), maxsplit=1)[0]
        return name, "UNKNOWN"

    match = re.match(
        r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)\s*" r"(?:\[[^\]]+\])?\s*==\s*([A-Za-z0-9][A-Za-z0-9_.+!-]*)", line
    )
    if match:
        return match.group(1), match.group(2)

    # Keep unpinned requirements visible, but their version is not resolved.
    match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)", line)
    if match:
        return match.group(1), "UNKNOWN"
    return None


def read_requirements(path: Path) -> dict[str, Package]:
    packages: dict[str, Package] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        # Strip comments, but leave URL fragments intact.
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parsed = extract_name_version(line)
        if parsed:
            name, version = parsed
            packages[canonical_name(name)] = Package(name=name, version=version)
    return packages


def read_toml_lock(path: Path) -> dict[str, Package]:
    import tomllib

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    packages: dict[str, Package] = {}

    if isinstance(data.get("package"), list):  # uv.lock and poetry.lock
        entries = data["package"]
    else:
        entries = []

    for entry in entries:
        name = entry.get("name")
        version = entry.get("version")
        if not name or not version:
            continue
        raw_license = entry.get("license")
        if isinstance(raw_license, dict):
            raw_license = raw_license.get("text") or raw_license.get("file")
        package = Package(name=str(name), version=str(version))
        if raw_license:
            package.license = normalize_license(str(raw_license))
            package.confidence = 0.8 if package.license != "UNKNOWN" else 0.0
            package.evidence_source = "lockfile licence field"
        packages[canonical_name(package.name)] = package

    return packages


def read_lockfile(path: Path) -> dict[str, Package]:
    suffix = path.suffix.casefold()
    if suffix == ".txt" or path.name.startswith("requirements"):
        return read_requirements(path)
    return read_toml_lock(path)


def license_files(dist: importlib.metadata.Distribution) -> list[Path]:
    """Find declared and conventional licence files inside a dist-info directory."""
    found: list[Path] = []
    metadata = dist.metadata
    declared = metadata.get_all("License-File") or []

    for relative in declared:
        try:
            candidate = Path(dist.locate_file(relative)).resolve()
            if candidate.is_file():
                found.append(candidate)
        except (OSError, ValueError):
            pass

    for item in dist.files or []:
        relative = str(item).replace("\\", "/")
        leaf = Path(relative).name.upper()
        if (
            leaf in {"LICENSE", "LICENCE", "COPYING", "NOTICE"}
            or leaf.startswith(("LICENSE.", "LICENCE.", "COPYING."))
            or relative.lower().startswith(("licenses/", "license/"))
        ):
            try:
                candidate = Path(dist.locate_file(item)).resolve()
                if candidate.is_file() and candidate not in found:
                    found.append(candidate)
            except (OSError, ValueError):
                pass
    return found


def detect_text_license(path: Path) -> tuple[str, float] | None:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None

    identifier = re.search(r"SPDX-License-Identifier:\s*([A-Za-z0-9.+-]+)", text, re.IGNORECASE)
    if identifier:
        detected = normalize_license(identifier.group(1))
        if detected != "UNKNOWN":
            return detected, 0.95

    folded = text.casefold()
    for license_id, fingerprints in TEXT_LICENSES.items():
        if all(phrase in folded for phrase in fingerprints):
            return license_id, 0.75
    return None


def installed_evidence() -> dict[tuple[str, str], Package]:
    """Read installed distribution metadata and licence-file evidence."""
    evidence: dict[tuple[str, str], Package] = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name")
        version = dist.version
        if not name or not version:
            continue

        candidates: list[tuple[str, float, str, str]] = []
        expression = dist.metadata.get("License-Expression")
        if expression:
            candidates.append((normalize_license(expression), 0.98, "License-Expression", ""))

        legacy = dist.metadata.get("License")
        if legacy:
            candidates.append((normalize_license(legacy), 0.7, "License", ""))

        classifiers = dist.metadata.get_all("Classifier") or []
        for classifier in classifiers:
            prefix = "License :: OSI Approved :: "
            if classifier.startswith(prefix):
                candidates.append((normalize_license(classifier[len(prefix) :]), 0.65, "classifier", ""))

        for file_path in license_files(dist):
            detected = detect_text_license(file_path)
            if detected:
                license_id, confidence = detected
                candidates.append((license_id, confidence, "licence file", str(file_path)))
                break

        useful = [item for item in candidates if item[0] != "UNKNOWN"]
        if not useful:
            selected = Package(name, version)
        else:
            # Prefer explicit SPDX metadata, then other metadata, then file text.
            priority = {"License-Expression": 4, "License": 3, "classifier": 2, "licence file": 1}
            chosen = max(useful, key=lambda item: priority[item[2]])
            conflicts = sorted({item[0] for item in useful if item[0] != chosen[0]})
            confidence = chosen[1] * (0.7 if conflicts else 1.0)
            selected = Package(
                name=name,
                version=version,
                license=chosen[0],
                confidence=confidence,
                evidence_source=chosen[2],
                evidence_location=chosen[3],
                conflicting_evidence=conflicts,
            )
        evidence[(canonical_name(name), version)] = selected
    return evidence


def enrich(packages: dict[str, Package], installed: dict[tuple[str, str], Package]) -> None:
    for key, package in packages.items():
        match = installed.get((key, package.version))
        if not match:
            continue
        # Prefer direct lockfile licence evidence; otherwise use installed metadata.
        if package.license == "UNKNOWN" or match.confidence > package.confidence:
            package.license = match.license
            package.confidence = match.confidence
            package.evidence_source = match.evidence_source
            package.evidence_location = match.evidence_location
            package.conflicting_evidence = match.conflicting_evidence


def load_policy(path: Path | None) -> tuple[str, set[str], set[str]]:
    import tomllib

    if path is None:
        return "unspecified", set(), set()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    distribution = str(data.get("distribution", "wheel"))
    if distribution not in {"saas", "wheel", "internal"}:
        msg = "policy distribution must be saas, wheel, or internal"
        raise ValueError(msg)

    section = data.get("policies", {}).get(distribution, {})
    allow = data.get("allow", section.get("allow", []))
    deny = data.get("deny", section.get("deny", []))
    return (
        distribution,
        {normalize_license(str(item)) for item in allow},
        {normalize_license(str(item)) for item in deny},
    )


def license_ids(expression: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9.+-]*", expression)
        if token.upper() not in {"AND", "OR", "WITH"}
    }


def verdict(package: Package, allow: set[str], deny: set[str]) -> tuple[str, str]:
    if package.license == "UNKNOWN":
        return "DENIED", "licence is unknown"
    identifiers = license_ids(package.license)
    denied = identifiers & deny
    if denied:
        return "DENIED", "policy denial for " + ", ".join(sorted(denied))
    if allow and not identifiers.issubset(allow):
        unlisted = identifiers - allow
        return "DENIED", "not allowed by policy: " + ", ".join(sorted(unlisted))
    if not allow and not deny:
        return "UNASSESSED", "no allow/deny rules configured"
    return "OK", "allowed by policy"


def github_annotation(level: str, message: str) -> None:
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{level} title=Dependency licence policy::{escaped}", file=sys.stderr)


def main() -> int:
    import tomllib

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths", nargs="*", type=Path, metavar="OLD NEW", help="old and new license files (alternative to --from/--to)"
    )
    parser.add_argument("--from", dest="old_file", required=False, type=Path)
    parser.add_argument("--to", dest="new_file", required=False, type=Path)
    parser.add_argument("--policy", type=Path)
    parser.add_argument(
        "--installed",
        action="store_true",
        help="enrich exact name/version matches from installed distribution metadata",
    )
    parser.add_argument("--github-annotations", action="store_true")
    parser.add_argument("--json", action="store_true", help="emit structured JSON")
    args = parser.parse_args()
    if args.paths:
        if len(args.paths) != 2 or args.old_file is not None or args.new_file is not None:
            parser.error("provide exactly two license files, or use --from/--to")
        args.old_file, args.new_file = args.paths
    if args.old_file is None or args.new_file is None:
        parser.error("the following arguments are required: two license files (or --from/--to)")

    try:
        old = read_lockfile(args.old_file)
        new = read_lockfile(args.new_file)
        distribution, allow, deny = load_policy(args.policy)
        if args.installed:
            installed = installed_evidence()
            enrich(old, installed)
            enrich(new, installed)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    changes: list[dict[str, Any]] = []
    for key in sorted(new):
        current = new[key]
        previous = old.get(key)
        if previous is None:
            status = "ADDED"
        elif previous.version != current.version or previous.license != current.license:
            status = "CHANGED"
        else:
            continue

        result, reason = verdict(current, allow, deny)
        changes.append({
            "status": status,
            "name": current.name,
            "old_version": previous.version if previous else None,
            "version": current.version,
            "old_license": previous.license if previous else None,
            "license": current.license,
            "verdict": result,
            "reason": reason,
            "confidence": current.confidence,
            "evidence_source": current.evidence_source,
            "evidence_location": current.evidence_location,
            "conflicting_evidence": current.conflicting_evidence,
        })

    if args.json:
        print(json.dumps({"distribution": distribution, "changes": changes}, indent=2))
    else:
        for item in changes:
            if item["status"] == "ADDED":
                transition = f"{item['version']}  {item['license']}"
            else:
                transition = f"{item['old_version']} → {item['version']}  {item['old_license']} → {item['license']}"
            detail = f"{item['verdict']} ({item['reason']})"
            evidence = item["evidence_location"] or "no licence file found"
            print(
                f"{item['status']:<7} {item['name']:<28} {transition:<48} "
                f"{detail}  [confidence={item['confidence']:.2f}; evidence={evidence}]"
            )
            if item["conflicting_evidence"]:
                print("        conflicting evidence: " + ", ".join(item["conflicting_evidence"]))
            if args.github_annotations and item["verdict"] == "DENIED":
                github_annotation("error", f"{item['name']} {item['version']}: {item['license']} — {item['reason']}")
        if not changes:
            print("No added or changed packages.")

    return 1 if any(item["verdict"] == "DENIED" for item in changes) else 0


if __name__ == "__main__":
    raise SystemExit(main())
