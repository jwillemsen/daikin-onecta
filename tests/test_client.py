"""Tests for the Daikin Onecta client."""

import json
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from fake_onecta_api import FakeOnectaApi

from daikin_onecta import (
    OnectaApiError,
    OnectaAuthenticationError,
    OnectaClient,
    OnectaConnectionError,
    OnectaRateLimitError,
    OnectaResponseError,
    models,
)
from daikin_onecta.client import ONECTA_API_URL

FIXTURES = Path(__file__).parent / "fixtures"
GATEWAY_DEVICES = "/v1/gateway-devices"
CLIMATE_CONTROL = "/v1/gateway-devices/gateway-1/management-points/climateControl"


async def token_provider() -> str:
    """Return a test access token."""
    return "token"


@pytest.fixture
async def api() -> AsyncIterator[FakeOnectaApi]:
    """Serve a fake Onecta API on a local HTTP server."""
    fake_api = FakeOnectaApi()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake_api.handle)
    server = TestServer(app)
    await server.start_server()
    fake_api.base_url = str(server.make_url(""))
    yield fake_api
    await server.close()


@pytest.fixture
async def client(api: FakeOnectaApi) -> AsyncIterator[OnectaClient]:
    """Return a client that talks to the fake API."""
    async with aiohttp.ClientSession() as session:
        yield OnectaClient(session, token_provider, base_url=api.base_url)


class _FailingSession:
    """A session whose requests fail before reaching a server."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.urls: list[str] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.urls.append(url)
        raise self.error


async def test_get_gateway_devices(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Return gateway devices from the API with the documented request headers."""
    payload = [
        {
            "id": "gateway-1",
            "deviceModel": "test",
            "isCloudConnectionUp": {"value": True, "settable": False},
            "managementPoints": [],
        }
    ]
    api.get(GATEWAY_DEVICES, payload=payload, headers={"X-RateLimit-Remaining-day": "123"})

    devices = await client.get_gateway_devices()

    assert len(devices) == 1
    assert devices[0].id == "gateway-1"
    assert devices[0].device_model == "test"
    assert devices[0].available is True
    assert client.rate_limit.day_remaining == 123
    (request,) = api.requests_for("GET", GATEWAY_DEVICES)
    assert request.headers["Authorization"] == "Bearer token"
    assert request.headers["Content-Type"] == "application/json"


async def test_default_base_url() -> None:
    """Send requests to the Daikin Onecta cloud by default."""
    session = _FailingSession(aiohttp.ClientConnectionError("offline"))
    client = OnectaClient(cast(aiohttp.ClientSession, session), token_provider)

    with pytest.raises(OnectaConnectionError):
        await client.get_gateway_devices()

    assert session.urls == [f"{ONECTA_API_URL}{GATEWAY_DEVICES}"]


