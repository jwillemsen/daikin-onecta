"""Models returned by the Daikin Onecta API."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from mashumaro import DataClassDictMixin
from mashumaro.config import BaseConfig

from .exceptions import ScheduleValidationError, ScheduleValidationReason

_LOGGER = logging.getLogger(__name__)
_WARNED_MALFORMED_FIXED_MODES: set[tuple[str, str, str]] = set()

ENERGY_BLOCKS_PER_DAY = 12
ENERGY_BLOCK_HOURS = 2
# Daikin rolls its energy day over between about 00:30 and 01:30 local time,
# so before this time it is unknown whether the arrays describe yesterday.
ENERGY_DAY_ROLLOVER_SETTLED = time(3)


class OnectaModel(DataClassDictMixin):
    """Base model using Daikin API field aliases."""

    class Config(BaseConfig):
        """Mashumaro configuration."""

        omit_none = True


@dataclass(slots=True)
class SiteLocation(OnectaModel):
    """Location metadata reported for a Daikin site."""

    country_code: str | None = None
    place_id: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    level: str | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"country_code": "countryCode", "place_id": "placeID"}


@dataclass(slots=True)
class SiteUser(OnectaModel):
    """A user linked to a Daikin site."""

    id: str
    role: str | None = None


@dataclass(slots=True)
class Site(OnectaModel):
    """A Daikin site and its linked gateway devices and users."""

    id: str
    name: str | None = None
    role: str | None = None
    location: SiteLocation | None = None
    users: list[SiteUser] | None = None
    gateway_device_ids: list[str] | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"gateway_device_ids": "gatewayDevices"}

    @classmethod
    def __pre_deserialize__(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Reject malformed gateway-device IDs before they affect membership."""
        data = dict(data)
        gateway_devices = data.get("gatewayDevices")
        if gateway_devices is not None and (
            not isinstance(gateway_devices, list)
            or not all(isinstance(gateway_device_id, str) for gateway_device_id in gateway_devices)
        ):
            raise ValueError("gatewayDevices must be a list of strings")
        return data

    def has_gateway_device(self, gateway_device_id: str) -> bool | None:
        """Return whether the site's complete device list contains an ID.

        ``None`` preserves an absent ``gatewayDevices`` field as unknown rather
        than treating it as evidence that a gateway was removed.
        """
        if self.gateway_device_ids is None:
            return None
        return gateway_device_id in self.gateway_device_ids


@dataclass(slots=True)
class Characteristic[T](OnectaModel):
    """Common envelope used by Daikin management-point characteristics."""

    value: T
    settable: bool = False
    values: list[T] | None = None
    ref: str | None = None
    requires_reboot: bool | None = None
    min_value: int | float | None = None
    max_value: int | float | None = None
    step_value: int | float | None = None
    max_length: int | None = None
    unit: str | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {
            "requires_reboot": "requiresReboot",
            "min_value": "minValue",
            "max_value": "maxValue",
            "step_value": "stepValue",
            "max_length": "maxLength",
        }


@dataclass(slots=True)
class Setpoint(OnectaModel):
    """Temperature or offset setpoint."""

    value: int | float
    settable: bool = False
    min_value: int | float | None = None
    max_value: int | float | None = None
    step_value: int | float | None = None
    unit: str | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {
            "min_value": "minValue",
            "max_value": "maxValue",
            "step_value": "stepValue",
        }


@dataclass(slots=True)
class OperationModeSetpoints(OnectaModel):
    """Setpoints available for an operation mode."""

    setpoints: dict[str, Setpoint]


@dataclass(slots=True)
class TemperatureControl(OnectaModel):
    """Temperature control grouped by operation mode."""

    operation_modes: dict[str, OperationModeSetpoints]

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"operation_modes": "operationModes"}


@dataclass(slots=True)
class ScheduleOption(OnectaModel):
    """A configured schedule that can be selected."""

    id: str
    name: str


def _same_json(first: Any, second: Any) -> bool:
    """Return whether two JSON values are equal, telling booleans from numbers.

    Python treats True as equal to 1, so plain equality would let a changed
    flag such as meta.isReadOnly pass as unchanged.
    """
    if isinstance(first, bool) or isinstance(second, bool):
        return type(first) is type(second) and first == second
    if isinstance(first, Mapping) and isinstance(second, Mapping):
        return first.keys() == second.keys() and all(_same_json(first[key], second[key]) for key in first)
    if isinstance(first, list | tuple) and isinstance(second, list | tuple):
        return len(first) == len(second) and all(_same_json(a, b) for a, b in zip(first, second, strict=True))
    if isinstance(first, Mapping | list | tuple) or isinstance(second, Mapping | list | tuple):
        return False
    return bool(first == second)


def _typed_schedule_definitions(schedules: Mapping[Any, Any]) -> dict[str, dict[str, Any]]:
    """Return the typed view of raw schedule definitions, keyed by schedule ID."""
    typed_schedules: dict[str, dict[str, Any]] = {}
    for schedule_id, schedule_data in schedules.items():
        if not isinstance(schedule_id, str) or not isinstance(schedule_data, Mapping):
            continue
        schedule: dict[str, Any] = {"settable": bool(schedule_data.get("settable", False))}
        schedule_meta = schedule_data.get("meta")
        read_only = (
            schedule_meta.get("isReadOnly") if isinstance(schedule_meta, Mapping) else schedule_data.get("read_only")
        )
        schedule["read_only"] = read_only is True
        schedule_name = schedule_data.get("name")
        if isinstance(schedule_name, Mapping) and isinstance(schedule_name.get("value"), str):
            schedule["name"] = dict(schedule_name)
        typed_schedules[schedule_id] = schedule
    return typed_schedules


@dataclass(slots=True)
class ScheduleDefinition(OnectaModel):
    """One named schedule available for a schedule mode."""

    name: Characteristic[str] | None = None
    settable: bool = False
    # Daikin marks schedules that cannot be changed with meta.isReadOnly.
    read_only: bool = False


