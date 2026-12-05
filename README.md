# daikin-onecta

[![CI](https://github.com/jwillemsen/daikin-onecta/actions/workflows/ci.yml/badge.svg)](https://github.com/jwillemsen/daikin-onecta/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/jwillemsen/daikin-onecta/graph/badge.svg)](https://codecov.io/gh/jwillemsen/daikin-onecta)
[![PyPI version](https://img.shields.io/pypi/v/daikin-onecta.svg)](https://pypi.org/project/daikin-onecta/)
[![Python versions](https://img.shields.io/pypi/pyversions/daikin-onecta.svg)](https://pypi.org/project/daikin-onecta/)
[![License](https://img.shields.io/pypi/l/daikin-onecta.svg)](https://github.com/jwillemsen/daikin-onecta/blob/main/LICENSE)

Async Python client for the Daikin Onecta cloud API.

This library contains the Daikin-specific API layer used by the Home Assistant
Daikin Onecta integration. It deliberately has no dependency on Home Assistant.

## Usage

```python
import aiohttp

from daikin_onecta import OnectaClient


async def token_provider() -> str:
    return "access-token"


async with aiohttp.ClientSession() as session:
    client = OnectaClient(session, token_provider)
    devices = await client.get_gateway_devices()
```

Authentication is supplied by an asynchronous token callback so applications
remain responsible for their own OAuth flow and token refresh.

## Errors

Requests raise typed exceptions instead of returning error sentinel values:

- `OnectaAuthenticationError` for HTTP 401 and 403 responses;
- `OnectaRateLimitError` for HTTP 429 responses;
- `OnectaApiError` for other unsuccessful HTTP responses;
- `OnectaResponseError` when a successful response has an invalid body;
- `OnectaConnectionError` for transport failures.

All request errors provide their HTTP `method` and relative API `path`.
`OnectaRateLimitError.rate_limit` contains the immutable rate-limit snapshot
returned with the rejected response, including `retry_after`.

## Replacing schedules

Daikin replaces every schedule of an operation mode at once. Check the edited
schedules before sending them, and apply them to the cached state afterwards:

```python
state = point.schedule_state
schedules = state.schedule_data  # a copy, keyed by mode then schedule ID
schedules["heating"]["0"]["actions"] = {"monday": {"07:00:00": {"domesticHotWaterTemperature": 50}}}

state.validate_replacement(schedules)  # raises ScheduleValidationError
for mode, mode_schedules in schedules.items():
    await client.schedule(gateway_id, point.embedded_id).replace_schedules(mode, mode_schedules)
    state.apply_replacement(mode, mode_schedules)
```

`ScheduleValidationError.reason` says why the data was refused:

- `UNAVAILABLE`: the point has no schedule, it cannot be changed, or the cloud
  advertises a schedule ID without a definition, which a replacement would delete;
- `INVALID`: an unknown mode or schedule ID, a schedule without `actions`, or
  malformed actions;
- `INCOMPLETE`: a schedule of the mode is missing, which Daikin would delete;
- `READ_ONLY`: a schedule marked `meta.isReadOnly` was changed;
- `UNSUPPORTED_ACTION`: an action sets a type that the mode does not list in
  `meta.actionTypes`; `action_type` names it.

The error also carries the `mode` and `schedule_id` it is about, when known.

## Status

The API is currently alpha. The first release intentionally exposes gateway
devices as raw dictionaries while the stable typed device model is developed.
