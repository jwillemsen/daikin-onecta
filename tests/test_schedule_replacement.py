"""Tests for validating and applying a schedule replacement."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from daikin_onecta import (
    GatewayDevice,
    ScheduleClient,
    ScheduleValidationError,
    ScheduleValidationReason,
    models,
)
from daikin_onecta.models import ManagementPoint, Schedule, ScheduleState

FIXTURES = Path(__file__).parent / "fixtures"


def _all_points_with_schedule() -> list[tuple[str, ManagementPoint]]:
    """Return every management point with a schedule in the fixtures."""
    points = []
    for path in sorted(FIXTURES.glob("*.json")):
        data = json.loads(path.read_text())
        if not isinstance(data, list):
            continue
        for device in data:
            if "managementPoints" not in device:
                continue
            for point in GatewayDevice.from_dict(device).management_points:
                if point.schedule is not None:
                    points.append((f"{path.stem}:{point.embedded_id}", point))
    return points


def _point(fixture: str, point_type: str) -> ManagementPoint:
    """Return the first management point of a type with a schedule."""
    return next(
        point
        for name, point in _all_points_with_schedule()
        if name.startswith(f"{fixture}:") and point.management_point_type == point_type
    )


def _state(fixture: str, point_type: str) -> ScheduleState:
    """Return the schedule state of the first matching management point."""
    state = _point(fixture, point_type).schedule_state
    assert state is not None
    return state


def _refusal(state: ScheduleState, replacement: Any) -> ScheduleValidationError:
    """Return the error raised for a refused replacement."""
    with pytest.raises(ScheduleValidationError) as err:
        state.validate_replacement(replacement)
    return err.value


@pytest.mark.parametrize(("name", "point"), _all_points_with_schedule(), ids=lambda value: str(value)[:40])
def test_unchanged_schedules_pass(name: str, point: ManagementPoint) -> None:
    """Accept the schedules of every fixture written back unchanged."""
    state = point.schedule_state
    assert state is not None
    assert point.schedule is not None
    if not point.schedule.settable:
        assert _refusal(state, state.schedule_data).reason is ScheduleValidationReason.UNAVAILABLE
        return

    state.validate_replacement(state.schedule_data)


def test_schedule_data_is_a_copy() -> None:
    """Return schedule data that can be edited without touching the model."""
    state = _state("mc80z", "domesticHotWaterTank")
    data = state.schedule_data
    data["heating"]["0"]["actions"] = {"monday": {}}

    assert state.schedule_data["heating"]["0"]["actions"] != {"monday": {}}


def test_unavailable_without_settable_schedule() -> None:
    """Refuse a replacement when Daikin reports the schedule as not settable."""
    state = _state("holidaymode", "climateControl")

    assert _refusal(state, state.schedule_data).reason is ScheduleValidationReason.UNAVAILABLE


def test_unavailable_without_schedule() -> None:
    """Refuse a replacement for a management point without a schedule."""
    point = _point("mc80z", "domesticHotWaterTank")
    point.schedule = None

    assert _refusal(ScheduleState(point), {}).reason is ScheduleValidationReason.UNAVAILABLE


@pytest.mark.parametrize(
    "replacement",
    [
        "invalid",
        {"cooling": {}},
        {"heating": "invalid"},
        {"heating": {"0": "invalid"}},
        {"heating": {"0": {"actions": {}}, "1": {"actions": {}}}},
    ],
)
def test_invalid_modes_and_ids(replacement: Any) -> None:
    """Refuse unknown modes, unknown schedule IDs and malformed data."""
    state = _state("mc80z", "domesticHotWaterTank")

    assert _refusal(state, replacement).reason is ScheduleValidationReason.INVALID


@pytest.mark.parametrize(
    "actions",
    [None, "invalid", {"monday": "invalid"}, {"monday": {"07:00:00": "invalid"}}],
)
def test_invalid_actions(actions: Any) -> None:
    """Refuse a schedule without actions or with malformed actions."""
    state = _state("mc80z", "domesticHotWaterTank")
    schedules = state.schedule_data["heating"]
    if actions is None:
        del schedules["0"]["actions"]
    else:
        schedules["0"]["actions"] = actions

    error = _refusal(state, {"heating": schedules})

    assert error.reason is ScheduleValidationReason.INVALID
    assert (error.mode, error.schedule_id) == ("heating", "0")


def test_empty_actions_are_accepted() -> None:
    """Accept an empty actions mapping, Daikin's form for an empty schedule."""
    state = _state("mc80z", "domesticHotWaterTank")
    schedules = state.schedule_data["heating"]
    schedules["0"]["actions"] = {}

    state.validate_replacement({"heating": schedules})


