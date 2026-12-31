"""Tests for the Zaptec configuration flow."""

from collections.abc import Iterator
from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import (
    AuthenticationError,
    RequestConnectionError,
    RequestDataError,
    RequestError,
    RequestRetryError,
    RequestTimeoutError,
)

from custom_components.zaptec.const import CONF_CHARGERS, CONF_MANUAL_SELECT, CONF_PREFIX, DOMAIN

USERNAME = "User@Example.com"
CREDENTIALS = {CONF_USERNAME: USERNAME, CONF_PASSWORD: "pass"}

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "flow_zaptec")


@pytest.fixture
def flow_zaptec(mock_zaptec: MagicMock) -> Iterator[MagicMock]:
    """Let the config flow use the mocked client."""
    with patch("custom_components.zaptec.config_flow.Zaptec", return_value=mock_zaptec) as mock:
        yield mock


@pytest.fixture(autouse=True)
def setup_entry() -> Iterator[AsyncMock]:
    """Skip the setup of the entries that the flows create or reload."""
    with patch("custom_components.zaptec.async_setup_entry", return_value=True) as mock:
        yield mock


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """An existing entry for the account. One of its chargers has been removed from Zaptec."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USERNAME.lower(),
        data=CREDENTIALS
        | {
            CONF_PREFIX: "Home",
            CONF_MANUAL_SELECT: True,
            CONF_CHARGERS: ["chg-mock-1", "chg-removed-1"],
        },
    )
    entry.add_to_hass(hass)
    return entry


async def _start_user_flow(hass: HomeAssistant, user_input: dict[str, Any]) -> ConfigFlowResult:
    """Start a flow as the user and submit the first form."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


def _suggested_values(result: ConfigFlowResult) -> dict[str, Any]:
    """Return the values that a form is prefilled with."""
    return {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }


async def test_user_flow_creates_an_entry(
    hass: HomeAssistant,
    mock_zaptec: MagicMock,
    flow_zaptec: MagicMock,
    setup_entry: AsyncMock,
) -> None:
    """Valid credentials create an entry, without fetching the chargers."""
    result = await _start_user_flow(hass, CREDENTIALS)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Zaptec"
    assert result["data"] == CREDENTIALS
    assert result["result"].unique_id == USERNAME.lower()
    assert flow_zaptec.call_args.kwargs["username"] == USERNAME
    assert flow_zaptec.call_args.kwargs["password"] == CREDENTIALS[CONF_PASSWORD]
    mock_zaptec.build.assert_not_awaited()
    setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(RequestConnectionError("down"), "cannot_connect", id="connection"),
        pytest.param(RequestTimeoutError("slow"), "cannot_connect", id="timeout"),
        pytest.param(AuthenticationError("bad credentials"), "invalid_auth", id="authentication"),
        pytest.param(
            RequestError("unavailable", HTTPStatus.SERVICE_UNAVAILABLE),
            "cannot_connect",
            id="http-503",
        ),
        pytest.param(RequestError("forbidden", HTTPStatus.FORBIDDEN), "unknown", id="http-403"),
        pytest.param(ValueError("bug"), "unknown", id="unexpected"),
    ],
)
async def test_user_flow_recovers_from_login_errors(
    hass: HomeAssistant,
    mock_zaptec: MagicMock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    expected: str,
) -> None:
    """A failed login shows the reason, and the user can try again."""
    mock_zaptec.login.side_effect = error
    result = await _start_user_flow(hass, CREDENTIALS)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": expected}
    assert _suggested_values(result) == CREDENTIALS
    # Only unknown errors need a traceback to find the cause
    assert ("Traceback" in caplog.text) is (expected == "unknown")

    mock_zaptec.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("entry")
async def test_user_flow_rejects_an_account_that_is_already_set_up(hass: HomeAssistant) -> None:
    """The same account can't be added twice, also when written in another case."""
    result = await _start_user_flow(hass, CREDENTIALS | {CONF_USERNAME: USERNAME.upper()})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_user_flow_with_charger_selection(
    hass: HomeAssistant, mock_zaptec: MagicMock
) -> None:
    """The user can select chargers, and has to select at least one."""
    charger = mock_zaptec.chargers[0]
    charger.get.side_effect = {"DeviceId": "ZAP000001", "CircuitName": "Garage"}.get
    result = await _start_user_flow(hass, CREDENTIALS | {CONF_MANUAL_SELECT: True})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "chargers"
    assert result["errors"] == {}
    assert result["data_schema"].schema[CONF_CHARGERS].options == {
        charger.id: "Mock Charger (ZAP000001) in Garage circuit of Mock Home installation"
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CHARGERS: []}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_chargers_selected"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CHARGERS: [charger.id]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == CREDENTIALS | {
        CONF_MANUAL_SELECT: True,
        CONF_CHARGERS: [charger.id],
    }
    mock_zaptec.build.assert_awaited_once()


