"""Tests for the versions and pinned requirements."""

import json
from pathlib import Path
import tomllib

from custom_components.zaptec.const import VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_integration_versions_match() -> None:
    """The release is named from manifest.json, so the other versions must agree."""
    manifest = json.loads((ROOT / "custom_components/zaptec/manifest.json").read_text())
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())

    assert manifest["version"] == pyproject["project"]["version"] == VERSION


def test_manifest_and_pyproject_pin_the_same_versions() -> None:
    """The requirements in manifest.json are mirrored in pyproject.toml."""
    manifest = json.loads((ROOT / "custom_components/zaptec/manifest.json").read_text())
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())

    requirements = set(manifest["requirements"])
    dependencies = set(pyproject["project"]["dependencies"])
    pyzaptec_pins = {dep for dep in dependencies if dep.startswith("pyzaptec==")}

    assert pyzaptec_pins
    assert pyzaptec_pins <= requirements <= dependencies


def test_pyzaptec_is_not_overridden_by_a_remote_source() -> None:
    """A git or url source could be tested instead of the published version."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    source = pyproject.get("tool", {}).get("uv", {}).get("sources", {}).get("pyzaptec", {})

    assert not {"git", "url"} & set(source)
