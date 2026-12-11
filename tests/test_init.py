"""Tests for custom_components.zaptec.__init__."""

from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
import pytest

from custom_components.zaptec import _config_entry_error, async_setup_entry
from custom_components.zaptec.zaptec.exceptions import (
    AuthenticationError,
    RequestConnectionError,
    RequestError,
    RequestRetryError,
    RequestTimeoutError,
)


@pytest.mark.parametrize(
    ("err", "expected"),
    [
        pytest.param(AuthenticationError("bad"), ConfigEntryAuthFailed, id="auth-error"),
        pytest.param(RequestTimeoutError("slow"), ConfigEntryNotReady, id="timeout"),
        pytest.param(RequestConnectionError("down"), ConfigEntryNotReady, id="connection"),
        pytest.param(RequestRetryError("exhausted"), ConfigEntryNotReady, id="retries-exhausted"),
        pytest.param(
            RequestError("internal", HTTPStatus.INTERNAL_SERVER_ERROR),
            ConfigEntryNotReady,
            id="http-500",
        ),
        pytest.param(
            RequestError("unavailable", HTTPStatus.SERVICE_UNAVAILABLE),
            ConfigEntryNotReady,
            id="http-503",
        ),
        pytest.param(
            RequestError("too many", HTTPStatus.TOO_MANY_REQUESTS),
            ConfigEntryNotReady,
            id="http-429",
        ),
        pytest.param(
            RequestError("forbidden", HTTPStatus.FORBIDDEN),
            ConfigEntryError,
            id="http-403",
        ),
        pytest.param(
            RequestError("not found", HTTPStatus.NOT_FOUND),
            ConfigEntryError,
            id="http-404",
        ),
    ],
)
def test_config_entry_error_mapping(err: Exception, expected: type[Exception]) -> None:
    """Setup API errors map to the right Home Assistant config-entry error."""
    assert isinstance(_config_entry_error(err), expected)


@pytest.mark.parametrize(
    ("err", "expected"),
    [
        pytest.param(RequestTimeoutError("slow"), ConfigEntryNotReady, id="timeout"),
        pytest.param(RequestConnectionError("down"), ConfigEntryNotReady, id="connection"),
        pytest.param(
            RequestRetryError("500 retries"), ConfigEntryNotReady, id="retries-exhausted"
        ),
        pytest.param(
            RequestError("unavailable", HTTPStatus.SERVICE_UNAVAILABLE),
            ConfigEntryNotReady,
            id="http-503",
        ),
        pytest.param(AuthenticationError("expired"), ConfigEntryAuthFailed, id="auth-error"),
        pytest.param(
            RequestError("forbidden", HTTPStatus.FORBIDDEN),
            ConfigEntryError,
            id="http-403",
        ),
    ],
)
@pytest.mark.asyncio
async def test_first_time_setup_maps_api_errors(
    err: Exception, expected: type[Exception]
) -> None:
    """Transient Zaptec API errors during first_time_setup raise ConfigEntryNotReady."""
    entry = SimpleNamespace(
        entry_id="test-entry",
        data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"},
    )
    fake_zaptec = MagicMock()
    fake_zaptec.login = AsyncMock()

    with (
        patch("custom_components.zaptec.remove_deprecated_entities"),
        patch("custom_components.zaptec.async_get_clientsession", return_value=MagicMock()),
        patch("custom_components.zaptec.Zaptec", return_value=fake_zaptec),
        patch(
            "custom_components.zaptec.ZaptecManager.first_time_setup",
            new=AsyncMock(side_effect=err),
        ),
        pytest.raises(expected),
    ):
        await async_setup_entry(MagicMock(), entry)  # type: ignore[arg-type]
