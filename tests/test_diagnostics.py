"""Tests for diagnostics.py."""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import Installation, RequestError, Zaptec

from custom_components.zaptec.const import DOMAIN
from custom_components.zaptec.diagnostics import (
    async_get_config_entry_diagnostics,
    async_get_device_diagnostics,
)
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


SECRETS = (
    INSTALLATION_ID,
    CIRCUIT_ID,
    CHARGER_ID,
    SERIAL_NO,
    INSTALLATION_NAME,
    CHARGER_NAME,
    ADDRESS,
    PIN,
)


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
    for secret in SECRETS:
        assert secret not in dump


async def test_device_diagnostics(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    zaptec: Zaptec,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The diagnostics of a device are those of the whole entry."""
    await setup_integration(hass, mock_config_entry, zaptec)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, CHARGER_ID), mock_config_entry.entry_id
    )
    assert device is not None

    out = await async_get_device_diagnostics(hass, mock_config_entry, device)

    assert out == await async_get_config_entry_diagnostics(hass, mock_config_entry)


@pytest.mark.parametrize(
    ("url", "expected_results"),
    [
        # Without the installations, their details and hierarchy are not requested
        pytest.param("installation", 4, id="installations"),
        pytest.param(f"installation/{INSTALLATION_ID}", 7, id="installation"),
        # The circuit comes from the hierarchy
        pytest.param(f"installation/{INSTALLATION_ID}/hierarchy", 6, id="hierarchy"),
        # The charger is still found through the hierarchy
        pytest.param("chargers", 7, id="chargers"),
        pytest.param(f"chargers/{CHARGER_ID}", 7, id="charger"),
        pytest.param(f"chargers/{CHARGER_ID}/state", 7, id="state"),
    ],
)
async def test_diagnostics_with_a_failing_request(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    zaptec: Zaptec,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    expected_results: int,
) -> None:
    """A failing request is reported without secrets, and the rest is still there."""
    await setup_integration(hass, mock_config_entry, zaptec)
    working_request = zaptec.request

    async def request(requested: str, **kwargs: Any) -> Any:
        if requested == url:
            raise RequestError(f"GET {url} failed", 500)
        return await working_request(requested, **kwargs)

    monkeypatch.setattr(zaptec, "request", request)

    out = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert "failures" not in out
    assert len(out["api"]) == expected_results
    errors = [data for data in out["api"].values() if "exception" in data]
    assert [error["exception"] for error in errors] == ["RequestError"]
    assert len(out["zaptec"]) == 2  # noqa: PLR2004
    assert all(out["entities"].values())
    dump = json.dumps(out)
    for secret in SECRETS:
        assert secret not in dump


async def test_diagnostics_reports_an_unexpected_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    zaptec: Zaptec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response that is not JSON data is reported as such."""
    await setup_integration(hass, mock_config_entry, zaptec)
    monkeypatch.setattr(zaptec, "request", AsyncMock(return_value=b"maintenance"))

    out = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert set(out["api"]) == {"installation", "chargers"}
    assert all("got type bytes" in data["type error"] for data in out["api"].values())


async def test_diagnostics_are_empty_after_an_unexpected_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    zaptec: Zaptec,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unexpected error is logged, and the diagnostics are empty."""
    await setup_integration(hass, mock_config_entry, zaptec)
    device = dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)[0]

    with patch("custom_components.zaptec.diagnostics.Redactor", side_effect=ValueError("bug")):
        assert await async_get_config_entry_diagnostics(hass, mock_config_entry) == {}
        assert await async_get_device_diagnostics(hass, mock_config_entry, device) == {}

    assert caplog.text.count("ValueError: bug") == 2  # noqa: PLR2004
