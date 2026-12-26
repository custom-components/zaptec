#!/usr/bin/env python
"""Script for checking requirements wrt HA."""

import argparse
from contextlib import suppress
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http import HTTPStatus
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from urllib.response import addinfourl

from packaging.requirements import Requirement
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "custom_components" / "zaptec" / "manifest.json"
HACS = ROOT / "hacs.json"
CONSTRAINTS_URL = "https://raw.githubusercontent.com/home-assistant/core/{v}/homeassistant/package_constraints.txt"
HA_RELEASES_URL = "https://api.github.com/repos/home-assistant/core/tags"
PYPI_URL = "https://pypi.org/pypi/{package}/json"
MAX_REQUEST_ATTEMPTS = 4
MAX_RETRY_DELAY = 60
CALENDAR_RELEASE_PARTS = 3
FIRST_CALENDAR_VERSION_YEAR = 2000
OLDER_TAG_PAGES = 2


def open_url(url: str) -> addinfourl:
    """Open a URL, retrying rate limits and service unavailability within a bounded delay."""
    for attempt in range(MAX_REQUEST_ATTEMPTS):
        try:
            return urllib.request.urlopen(url)  # noqa: S310
        except urllib.error.HTTPError as error:
            remaining = error.headers.get("X-RateLimit-Remaining", "").strip(" \t")
            retry_after_header = error.headers.get("Retry-After")
            retryable = error.code in (
                HTTPStatus.TOO_MANY_REQUESTS,
                HTTPStatus.SERVICE_UNAVAILABLE,
            ) or (
                error.code == HTTPStatus.FORBIDDEN
                and (retry_after_header is not None or remaining == "0")
            )
            if not retryable or attempt == MAX_REQUEST_ATTEMPTS - 1:
                raise

            delay: float = 2**attempt
            retry_after = (retry_after_header or "").strip(" \t")
            if retry_after:
                if retry_after.isascii() and retry_after.isdigit():
                    with suppress(ValueError):
                        delay = max(delay, int(retry_after))
                else:
                    try:
                        retry_at = parsedate_to_datetime(retry_after)
                        delay = max(delay, (retry_at - datetime.now(UTC)).total_seconds())
                    except (TypeError, ValueError, OverflowError):
                        pass
            if remaining == "0":
                reset = error.headers.get("X-RateLimit-Reset", "").strip(" \t")
                if not reset.isascii() or not reset.isdigit():
                    print(f"Rate limit reset time missing or invalid for {url}", file=sys.stderr)
                    raise
                try:
                    delay = max(delay, int(reset) - datetime.now(UTC).timestamp())
                except (ValueError, OverflowError) as reset_error:
                    print(f"Rate limit reset time invalid for {url}", file=sys.stderr)
                    raise error from reset_error
            if delay > MAX_RETRY_DELAY:
                raise
            error.close()
            print(f"HTTP {error.code} fetching {url}; retrying in {delay:g}s", file=sys.stderr)
            time.sleep(delay)

    raise AssertionError("unreachable")


def load_manifest_requirements() -> list[Requirement]:
    with MANIFEST.open() as f:
        manifest = json.load(f)
        reqs: list[str] = manifest.get("requirements", [])
        return [Requirement(req) for req in reqs]


def load_minimum_ha_version() -> Version:
    with HACS.open() as f:
        hacs = json.load(f)
        return Version(hacs.get("homeassistant", None))


def load_relevant_constraints(url: str, reqs: list[Requirement]) -> dict[str, Requirement]:
    names = [req.name for req in reqs]
    constraints: dict[str, Requirement] = {}
    with open_url(url) as response:
        for raw_line in response:
            line = raw_line.decode().strip()
            if not line or line.startswith("#"):
                continue

            constraint = Requirement(line)
            if constraint.name in names:
                constraints[constraint.name] = constraint
    return constraints


def get_pypi_versions_for_package(package: str) -> list[Version]:
    url = PYPI_URL.format(package=package)

    versions: list[Version] = []
    with open_url(url) as resp:
        data = json.load(resp)

        for v in data.get("releases", {}):
            try:
                versions.append(Version(v))
            except InvalidVersion:
                continue
    return versions


def get_pypi_versions(packages: list[str]) -> dict[str, list[Version]]:
    versions: dict[str, list[Version]] = {}
    for package in packages:
        versions[package] = get_pypi_versions_for_package(package)
    return versions


def check_compatibility(
    requirements: list[Requirement],
    constraints: dict[str, Requirement],
    pypi_lib: dict[str, list[Version]],
) -> list[str]:
    errors: list[str] = []
    for req in requirements:
        if req.name not in constraints:
            print(f"No constraints on {req.name}")
            continue

        constraint = constraints[req.name]
        versions = pypi_lib[req.name]
        valid_versions_ha = list(constraint.specifier.filter(versions))
        valid_versions = list(req.specifier.filter(valid_versions_ha))
        if valid_versions:
            print(f"{req.name} is satisfied by {valid_versions}")
        else:
            errors.append(
                f"{req.name} cannot be satisfied because {req.specifier} and "
                f"{constraint.specifier} are mutually exclusive"
            )

    return errors