@dataclass(slots=True)
class ScheduleMode(OnectaModel):
    """Schedule selection and definitions for one Daikin operation mode."""

    current_schedule: Characteristic[str] | None = None
    enabled: Characteristic[bool] | None = None
    schedules: dict[str, ScheduleDefinition] = field(default_factory=dict)
    raw_schedules: dict[str, Any] = field(default_factory=dict, repr=False)
    # Action types a schedule of this mode may set, from meta.actionTypes.
    # None when the cloud does not report them.
    action_types: list[str] | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"current_schedule": "currentSchedule"}

    def validate_replacement(self, mode: str, schedules: Any) -> None:
        """Check schedules that would replace every schedule of this mode.

        Daikin replaces the whole mode, so every schedule ID must be present.
        Read-only schedules must be unchanged, every schedule needs its
        actions, and when the mode lists its action types each action may only
        set those. Raises ScheduleValidationError otherwise.
        """
        # Daikin replaces the whole mode, so every schedule ID the cloud knows,
        # whether advertised, active or in the raw definitions, needs a usable
        # definition the caller could have passed back.
        known_ids: list[Any] = [*self.raw_schedules]
        if self.current_schedule is not None:
            known_ids += [*(self.current_schedule.values or []), self.current_schedule.value]
        for schedule_id in known_ids:
            if schedule_id not in self.schedules:
                raise ScheduleValidationError(
                    ScheduleValidationReason.UNAVAILABLE, mode=mode, schedule_id=str(schedule_id)
                )
        if not isinstance(schedules, Mapping) or any(
            not isinstance(definition, Mapping) for definition in schedules.values()
        ):
            raise ScheduleValidationError(ScheduleValidationReason.INVALID, mode=mode)
        for schedule_id in schedules:
            if schedule_id not in self.schedules:
                raise ScheduleValidationError(ScheduleValidationReason.INVALID, mode=mode, schedule_id=str(schedule_id))
        for schedule_id, definition in self.schedules.items():
            if schedule_id not in schedules:
                raise ScheduleValidationError(ScheduleValidationReason.INCOMPLETE, mode=mode, schedule_id=schedule_id)
            if definition.read_only and not _same_json(schedules[schedule_id], self.raw_schedules.get(schedule_id)):
                raise ScheduleValidationError(ScheduleValidationReason.READ_ONLY, mode=mode, schedule_id=schedule_id)
        for schedule_id, definition in schedules.items():
            self._validate_actions(mode, schedule_id, definition.get("actions"))

    def _validate_actions(self, mode: str, schedule_id: str, actions: Any) -> None:
        """Check the day, time and action structure and the action types."""
        if not isinstance(actions, Mapping) or any(
            not isinstance(moments, Mapping) or any(not isinstance(action, Mapping) for action in moments.values())
            for moments in actions.values()
        ):
            raise ScheduleValidationError(ScheduleValidationReason.INVALID, mode=mode, schedule_id=schedule_id)
        if self.action_types is None:
            return
        for moments in actions.values():
            for action in moments.values():
                for action_type in action:
                    if action_type not in self.action_types:
                        raise ScheduleValidationError(
                            ScheduleValidationReason.UNSUPPORTED_ACTION,
                            mode=mode,
                            schedule_id=schedule_id,
                            action_type=str(action_type),
                        )


@dataclass(slots=True)
class ScheduleSelection(OnectaModel):
    """Schedule selection state for one Daikin schedule mode."""

    mode: str
    selected: str
    options: list[ScheduleOption]
    enabled: bool
    enabled_settable: bool

    @property
    def current_option(self) -> str | None:
        """Return the readable name of the selected schedule."""
        if not self.enabled:
            return None
        return next((option.name for option in self.options if option.id == self.selected), self.selected)