def test_incomplete_mode() -> None:
    """Refuse a mode with a schedule left out, which Daikin would delete."""
    state = _state("mc80z", "climateControl")
    schedules = state.schedule_data["any"]
    del schedules["1"]

    error = _refusal(state, {"any": schedules})

    assert error.reason is ScheduleValidationReason.INCOMPLETE
    assert error.schedule_id == "1"


def test_advertised_schedule_without_definition() -> None:
    """Refuse a replacement when the cloud advertises an ID without a definition.

    Daikin replaces the whole mode, so sending only the defined schedule
    could delete the advertised one the caller never saw.
    """
    schedule = Schedule.from_dict(
        {
            "modes": {
                "heating": {
                    "currentSchedule": {"value": "0", "values": ["0", "1"]},
                    "schedules": {"0": {"actions": {}}},
                }
            }
        }
    )
    schedule_mode = schedule.modes["heating"]

    with pytest.raises(ScheduleValidationError) as err:
        schedule_mode.validate_replacement("heating", {"0": {"actions": {}}})

    assert err.value.reason is ScheduleValidationReason.UNAVAILABLE
    assert (err.value.mode, err.value.schedule_id) == ("heating", "1")


def test_active_schedule_without_definition() -> None:
    """Refuse a replacement when the active schedule has no definition."""
    schedule = Schedule.from_dict(
        {
            "modes": {
                "heating": {
                    "currentSchedule": {"value": "1", "values": ["0"]},
                    "schedules": {"0": {"actions": {}}},
                }
            }
        }
    )

    with pytest.raises(ScheduleValidationError) as err:
        schedule.modes["heating"].validate_replacement("heating", {"0": {"actions": {}}})

    assert err.value.reason is ScheduleValidationReason.UNAVAILABLE
    assert (err.value.mode, err.value.schedule_id) == ("heating", "1")


def test_raw_schedule_without_usable_definition() -> None:
    """Refuse a replacement when a raw schedule entry has no usable definition."""
    schedule = Schedule.from_dict(
        {
            "modes": {
                "heating": {
                    "currentSchedule": {"value": "0", "values": ["0"]},
                    "schedules": {"0": {"actions": {}}, "1": None},
                }
            }
        }
    )
    schedule_mode = schedule.modes["heating"]
    assert "1" in schedule_mode.raw_schedules
    assert "1" not in schedule_mode.schedules

    with pytest.raises(ScheduleValidationError) as err:
        schedule_mode.validate_replacement("heating", {"0": {"actions": {}}})

    assert err.value.reason is ScheduleValidationReason.UNAVAILABLE
    assert (err.value.mode, err.value.schedule_id) == ("heating", "1")


def test_read_only_schedule_must_be_unchanged() -> None:
    """Refuse a change to a schedule that Daikin marks read-only."""
    state = _state("gas", "climateControl")
    schedules = state.schedule_data["heating"]
    state.validate_replacement({"heating": schedules})
    schedules["2"]["actions"] = {"monday": {"07:00:00": {"roomTemperature": 20}}}

    error = _refusal(state, {"heating": schedules})

    assert error.reason is ScheduleValidationReason.READ_ONLY
    assert error.schedule_id == "2"


def test_read_only_flag_as_number_is_a_change() -> None:
    """Refuse a read-only flag changed from JSON true to 1 before any PUT."""
    state = _state("gas", "climateControl")
    schedules = state.schedule_data["heating"]
    assert schedules["2"]["meta"]["isReadOnly"] is True
    schedules["2"]["meta"]["isReadOnly"] = 1

    error = _refusal(state, {"heating": schedules})

    assert error.reason is ScheduleValidationReason.READ_ONLY
    assert error.schedule_id == "2"


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ({"a": [1, {"b": True}]}, {"a": [1, {"b": True}]}, True),
        ({"a": True}, {"a": 1}, False),
        ({"a": 0}, {"a": False}, False),
        ({"a": [True]}, {"a": [1]}, False),
        ({"a": 1}, {"a": 1.0}, True),
        ({"a": [1]}, {"a": [1, 2]}, False),
        ({"a": {"b": 1}}, {"a": {"c": 1}}, False),
        ({"a": [1]}, {"a": {"0": 1}}, False),
        ({"a": "1"}, {"a": 1}, False),
        ({"a": None}, {"a": None}, True),
    ],
)
def test_same_json(first: Any, second: Any, same: bool) -> None:
    """Compare JSON values the way Daikin sees them, booleans apart from numbers."""
    assert models._same_json(first, second) is same


