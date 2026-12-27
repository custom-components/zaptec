"""Tests for Home Assistant requirement validation."""

from datetime import UTC, datetime
from email.message import Message
from io import BytesIO
import json
import sys
from unittest.mock import MagicMock, call
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request

from packaging.requirements import Requirement
from packaging.version import Version
import pytest

from scripts import check_requirements

RATE_LIMIT_NOW = datetime(2026, 12, 26, 17, tzinfo=UTC)
RATE_LIMIT_TIMESTAMP = int(RATE_LIMIT_NOW.timestamp())


@pytest.mark.parametrize(
    ("manifest_requirement", "expected"),
    [
        pytest.param("pyzaptec==1", ["pyzaptec==1", "runtime>=2"], id="runtime-only"),
        pytest.param(
            "pyzaptec[feature]==1",
            ["pyzaptec[feature]==1", "runtime>=2", 'optional; extra == "feature"'],
            id="requested-extra",
        ),
    ],
)
def test_load_installed_pyzaptec_requirements(
    monkeypatch: pytest.MonkeyPatch, manifest_requirement: str, expected: list[str]
) -> None:
    """Use installed distribution metadata and honor extras and environment markers."""
    monkeypatch.setattr(
        check_requirements,
        "load_manifest_requirements",
        lambda: [Requirement(manifest_requirement)],
    )
    installed = MagicMock(
        version="1",
        requires=[
            "runtime>=2",
            'optional; extra == "feature"',
            'development; extra == "dev"',
            'unsupported; python_version < "3"',
        ],
    )
    get_distribution = MagicMock(return_value=installed)
    monkeypatch.setattr(check_requirements, "distribution", get_distribution)

    requirements = check_requirements.load_requirements()

    assert requirements == [Requirement(requirement) for requirement in expected]
    get_distribution.assert_called_once_with("pyzaptec")


def test_combined_requirements_use_normalized_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Require one version to satisfy both manifest and library dependencies."""
    monkeypatch.setattr(
        check_requirements,
        "open_url",
        lambda _url: BytesIO(b"example-package>=1,<4\n"),
    )
    requirements = [Requirement("Example_Package<2"), Requirement("example.package>=2")]
    constraints = check_requirements.load_relevant_constraints(
        "https://example.com", requirements
    )

    assert list(constraints) == ["example-package"]
    assert check_requirements.check_compatibility(
        requirements, constraints, {"example-package": [Version("1"), Version("2")]}
    ) == ["example-package cannot be satisfied because <2, >=2 and <4,>=1 are mutually exclusive"]


def test_pyzaptec_dependency_incompatible_with_minimum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject an HA release whose constraint excludes an installed library dependency."""
    monkeypatch.setattr(
        check_requirements,
        "load_manifest_requirements",
        lambda: [Requirement("pyzaptec==1")],
    )
    monkeypatch.setattr(
        check_requirements,
        "distribution",
        lambda _name: MagicMock(version="1", requires=["library>=2"]),
    )
    monkeypatch.setattr(
        check_requirements, "get_ha_tags", lambda _minimum, _suggest_lower: ["2026.9.0"]
    )
    monkeypatch.setattr(
        check_requirements,
        "load_relevant_constraints",
        lambda _url, _reqs: {"library": Requirement("library<2")},
    )
    monkeypatch.setattr(
        check_requirements,
        "get_pypi_versions_for_package",
        lambda _package: [Version("1"), Version("2")],
    )

    assert (
        check_requirements.check_minimum_ha_version(
            check_requirements.load_requirements(), Version("2026.9.0")
        )
        == 1
    )