@dataclass(slots=True)
class Schedule(OnectaModel):
    """Schedule data used to select a configured schedule."""

    current_mode: Characteristic[str] | None = None
    modes: dict[str, ScheduleMode] = field(default_factory=dict)

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"current_mode": "currentMode"}

    @classmethod
    def __pre_deserialize__(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Ignore malformed optional schedule modes from cloud responses."""
        data = dict(data)
        modes = data.get("modes")
        if not isinstance(modes, dict):
            data["modes"] = {}
            return data

        valid_modes: dict[str, dict[str, Any]] = {}
        for mode_name, mode_data in modes.items():
            if not isinstance(mode_name, str) or not isinstance(mode_data, dict):
                continue
            current = mode_data.get("currentSchedule", mode_data.get("current_schedule"))
            if not isinstance(current, dict):
                continue
            selected = current.get("value")
            available = current.get("values")
            if not isinstance(selected, str) or not isinstance(available, list):
                continue

            current = dict(current)
            current["values"] = [schedule_id for schedule_id in available if isinstance(schedule_id, str)]
            mode: dict[str, Any] = {"currentSchedule": current}
            if isinstance(enabled := mode_data.get("enabled"), dict) and isinstance(enabled.get("value"), bool):
                mode["enabled"] = enabled
            meta = mode_data.get("meta")
            action_types = meta.get("actionTypes") if isinstance(meta, dict) else mode_data.get("action_types")
            if isinstance(action_types, dict | list):
                mode["action_types"] = [action_type for action_type in action_types if isinstance(action_type, str)]
            if isinstance(schedules := mode_data.get("schedules"), dict):
                # Keep the complete API schedule definitions for callers that
                # need to export, edit, and replace schedules. The typed view
                # below intentionally remains limited to schedule selection.
                raw_schedules = mode_data.get("raw_schedules")
                mode["raw_schedules"] = raw_schedules if isinstance(raw_schedules, dict) else schedules
                mode["schedules"] = _typed_schedule_definitions(schedules)
            valid_modes[mode_name] = mode
        data["modes"] = valid_modes
        return data

    @property
    def selections(self) -> list[ScheduleSelection]:
        """Return selectable schedules without exposing schedule actions."""
        result: list[ScheduleSelection] = []
        for mode, mode_data in self.modes.items():
            current = mode_data.current_schedule
            if current is None:
                continue
            options: list[ScheduleOption] = []
            for schedule_id in current.values or []:
                schedule_data = mode_data.schedules.get(schedule_id)
                name = schedule_data.name.value if schedule_data and schedule_data.name else None
                options.append(ScheduleOption(id=schedule_id, name=name or schedule_id))
            result.append(
                ScheduleSelection(
                    mode=mode,
                    selected=current.value,
                    options=options,
                    enabled=mode_data.enabled.value if mode_data.enabled is not None else False,
                    enabled_settable=mode_data.enabled.settable if mode_data.enabled is not None else False,
                )
            )
        return result

    def apply_selection(self, mode: str, schedule_id: str, *, enabled: bool) -> bool:
        """Apply a successful schedule-selection command to the local model."""
        schedule_mode = self.modes.get(mode)
        if schedule_mode is None or schedule_mode.current_schedule is None:
            return False
        schedule_mode.current_schedule.value = schedule_id
        if schedule_mode.enabled is not None:
            schedule_mode.enabled.value = enabled
        return True

    def validate_replacement(self, replacement: Any) -> None:
        """Check schedules per mode that would replace the current ones."""
        if not isinstance(replacement, Mapping):
            raise ScheduleValidationError(ScheduleValidationReason.INVALID)
        for mode, schedules in replacement.items():
            schedule_mode = self.modes.get(mode)
            if schedule_mode is None:
                raise ScheduleValidationError(ScheduleValidationReason.INVALID, mode=str(mode))
            schedule_mode.validate_replacement(mode, schedules)

    def apply_replacement(self, mode: str, schedules: Mapping[str, Any]) -> bool:
        """Apply a successful schedule replacement to the local model."""
        schedule_mode = self.modes.get(mode)
        if schedule_mode is None:
            return False
        # Daikin's documented payload can carry only the actions, so a field
        # the payload leaves out, such as the name, keeps its cached value.
        cached = schedule_mode.raw_schedules
        schedule_mode.raw_schedules = {
            schedule_id: {
                **(deepcopy(cached[schedule_id]) if isinstance(cached.get(schedule_id), Mapping) else {}),
                **deepcopy(dict(definition)),
            }
            for schedule_id, definition in schedules.items()
        }
        # Keep the typed view, and so the selection names, in step with the
        # replaced definitions.
        schedule_mode.schedules = {
            schedule_id: ScheduleDefinition.from_dict(definition)
            for schedule_id, definition in _typed_schedule_definitions(schedule_mode.raw_schedules).items()
        }
        return True


@dataclass(slots=True)
class HolidayMode(OnectaModel):
    """Holiday mode state."""

    enabled: bool
    start_date: str | None = None
    end_date: str | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"start_date": "startDate", "end_date": "endDate"}


@dataclass(slots=True)
class SensoryData(OnectaModel):
    """Named sensor characteristics exposed by a management point."""

    room_temperature: Characteristic[int | float] | None = None
    outdoor_temperature: Characteristic[int | float] | None = None
    leaving_water_temperature: Characteristic[int | float] | None = None
    tank_temperature: Characteristic[int | float] | None = None
    room_humidity: Characteristic[int | float] | None = None
    pm1_concentration: Characteristic[int | float] | None = None
    pm25_concentration: Characteristic[int | float] | None = None
    pm10_concentration: Characteristic[int | float] | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {
            "room_temperature": "roomTemperature",
            "outdoor_temperature": "outdoorTemperature",
            "leaving_water_temperature": "leavingWaterTemperature",
            "tank_temperature": "tankTemperature",
            "room_humidity": "roomHumidity",
            "pm1_concentration": "pm1Concentration",
            "pm25_concentration": "pm25Concentration",
            "pm10_concentration": "pm10Concentration",
        }

    def characteristic(self, name: str) -> Characteristic[int | float] | None:
        """Return one sensory characteristic by its Daikin API name."""
        attributes = {
            "roomTemperature": self.room_temperature,
            "outdoorTemperature": self.outdoor_temperature,
            "leavingWaterTemperature": self.leaving_water_temperature,
            "tankTemperature": self.tank_temperature,
            "roomHumidity": self.room_humidity,
            "pm1Concentration": self.pm1_concentration,
            "pm25Concentration": self.pm25_concentration,
            "pm10Concentration": self.pm10_concentration,
        }
        return attributes.get(name)


@dataclass(slots=True)
class _IntegerFixedMode(OnectaModel):
    """Integer fixed fan mode with optional range metadata."""

    value: int
    settable: bool = False
    min_value: int | None = None
    max_value: int | None = None
    step_value: int | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {
            "min_value": "minValue",
            "max_value": "maxValue",
            "step_value": "stepValue",
        }

    @classmethod
    def __pre_deserialize__(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Reject fractional fixed-mode values instead of truncating them."""
        if invalid_field := _invalid_integer_fixed_mode_field(data):
            raise ValueError(f"{invalid_field} must be an integer")
        return data


@dataclass(slots=True)
class FanSpeedMode(_IntegerFixedMode):
    """Integer fan-speed mode."""


def _without_invalid_integer_modes(data: dict[str, Any], *, control: str) -> dict[str, Any]:
    """Ignore malformed fixed-mode entries without rejecting their device."""
    data = dict(data)
    modes = data.get("modes")
    if not isinstance(modes, dict):
        return data

    valid_modes: dict[str, Any] = {}
    for name, mode in modes.items():
        mode_name = str(name)
        invalid_field = _invalid_integer_fixed_mode_field(mode) if isinstance(mode, dict) else None
        if isinstance(mode, dict) and invalid_field is None:
            valid_modes[name] = mode
            continue

        warning_key = (control, mode_name, invalid_field or "definition")
        if warning_key not in _WARNED_MALFORMED_FIXED_MODES:
            _WARNED_MALFORMED_FIXED_MODES.add(warning_key)
            _LOGGER.warning(
                "Ignoring malformed fixed %s mode %s (invalid %s)",
                control,
                mode_name,
                invalid_field or "definition",
            )
    data["modes"] = valid_modes
    return data


def _invalid_integer_fixed_mode_field(data: dict[str, Any]) -> str | None:
    """Return the first fixed-mode field that is not a whole number."""
    for key in ("value", "minValue", "maxValue", "stepValue"):
        value = data.get(key)
        if key == "value" and value is None:
            return key
        if value is None:
            continue
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or (isinstance(value, float) and not value.is_integer())
        ):
            return key
    return None


@dataclass(slots=True)
class FanSpeed(OnectaModel):
    """Fan-speed selection for an operation mode."""

    current_mode: Characteristic[str]
    modes: dict[str, FanSpeedMode] | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"current_mode": "currentMode"}

    @classmethod
    def __pre_deserialize__(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Ignore malformed fixed-speed entries without rejecting the device."""
        return _without_invalid_integer_modes(data, control="fan speed")


@dataclass(slots=True)
class FanDirectionMode(_IntegerFixedMode):
    """Integer louvre position for a fan direction mode."""


@dataclass(slots=True)
class FanDirectionAxis(OnectaModel):
    """Fan-direction selection for one axis."""

    current_mode: Characteristic[str]
    modes: dict[str, FanDirectionMode] | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"current_mode": "currentMode"}

    @classmethod
    def __pre_deserialize__(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Ignore malformed fixed-direction entries without rejecting the device."""
        return _without_invalid_integer_modes(data, control="fan direction")


@dataclass(slots=True)
class FanDirection(OnectaModel):
    """Horizontal and vertical fan-direction controls."""

    horizontal: FanDirectionAxis | None = None
    vertical: FanDirectionAxis | None = None


@dataclass(slots=True)
class FanOperationMode(OnectaModel):
    """Fan controls for one HVAC operation mode."""

    fan_speed: FanSpeed | None = None
    fan_direction: FanDirection | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"fan_speed": "fanSpeed", "fan_direction": "fanDirection"}


@dataclass(slots=True)
class FanControl(OnectaModel):
    """Fan controls grouped by HVAC or air-purification operation mode."""

    operation_modes: dict[str, FanOperationMode] | None = None
    air_purification_modes: dict[str, FanOperationMode] | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {
            "operation_modes": "operationModes",
            "air_purification_modes": "airPurificationModes",
        }


@dataclass(slots=True)
class ConsumptionSeries(OnectaModel):
    """Consumption values for the API day, week, and month buckets."""

    day: list[int | float | None] | None = None
    week: list[int | float | None] | None = None
    month: list[int | float | None] | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {"day": "d", "week": "w", "month": "m"}


@dataclass(slots=True)
class ConsumptionByPurpose(OnectaModel):
    """Consumption series split by heating and cooling."""

    heating: ConsumptionSeries | None = None
    cooling: ConsumptionSeries | None = None


@dataclass(slots=True)
class ConsumptionSource(ConsumptionByPurpose):
    """Consumption for one energy source."""

    unit: str | None = None


@dataclass(slots=True)
class ConsumptionData(OnectaModel):
    """Energy data grouped by energy source."""

    electrical: ConsumptionSource | None = None
    gas: ConsumptionSource | None = None
    thermal: ConsumptionSource | None = None


@dataclass(slots=True)
class ManagementPoint(OnectaModel):
    """A Daikin management point.

    Simple characteristics use the common typed envelope. Complex trees are
    modeled separately when their structure is stable across device families.
    """

    embedded_id: str
    management_point_type: str
    management_point_category: str | None = None
    management_point_sub_type: str | None = None
    name: Characteristic[str] | None = None
    operation_mode: Characteristic[str] | None = None
    on_off_mode: Characteristic[str] | None = None
    software_version: Characteristic[str] | None = None
    firmware_version: Characteristic[str] | None = None
    eeprom_version: Characteristic[str] | None = None
    model_info: Characteristic[str] | None = None
    serial_number: Characteristic[str] | None = None
    error_code: Characteristic[str] | None = None
    is_in_error_state: Characteristic[bool] | None = None
    is_in_warning_state: Characteristic[bool] | None = None
    is_in_caution_state: Characteristic[bool] | None = None
    is_firmware_update_supported: Characteristic[bool] | None = None
    firmware_update: Characteristic[dict[str, Any]] | None = None
    firmware_update_status: Characteristic[str] | None = None
    temperature_control: Characteristic[TemperatureControl] | None = None
    sensory_data: Characteristic[SensoryData] | None = None
    fan_control: Characteristic[FanControl] | None = None
    schedule: Characteristic[Schedule] | None = None
    consumption_data: Characteristic[ConsumptionData] | None = None
    output_data: Characteristic[ConsumptionData] | None = None
    holiday_mode: Characteristic[HolidayMode] | None = None
    characteristics: dict[str, Characteristic[Any]] = field(default_factory=dict)

    @classmethod
    def __pre_deserialize__(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Collect unmodeled simple characteristics before deserialization."""
        data = dict(data)
        known = {
            "embeddedId",
            "managementPointType",
            "managementPointCategory",
            "managementPointSubType",
            "name",
            "operationMode",
            "onOffMode",
            "softwareVersion",
            "firmwareVersion",
            "eepromVersion",
            "modelInfo",
            "serialNumber",
            "errorCode",
            "isInErrorState",
            "isInWarningState",
            "isInCautionState",
            "isFirmwareUpdateSupported",
            "firmwareUpdate",
            "firmwareUpdateStatus",
            "temperatureControl",
            "sensoryData",
            "fanControl",
            "schedule",
            "consumptionData",
            "outputData",
            "holidayMode",
        }
        data["characteristics"] = {
            name: value
            for name, value in data.items()
            if name not in known
            and isinstance(value, dict)
            and "value" in value
            and not isinstance(value["value"], dict)
        }
        return data

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {
            "embedded_id": "embeddedId",
            "management_point_type": "managementPointType",
            "management_point_category": "managementPointCategory",
            "management_point_sub_type": "managementPointSubType",
            "operation_mode": "operationMode",
            "on_off_mode": "onOffMode",
            "software_version": "softwareVersion",
            "firmware_version": "firmwareVersion",
            "eeprom_version": "eepromVersion",
            "model_info": "modelInfo",
            "serial_number": "serialNumber",
            "error_code": "errorCode",
            "is_in_error_state": "isInErrorState",
            "is_in_warning_state": "isInWarningState",
            "is_in_caution_state": "isInCautionState",
            "is_firmware_update_supported": "isFirmwareUpdateSupported",
            "firmware_update": "firmwareUpdate",
            "firmware_update_status": "firmwareUpdateStatus",
            "temperature_control": "temperatureControl",
            "sensory_data": "sensoryData",
            "fan_control": "fanControl",
            "consumption_data": "consumptionData",
            "output_data": "outputData",
            "holiday_mode": "holidayMode",
        }

    def characteristic(self, name: str) -> Characteristic[Any] | None:
        """Return a characteristic by its Daikin API name."""
        modeled = {
            "name": self.name,
            "operationMode": self.operation_mode,
            "onOffMode": self.on_off_mode,
            "softwareVersion": self.software_version,
            "firmwareVersion": self.firmware_version,
            "eepromVersion": self.eeprom_version,
            "modelInfo": self.model_info,
            "serialNumber": self.serial_number,
            "errorCode": self.error_code,
            "isInErrorState": self.is_in_error_state,
            "isInWarningState": self.is_in_warning_state,
            "isInCautionState": self.is_in_caution_state,
            "isFirmwareUpdateSupported": self.is_firmware_update_supported,
            "firmwareUpdateStatus": self.firmware_update_status,
        }
        return modeled.get(name) or self.characteristics.get(name)

    def simple_characteristics(self) -> dict[str, Characteristic[Any]]:
        """Return scalar/list-valued characteristics for entity discovery."""
        result = dict(self.characteristics)
        for name in (
            "name",
            "operationMode",
            "onOffMode",
            "softwareVersion",
            "firmwareVersion",
            "eepromVersion",
            "modelInfo",
            "serialNumber",
            "errorCode",
            "isInErrorState",
            "isInWarningState",
            "isInCautionState",
            "isFirmwareUpdateSupported",
            "firmwareUpdateStatus",
        ):
            characteristic = self.characteristic(name)
            if characteristic is not None:
                result[name] = characteristic
        return result

    def scalar_characteristics(self) -> dict[str, Characteristic[Any]]:
        """Return every scalar characteristic suitable for generic discovery."""
        return self.simple_characteristics()

    def scalar_characteristic(self, name: str) -> Characteristic[Any] | None:
        """Return one scalar characteristic by its Daikin API name."""
        return self.scalar_characteristics().get(name)

    def sensory_characteristic(self, name: str) -> Characteristic[int | float] | None:
        """Return one sensory characteristic by its Daikin API name."""
        sensory_data = self.sensory_data
        return sensory_data.value.characteristic(name) if sensory_data is not None else None

    @property
    def model(self) -> str | None:
        """Return the management point's model identifier, when reported."""
        return self.model_info.value if self.model_info is not None else None

    @property
    def serial(self) -> str | None:
        """Return the management point's serial number, when reported."""
        return self.serial_number.value if self.serial_number is not None else None

    @property
    def version(self) -> str | None:
        """Return the best available software version for the management point."""
        for characteristic in (
            self.software_version,
            self.firmware_version,
            self.eeprom_version,
        ):
            if characteristic is not None and characteristic.value:
                return characteristic.value
        return None

    @property
    def climate_control(self) -> ClimateControl | None:
        """Return the typed climate-control view for this management point."""
        if self.management_point_type != "climateControl":
            return None
        return ClimateControl(self)

    @property
    def air_purification(self) -> AirPurification | None:
        """Return the typed air-purification view when supported."""
        if self.management_point_type != "climateControl" or self.characteristic("airPurificationMode") is None:
            return None
        return AirPurification(self)

    @property
    def domestic_hot_water(self) -> DomesticHotWater | None:
        """Return the typed domestic-hot-water view for this management point."""
        if self.management_point_type not in {
            "domesticHotWaterTank",
            "domesticHotWaterFlowThrough",
        }:
            return None
        return DomesticHotWater(self)

    @property
    def schedule_state(self) -> ScheduleState | None:
        """Return the typed schedule state when the point exposes schedules."""
        return ScheduleState(self) if self.schedule is not None else None

    @property
    def firmware(self) -> Firmware | None:
        """Return typed firmware state when the point exposes firmware data."""
        if not any(
            (
                self.firmware_version,
                self.software_version,
                self.is_firmware_update_supported,
                self.firmware_update,
                self.firmware_update_status,
            )
        ):
            return None
        return Firmware(self)

    @property
    def consumption(self) -> EnergyData | None:
        """Return typed consumed-energy data when reported."""
        return EnergyData(self.consumption_data.value) if self.consumption_data else None

    @property
    def energy_output(self) -> EnergyData | None:
        """Return typed generated-energy data when reported."""
        return EnergyData(self.output_data.value) if self.output_data else None

    @property
    def energy_aggregates(self) -> list[EnergyAggregate]:
        """Return every energy aggregate reported by this management point."""
        result: list[EnergyAggregate] = []
        for data_type, energy_data in (("consumption", self.consumption), ("output", self.energy_output)):
            if energy_data is not None:
                result.extend(energy_data.aggregates(data_type))
        return result


@dataclass(frozen=True, slots=True)
class ClimateControl:
    """Read typed climate-control state from a management point.

    This view exposes Daikin's native capabilities. Consumers remain
    responsible for mapping those values to their own domain models.
    """

    management_point: ManagementPoint

    @property
    def operation_mode(self) -> Characteristic[str] | None:
        """Return the native operation-mode characteristic."""
        return self.management_point.operation_mode

    @property
    def on_off_mode(self) -> Characteristic[str] | None:
        """Return the power characteristic."""
        return self.management_point.on_off_mode

    @property
    def current_operation_mode(self) -> str | None:
        """Return the current Daikin operation-mode value."""
        operation_mode = self.operation_mode
        return operation_mode.value if operation_mode is not None else None

    @property
    def operation_modes(self) -> list[str]:
        """Return all advertised Daikin operation modes, including the current mode."""
        operation_mode = self.operation_mode
        if operation_mode is None:
            return []
        modes = list(operation_mode.values or [])
        if operation_mode.value not in modes:
            modes.append(operation_mode.value)
        return modes

    def setpoint(self, target: str, operation_mode: str | None = None) -> Setpoint | None:
        """Return a temperature target for a native operation mode."""
        temperature_control = self.management_point.temperature_control
        if temperature_control is None:
            return None
        mode = operation_mode or self.current_operation_mode
        if mode is None:
            return None
        mode_setpoints = temperature_control.value.operation_modes.get(mode)
        if mode_setpoints is None:
            return None
        return mode_setpoints.setpoints.get(target)

    @property
    def setpoint_types(self) -> list[str]:
        """Return the distinct target names advertised across operation modes."""
        temperature_control = self.management_point.temperature_control
        if temperature_control is None:
            return []
        return list(
            dict.fromkeys(
                target for mode in temperature_control.value.operation_modes.values() for target in mode.setpoints
            )
        )

    def sensory_data(self, target: str) -> Characteristic[int | float] | None:
        """Return a sensory characteristic by its Daikin target name."""
        sensory_data = self.management_point.sensory_data
        if sensory_data is None:
            return None
        attributes = {
            "roomTemperature": "room_temperature",
            "outdoorTemperature": "outdoor_temperature",
            "leavingWaterTemperature": "leaving_water_temperature",
            "tankTemperature": "tank_temperature",
            "roomHumidity": "room_humidity",
            "pm1Concentration": "pm1_concentration",
            "pm25Concentration": "pm25_concentration",
            "pm10Concentration": "pm10_concentration",
        }
        attribute = attributes.get(target)
        return getattr(sensory_data.value, attribute) if attribute is not None else None

    def current_temperature(self, target: str) -> int | float | None:
        """Return the sensed temperature corresponding to a target.

        ONECTA reports the current leaving-water temperature for the
        ``leavingWaterOffset`` target rather than a separate offset sensor.
        """
        sensory_data = self.sensory_data(target)
        if sensory_data is None and target == "leavingWaterOffset":
            sensory_data = self.sensory_data("leavingWaterTemperature")
        return sensory_data.value if sensory_data is not None else None

    def fan_operation(self, operation_mode: str | None = None) -> FanOperationMode | None:
        """Return fan controls for a native operation mode."""
        fan_control = self.management_point.fan_control
        mode = operation_mode or self.current_operation_mode
        if fan_control is None or mode is None:
            return None
        return (fan_control.value.operation_modes or {}).get(mode)

    def mode_characteristic(self, name: str) -> Characteristic[Any] | None:
        """Return a named Daikin mode characteristic by its API name."""
        if name == "holidayMode":
            return self.management_point.holiday_mode
        return self.management_point.characteristic(name)


@dataclass(frozen=True, slots=True)
class AirPurification:
    """Read typed air-purification state from a management point."""

    management_point: ManagementPoint

    @property
    def power(self) -> Characteristic[str] | None:
        """Return the power characteristic."""
        return self.management_point.on_off_mode

    @property
    def mode(self) -> Characteristic[str] | None:
        """Return the native air-purification mode characteristic."""
        return self.management_point.characteristic("airPurificationMode")

    @property
    def modes(self) -> list[str]:
        """Return all advertised native air-purification modes."""
        mode = self.mode
        if mode is None:
            return []
        modes = list(mode.values or [])
        if mode.value not in modes:
            modes.append(mode.value)
        return modes

    def fan_operation(self, mode: str | None = None) -> FanOperationMode | None:
        """Return fan controls for a native air-purification mode."""
        fan_control = self.management_point.fan_control
        active_mode = mode or (self.mode.value if self.mode is not None else None)
        if fan_control is None or active_mode is None:
            return None
        return (fan_control.value.air_purification_modes or {}).get(active_mode)


@dataclass(frozen=True, slots=True)
class EnergyData:
    """Read Daikin's rolling energy history without exposing API trees."""

    data: ConsumptionData

    def aggregates(self, data_type: str) -> list[EnergyAggregate]:
        """Return every energy aggregate available from this energy data."""
        result: list[EnergyAggregate] = []
        for source in ("electrical", "gas", "thermal"):
            for operation_mode in ("heating", "cooling"):
                for period in ("day", "week", "month"):
                    if self.values(source, operation_mode, period) is None:
                        continue
                    result.append(EnergyAggregate(self, data_type, source, operation_mode, period))
                    if period == "month":
                        result.append(EnergyAggregate(self, data_type, source, operation_mode, "year"))
        return result

    def source(self, name: str) -> ConsumptionSource | None:
        """Return an energy source such as electrical, gas, or thermal."""
        return getattr(self.data, name, None)

    def series(self, source: str, purpose: str) -> ConsumptionSeries | None:
        """Return the rolling series for a source and purpose."""
        energy_source = self.source(source)
        return getattr(energy_source, purpose, None) if energy_source else None

    def values(self, source: str, purpose: str, period: str) -> list[int | float | None] | None:
        """Return raw day, week, or month values for an energy series."""
        series = self.series(source, purpose)
        return getattr(series, period, None) if series else None

    def current_total(self, source: str, purpose: str, period: str, *, month: int | None = None) -> float | None:
        """Return Daikin's current rolling total for a period.

        Daily, weekly, and yearly arrays hold the previous period first and the
        current period second. Monthly values require the caller's calendar
        month because Daikin stores the current year's months in one array.
        """
        raw_period = "month" if period in {"month", "year"} else period
        values = self.values(source, purpose, raw_period)
        if values is None:
            return None
        normalized = [0 if value is None else value for value in values]
        if period == "week":
            values_to_sum = normalized[7:]
        elif period == "month":
            if month is None or not 1 <= month <= 12:
                return None
            values_to_sum = normalized[11 + month : 12 + month]
        else:
            values_to_sum = normalized[12:]
        return round(sum(values_to_sum), 3)

    def current_day(
        self, source: str, purpose: str, now: datetime, *, observed_at: datetime | None = None
    ) -> date | None:
        """Return the local day that the second half of the day array describes.

        ``now`` must be in the installation's time zone, see
        ``GatewayDevice.time_zone``. Daikin publishes the 22:00-24:00 block only
        after its own day rollover, some time after midnight, so the day is
        unknown until ``ENERGY_DAY_ROLLOVER_SETTLED``. After that, the last day
        reported in the weekly array must be today; otherwise the data is stale,
        for example because the gateway stopped reporting, and None is returned.

        The weekly array cannot tell this week from a week that is a whole
        number of weeks ago. Pass ``observed_at``, for example
        ``GatewayDevice.updated_at``, to also return None when the data was not
        updated on the local day of ``now``. Without it, data that is exactly
        whole weeks old is dated as today.
        """
        if now.time() < ENERGY_DAY_ROLLOVER_SETTLED:
            return None
        today = now.date()
        if observed_at is not None and observed_at.astimezone(now.tzinfo).date() != today:
            return None
        week = self.values(source, purpose, "week")
        if week is not None:
            if len(week) != 14:
                return None
            # The second half is this week, Monday first, with null future days.
            reported = [index for index, value in enumerate(week[7:]) if value is not None]
            if not reported or reported[-1] != today.weekday():
                return None
        return today

    def day_blocks(
        self, source: str, purpose: str, now: datetime, *, observed_at: datetime | None = None
    ) -> list[EnergyBlock] | None:
        """Return the reported two-hour blocks of yesterday and today.

        Each block starts at its local wall-clock time in the time zone of
        ``now``, which must be the installation's time zone. Blocks Daikin has
        not reported yet are left out. Returns None when the series has no day
        array or when ``current_day`` cannot tell which day it describes; pass
        ``observed_at`` as described there.
        """
        values = self.values(source, purpose, "day")
        if values is None or len(values) != 2 * ENERGY_BLOCKS_PER_DAY:
            return None
        if (today := self.current_day(source, purpose, now, observed_at=observed_at)) is None:
            return None
        yesterday = today - timedelta(days=1)
        return [
            EnergyBlock(
                start=datetime.combine(
                    yesterday if index < ENERGY_BLOCKS_PER_DAY else today,
                    time((index % ENERGY_BLOCKS_PER_DAY) * ENERGY_BLOCK_HOURS),
                    tzinfo=now.tzinfo,
                ),
                value=float(value),
            )
            for index, value in enumerate(values)
            if value is not None
        ]


@dataclass(frozen=True, slots=True)
class EnergyBlock:
    """Energy reported for one two-hour block of the installation's local day."""

    start: datetime
    value: float


@dataclass(frozen=True, slots=True)
class EnergyAggregate:
    """One available energy aggregate from a management point."""

    _energy_data: EnergyData
    data_type: str
    source: str
    operation_mode: str
    period: str

    def current_total(self, *, month: int | None = None) -> float | None:
        """Return this aggregate's current total."""
        return self._energy_data.current_total(
            self.source,
            self.operation_mode,
            self.period,
            month=month,
        )


@dataclass(frozen=True, slots=True)
class DomesticHotWater:
    """Read typed domestic-hot-water state from a management point."""

    management_point: ManagementPoint

    @property
    def power(self) -> Characteristic[str] | None:
        """Return the on/off characteristic."""
        return self.management_point.on_off_mode

    @property
    def powerful_mode(self) -> Characteristic[Any] | None:
        """Return the optional powerful-mode characteristic."""
        return self.management_point.characteristic("powerfulMode")

    @property
    def temperature(self) -> Setpoint | None:
        """Return the domestic-hot-water heating target."""
        control = self.management_point.temperature_control
        if control is None:
            return None
        heating = control.value.operation_modes.get("heating")
        return heating.setpoints.get("domesticHotWaterTemperature") if heating is not None else None

    @property
    def current_temperature(self) -> int | float | None:
        """Return the tank temperature when it is reported."""
        sensory = self.management_point.sensory_data
        tank = sensory.value.tank_temperature if sensory is not None else None
        return tank.value if tank is not None else None


@dataclass(frozen=True, slots=True)
class ScheduleState:
    """Read typed schedule state from a management point."""

    management_point: ManagementPoint

    @property
    def selections(self) -> list[ScheduleSelection]:
        """Return all configured schedule selections."""
        schedule = self.management_point.schedule
        return schedule.value.selections if schedule is not None else []

    @property
    def active_selection(self) -> ScheduleSelection | None:
        """Return the selection for the active schedule mode."""
        schedule = self.management_point.schedule
        if schedule is None or schedule.value.current_mode is None:
            return None
        mode = schedule.value.current_mode.value
        return next((item for item in self.selections if item.mode == mode), None)

    def apply_selection(self, mode: str, schedule_id: str, *, enabled: bool) -> bool:
        """Apply a successful schedule-selection command to the local state."""
        schedule = self.management_point.schedule
        return schedule.value.apply_selection(mode, schedule_id, enabled=enabled) if schedule is not None else False

    @property
    def schedule_data(self) -> dict[str, dict[str, Any]]:
        """Return a copy of the full schedule definitions, keyed by mode."""
        schedule = self.management_point.schedule
        if schedule is None:
            return {}
        return {mode: deepcopy(mode_data.raw_schedules) for mode, mode_data in schedule.value.modes.items()}

    def validate_replacement(self, replacement: Any) -> None:
        """Check schedules per mode before replacing them with ScheduleClient.

        Raises ScheduleValidationError when the point has no schedule, the
        schedule cannot be changed, or the data would be refused or would
        delete schedules.
        """
        schedule = self.management_point.schedule
        if schedule is None or not schedule.settable:
            raise ScheduleValidationError(ScheduleValidationReason.UNAVAILABLE)
        schedule.value.validate_replacement(replacement)

    def apply_replacement(self, mode: str, schedules: Mapping[str, Any]) -> bool:
        """Apply a successful schedule replacement to the local state."""
        schedule = self.management_point.schedule
        return schedule.value.apply_replacement(mode, schedules) if schedule is not None else False


@dataclass(frozen=True, slots=True)
class Firmware:
    """Read typed firmware-update state from a management point."""

    management_point: ManagementPoint

    @property
    def installed_version(self) -> str | None:
        """Return the installed firmware or software version."""
        installed = self.management_point.firmware_version or self.management_point.software_version
        return installed.value if installed is not None else None

    @property
    def has_installed_version(self) -> bool:
        """Return whether the management point reports installed firmware."""
        return self.installed_version is not None

    @property
    def update_supported(self) -> bool:
        """Return whether the cloud allows firmware installation."""
        supported = self.management_point.is_firmware_update_supported
        return bool(supported.value) if supported is not None else False

    @property
    def offered_update(self) -> FirmwareOffer | None:
        """Return typed metadata for the optional offered firmware."""
        update = self.management_point.firmware_update
        return FirmwareOffer.from_data(update.value) if update is not None else None

    @property
    def firmware_id(self) -> str | None:
        """Return the install target ID for the offered update."""
        update = self.offered_update
        return update.firmware_id if update is not None else None

    @property
    def in_progress(self) -> bool:
        """Return whether a firmware installation is in progress."""
        status = self.management_point.firmware_update_status
        return status is not None and status.value == "in-progress"

    @property
    def has_update_status(self) -> bool:
        """Return whether the cloud reports firmware-update status."""
        return self.management_point.firmware_update_status is not None


@dataclass(frozen=True, slots=True)
class FirmwareOffer:
    """Metadata for firmware offered by the Daikin cloud."""

    firmware_id: str | None
    version: str | None
    description: str | None
    update_type: str | None

    @classmethod
    def from_data(cls, data: Any) -> FirmwareOffer | None:
        """Build an offer from optional, partially typed cloud metadata."""
        if not isinstance(data, dict):
            return None
        return cls(
            firmware_id=data.get("id") if isinstance(data.get("id"), str) else None,
            version=data.get("version") if isinstance(data.get("version"), str) else None,
            description=data.get("description") if isinstance(data.get("description"), str) else None,
            update_type=data.get("type") if isinstance(data.get("type"), str) else None,
        )


@dataclass(slots=True)
class GatewayDevice(OnectaModel):
    """A Daikin Onecta gateway device."""

    id: str
    device_model: str
    cloud_connection: Characteristic[bool] | None = None
    management_points: list[ManagementPoint] = field(default_factory=list)
    device_type: str | None = None
    embedded_id: str | None = None
    timestamp: str | None = None
    last_update_received: str | None = None

    class Config(OnectaModel.Config):
        """Mashumaro configuration."""

        aliases = {
            "device_model": "deviceModel",
            "management_points": "managementPoints",
            "cloud_connection": "isCloudConnectionUp",
            "device_type": "type",
            "embedded_id": "embeddedId",
            "last_update_received": "lastUpdateReceived",
        }

    def management_point(self, embedded_id: str) -> ManagementPoint | None:
        """Return a management point by its embedded ID."""
        return next((point for point in self.management_points if point.embedded_id == embedded_id), None)

    def management_points_by_type(self, management_point_type: str) -> list[ManagementPoint]:
        """Return all management points of a type."""
        return [point for point in self.management_points if point.management_point_type == management_point_type]

    def management_point_by_type(self, management_point_type: str) -> ManagementPoint | None:
        """Return the first management point of a type."""
        return next(iter(self.management_points_by_type(management_point_type)), None)

    @property
    def gateway_management_point(self) -> ManagementPoint | None:
        """Return the gateway management point, when provided by the cloud."""
        return self.management_point_by_type("gateway")

    @property
    def gateway_embedded_id(self) -> str | None:
        """Return the embedded ID used to address the gateway management point."""
        gateway = self.gateway_management_point
        return gateway.embedded_id if gateway is not None else None

    @property
    def display_name(self) -> str:
        """Return the cloud-provided climate name or the gateway model name."""
        for point in self.management_points_by_type("climateControl"):
            if point.name is not None and point.name.value:
                return point.name.value
        return self.device_model

    @property
    def mac_address(self) -> str | None:
        """Return the gateway MAC address, when provided by the cloud."""
        gateway = self.gateway_management_point
        mac_address = gateway.characteristic("macAddress") if gateway is not None else None
        return mac_address.value if mac_address is not None else None

    @property
    def updated_at(self) -> datetime | None:
        """Return when the cloud last received data from the gateway, if reported."""
        for value in (self.timestamp, self.last_update_received):
            if not value:
                continue
            try:
                updated_at = datetime.fromisoformat(value)
            except ValueError:
                continue
            if updated_at.tzinfo is not None:
                return updated_at
        return None

    @property
    def time_zone(self) -> str | None:
        """Return the IANA time zone of the installation, when provided by the cloud."""
        gateway = self.gateway_management_point
        time_zone = gateway.characteristic("timeZone") if gateway is not None else None
        if time_zone is None or not isinstance(time_zone.value, str) or not time_zone.value:
            return None
        return time_zone.value

    @property
    def available(self) -> bool:
        """Return whether the gateway is connected to the Daikin cloud.

        Daikin can omit the connection state, which is treated as offline.
        """
        return self.cloud_connection is not None and self.cloud_connection.value