def test_unsupported_action_type() -> None:
    """Refuse an action type that the mode does not list."""
    state = _state("mc80z", "climateControl")
    schedules = state.schedule_data["any"]
    schedules["0"]["actions"] = {"monday": {"07:00:00": {"operationMode": "heating"}}}

    error = _refusal(state, {"any": schedules})

    assert error.reason is ScheduleValidationReason.UNSUPPORTED_ACTION
    assert error.action_type == "operationMode"
    assert "action type operationMode" in str(error)


def test_any_action_type_without_listed_types() -> None:
    """Leave action types to Daikin when the mode does not list them."""
    state = _state("mc80z", "domesticHotWaterTank")
    point = state.management_point
    assert point.schedule is not None
    point.schedule.value.modes["heating"].action_types = None
    schedules = state.schedule_data["heating"]
    schedules["0"]["actions"] = {"monday": {"07:00:00": {"newActionType": 1}}}

    state.validate_replacement({"heating": schedules})


def test_apply_replacement_updates_a_copy() -> None:
    """Apply a successful replacement to the cached schedule definitions."""
    state = _state("mc80z", "domesticHotWaterTank")
    schedules = state.schedule_data["heating"]
    schedules["0"]["actions"] = {"monday": {"07:00:00": {"domesticHotWaterTemperature": 50}}}
    expected = deepcopy(schedules)

    assert state.apply_replacement("heating", schedules)
    schedules["0"]["actions"] = {}

    assert state.schedule_data["heating"] == expected
    assert not state.apply_replacement("cooling", schedules)


def test_apply_replacement_updates_selection_names() -> None:
    """Keep the selection names in step with a replaced definition."""
    state = _state("mc80z", "climateControl")
    schedules = state.schedule_data["any"]
    schedules["0"]["name"] = {"value": "New", "settable": True, "maxLength": 32}

    assert state.apply_replacement("any", schedules)

    assert state.schedule_data["any"]["0"]["name"]["value"] == "New"
    selection = next(item for item in state.selections if item.mode == "any")
    assert selection.options[0].id == "0"
    assert selection.options[0].name == "New"


def test_apply_actions_only_replacement_keeps_cached_fields() -> None:
    """Keep the cached name when Daikin's actions-only payload is applied."""
    schedule = Schedule.from_dict(
        {
            "modes": {
                "heating": {
                    "currentSchedule": {"value": "0", "values": ["0"]},
                    "schedules": {
                        "0": {
                            "name": {"value": "Weekday", "settable": True},
                            "meta": {"isReadOnly": False},
                            "actions": {"monday": {"07:00:00": {"roomTemperature": 20}}},
                        }
                    },
                }
            }
        }
    )
    replacement = {"0": {"actions": {}}}
    schedule.validate_replacement({"heating": replacement})

    assert schedule.apply_replacement("heating", replacement)

    definition = schedule.modes["heating"].raw_schedules["0"]
    assert definition["actions"] == {}
    assert definition["name"] == {"value": "Weekday", "settable": True}
    assert definition["meta"] == {"isReadOnly": False}
    assert schedule.selections[0].options[0].name == "Weekday"


def test_apply_replacement_without_schedule() -> None:
    """Report that nothing was applied without a schedule."""
    point = _point("mc80z", "domesticHotWaterTank")
    point.schedule = None
    state = ScheduleState(point)

    assert state.schedule_data == {}
    assert not state.apply_replacement("heating", {})


@pytest.mark.asyncio
async def test_replace_schedules_command() -> None:
    """Replace every schedule of a mode with Daikin's schedule PUT."""
    client = AsyncMock()
    schedule = ScheduleClient(client, "gateway-1", "domesticHotWaterTank")
    schedules = {"0": {"actions": {}}}

    await schedule.replace_schedules("heating", schedules)

    client.put_management_point.assert_awaited_once_with(
        "gateway-1",
        "domesticHotWaterTank",
        "schedule/heating/schedules",
        schedules,
    )
