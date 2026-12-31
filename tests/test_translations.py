"""Tests for the texts in translations/."""

import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations
import pytest

from custom_components.zaptec.const import DOMAIN

TRANSLATIONS = Path(__file__).parent.parent / "custom_components" / DOMAIN / "translations"


def _keys(texts: dict[str, Any], prefix: str = "") -> set[str]:
    """Return the full keys of all texts."""
    keys: set[str] = set()
    for key, value in texts.items():
        keys |= _keys(value, f"{prefix}{key}.") if isinstance(value, dict) else {prefix + key}
    return keys


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_config_flow_has_texts(hass: HomeAssistant) -> None:
    """The texts that Home Assistant does not supply itself are there."""
    texts = await async_get_translations(hass, "en", "config", {DOMAIN})

    expected = {
        "abort.already_configured",
        "abort.unique_id_mismatch",
        "step.reauth_confirm.title",
        "step.reauth_confirm.data.password",
    }
    assert {f"component.{DOMAIN}.config.{key}" for key in expected} <= texts.keys()


@pytest.mark.parametrize("path", sorted(TRANSLATIONS.glob("*.json")), ids=lambda path: path.stem)
def test_languages_have_no_leftover_texts(path: Path) -> None:
    """A text that is removed from English is removed from the other languages too."""
    english = json.loads((TRANSLATIONS / "en.json").read_text(encoding="utf-8"))
    texts = json.loads(path.read_text(encoding="utf-8"))

    assert _keys(texts) <= _keys(english)
