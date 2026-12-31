"""Zaptec testing configuration file."""

from collections.abc import Callable, Iterable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import Charger, Installation, Zaptec
from pyzaptec.utils import to_under

from custom_components.zaptec.const import DOMAIN
from custom_components.zaptec.manager import ZaptecManager


def _backed_get(data: dict[str, Any]) -> Callable[..., Any]:
    """Return a `.get()` backed by `data`, with `ZaptecBase`'s key normalization."""

    def _get(key: str, default: Any = None) -> Any:
        return {to_under(k): v for k, v in data.items()}.get(to_under(key), default)

    return _get


def reseed(obj: MagicMock, data: dict[str, Any]) -> None:
    """Replace the data behind a double built by `make_charger`/`make_installation`."""
    obj.get.side_effect = _backed_get(data)


INSTALLATION_DATA = {"Id": "inst-mock-1", "Name": "Mock Home"}

CHARGER_DATA = {
    "Id": "chg-mock-1",
    "Name": "Mock Charger",
    "DeviceId": "ZAP000001",
    "OperatingMode": "Connected_Requesting",
    "ChargerOperationMode": "Connected_Requesting",
}


def make_charger(
    data: dict[str, Any], *, installation: MagicMock | None = None, charging: bool = False
) -> MagicMock:
    """Build a spec'd Charger double backed by `data`."""
    charger = MagicMock(spec=Charger)
    charger.get.side_effect = _backed_get(data)
    charger.id = charger.get("Id")
    charger.name = charger.get("Name", "Mock Charger")
    charger.model = "Zaptec Charger"
    charger.qual_id = f"Charger[{charger.id[-6:]}]"
    charger.is_charging.return_value = charging
    charger.installation = installation
    charger.command = AsyncMock()
    charger.authorize_charge = AsyncMock()
    return charger


def make_installation(data: dict[str, Any], *, chargers: Iterable[MagicMock] = ()) -> MagicMock:
    """Build a spec'd Installation double backed by `data`."""
    install = MagicMock(spec=Installation)
    install.get.side_effect = _backed_get(data)
    install.id = install.get("Id")
    install.name = install.get("Name", "Mock Installation")
    install.model = "Zaptec Installation"
    install.qual_id = f"Installation[{install.id[-6:]}]"
    install.chargers = list(chargers)
    install.stream_main = AsyncMock(return_value=None)
    install.stream_close = AsyncMock(return_value=None)
    install.set_limit_current = AsyncMock()
    # Installation is a Mapping, so `spec` alone gives the double a __len__ of 0 and
    # makes it falsy, unlike any real populated installation.
    install.__len__.return_value = len(data)
    return install


@pytest.fixture
def mock_zaptec() -> MagicMock:
    """A spec'd Zaptec client seeded with one installation and one charger."""
    installation = make_installation(INSTALLATION_DATA)
    charger = make_charger(CHARGER_DATA, installation=installation, charging=False)
    installation.chargers = [charger]

    objects = {installation.id: installation, charger.id: charger}

    zaptec = MagicMock(spec=Zaptec)
    zaptec.__getitem__.side_effect = objects.__getitem__
    zaptec.__iter__.side_effect = lambda: iter(objects)
    zaptec.__contains__.side_effect = objects.__contains__
    zaptec.__len__.side_effect = lambda: len(objects)
    zaptec.get.side_effect = objects.get
    zaptec.objects.return_value = list(objects.values())
    zaptec.installations = [installation]
    zaptec.chargers = [charger]
    zaptec.login = AsyncMock(return_value=None)
    zaptec.build = AsyncMock(return_value=None)
    zaptec.poll = AsyncMock(return_value=None)
    zaptec.show_all_updates = False
    zaptec.redact = MagicMock()
    # The startup debug dump appends this to a string
    zaptec.redact.dumps.return_value = ""
    return zaptec


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """A MockConfigEntry for the zaptec domain."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Mock Zaptec",
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        entry_id="mock_entry_1",
        unique_id="user",
    )


async def setup_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> ZaptecManager:
    """Set the integration up through the real async_setup, with a mocked client."""
    mock_config_entry.add_to_hass(hass)
    with patch("custom_components.zaptec.Zaptec", return_value=mock_zaptec):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    return mock_config_entry.runtime_data