def test_tags_are_sorted_as_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep stable releases in numerical rather than alphabetical order."""
    pages = [
        [{"name": name} for name in ("2026.9.4", "2026.12.0", "2026.12.0b1", "invalid")],
        [{"name": "2026.10.0"}, {"name": "2030.1.0"}],
        [],
    ]
    open_url = MagicMock(side_effect=[BytesIO(json.dumps(page).encode()) for page in pages])
    monkeypatch.setattr(check_requirements, "open_url", open_url)

    assert check_requirements.get_ha_tags(Version("2026.10.0")) == [
        "2030.1.0",
        "2026.12.0",
        "2026.10.0",
        "2026.9.4",
    ]


@pytest.mark.parametrize(
    ("minimum", "suggest_lower", "expected_pages", "expected_versions"),
    [
        pytest.param("2026.1.0", False, 1, ["2026.1.0"], id="minimum-on-first-page"),
        pytest.param(
            "2023.1.0",
            False,
            4,
            ["2026.1.0", "2025.1.0", "2024.1.0", "2023.1.0"],
            id="minimum-after-three-pages",
        ),
        pytest.param(
            "2025.1.0",
            True,
            4,
            ["2026.1.0", "2025.1.0", "2024.1.0", "2023.1.0"],
            id="optional-older-pages",
        ),
        pytest.param(
            "2023.1.0",
            True,
            5,
            ["2026.1.0", "2025.1.0", "2024.1.0", "2023.1.0"],
            id="optional-at-end",
        ),
        pytest.param(
            "2022.1.0",
            False,
            5,
            ["2026.1.0", "2025.1.0", "2024.1.0", "2023.1.0"],
            id="missing-minimum",
        ),
    ],
)
def test_tag_pagination(
    monkeypatch: pytest.MonkeyPatch,
    minimum: str,
    suggest_lower: bool,
    expected_pages: int,
    expected_versions: list[str],
) -> None:
    """Fetch through the minimum or the end, with extra pages only when requested."""
    pages = [[{"name": name}] for name in ("2026.1.0", "2025.1.0", "2024.1.0", "2023.1.0")]
    pages.append([])
    open_url = MagicMock(side_effect=[BytesIO(json.dumps(page).encode()) for page in pages])
    monkeypatch.setattr(check_requirements, "open_url", open_url)

    assert check_requirements.get_ha_tags(Version(minimum), suggest_lower) == expected_versions
    assert open_url.call_args_list == [
        call(f"{check_requirements.HA_RELEASES_URL}?per_page=100&page={page}")
        for page in range(1, expected_pages + 1)
    ]


@pytest.mark.parametrize(
    ("suggest_lower", "expected_versions"),
    [
        pytest.param(False, ["2026.12.0", "2026.10.0", "2026.9.0"], id="minimum-boundary"),
        pytest.param(
            True, ["2026.12.0", "2026.10.0", "2026.9.0", "2026.8.0"], id="older-optional"
        ),
    ],
)
def test_check_minimum_release_boundary(
    monkeypatch: pytest.MonkeyPatch, suggest_lower: bool, expected_versions: list[str]
) -> None:
    """Check all supported releases and only search older releases on request."""
    get_tags = MagicMock(return_value=["2026.12.0", "2026.10.0", "2026.9.0", "2026.8.0"])
    monkeypatch.setattr(check_requirements, "get_ha_tags", get_tags)
    load_constraints = MagicMock(return_value={})
    monkeypatch.setattr(check_requirements, "load_relevant_constraints", load_constraints)

    assert (
        check_requirements.check_minimum_ha_version([], Version("2026.9.0"), suggest_lower) == 0
    )
    get_tags.assert_called_once_with(Version("2026.9.0"), suggest_lower)
    assert load_constraints.call_args_list == [
        call(check_requirements.get_constraints_url(version), []) for version in expected_versions
    ]


def test_missing_minimum_fails_before_fetching_constraints(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Do not report success when the minimum tag is absent."""
    monkeypatch.setattr(
        check_requirements, "get_ha_tags", lambda _minimum, _suggest_lower: ["2026.12.0"]
    )
    load_constraints = MagicMock()
    monkeypatch.setattr(check_requirements, "load_relevant_constraints", load_constraints)

    assert check_requirements.check_minimum_ha_version([], Version("2026.9.0")) == 1
    assert "2026.9.0 not found" in capsys.readouterr().err
    load_constraints.assert_not_called()


