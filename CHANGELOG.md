# Changelog

## Next version

* Added Marketplace `categories` (`energy.ev_charging`) and `connectivity` (`cloud`) metadata to `manifest.json` (#488)
* Report exhausted API retries as a connection error, not invalid credentials,
  when selecting chargers during configuration (#465)
* Temporary Zaptec API and retry errors during initial setup now trigger automatic retries (#465)
* Migration of the API facing parts of the integrating to a self contained
  package https://github.com/ha-zaptec-community/pyzaptec (#467)
* CI, devcontainer and project setup fixes (#470)
* Replaces via_device with via_device_id to avoid deprecation warning (#447)
* **Breaking:** Minimum supported Home Assistant version is now 2026.10 (#447, #485)
* Added hourly energy statistics per charger for the Energy Dashboard, based on
  completed charge sessions (#416)
* Enforced a 6 A minimum for the charger minimum-current setting and improved setting-error messages (#429)
* Devices of chargers that are no longer selected are now removed (#424)
* Fixed charging commands failing when `FinalStopActive` is missing (#467; ha-zaptec-community/pyzaptec#6)
* A repair issue is shown when the Zaptec account lacks the Owner or Service role
  for an installation or its chargers (#426; ha-zaptec-community/pyzaptec#11)
* Expanded the supported Pydantic range and updated its minimum version (#451, #470)
* Fixed the Zaptec actions only reaching the chargers of the first account when
  several accounts are set up (#419)
* Added missing texts for reauthentication and other config flow messages (#493)
* **Breaking:** Removed the deprecated actions `stop_charging`, `resume_charging`,
  `authorize_charging`, `deauthorize_charging`, `restart_charger` and
  `upgrade_firmware`. In automations, use `button.press` on the matching button
  instead (#419)
* Error messages show why Zaptec rejected a change or command, such as Zaptec Sense
  managing the installation (#427; ha-zaptec-community/pyzaptec#10)
* Home Assistant asks for the new password at the next update after Zaptec rejects the
  login, not only after a reload (#498)
* A lost connection to Zaptec no longer logs an error on every poll or setup retry (#498)
* The integration reloads once after reauthenticating or reconfiguring, instead of twice
  or, without changes, not at all (#498)
* The password is no longer written to the debug log during reauthentication (#492)
* Fixed broken Zaptec help links in the README (#463)
* Improved Home Assistant dependency compatibility checks and rate-limit handling (#469)
* Added retries for temporary service-unavailable errors in dependency checks (#471)
* Expanded development setup documentation and updated contributor guidance (#474)
* CI tests with the `main` version of pyzaptec, except for releases (#476)
* Fixed mypy errors in the config flow, actions and diagnostics (#486)
* Releases are validated and drafted by the "Draft release" workflow (#477)
* A weekly run validates against the latest pyzaptec `main` and Home Assistant (#477)
* Move the tests to Home Assistant's test harness. They no longer need a Zaptec
  login (#414)
* **Breaking:** Removed the state attributes from the `<name> Charger` and
  `<name> Installation` diagnostics sensors (#388)
* The charger's serial number is now shown on its device page (#388)

## 0.8.8

This is a maintenance release fixing a lot of minor issues.

This update is required to run on HA Core 2026.11+.

Main highlights:

  * Fixed the recorder warning about the charger's state attributes exceeding 16 KB (#382, #421, #436).
    Heads-up: these state attributes are targeted to be removed entirely in 0.9.0 (#388).
  * More robust against Zaptec API and connection problems (#359, #392, #400, #417, #433).
  * Session details now update within seconds when a charging session starts or ends (#434).
  * Added sensors showing who authorized a charging session (#431).
  * Added German and French translations.

On the development side, we have updated the AI policy and improved the CI
setup. Code quality has been improved by fixing a lot of code errors and
increasing the test coverage.

Shoutout to @rhammen for taking the initiative to fix many of the issues
in the integration, making it more robust.

> [!NOTE]
> **The Zaptec HA integration is moving!**
>
> As we are not in full control of the repo
> where it is located now, we will migrate to a new location where we are better
> set up to maintain the integration.
>
>   https://github.com/ha-zaptec-community/ha-zaptec
>
> When this will happen is not yet clear, but if you have trouble finding the
> integration in the old location, this is the one to try.

## 0.8.7

This is a minor release that is required to be able to run on HA Core 2026.5+.

It contains minor dependency updates for pydantic and azure-servicebus.

## 0.8.6

This is a minor release that fixes a validation issue that caused the integration to stop working for users with at least one charger they only have the User role for.
See issue #357

In addition, it also fixes an issue where calls to the localSettings-API triggered an error on validating the response.
See issue #354

## 0.8.5

This is a minor release that fixes a bug in the setting of the Min/Max current of a charger.

This update is required to be able to run on HA Core 2025.11+.

## 0.8.4

This is a minor release that is required to be able to run on HA Core 2025.11+.

It contains minor fixes for pydantic validation (checks of the data from Zaptec portal) and increases the test coverage.

## 0.8.3

This is a release which primarily fixes an issue that caused the integration to stop working when being used by a user that doesn't have admin rights. See [#320](https://github.com/custom-components/zaptec/issues/320) for more information.

The release fixes compatibility with HA Core 2025.10+. Older versions of Zaptec will not work with newer HA versions and must be upgraded to this version. The minimum HA version compatible with this integration is 2025.7.

This release also introduces Norwegian translations, both bokmål and nynorsk language variants. There is a lot of ongoing efforts to improve the code quality, testability and structure of the integration. Most of this work is behind the scenes and should not affect the usage of it.

## 0.8.2

This release is a minor release, fixing a few critical issue regarding

Fix error in limit_current service call, which is used by blueprints
Adding documentation that the v0.8.x releases breaks the blueprints
If you're coming from v0.7.x, I recommend reading the [release notes for v0.8.1](#081) as well.

## 0.8.1

The v0.8.1 is a major release with a lot of changes. The integration has been completely redesigned and may impact your existing automations.

The main goal of this release has been to adopt the [Zaptec API Fair Use policy](https://docs.zaptec.com/docs/api-fair-use-policy#/). The mechanism for synchronizing HA entities with the Zaptec portal has been made more robust. It reduces the number of requests to Zaptec and fixes the issues of getting "429 Too many requests" -- especially on larger installations.

✨ Feature highlight
- New system for polling and updating information in HA (see [#202](https://github.com/custom-components/zaptec/issues/202))
  - Chargers are polled every 10 minutes in idle, while every minute when charging
  - General device information is polled every hour
  - Firmware version updates are polled once per day
- Implemented request rate limiter to avoid "429 Too many requests"
- Automatic polling from Zaptec after any button or value changes from HA to update the UI more quickly
- Change charger settings to use the official settings API
- Prevent sending pause/resume when not in the correct charging mode
- Support for reconfiguring the integration and integration reload now works
- Many internal changes and cleanups to classes and methods, including better logging
- Add support for 3 to 1-phase switching (PRO and Go 2 changers only) - NEW in v0.8.1

⚠️ Breaking changes
- `charger_mode` has changed values. E.g. from "Charging" to "connected_charging" due to using the lower-case native Zaptec values. Your automation might need an update.
- `permanent_cable_lock` has changed from _"lock"_ type to _"switch"_ type.
- There is no longer support for configuring Zaptec by YAML, only using the UI
- The user setting poll/scan interval has been removed, in favor of the improved polling system
- The _"Circuit"_ device and entity, notably _"Max Current"_, have been removed
- Service/action calls to named commands, such as _"resume_charging"_ are now deprecated in favor of the button entities. They will be removed in a later release.
ℹ️ Known issues
- Sending a _"deauthorize_and_stop"_ command will give an error. This is due to Zaptec sending back error code 500 (internal server error). However, the command seems to execute the task, despite the error.
- Setting custom poll intervals, like described [here](https://www.home-assistant.io/common-tasks/general/#defining-a-custom-polling-interval), will have unexpected effects. If the automatic polling is turned off, not all the data in the integration will update properly.

## 0.7.4

This release is a minor release fixing an issue with blocking calls within the Zaptec API calls.

## 0.7.3

This release is a minor fix. The two most important fixes are the blocking call warning from HA and a negative energy issue. The blocking call is is due to a 3rd party library which has been updated. The negative charge energy issue caused the energy view in HA to show up as a negative number.

## 0.7.2
This release is an improvement release of the Zaptec integration. It contains a lot of stability fixes, especially for the amount of logging and how API errors are handled. It adds a couple of new entities that have been requested such as cable locking and status light brightness setting. As the first non-English translation, Dutch translation has been added (shout-out to @c0mplex1 ). See below for the full list of features and fixes.

## 0.7.1

⚠️ IMPORTANT ⚠️
**If running version < 0.7.0: This release contains breaking changes!** Entities and device names have changed significantly. You will have to update your automations after installation. It can prove easier to uninstall the zaptec integration before installing 0.7.1 to ensure all entity names gets properly updated.

## 0.7.0

‼️ BREAKING CHANGE

⚠️ **NOTE:** This release contains breaking changes. Entities and device names have changed significantly. You will have to update your automations after installation.