def get_ha_tags(minimum: Version, suggest_lower: bool = False) -> list[str]:
    versions: list[str] = []
    page = 1
    last_page: int | None = None
    while last_page is None or page <= last_page:
        url = f"{HA_RELEASES_URL}?per_page=100&page={page}"
        with open_url(url) as resp:
            data = json.load(resp)
        if not data:
            break
        for tag in data:
            name: str = tag["name"]
            try:
                version = Version(name)
            except InvalidVersion:
                continue
            if (
                len(version.release) == CALENDAR_RELEASE_PARTS
                and version.release[0] >= FIRST_CALENDAR_VERSION_YEAR
                and not (version.is_prerelease or version.is_devrelease or version.is_postrelease)
            ):
                versions.append(name)
                if version == minimum and last_page is None:
                    last_page = page + (OLDER_TAG_PAGES if suggest_lower else 0)
        page += 1

    return sorted(versions, key=Version, reverse=True)


def get_constraints_url(version: str = "") -> str:
    return CONSTRAINTS_URL.format(v=version or "dev")


def check_minimum_ha_version(
    requirements: list[Requirement], minimum: Version, suggest_lower: bool = False
) -> int:
    """Check all discovered releases through the minimum, optionally going further."""
    versions = get_ha_tags(minimum, suggest_lower)
    if not any(Version(version) == minimum for version in versions):
        print(
            f"Minimum Home Assistant version {minimum} not found in the fetched tags.",
            file=sys.stderr,
        )
        return 1

    if not suggest_lower:
        versions = [version for version in versions if Version(version) >= minimum]
    print(f"Checking HA tags: {versions}")
    pypi_versions: dict[str, list[Version]] = {}
    last_working = None
    for ha_version in versions:
        print(f"\nChecking HA version {ha_version}")
        constraints = load_relevant_constraints(get_constraints_url(ha_version), requirements)
        for package in constraints:
            if package not in pypi_versions:
                pypi_versions[package] = get_pypi_versions_for_package(package)
        errors = check_compatibility(requirements, constraints, pypi_versions)

        if errors:
            print(f"Found incompatibilities with HA version {ha_version}:")
            for error in errors:
                print(" -", error)
            if Version(ha_version) >= minimum:
                print(
                    f"Home Assistant {ha_version} is within the supported range; update the requirements or minimum."
                )
                return 1
            if last_working is None:
                raise RuntimeError("Encountered an older release before checking the minimum")
            if Version(last_working) < minimum:
                print(
                    f"Oldest consecutively compatible version found was {last_working}, "
                    f"minimum in hacs.json is {minimum}, consider relaxing ha requirement."
                )
            else:
                print("Oldest consecutively compatible version matches the minimum in hacs.json.")
            return 0
        last_working = ha_version

    if suggest_lower and last_working is not None and Version(last_working) < minimum:
        print(
            f"No incompatibilities found; oldest checked version was {last_working}, "
            "consider relaxing ha requirement."
        )
    else:
        print(f"All checked releases through {minimum} are compatible.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--current-ha-dev", action="store_true")
    parser.add_argument("--minimum-ha-version", action="store_true")
    parser.add_argument(
        "--suggest-lower-minimum",
        action="store_true",
        help="Also search older fetched releases for a potentially lower minimum HA version",
    )
    args = parser.parse_args()

    if args.suggest_lower_minimum:
        args.minimum_ha_version = True
    if not any([args.current_ha_dev, args.minimum_ha_version]):
        print("Defaulting to both checks since none were specified")
        args.current_ha_dev = True
        args.minimum_ha_version = True

    requirements = load_manifest_requirements()

    if args.current_ha_dev:
        print("Checking manifest.json requirements against current dev branch of HA\n")
        constraints = load_relevant_constraints(get_constraints_url(), requirements)
        pypi_versions = get_pypi_versions(list(constraints.keys()))
        errors = check_compatibility(requirements, constraints, pypi_versions)

        if errors:
            print("Found incompatibilities with current HA dev:")
            for e in errors:
                print(" -", e)
            sys.exit(1)
        else:
            print("All requirements are compatible with Home Assistant constraints.\n")

    if args.minimum_ha_version:
        print("Checking manifest.json requirements against the minimum HA version in hacs.json\n")
        sys.exit(
            check_minimum_ha_version(
                requirements, load_minimum_ha_version(), args.suggest_lower_minimum
            )
        )
