"""Tests for diagnostics.py."""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import Installation, Zaptec

from custom_components.zaptec.diagnostics import async_get_config_entry_diagnostics
from tests.conftest import setup_integration

INSTALLATION_ID = "11111111-aaaa-4aaa-8aaa-000000000001"
CIRCUIT_ID = "22222222-bbbb-4bbb-8bbb-000000000002"
CHARGER_ID = "33333333-cccc-4ccc-8ccc-000000000003"
SERIAL_NO = "ZAP000042"
INSTALLATION_NAME = "Example Home"
CHARGER_NAME = "Example Charger"
ADDRESS = "Example Street 1"
PIN = "4711"

INSTALLATION = {
    "Id": INSTALLATION_ID,
    "Name": INSTALLATION_NAME,
    "Address": ADDRESS,
    "MaxCurrent": 25.0,
}
CHARGER = {
    "Id": CHARGER_ID,
    "Name": CHARGER_NAME,
    "SerialNo": SERIAL_NO,
    "DeviceType": 4,
}

RESPONSES: dict[str, Any] = {
    "constants": {"Observations": {"Pin": 100}},
    "installation": {"Data": [INSTALLATION], "Pages": 1},
    f"installation/{INSTALLATION_ID}": INSTALLATION,
    f"installation/{INSTALLATION_ID}/hierarchy": {
        "Id": INSTALLATION_ID,
        "Circuits": [{"Id": CIRCUIT_ID, "MaxCurrent": 25.0, "Chargers": [CHARGER]}],
    },
    "chargers": {"Data": [CHARGER], "Pages": 1},
    f"chargers/{CHARGER_ID}": CHARGER,
    f"chargers/{CHARGER_ID}/state": [{"StateId": 100, "ValueAsString": PIN}],
    f"chargerFirmware/installation/{INSTALLATION_ID}": [],
}


@pytest.fixture
async def zaptec(monkeypatch: pytest.MonkeyPatch) -> Zaptec:
    """A real Zaptec client that gets its responses from RESPONSES."""

    async def request(url: str, **_kwargs: Any) -> Any:
        # A copy, as pyzaptec modifies the responses it gets
        return json.loads(json.dumps(RESPONSES[url]))

    client = Zaptec("user", "pass", client=MagicMock(spec=aiohttp.ClientSession))
    monkeypatch.setattr(client, "login", AsyncMock())
    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(Installation, "stream_main", AsyncMock())
    return client


async def test_diagnostics(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, zaptec: Zaptec
) -> None:
    """The diagnostics are complete and contain no sensitive data."""
    await setup_integration(hass, mock_config_entry, zaptec)

    out = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert "failures" not in out
    assert len(out["api"]) == 7  # noqa: PLR2004
    assert {obj["qual_id"] for obj in out["zaptec"]} == {
        zaptec[INSTALLATION_ID].qual_id,
        zaptec[CHARGER_ID].qual_id,
    }
    assert all(out["entities"].values())

    dump = json.dumps(out)
    assert "exception" not in dump
    for secret in (
        INSTALLATION_ID,
        CIRCUIT_ID,
        CHARGER_ID,
        SERIAL_NO,
        INSTALLATION_NAME,
        CHARGER_NAME,
        ADDRESS,
        PIN,
    ):
        assert secret not in dump