async def test_charger_without_details_is_listed(
    hass: HomeAssistant, mock_zaptec: MagicMock
) -> None:
    """A charger is listed by its name when the other details are missing."""
    charger = mock_zaptec.chargers[0]
    charger.get.side_effect = {}.get
    charger.installation = None

    result = await _start_user_flow(hass, CREDENTIALS | {CONF_MANUAL_SELECT: True})

    assert result["data_schema"].schema[CONF_CHARGERS].options == {charger.id: "Mock Charger (-)"}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(RequestConnectionError("down"), "cannot_connect", id="connection"),
        pytest.param(RequestTimeoutError("slow"), "cannot_connect", id="timeout"),
        pytest.param(RequestDataError("invalid"), "cannot_connect", id="data"),
        pytest.param(RequestRetryError("500 retries exhausted"), "cannot_connect", id="retries"),
        pytest.param(AuthenticationError("bad credentials"), "invalid_auth", id="authentication"),
        pytest.param(
            RequestError("unavailable", HTTPStatus.SERVICE_UNAVAILABLE),
            "cannot_connect",
            id="http-503",
        ),
        pytest.param(RequestError("forbidden", HTTPStatus.FORBIDDEN), "unknown", id="http-403"),
        pytest.param(ValueError("bug"), "unknown", id="unexpected"),
    ],
)
async def test_user_flow_recovers_from_errors_fetching_the_chargers(
    hass: HomeAssistant,
    mock_zaptec: MagicMock,
    flow_zaptec: MagicMock,
    error: Exception,
    expected: str,
) -> None:
    """When the chargers can't be fetched, the first form shows why and allows a retry."""
    user_input = CREDENTIALS | {CONF_MANUAL_SELECT: True}
    mock_zaptec.build.side_effect = error
    result = await _start_user_flow(hass, user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": expected}
    assert _suggested_values(result) == user_input

    mock_zaptec.build.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "chargers"
    assert result["errors"] == {}
    assert list(result["data_schema"].schema[CONF_CHARGERS].options) == ["chg-mock-1"]
    # The client of the failed attempt can be partly built, so it is not reused
    assert flow_zaptec.call_count == 2  # noqa: PLR2004


async def test_reconfigure_recovers_from_errors_fetching_the_chargers(
    hass: HomeAssistant, mock_zaptec: MagicMock, entry: MockConfigEntry
) -> None:
    """Reconfiguring can be retried too, without losing the changes."""
    # The form leaves out the prefix when it is cleared
    user_input = CREDENTIALS | {CONF_PASSWORD: "new", CONF_MANUAL_SELECT: True}
    result = await entry.start_reconfigure_flow(hass)
    mock_zaptec.build.side_effect = RequestTimeoutError("slow")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}
    assert _suggested_values(result) == user_input

    mock_zaptec.build.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    assert result["step_id"] == "chargers"
    assert result["errors"] == {}
    assert _suggested_values(result) == {CONF_CHARGERS: ["chg-mock-1"]}


async def test_reconfigure_updates_the_entry(
    hass: HomeAssistant, entry: MockConfigEntry, setup_entry: AsyncMock
) -> None:
    """Reconfiguring suggests the current values, and updates and reloads the entry.

    Removed chargers aren't suggested, since the form can't be submitted with them.
    """
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    current = CREDENTIALS | {CONF_PREFIX: "Home", CONF_MANUAL_SELECT: True}
    assert _suggested_values(result) == current

    changes = current | {CONF_PASSWORD: "new", CONF_PREFIX: "Garage"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], changes)
    assert result["step_id"] == "chargers"
    assert _suggested_values(result) == {CONF_CHARGERS: ["chg-mock-1"]}

    selection = _suggested_values(result)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], selection)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == changes | selection
    setup_entry.assert_awaited_once()


async def test_reconfigure_clears_the_optional_settings(
    hass: HomeAssistant, entry: MockConfigEntry, setup_entry: AsyncMock
) -> None:
    """Optional settings that are cleared in the form are removed from the entry."""
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == CREDENTIALS
    setup_entry.assert_awaited_once()


async def test_reconfigure_rejects_another_account(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """An entry can't be switched to another account."""
    before = dict(entry.data)
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS | {CONF_USERNAME: "other@example.com"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data == before


async def test_reauth_updates_the_password(
    hass: HomeAssistant,
    mock_zaptec: MagicMock,
    flow_zaptec: MagicMock,
    entry: MockConfigEntry,
    setup_entry: AsyncMock,
) -> None:
    """Reauthentication asks for a password until it works, then reloads the entry."""
    before = dict(entry.data)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    mock_zaptec.login.side_effect = AuthenticationError("bad credentials")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data == before

    mock_zaptec.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == before | {CONF_PASSWORD: "new"}
    setup_entry.assert_awaited_once()
    assert flow_zaptec.call_args.kwargs["username"] == USERNAME
