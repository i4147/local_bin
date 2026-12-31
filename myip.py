#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx
from loguru import logger

# --- Configuration ---
TIMEOUT_SECONDS = 5.0
USER_AGENT = "public-ip-info/1.0"

# Service definitions: (name, URL, JSON extraction callable)
# Each callable receives parsed JSON and returns dict with optional keys:
# ip, country, region, city, isp
@dataclass(slots=True)
class Service:
    name: str
    url: str
    parser: Any  # callable(json_data) -> dict

    def __post_init__(self) -> None:
        if not callable(self.parser):
            raise TypeError(f"Parser for {self.name} must be callable")


def parse_ipapi(data: dict[str, Any]) -> dict[str, str]:
    return {
        "ip": data.get("query", ""),
        "country": data.get("country", ""),
        "region": data.get("regionName", ""),
        "city": data.get("city", ""),
        "isp": data.get("isp", ""),
    }


def parse_ipwhois(data: dict[str, Any]) -> dict[str, str]:
    return {
        "ip": data.get("ip", ""),
        "country": data.get("country", ""),
        "region": data.get("region", ""),
        "city": data.get("city", ""),
        "isp": data.get("connection", {}).get("isp", ""),
    }


def parse_ipinfo(data: dict[str, Any]) -> dict[str, str]:
    return {
        "ip": data.get("ip", ""),
        "country": data.get("country", ""),
        "region": data.get("region", ""),
        "city": data.get("city", ""),
        "isp": data.get("org", ""),
    }


def parse_geoplugin(data: dict[str, Any]) -> dict[str, str]:
    return {
        "ip": data.get("geoplugin_request", ""),
        "country": data.get("geoplugin_countryName", ""),
        "region": data.get("geoplugin_region", ""),
        "city": data.get("geoplugin_city", ""),
        "isp": data.get("geoplugin_isp", ""),
    }


SERVICES: list[Service] = [
    Service("ip-api.com", "http://ip-api.com/json/", parse_ipapi),
    Service("ipwho.is", "https://ipwho.is/", parse_ipwhois),
    Service("ipinfo.io", "https://ipinfo.io/json", parse_ipinfo),
    Service("geoplugin.net", "http://www.geoplugin.net/json.gp", parse_geoplugin),
]


# --- Core logic ---
class ResultProtocol(Protocol):
    ip: str
    country: str
    region: str
    city: str
    isp: str
    source: str


@dataclass(slots=True)
class Result:
    ip: str = ""
    country: str = ""
    region: str = ""
    city: str = ""
    isp: str = ""
    source: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "ip": self.ip,
            "country": self.country,
            "region": self.region,
            "city": self.city,
            "isp": self.isp,
            "source": self.source,
        }


async def fetch_service(client: httpx.AsyncClient, service: Service) -> Result | None:
    """Try a single service, return Result or None on any failure."""
    try:
        response = await client.get(service.url, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            logger.warning(f"{service.name}: response is not a JSON object")
            return None

        parsed = service.parser(data)
        if not parsed.get("ip"):
            logger.warning(f"{service.name}: no IP address in response")
            return None

        return Result(
            ip=parsed.get("ip", ""),
            country=parsed.get("country", ""),
            region=parsed.get("region", ""),
            city=parsed.get("city", ""),
            isp=parsed.get("isp", ""),
            source=service.name,
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.debug(f"{service.name} failed: {exc}")
        return None


async def get_public_info() -> Result | None:
    """Try services in order, return first successful Result."""
    headers = {"User-Agent": USER_AGENT}
    async with httpx.AsyncClient(headers=headers, follow_redirects=True) as client:
        for service in SERVICES:
            result = await fetch_service(client, service)
            if result is not None:
                return result
    return None


# --- CLI ---
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Determine public network connection details (IP, location, ISP).",
        epilog="Queries multiple free IP-geolocation services with automatic fallback.",
    )
    parser.add_argument(
        "-j", "--json",
        action="store_true",
        help="Output results as JSON instead of human-readable text.",
    )
    return parser.parse_args()


def print_human(result: Result) -> None:
    labels = [
        ("IP Address", result.ip),
        ("Country", result.country),
        ("Region", result.region),
        ("City", result.city),
        ("ISP", result.isp),
        ("Source", result.source),
    ]
    for label, value in labels:
        display = value if value else "(not provided)"
        print(f"{label:<12}: {display}")


def main() -> int:
    args = parse_args()

    try:
        result = asyncio.run(get_public_info())
    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        return 130

    if result is None:
        print(
            "Error: Could not retrieve public network information from any service.\n"
            "Please check your internet connection and try again.",
            file=sys.stderr,
        )
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print_human(result)

    return 0


if __name__ == "__main__":
    sys.exit(main())