async def test_get_gateway_devices_ignores_malformed_fixed_mode(
    api: FakeOnectaApi,
    client: OnectaClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep a gateway when one fixed fan-speed value is malformed."""
    monkeypatch.setattr(models, "_WARNED_MALFORMED_FIXED_MODES", set())
    payload = json.loads((FIXTURES / "climate_fixedfanmode.json").read_text())
    fixed_speed = payload[0]["managementPoints"][1]["fanControl"]["value"]
    fixed_speed["operationModes"]["heating"]["fanSpeed"]["modes"]["fixed"]["value"] = 2.5
    api.get(GATEWAY_DEVICES, payload=payload)

    devices = await client.get_gateway_devices()

    assert len(devices) == 1
    point = devices[0].management_point("climateControl")
    assert point is not None
    climate_control = point.climate_control
    assert climate_control is not None
    fan_operation = climate_control.fan_operation("heating")
    assert fan_operation is not None
    assert fan_operation.fan_speed is not None
    assert fan_operation.fan_speed.modes == {}
    assert "Ignoring malformed fixed fan speed mode fixed (invalid value)" in caplog.text


async def test_get_gateway_devices_without_management_points(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Allow a gateway response where Daikin omits management points."""
    api.get(GATEWAY_DEVICES, payload=json.loads((FIXTURES / "issue_841_gateway_devices.json").read_text()))

    devices = await client.get_gateway_devices()

    assert len(devices) == 1
    assert devices[0].id == "test-altherma-gateway"
    assert devices[0].device_type == "heating"
    assert devices[0].management_points == []


async def test_get_sites(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Return the complete documented site data."""
    payload = [
        {
            "id": "site-1",
            "name": "Home",
            "role": "admin",
            "location": {
                "countryCode": "NL",
                "placeID": "NL/GEO/p0/1",
                "latitude": 52.0,
                "longitude": 5.0,
                "level": "municipality",
            },
            "users": [{"id": "user-1", "role": "admin"}],
            "gatewayDevices": ["gateway-1", "gateway-2"],
        }
    ]
    api.get("/v1/sites", payload=payload)

    sites = await client.get_sites()

    site = sites[0]
    assert site.id == "site-1"
    assert site.name == "Home"
    assert site.role == "admin"
    assert site.location is not None
    assert site.location.country_code == "NL"
    assert site.location.place_id == "NL/GEO/p0/1"
    assert site.location.latitude == 52.0
    assert site.location.longitude == 5.0
    assert site.location.level == "municipality"
    assert [(user.id, user.role) for user in site.users or []] == [("user-1", "admin")]
    assert site.gateway_device_ids == ["gateway-1", "gateway-2"]
    assert site.has_gateway_device("gateway-1") is True
    assert site.has_gateway_device("gateway-3") is False


async def test_get_sites_preserves_unknown_gateway_membership(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Do not treat an omitted device list as an empty one."""
    api.get("/v1/sites", payload=[{"id": "site-1"}])

    sites = await client.get_sites()

    assert sites[0].gateway_device_ids is None
    assert sites[0].has_gateway_device("gateway-1") is None


@pytest.mark.parametrize("payload", [None, {"id": "site-1"}, [{"id": "site-1", "gatewayDevices": "gateway-1"}]])
async def test_get_sites_rejects_invalid_responses(api: FakeOnectaApi, client: OnectaClient, payload: object) -> None:
    """Reject malformed site responses."""
    api.get("/v1/sites", payload=payload)

    with pytest.raises(OnectaResponseError) as exc_info:
        await client.get_sites()

    assert exc_info.value.path == "/v1/sites"


async def test_rate_limit_error(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Expose Daikin retry-after information on HTTP 429."""
    api.get(
        GATEWAY_DEVICES,
        status=429,
        headers={
            "Retry-After": "60",
            "X-RateLimit-Limit-minute": "120",
            "X-RateLimit-Remaining-day": "456",
            "RateLimit-Reset": "1200",
        },
    )

    with pytest.raises(OnectaRateLimitError) as exc_info:
        await client.get_gateway_devices()

    error = exc_info.value
    assert error.method == "GET"
    assert error.path == GATEWAY_DEVICES
    assert error.retry_after == 60
    assert error.rate_limit.minute_limit == 120
    assert error.rate_limit.day_remaining == 456
    assert error.rate_limit.reset == 1200


@pytest.mark.parametrize("status", [401, 403])
async def test_authentication_error(api: FakeOnectaApi, client: OnectaClient, status: int) -> None:
    """Translate authentication failures to a dedicated exception."""
    api.get(GATEWAY_DEVICES, status=status)

    with pytest.raises(OnectaAuthenticationError) as exc_info:
        await client.get_gateway_devices()

    assert exc_info.value.status == status
    assert exc_info.value.method == "GET"
    assert exc_info.value.path == GATEWAY_DEVICES


async def test_unexpected_api_error(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Raise an API error instead of returning an empty device list."""
    api.get(GATEWAY_DEVICES, status=500, body="server error")

    with pytest.raises(OnectaApiError) as exc_info:
        await client.get_gateway_devices()

    assert exc_info.value.status == 500
    assert exc_info.value.method == "GET"
    assert exc_info.value.path == GATEWAY_DEVICES


async def test_api_error_without_rate_limit_headers_preserves_last_quota(
    api: FakeOnectaApi, client: OnectaClient
) -> None:
    """Keep the last known quota when an API error omits rate-limit headers."""
    api.get(
        GATEWAY_DEVICES,
        payload=[
            {
                "id": "gateway-1",
                "deviceModel": "test",
                "isCloudConnectionUp": {"value": True, "settable": False},
                "managementPoints": [],
            }
        ],
        headers={
            "X-RateLimit-Limit-minute": "20",
            "X-RateLimit-Limit-day": "200",
            "X-RateLimit-Remaining-minute": "7",
            "X-RateLimit-Remaining-day": "123",
            "RateLimit-Reset": "99",
        },
    )
    api.get("/v1/sites", status=500, body="server error")

    await client.get_gateway_devices()
    with pytest.raises(OnectaApiError):
        await client.get_sites()

    assert client.rate_limit.minute_limit == 20
    assert client.rate_limit.day_limit == 200
    assert client.rate_limit.minute_remaining == 7
    assert client.rate_limit.day_remaining == 123
    assert client.rate_limit.retry_after is None
    assert client.rate_limit.reset == 99


async def test_set_schedule(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Select an existing schedule through the schedule endpoint."""
    path = f"{CLIMATE_CONTROL}/schedule/heating/current"
    api.put(path, status=204)

    await client.set_schedule("gateway-1", "climateControl", "heating", "scheduleHeatingRT2")

    (request,) = api.requests_for("PUT", path)
    assert request.json == {"scheduleId": "scheduleHeatingRT2", "enabled": True}


async def test_invalid_json_response(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Translate a successful non-JSON response to a response error."""
    api.get(GATEWAY_DEVICES, status=200, body="not json")

    with pytest.raises(OnectaResponseError, match="Invalid JSON response") as exc_info:
        await client.get_gateway_devices()

    assert exc_info.value.status == 200
    assert exc_info.value.method == "GET"
    assert exc_info.value.path == GATEWAY_DEVICES


async def test_empty_success_response(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Return None for a successful response without a body."""
    api.post(f"{CLIMATE_CONTROL}/refresh", status=200, body="")

    assert await client.post_management_point("gateway-1", "climateControl", "refresh", None) is None


@pytest.mark.parametrize("payload", [None, {"id": "gateway-1"}])
async def test_gateway_devices_requires_list(api: FakeOnectaApi, client: OnectaClient, payload: object) -> None:
    """Reject a gateway-device response that is not a list."""
    api.get(GATEWAY_DEVICES, payload=payload)

    with pytest.raises(OnectaApiError, match="Expected a list of gateway devices"):
        await client.get_gateway_devices()


async def test_invalid_gateway_device(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Translate invalid gateway-device data to an API error."""
    api.get(GATEWAY_DEVICES, payload=[{"id": "gateway-1"}])

    with pytest.raises(OnectaApiError, match="Invalid gateway device data"):
        await client.get_gateway_devices()


@pytest.mark.parametrize(
    "error",
    [aiohttp.ClientConnectionError("offline"), TimeoutError("timed out")],
)
async def test_connection_error(error: Exception) -> None:
    """Translate connection failures to a dedicated exception."""
    session = _FailingSession(error)
    client = OnectaClient(cast(aiohttp.ClientSession, session), token_provider)

    with pytest.raises(OnectaConnectionError, match=str(error)) as exc_info:
        await client.get_gateway_devices()

    assert exc_info.value.method == "GET"
    assert exc_info.value.path == GATEWAY_DEVICES


async def test_unreachable_server(api: FakeOnectaApi) -> None:
    """Translate a refused connection to a connection error."""
    async with aiohttp.ClientSession() as session:
        server = TestServer(web.Application())
        await server.start_server()
        base_url = str(server.make_url(""))
        await server.close()
        client = OnectaClient(session, token_provider, base_url=base_url)

        with pytest.raises(OnectaConnectionError) as exc_info:
            await client.get_gateway_devices()

    assert exc_info.value.path == GATEWAY_DEVICES


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (None, {"value": "heating"}),
        ("/operationModes/heating", {"value": 21.5, "path": "/operationModes/heating"}),
    ],
)
async def test_patch_characteristic(
    api: FakeOnectaApi, client: OnectaClient, path: str | None, expected: dict[str, object]
) -> None:
    """Patch a characteristic with an optional nested path."""
    url_path = f"{CLIMATE_CONTROL}/characteristics/operationMode"
    api.patch(url_path, status=204)

    value = "heating" if path is None else 21.5
    await client.patch_characteristic("gateway-1", "climateControl", "operationMode", value, path=path)

    (request,) = api.requests_for("PATCH", url_path)
    assert request.json == expected


async def test_patch_characteristic_ignores_malformed_success_body(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Treat a successful PATCH as successful without parsing its unused body."""
    api.patch(f"{CLIMATE_CONTROL}/characteristics/operationMode", status=200, body="not-json")

    await client.patch_characteristic("gateway-1", "climateControl", "operationMode", "heating")


async def test_post_management_point(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Return JSON data from a management-point POST."""
    path = f"{CLIMATE_CONTROL}/refresh"
    api.post(path, payload={"status": "accepted"})

    result = await client.post_management_point("gateway-1", "climateControl", "refresh", {"force": True})

    assert result == {"status": "accepted"}
    (request,) = api.requests_for("POST", path)
    assert request.json == {"force": True}


async def test_put_management_point_custom_base_url(api: FakeOnectaApi) -> None:
    """Normalize a custom base URL and return PUT response data."""
    path = f"{CLIMATE_CONTROL}/resource"
    api.put(path, payload={"updated": True})
    async with aiohttp.ClientSession() as session:
        # The fake API's base URL has no trailing slash; the client strips it.
        client = OnectaClient(session, token_provider, base_url=f"{api.base_url}/")

        result = await client.put_management_point("gateway-1", "climateControl", "resource")

    assert result == {"updated": True}
    (request,) = api.requests_for("PUT", path)
    assert request.json is None


async def test_disable_schedule(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Disable a configured schedule."""
    path = f"{CLIMATE_CONTROL}/schedule/heating/current"
    api.put(path, status=204)

    await client.set_schedule(
        "gateway-1",
        "climateControl",
        "heating",
        "scheduleHeatingRT2",
        enabled=False,
    )

    (request,) = api.requests_for("PUT", path)
    assert request.json == {"scheduleId": "scheduleHeatingRT2", "enabled": False}


@pytest.mark.parametrize(
    ("enabled", "start_date", "end_date", "expected"),
    [
        (
            True,
            date(2026, 10, 5),
            date(2026, 12, 4),
            {"enabled": True, "startDate": "2026-10-05", "endDate": "2026-12-04"},
        ),
        (False, None, None, {"enabled": False}),
    ],
)
async def test_set_holiday_mode(
    api: FakeOnectaApi,
    client: OnectaClient,
    enabled: bool,
    start_date: date | None,
    end_date: date | None,
    expected: dict[str, str | bool],
) -> None:
    """Set holiday mode through its typed API endpoint."""
    path = f"{CLIMATE_CONTROL}/holiday-mode"
    api.post(path, status=204)

    await client.set_holiday_mode(
        "gateway-1",
        "climateControl",
        enabled,
        start_date=start_date,
        end_date=end_date,
    )

    (request,) = api.requests_for("POST", path)
    assert request.json == expected


@pytest.mark.parametrize(
    ("enabled", "start_date", "end_date"),
    [(True, None, None), (False, date(2026, 10, 5), date(2026, 12, 4))],
)
async def test_set_holiday_mode_rejects_invalid_dates(
    api: FakeOnectaApi,
    client: OnectaClient,
    enabled: bool,
    start_date: date | None,
    end_date: date | None,
) -> None:
    """Reject invalid holiday-mode payloads before making a cloud request."""
    with pytest.raises(ValueError):
        await client.set_holiday_mode(
            "gateway-1",
            "climateControl",
            enabled,
            start_date=start_date,
            end_date=end_date,
        )

    assert api.requests == []


async def test_install_firmware(api: FakeOnectaApi, client: OnectaClient) -> None:
    """Start a firmware installation through its typed API endpoint."""
    path = "/v1/gateway-devices/gateway-1/management-points/gateway/firmware/firmware-1"
    api.put(path, status=204)

    await client.install_firmware("gateway-1", "gateway", "firmware-1")

    (request,) = api.requests_for("PUT", path)
    assert request.json is None


async def test_unregistered_request_is_an_api_error(api: FakeOnectaApi, client: OnectaClient) -> None:
    """The fake API answers requests it does not know with a 404."""
    with pytest.raises(OnectaApiError) as exc_info:
        await client.get_sites()

    assert exc_info.value.status == 404
