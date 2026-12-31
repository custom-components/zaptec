# Development of the Zaptec HA integration

This document intends to contain various documentation and tips & tricks for
developing the integration.

## Q: Where did `custom_components/zaptec/zaptec/api.py` go?

> [!IMPORTANT]
> **BREAKING CHANGES**.
>
> The API access code, including `api.py`, has moved to `src/pyzaptec/` in
> [pyzaptec](https://github.com/ha-zaptec-community/pyzaptec), a separately
> released package. Import its public API from `pyzaptec`, not `.zaptec`.
> See [project structure](#project-structure).
>
> Without a local checkout, setup installs a published version. To develop both
> repositories, see [setting up VS Code](#setting-up-vs-code).
> The repositories have separate tests; see [running tests](#running-tests).
>
> This separation follows
> [Home Assistant's API library guidelines](https://contributors.home-assistant.io/core/integrations/api-library/).

## Project structure

The project is divided into two repositories:

- [pyzaptec](https://github.com/ha-zaptec-community/pyzaptec) - The Python
  library for communicating with the Zaptec cloud services. It has no Home
  Assistant specific code and is released independently.

- `custom_components/zaptec/*.py` - The Home Assistant integration. It uses
  the public interface exported by `pyzaptec`.

The integration's pyzaptec requirement is specified in
`custom_components/zaptec/manifest.json` and mirrored in `pyproject.toml` for
development. Update both when changing the supported package versions.

## Guidelines

This is a collection of guidelines that should be considered when working with:

- Use ruff format to autoformat the sources. This is what HA is using and it's
  best if this integration is doing the same.

- When adding a new entity, check that it's a "state" variable. The state vars
  are polled much more frequently than any of the others. Some vars exist in
  either under slightly different names and then the state variant should be
  preferred.

- Use the HA quality scale guidelines:
  https://developers.home-assistant.io/docs/core/integration-quality-scale/rules

## Documentation

- Update `CHANGELOG.md` and fill in a short entry of the change under
  "next version".

- If the feature touches the user, update the main user development manual in
  `README.md`.

## Linting and formatting

The codebase in this project should be aligned with the formatting and linting
rules of Home Assistant. `ruff` is being used as the choice of linter.

The ruff settings are not precisely the same as HA because HA has a very
extensive rule list. When encountering linting errors in this project, it might
be that the rule is too strict. If HA has added an exception for the rule, we
should be inclined to follow suit.

- https://github.com/home-assistant/core/blob/dev/pyproject.toml#L652

## Logging

The Zaptec integration has a number of internal ways to increase debug logging
for developers.

* `const.REDACT_LOGS` - Enables or disables the redaction of sensitive data
  from `api.py`.

* `const.REDACT_DUMP_ON_STARTUP` - Enables or disables the printing of the
  redaction database on HA initialization.

For API logging flags, see the
[pyzaptec development guide](https://github.com/ha-zaptec-community/pyzaptec/blob/main/DEVELOPMENT.md#logging).

# Setup development environment

This section goes through the steps of setting up the development environment
using VSCode and Dev containers.

## Prerequisites

- Git. For Windows: https://gitforwindows.org/index.html

- VS Code. https://code.visualstudio.com/

- Install "Dev Containers" extension into VS Code,
  https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers

- Windows: WSL2 https://learn.microsoft.com/en-us/windows/wsl/install

- GitHub account (if you are going to make contributions), https://github.com

- If on Windows with WSL2, install a Linux of choice. Open a command prompt
  and enter

        wsl --install -d Ubuntu  # Or the distro you prefer

## GitHub fork

If you are going to make contributions to Zaptec, you need to fork a copy
of the Zaptec repo.

1. Log in or create a GitHub user

2. Navigate to https://github.com/custom-components/zaptec

3. Fork the repo, by pressing the "Fork" button

4. Press the green "<> Code" button and copy the URL.

You now have your own copy, a fork, of the repo. This is going to be the basis
for developing from. You can use either HTTPS or SSH URL of your choice. Please
see the documentation for git on how to set that up.

You can fork [pyzaptec](https://github.com/ha-zaptec-community/pyzaptec) in
the same way if you want to contribute to the library.

## Setting up VS Code

The recommended setup is to use the supplied dev container.

Containerization can cause performance issues on some platforms (macos), in
which case it might be useful to run development in your [local environment](#option-2-local-environment),
while running testing in the dev container.

### Option 1: Dev container

1. Check out Zaptec at a suitable location. On Windows, this should be on the
   WSL filesystem for optimal performance (see
   https://endjin.com/blog/supercharge-dev-containers-on-windows for details).

       # Here you can use your own fork address of zaptec
       git clone https://github.com/custom-components/zaptec.git

   **Optional**: If you also want to work on pyzaptec in the same dev container,
   you can check it out in the same directory

       # Go to the zaptec dir and clone your own fork of pyzaptec
       cd zaptec
       git clone https://github.com/ha-zaptec-community/pyzaptec.git

   The dev container will detect the presence of pyzaptec and install it in
   editable mode. If you add the checkout after the container is created, run
   `scripts/setup` in the container.

   The repositories have separate Git histories. Commit and submit changes to
   each repository separately.

2. Open VS Code and select "Open folder" (Ctrl+K Ctrl+O) and navigate to the
   directory with the zaptec integration

3. If VS Code asks "There is a Dev Container configuration available for this
   repository. Reopen folder to develop in a container (learn more)." then
   press "Reopen in container". Otherwise press F1 to open the command prompt
   and enter "Dev Containers: Rebuild and reopen in container"

4. If this is the first time VS Code will ask: "Dev Container requires Docker to
   run. Do you want to install Docker in WSL?" press yes.

This process takes quite a long time the first time. When complete, you now
have a development environment that is set up for developing. VS Code is set up
with the proper Python, the proper IntelliSense and the proper linting rules.

When a local pyzaptec checkout is present, `scripts/develop` prevents Home
Assistant from replacing it with the published package. By default, running
`uv sync` can replace the editable install; run `scripts/setup` again to
restore it.

Alternatively, uncomment the workspace and sources sections at the end of
`pyproject.toml` and run `uv sync --extra dev`. This makes pyzaptec a uv
workspace member, so `uv sync` uses the local checkout.

More info about dev containers:

- https://code.visualstudio.com/docs/devcontainers/containers
- https://developers.home-assistant.io/docs/development_environment/

### Option 2: Local environment

To develop both repositories locally with VS Code and uv:

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and the
   VS Code Python and Ruff extensions.

2. Check out Zaptec and clone pyzaptec inside it (use your forks if contributing):

       git clone https://github.com/custom-components/zaptec.git
       cd zaptec
       git clone https://github.com/ha-zaptec-community/pyzaptec.git

   The repositories have separate Git histories. Commit and submit changes to
   each repository separately.

3. Uncomment `[tool.uv.workspace]` and `[tool.uv.sources]` at the end of
   `pyproject.toml`. This tells uv to use the local pyzaptec checkout.

4. Install the project and development dependencies:

       uv sync --extra dev

5. **Optional**: Open the Zaptec folder in VS Code and select its `.venv` Python
   interpreter. Add these settings to `.vscode/settings.json`, preserving any
   existing settings:

   ```json
   {
       "ruff.configurationPreference": "filesystemFirst",
       "ruff.importStrategy": "fromEnvironment",
       "ruff.configuration": {
           "respect-gitignore": false
       }
   }
   ```

When the development setup is done this way, you can use `uv run` to
run commands, such as `uv run pytest` or `uv run ./scripts/test` in a
terminal. It will load the correct virtual environment which is in sync with the
project.

## Running Home Assistant

To run Home Assistant, the task is simple:

1. Press F1 and select "Tasks: Run Task" and press enter.

2. Select "Run Home Assistant on port 8123". Wait a few minutes until it
   reads "Home Assistant started" in the logs.

3. Open a web browser of choice and open "http://localhost:8123"

4. The first time you need to fill in a few questions to configure HA.

5. To enable Zaptec, you need to set it up the same way any new integration is
   done: Settings -> Devices & Services -> + Add integration (blue button) and
   then write "Zaptec".

The Zaptec integration is running in debug mode, so the log output will
contain a lot of info.

## Running tests

To run tests and check test coverage:

1. Run `./scripts/test` to generate the test- and coverage-reports

2. Either open `htmlcov/index.html` in a browser to view the html coverage
   report, or enable the "Coverage Gutters" extension to view the coverage
   directly in VSCode.

These are the integration tests. They use made-up test data and never need a
Zaptec login. They run under the `pytest-homeassistant` harness, which requires
Linux; use the Dev Container on Windows.

To run the pyzaptec tests separately:

1. Run `pyzaptec/scripts/test`

Add `--skip-api` to skip tests requiring live Zaptec credentials. For the
authoritative instructions, see the
[pyzaptec development guide](https://github.com/ha-zaptec-community/pyzaptec/blob/main/DEVELOPMENT.md#test-and-lint).

HA requires [95% coverage](https://developers.home-assistant.io/docs/core/integration-quality-scale/rules/test-coverage/)
for all core integration modules, and while HACS doesn't have the same
requirements, reaching this level is still a goal for this integration.

## pyzaptec version in CI

> [!IMPORTANT]
> The GitHub CI will use `main` of pyzaptec for testing in a PR, regardless of
> what version is pinned in `pyproject.toml`.

The tests and mypy in `validate.yml` use the `main` branch of pyzaptec, so a PR
can use pyzaptec features that aren't released yet. If a PR needs unreleased
pyzaptec code, say so in the PR, and update the version once it's released.

CI fails if PyPI has a newer pyzaptec release than the pinned version. It won't
detect that the integration needs code which isn't in the pinned version until
mypy errors fail CI, tracked in
[#479](https://github.com/custom-components/zaptec/issues/479). mypy in the
"Draft release" workflow can then report missing or changed APIs, but changes in
behavior are still only caught by tests.

The "Monitor compatibility" workflow runs the same validation on `master` every
week, to catch breakage from new changes in pyzaptec `main` or Home Assistant.
It can also be run manually.

## Releasing

Don't create releases or tags by hand. The "Draft release" workflow validates
with the published pyzaptec version first, so a failing check leaves nothing to
undo.

1. Release pyzaptec if needed.

2. Merge a release PR which updates:
   * The pyzaptec version in `manifest.json` and `pyproject.toml`
   * The integration version in `manifest.json`, `pyproject.toml` and `const.py`
   * `CHANGELOG.md`

3. Run the workflow on `master`, either from
   **Actions → Draft release → Run workflow** on GitHub, or with:

       gh workflow run release.yml -R custom-components/zaptec --ref master

   If all checks pass, it creates a draft release named after the version in
   `manifest.json`, with `zaptec.zip` attached. Versions like `1.0.0b1` are
   marked as pre-releases.

4. Open the draft on the
   [Releases page](https://github.com/custom-components/zaptec/releases), edit
   the notes and press **Publish release**. This creates the tag, and makes the
   release available to users.

If a check fails, fix it in a PR and run the workflow again. To redo a draft,
delete it first. Running the workflow on another branch only runs the checks,
which can be used to check a release PR before merging it.

## Checking Home Assistant requirement constraints

Activate the project's virtual environment first. The checker uses manifest
requirements and direct dependencies of the installed pyzaptec (including
editable installs and manifest extras), evaluating markers in that environment.
It prints the installed version, which should match the release being checked.
Transitive (recursive) dependencies are not checked.

Run `uv run scripts/check_requirements.py --minimum-ha-version` to check
released Home Assistant constraints down to the minimum version in `hacs.json`.
Add `--suggest-lower-minimum` to also search older fetched releases for a
potentially lower minimum. This optional search makes additional network requests.
Add `--continue` (or `-c`) to check all selected releases even after
incompatibilities are found. Incompatibilities in the dev branch or supported
release range still produce a nonzero exit status.
The minimum-version check fetches tags until it finds the minimum or runs out of
tags; the optional search fetches up to two additional pages.
Set `GITHUB_TOKEN` to authenticate GitHub tag requests and reduce rate limiting.
Rate-limited requests and HTTP 503 responses use exponential backoff and honor
longer server-requested waits up to 60 seconds. A missing or invalid primary
rate-limit reset time fails the check.

# Zaptec model and behaviors

This section describes various behaviors of the Zaptec API that might have an
impact on the implementation.

## Zaptec constants

The Zaptec API relies on a constants file which is used to look up settings
and number to string tables. This can be downloaded either from

https://api.zaptec.com/api/constants

Or by the snippet:

```py
import asyncio
import json

from pyzaptec import Zaptec

async def main():
    # No username and password is needed to download the constants
    async with Zaptec("", "") as zaptec:
        with open("constants.json", "w") as fp:
            json.dump(await zaptec.request("constants"), fp, indent=2)

asyncio.run(main())
```

See also the
[pyzaptec development guide](https://github.com/ha-zaptec-community/pyzaptec/blob/main/DEVELOPMENT.md#api-behavior).

## Resume charging when authorization required

When authorization required is enabled the restart of charging takes two steps
instead of one.

`State: Connected_Finished --> Command: ResumeCharging (507) --> State:
Connected_Requesting --> Command: AuthorizeCharge --> State: Connected_Charging`

Last observed Jul 2025

## Error codes on 500 Internal server error

When the Zaptec cloud returns HTTP error 500 Internal server error, the payload
contains Zaptec's own error code, and sometimes a readable reason in `Details`.
See the [discussion about 500 errors](
https://github.com/custom-components/zaptec/issues/176#issuecomment-3104485671).

```json
{"Code":528,"Details":null,"StackTrace":null}
```

The codes are listed in the API constants under `ErrorCodes`, where 528 is
`DeviceCommandRejected`.

Seen in the past, appears fixed (Dec 2026): `DeAuthorizeAndStop` (10001) returned
this error, although the command was carried out (#437).

pyzaptec provides both values on `RequestError` as `zaptec_code` and
`zaptec_details`, and `api_call_error()` in `errors.py` turns them into a
translated error message.

## SignedMeterValue

The field `SignedMeterValue` and `CompletedSession.SignedSession` are using the
Open Charge Metering Format, which can be read here:

* https://github.com/SAFE-eV/OCMF-Open-Charge-Metering-Format/blob/master/OCMF-en.md