@pytest.mark.parametrize(
    ("suggest_lower", "incompatible_release", "expected_result"),
    [
        pytest.param(False, "2026.10.0", 1, id="incompatible-intermediate"),
        pytest.param(False, "2026.9.0", 1, id="incompatible-minimum"),
        pytest.param(True, "2026.8.0", 0, id="incompatible-older-release"),
    ],
)
def test_incompatible_releases(
    monkeypatch: pytest.MonkeyPatch,
    suggest_lower: bool,
    incompatible_release: str,
    expected_result: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fail for any incompatible supported release, but advise for older ones."""
    monkeypatch.setattr(
        check_requirements,
        "get_ha_tags",
        lambda _minimum, _suggest_lower: ["2026.10.0", "2026.9.0", "2026.8.0"],
    )
    constraints = {
        check_requirements.get_constraints_url(incompatible_release): {
            "example": Requirement("example<1")
        }
    }
    monkeypatch.setattr(
        check_requirements,
        "load_relevant_constraints",
        lambda url, _reqs: constraints.get(url, {}),
    )
    monkeypatch.setattr(
        check_requirements, "get_pypi_versions_for_package", lambda _package: [Version("2")]
    )

    assert (
        check_requirements.check_minimum_ha_version(
            [Requirement("example>=2")], Version("2026.9.0"), suggest_lower
        )
        == expected_result
    )
    assert "consider relaxing" not in capsys.readouterr().out


@pytest.mark.parametrize(
    (
        "continue_on_error",
        "incompatible_releases",
        "expected_checked",
        "expected_result",
        "expected_message",
        "unexpected_message",
    ),
    [
        pytest.param(
            False,
            ["2026.10.0"],
            ["2026.10.0"],
            1,
            "within the supported range",
            "consider relaxing",
            id="default-stops-at-supported",
        ),
        pytest.param(
            True,
            ["2026.10.0", "2026.9.0", "2026.7.0"],
            ["2026.10.0", "2026.9.0", "2026.8.0", "2026.7.0", "2026.6.0"],
            1,
            "within the supported range",
            "consider relaxing",
            id="continue-after-supported-errors",
        ),
        pytest.param(
            False,
            ["2026.7.0"],
            ["2026.10.0", "2026.9.0", "2026.8.0", "2026.7.0"],
            0,
            "Oldest consecutively compatible version found was 2026.8.0",
            "oldest checked version was 2026.6.0",
            id="default-stops-at-older",
        ),
        pytest.param(
            True,
            ["2026.7.0"],
            ["2026.10.0", "2026.9.0", "2026.8.0", "2026.7.0", "2026.6.0"],
            0,
            "Oldest consecutively compatible version found was 2026.8.0",
            "oldest checked version was 2026.6.0",
            id="continue-after-older-error",
        ),
    ],
)
def test_continue_through_releases(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    continue_on_error: bool,
    incompatible_releases: list[str],
    expected_checked: list[str],
    expected_result: int,
    expected_message: str,
    unexpected_message: str,
) -> None:
    """Keep the original compatibility boundary while optionally checking later releases."""
    versions = ["2026.10.0", "2026.9.0", "2026.8.0", "2026.7.0", "2026.6.0"]
    monkeypatch.setattr(check_requirements, "get_ha_tags", lambda _minimum, _lower: versions)
    incompatible_urls = {
        check_requirements.get_constraints_url(version) for version in incompatible_releases
    }
    load_constraints = MagicMock(
        side_effect=lambda url, _reqs: (
            {"example": Requirement("example<1")} if url in incompatible_urls else {}
        )
    )
    monkeypatch.setattr(check_requirements, "load_relevant_constraints", load_constraints)
    monkeypatch.setattr(
        check_requirements, "get_pypi_versions_for_package", lambda _package: [Version("2")]
    )
    requirements = [Requirement("example>=2")]

    assert (
        check_requirements.check_minimum_ha_version(
            requirements,
            Version("2026.9.0"),
            suggest_lower=True,
            continue_on_error=continue_on_error,
        )
        == expected_result
    )
    assert load_constraints.call_args_list == [
        call(check_requirements.get_constraints_url(version), requirements)
        for version in expected_checked
    ]
    output = capsys.readouterr().out
    for version in set(incompatible_releases) & set(expected_checked):
        assert f"Found incompatibilities with HA version {version}" in output
    assert "All checked releases" not in output
    assert expected_message in output
    assert unexpected_message not in output


@pytest.mark.parametrize(
    ("option", "minimum_result", "expected_calls"),
    [
        pytest.param([], 0, [], id="default-stops-after-dev"),
        pytest.param(
            ["-c"],
            0,
            [call([], Version("2026.9.0"), suggest_lower=False, continue_on_error=True)],
            id="short-option",
        ),
        pytest.param(
            ["--continue"],
            1,
            [call([], Version("2026.9.0"), suggest_lower=False, continue_on_error=True)],
            id="long-option",
        ),
    ],
)
def test_continue_after_dev_incompatibility(
    monkeypatch: pytest.MonkeyPatch,
    option: list[str],
    minimum_result: int,
    expected_calls: list[object],
) -> None:
    """The CLI checks releases after dev failures only with the continue option."""
    monkeypatch.setattr(sys, "argv", ["check_requirements.py", *option])
    monkeypatch.setattr(check_requirements, "load_requirements", list)
    monkeypatch.setattr(check_requirements, "load_relevant_constraints", lambda _url, _reqs: {})
    monkeypatch.setattr(check_requirements, "get_pypi_versions", lambda _packages: {})
    monkeypatch.setattr(check_requirements, "check_compatibility", lambda *_args: ["failure"])
    monkeypatch.setattr(
        check_requirements, "load_minimum_ha_version", lambda: Version("2026.9.0")
    )
    check_minimum = MagicMock(return_value=minimum_result)
    monkeypatch.setattr(check_requirements, "check_minimum_ha_version", check_minimum)

    assert check_requirements.main() == 1
    assert check_minimum.call_args_list == expected_calls


def test_suggest_lower_when_all_checked_releases_are_compatible(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Suggest the oldest checked release if no incompatibility is found."""
    monkeypatch.setattr(
        check_requirements,
        "get_ha_tags",
        lambda _minimum, _suggest_lower: ["2026.9.0", "2026.8.0"],
    )
    monkeypatch.setattr(
        check_requirements, "load_relevant_constraints", MagicMock(return_value={})
    )

    assert (
        check_requirements.check_minimum_ha_version([], Version("2026.9.0"), suggest_lower=True)
        == 0
    )
    assert "oldest checked version was 2026.8.0, consider relaxing" in capsys.readouterr().out


def test_suggest_lower_when_older_release_is_incompatible(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Suggest the last consecutive compatible release below the minimum."""
    monkeypatch.setattr(
        check_requirements,
        "get_ha_tags",
        lambda _minimum, _suggest_lower: ["2026.9.0", "2026.8.0", "2026.7.0"],
    )
    constraints = {
        check_requirements.get_constraints_url("2026.7.0"): {"example": Requirement("example<1")}
    }
    monkeypatch.setattr(
        check_requirements,
        "load_relevant_constraints",
        lambda url, _reqs: constraints.get(url, {}),
    )
    monkeypatch.setattr(
        check_requirements, "get_pypi_versions_for_package", lambda _package: [Version("2")]
    )

    assert (
        check_requirements.check_minimum_ha_version(
            [Requirement("example>=2")], Version("2026.9.0"), suggest_lower=True
        )
        == 0
    )
    assert (
        "2026.8.0, minimum in hacs.json is 2026.9.0, consider relaxing" in capsys.readouterr().out
    )


def test_versions_are_fetched_for_new_constraints(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cache package versions separately as constraints change between releases."""
    monkeypatch.setattr(
        check_requirements,
        "get_ha_tags",
        lambda _minimum, _suggest_lower: ["2026.10.0", "2026.9.0"],
    )
    monkeypatch.setattr(
        check_requirements,
        "load_relevant_constraints",
        MagicMock(
            side_effect=[
                {"first": Requirement("first>=1")},
                {"first": Requirement("first>=1"), "second": Requirement("second>=1")},
            ]
        ),
    )
    get_versions = MagicMock(return_value=[Version("1")])
    monkeypatch.setattr(check_requirements, "get_pypi_versions_for_package", get_versions)

    assert (
        check_requirements.check_minimum_ha_version(
            [Requirement("first>=1"), Requirement("second>=1")], Version("2026.9.0")
        )
        == 0
    )
    assert get_versions.call_args_list == [call("first"), call("second")]


def http_error(
    status: int,
    retry_after: str | None = None,
    remaining: str | None = None,
    reset: str | None = None,
) -> HTTPError:
    """Create an HTTP error with optional retry instructions."""
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    if remaining is not None:
        headers["X-RateLimit-Remaining"] = remaining
    if reset is not None:
        headers["X-RateLimit-Reset"] = reset
    return HTTPError("https://example.com", status, "error", headers, None)


def test_github_api_uses_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Authenticate API requests when a token is provided."""
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    response = BytesIO(b"ok")
    urlopen = MagicMock(return_value=response)
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)

    assert check_requirements.open_url(check_requirements.HA_RELEASES_URL) is response
    request = urlopen.call_args.args[0]
    assert isinstance(request, Request)
    assert request.get_header("Authorization") == "Bearer test-token"


def test_github_api_works_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep anonymous access available when no token is configured."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    response = BytesIO(b"ok")
    urlopen = MagicMock(return_value=response)
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)

    assert check_requirements.open_url(check_requirements.HA_RELEASES_URL) is response
    urlopen.assert_called_once_with(check_requirements.HA_RELEASES_URL)


def test_github_api_retry_keeps_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retried GitHub requests remain authenticated."""
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    response = BytesIO(b"ok")
    urlopen = MagicMock(side_effect=[http_error(429), response])
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(check_requirements.time, "sleep", MagicMock())

    assert check_requirements.open_url(check_requirements.HA_RELEASES_URL) is response
    assert urlopen.call_args_list == [call(urlopen.call_args.args[0])] * 2
    for request_call in urlopen.call_args_list:
        assert request_call.args[0].get_header("Authorization") == "Bearer test-token"


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https://raw.githubusercontent.com/home-assistant/core/dev/file", id="raw"),
        pytest.param("https://pypi.org/pypi/example/json", id="pypi"),
        pytest.param("https://api.github.com.example.com/path", id="lookalike-host"),
        pytest.param("http://api.github.com/path", id="insecure-scheme"),
    ],
)
def test_github_token_not_sent_to_other_hosts(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """Keep the token off unrelated and insecure requests."""
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    response = BytesIO(b"ok")
    urlopen = MagicMock(return_value=response)
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)

    assert check_requirements.open_url(url) is response
    urlopen.assert_called_once_with(url)


def test_github_token_is_not_forwarded_on_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not forward authorization on redirects, even to a different host."""
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    urlopen = MagicMock(return_value=BytesIO(b"ok"))
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)
    check_requirements.open_url("https://api.github.com/repos/home-assistant/core/tags")
    request = urlopen.call_args.args[0]

    redirected = HTTPRedirectHandler().redirect_request(
        request, None, 302, "redirect", Message(), "https://example.com/"
    )

    assert redirected is not None
    assert redirected.get_header("Authorization") is None


@pytest.mark.parametrize(
    ("retry_after", "expected_delay"),
    [
        pytest.param(None, 1, id="exponential-backoff"),
        pytest.param("0", 1, id="retry-after-zero"),
        pytest.param("3", 3, id="retry-after-seconds"),
        pytest.param(" \t3 \t", 3, id="retry-after-seconds-whitespace"),
        pytest.param("invalid", 1, id="invalid-header"),
        pytest.param("²", 1, id="retry-after-superscript-digit"),
        pytest.param("٣", 1, id="retry-after-non-ascii-decimal"),
        pytest.param("9" * 5000, 1, id="retry-after-oversized-integer"),
        pytest.param("Sat, 26 Dec 2026 17:00:05 GMT", 5, id="retry-after-date"),
        pytest.param("Sat, 26 Dec 2026 16:59:55 GMT", 1, id="retry-after-past-date"),
        pytest.param(" \tSat, 26 Dec 2026 17:00:05 GMT \t", 5, id="retry-after-date-whitespace"),
    ],
)
@pytest.mark.parametrize("status", [429, 503])
def test_rate_limit_retries(
    monkeypatch: pytest.MonkeyPatch, status: int, retry_after: str | None, expected_delay: int
) -> None:
    """Retry rate limits and unavailable services using the indicated delay or backoff."""
    response = BytesIO(b"ok")
    error = http_error(status, retry_after)
    close = MagicMock()
    monkeypatch.setattr(error, "close", close)
    urlopen = MagicMock(side_effect=[error, response])
    sleep = MagicMock()
    clock = MagicMock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 26, 17, tzinfo=UTC)
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(check_requirements.time, "sleep", sleep)
    monkeypatch.setattr(check_requirements, "datetime", clock)

    assert check_requirements.open_url("https://example.com") is response
    assert urlopen.call_args_list == [call("https://example.com"), call("https://example.com")]
    close.assert_called_once_with()
    sleep.assert_called_once_with(expected_delay)


@pytest.mark.parametrize(
    ("retry_after", "remaining", "reset", "expected_delay"),
    [
        pytest.param("3", None, None, 3, id="forbidden-retry-after"),
        pytest.param("", None, None, 1, id="forbidden-empty-retry-after"),
        pytest.param(None, "0", str(RATE_LIMIT_TIMESTAMP + 5), 5, id="forbidden-primary-limit"),
        pytest.param(None, "0", str(RATE_LIMIT_TIMESTAMP + 60), 60, id="reset-at-delay-cap"),
        pytest.param(
            "3", "0", str(RATE_LIMIT_TIMESTAMP + 5), 5, id="reset-later-than-retry-after"
        ),
        pytest.param(
            "8", "0", str(RATE_LIMIT_TIMESTAMP + 5), 8, id="retry-after-later-than-reset"
        ),
        pytest.param(None, "0", str(RATE_LIMIT_TIMESTAMP - 5), 1, id="reset-already-passed"),
    ],
)
@pytest.mark.parametrize("status", [403, 429])
def test_rate_limit_retries_with_headers(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    retry_after: str | None,
    remaining: str | None,
    reset: str | None,
    expected_delay: int,
) -> None:
    """Respect the later server delay for marked rate-limit responses."""
    error = http_error(status, retry_after, remaining, reset)
    response = BytesIO(b"ok")
    urlopen = MagicMock(side_effect=[error, response])
    sleep = MagicMock()
    clock = MagicMock(wraps=datetime)
    clock.now.return_value = RATE_LIMIT_NOW
    close = MagicMock()
    monkeypatch.setattr(error, "close", close)
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(check_requirements.time, "sleep", sleep)
    monkeypatch.setattr(check_requirements, "datetime", clock)

    assert check_requirements.open_url("https://example.com") is response
    assert urlopen.call_args_list == [call("https://example.com"), call("https://example.com")]
    close.assert_called_once_with()
    sleep.assert_called_once_with(expected_delay)


@pytest.mark.parametrize(
    ("remaining", "reset"),
    [
        pytest.param(None, None, id="permission-denied"),
        pytest.param("1", None, id="remaining-positive"),
        pytest.param("0", None, id="missing-reset"),
        pytest.param("0", "invalid", id="invalid-reset"),
        pytest.param("0", "9" * 5000, id="oversized-reset"),
        pytest.param("0", str(RATE_LIMIT_TIMESTAMP + 61), id="reset-exceeds-limit"),
    ],
)
def test_forbidden_responses_not_retried_without_safe_delay(
    monkeypatch: pytest.MonkeyPatch, remaining: str | None, reset: str | None
) -> None:
    """Propagate permissions errors and reset times we cannot safely wait for."""
    error = http_error(403, remaining=remaining, reset=reset)
    urlopen = MagicMock(side_effect=error)
    sleep = MagicMock()
    clock = MagicMock(wraps=datetime)
    clock.now.return_value = RATE_LIMIT_NOW
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(check_requirements.time, "sleep", sleep)
    monkeypatch.setattr(check_requirements, "datetime", clock)

    with pytest.raises(HTTPError) as exc_info:
        check_requirements.open_url("https://example.com")

    assert exc_info.value is error
    urlopen.assert_called_once_with("https://example.com")
    sleep.assert_not_called()


@pytest.mark.parametrize(
    ("errors", "expected_sleeps"),
    [
        pytest.param([http_error(500)], [], id="other-http-error"),
        pytest.param([http_error(429, "61")], [], id="retry-after-exceeds-limit"),
        pytest.param([http_error(503, "61")], [], id="service-retry-after-exceeds-limit"),
        pytest.param([http_error(429) for _ in range(4)], [1, 2, 4], id="retry-exhausted"),
        pytest.param(
            [http_error(503) for _ in range(4)], [1, 2, 4], id="service-retry-exhausted"
        ),
        pytest.param(
            [http_error(403, "1") for _ in range(4)], [1, 2, 4], id="forbidden-retry-exhausted"
        ),
        pytest.param(
            [http_error(503, "0") for _ in range(4)], [1, 2, 4], id="service-zero-retry-exhausted"
        ),
    ],
)
def test_request_failures_are_not_hidden(
    monkeypatch: pytest.MonkeyPatch, errors: list[HTTPError], expected_sleeps: list[int]
) -> None:
    """Propagate HTTP failures without exceeding retry or delay limits."""
    urlopen = MagicMock(side_effect=errors)
    sleep = MagicMock()
    monkeypatch.setattr(check_requirements.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(check_requirements.time, "sleep", sleep)

    with pytest.raises(HTTPError) as exc_info:
        check_requirements.open_url("https://example.com")

    assert exc_info.value is errors[-1]
    assert sleep.call_args_list == [call(delay) for delay in expected_sleeps]
    assert urlopen.call_count == len(errors)
