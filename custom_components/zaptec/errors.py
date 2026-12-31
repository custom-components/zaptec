"""Translated Home Assistant errors for failed Zaptec API calls."""

from __future__ import annotations

from http import HTTPStatus

from homeassistant.exceptions import HomeAssistantError
from pyzaptec import (
    RETRYABLE_HTTP_STATUSES,
    ZCONST,
    AuthenticationError,
    InsufficientRoleError,
    RequestConnectionError,
    RequestError,
    RequestRetryError,
    RequestTimeoutError,
)

from .const import DOMAIN

# From `ErrorCodes` in the API constants
CODE_DEVICE_COMMAND_REJECTED = 528
CODE_OPERATION_FAILED_DUE_TO_CHARGER_STATE = 538

# Details phrases for "Automatic charging" (Zaptec Sense) and "Scheduled charging"
APM_IN_USE = "when using APM"
SCHEDULED_IN_USE = "scheduled power management"


def is_temporary_error(exc: Exception) -> bool:
    """Return whether a failed login or fetch can succeed when tried again later.

    Not for commands and changes: Zaptec also uses HTTP 500 to reject those.
    """
    if isinstance(exc, RequestError):
        return (
            exc.error_code in RETRYABLE_HTTP_STATUSES
            or exc.error_code == HTTPStatus.INTERNAL_SERVER_ERROR
        )
    return isinstance(exc, (RequestTimeoutError, RequestConnectionError, RequestRetryError))


def _http_status(code: int) -> str:
    """Return the status with its name, if it is a standard one."""
    try:
        return f"HTTP {int(code)} {HTTPStatus(code).phrase}"
    except ValueError:
        return f"HTTP {int(code)}"


def _client_reason(exc: Exception) -> str | None:
    """Return the reason for an error that has no Zaptec error code.

    The text of pyzaptec's request and authentication errors is not used, since
    it can contain the URL or a dump of the response.
    """
    if isinstance(exc, (InsufficientRoleError, ValueError)):
        return str(exc) or None
    if isinstance(exc, RequestError):
        return _http_status(exc.error_code)
    if isinstance(exc, AuthenticationError):
        return "authentication failed"
    if isinstance(exc, RequestTimeoutError):
        return "request timed out"
    if isinstance(exc, RequestConnectionError):
        return "connection failed"
    return None


def api_call_error(exc: Exception, action: str) -> HomeAssistantError:
    """Return a translated error explaining why a Zaptec API call failed.

    Zaptec reports the reason for a rejected call as an error code in the body
    of an HTTP 500, sometimes with human-readable Details. `action` describes
    what was attempted, e.g. "Set current limit to 6.0".
    """
    code = exc.zaptec_code if isinstance(exc, RequestError) else None
    details = exc.zaptec_details if isinstance(exc, RequestError) else None
    if not isinstance(details, str):
        details = None  # Details comes straight from the API, so don't trust its type

    placeholders = {"action": action}
    # Checked before the details, since the command may still have been carried out
    if code == CODE_DEVICE_COMMAND_REJECTED:
        key = "api_error_command_rejected"
    elif details and APM_IN_USE in details:
        key = "api_error_apm"
    elif details and SCHEDULED_IN_USE in details:
        key = "api_error_scheduled"
    elif details:
        key = "api_error_details"
        placeholders["details"] = details
    elif code == CODE_OPERATION_FAILED_DUE_TO_CHARGER_STATE:
        key = "api_error_charger_state"
    elif code is not None:
        key = "api_error_code"
        placeholders["reason"] = ZCONST.type_error_code(code)
    elif reason := _client_reason(exc):
        key = "api_error_details"
        placeholders["details"] = reason
    else:
        key = "api_error"

    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )
