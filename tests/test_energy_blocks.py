"""Tests for Daikin's two-hour energy blocks and the installation time zone."""

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from daikin_onecta import EnergyBlock, GatewayDevice
from daikin_onecta.models import Characteristic, EnergyData, ManagementPoint

FIXTURES = Path(__file__).parent / "fixtures"
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
# Monday, matching the weekly arrays of the altherma3m fixture.
MONDAY_AFTERNOON = datetime(2026, 11, 30, 15, 0, tzinfo=AMSTERDAM)
TUESDAY_MORNING = datetime(2026, 12, 1, 10, 0, tzinfo=AMSTERDAM)
THIS_WEEK_MONDAY = [0] * 7 + [1] + [None] * 6


def _load_devices(name: str) -> list[GatewayDevice]:
    """Load gateway devices from a fixture."""
    return [GatewayDevice.from_dict(device) for device in json.loads((FIXTURES / name).read_text())]


def _energy(day: list[Any] | None, week: list[Any] | None) -> EnergyData:
    """Return energy data with one electrical heating series."""
    series: dict[str, Any] = {}
    if day is not None:
        series["d"] = day
    if week is not None:
        series["w"] = week
    point = ManagementPoint.from_dict(
        {
            "embeddedId": "climate",
            "managementPointType": "climateControl",
            "consumptionData": {"value": {"electrical": {"heating": series}}},
        }
    )
    assert point.consumption is not None
    return point.consumption


def test_gateway_time_zone() -> None:
    """The installation time zone comes from the gateway management point."""
    devices = _load_devices("altherma.json")
    assert devices[0].time_zone is None
    assert devices[1].time_zone == "Europe/Amsterdam"

    gateway = devices[1].gateway_management_point
    assert gateway is not None
    gateway.characteristics["timeZone"] = Characteristic(value="")
    assert devices[1].time_zone is None
    gateway.characteristics["timeZone"] = Characteristic(value=1)
    assert devices[1].time_zone is None

    no_gateway = GatewayDevice(id="gateway", device_model="model")
    assert no_gateway.time_zone is None


@pytest.mark.parametrize(
    ("now", "week", "expected"),
    [
        pytest.param(MONDAY_AFTERNOON, None, date(2026, 11, 30), id="no_week"),
        pytest.param(MONDAY_AFTERNOON, THIS_WEEK_MONDAY, date(2026, 11, 30), id="monday"),
        pytest.param(MONDAY_AFTERNOON.replace(hour=2), THIS_WEEK_MONDAY, None, id="before_rollover_settled"),
        pytest.param(MONDAY_AFTERNOON, [0] * 14, None, id="last_week_not_rolled_over"),
        pytest.param(MONDAY_AFTERNOON, [0] * 7 + [None] * 7, None, id="no_days"),
        pytest.param(MONDAY_AFTERNOON, [0] * 13, None, id="wrong_length"),
        pytest.param(TUESDAY_MORNING, THIS_WEEK_MONDAY, None, id="stale_monday"),
    ],
)
def test_current_day(now: datetime, week: list[Any] | None, expected: date | None) -> None:
    """Daikin's current day is only trusted once it matches the local date."""
    assert _energy([0] * 24, week).current_day("electrical", "heating", now) == expected


def test_day_blocks_from_fixture() -> None:
    """Yesterday's and today's reported blocks start at their local time."""
    device = _load_devices("altherma3m.json")[0]
    point = device.management_point_by_type("climateControl")
    assert point is not None
    assert point.consumption is not None

    blocks = point.consumption.day_blocks("electrical", "heating", MONDAY_AFTERNOON)

    assert blocks is not None
    # Yesterday's twelve blocks and today's seven reported blocks.
    assert len(blocks) == 19
    assert blocks[0] == EnergyBlock(datetime(2026, 11, 29, 0, tzinfo=AMSTERDAM), 1.0)
    assert blocks[11] == EnergyBlock(datetime(2026, 11, 29, 22, tzinfo=AMSTERDAM), 1.0)
    assert blocks[12] == EnergyBlock(datetime(2026, 11, 30, 0, tzinfo=AMSTERDAM), 0.0)
    assert blocks[-1] == EnergyBlock(datetime(2026, 11, 30, 12, tzinfo=AMSTERDAM), 0.0)
    assert sum(block.value for block in blocks) == 14.0


def test_day_blocks_after_rollover_include_the_late_block() -> None:
    """After Daikin's rollover the late 22:00 block belongs to yesterday."""
    day = [0, 1, 1, 1, 1, 0, 0, 2, 3, 1, 1, 2, 1, 1, 1, 1, 1, *[None] * 7]
    week = [13, 10, 8, 5, 4, 11, 10, 13, 5, *[None] * 5]

    blocks = _energy(day, week).day_blocks("electrical", "heating", TUESDAY_MORNING)

    assert blocks is not None
    assert blocks[11] == EnergyBlock(datetime(2026, 11, 30, 22, tzinfo=AMSTERDAM), 2.0)
    assert blocks[-1] == EnergyBlock(datetime(2026, 12, 1, 8, tzinfo=AMSTERDAM), 1.0)


def test_day_blocks_on_spring_forward_day() -> None:
    """Block start times follow the local wall clock on clock-change days."""
    sunday = datetime(2027, 3, 28, 10, 0, tzinfo=AMSTERDAM)

    blocks = _energy([None] * 12 + [1, 1, 1] + [None] * 9, [0] * 13 + [1]).day_blocks("electrical", "heating", sunday)

    assert blocks is not None
    assert [block.start.hour for block in blocks] == [0, 2, 4]
    # 02:00 does not exist that day; it resolves to the same instant as 03:00.
    assert blocks[1].start.astimezone(ZoneInfo("UTC")).hour == 1
    assert blocks[2].start.astimezone(ZoneInfo("UTC")).hour == 2


@pytest.mark.parametrize(
    ("day", "week", "now"),
    [
        pytest.param(None, THIS_WEEK_MONDAY, MONDAY_AFTERNOON, id="no_day_array"),
        pytest.param([1] * 12, THIS_WEEK_MONDAY, MONDAY_AFTERNOON, id="short_day_array"),
        pytest.param([1] * 24, THIS_WEEK_MONDAY, TUESDAY_MORNING, id="unknown_day"),
    ],
)
def test_day_blocks_unavailable(day: list[Any] | None, week: list[Any], now: datetime) -> None:
    """No blocks are returned when the array or its day is unusable."""
    assert _energy(day, week).day_blocks("electrical", "heating", now) is None


def test_day_blocks_without_reported_blocks() -> None:
    """A day array without values gives an empty list."""
    assert _energy([None] * 24, THIS_WEEK_MONDAY).day_blocks("electrical", "heating", MONDAY_AFTERNOON) == []


def test_gateway_updated_at() -> None:
    """The update time comes from the timestamp, then lastUpdateReceived."""
    utc = ZoneInfo("UTC")
    device = _load_devices("altherma3m.json")[0]
    assert device.updated_at == datetime(2024, 3, 25, 14, 4, 37, 504000, tzinfo=utc)

    device.timestamp = None
    device.last_update_received = "2024-03-25T15:00:00Z"
    assert device.updated_at == datetime(2024, 3, 25, 15, tzinfo=utc)

    device.timestamp = "not a time"
    device.last_update_received = "2024-03-25T15:00:00"
    assert device.updated_at is None

    device.last_update_received = None
    assert device.updated_at is None


@pytest.mark.parametrize(
    ("observed_at", "expected"),
    [
        pytest.param(datetime(2026, 11, 30, 13, 0, tzinfo=ZoneInfo("UTC")), date(2026, 11, 30), id="same_day"),
        pytest.param(datetime(2026, 11, 23, 13, 0, tzinfo=ZoneInfo("UTC")), None, id="one_week_old"),
        # 23:30 UTC on Sunday is already Monday in Amsterdam.
        pytest.param(datetime(2026, 11, 29, 23, 30, tzinfo=ZoneInfo("UTC")), date(2026, 11, 30), id="local_day"),
    ],
)
def test_current_day_rejects_data_not_updated_today(observed_at: datetime, expected: date | None) -> None:
    """Data that is whole weeks old is rejected when the update time is known."""
    energy = _energy([1] * 24, THIS_WEEK_MONDAY)

    assert energy.current_day("electrical", "heating", MONDAY_AFTERNOON, observed_at=observed_at) == expected
    blocks = energy.day_blocks("electrical", "heating", MONDAY_AFTERNOON, observed_at=observed_at)
    assert (blocks is None) == (expected is None)
