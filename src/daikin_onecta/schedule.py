"""Schedule commands for the Daikin Onecta cloud API."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .client import OnectaClient


class ScheduleClient:
    """Execute schedule commands for one management point."""

    def __init__(
        self,
        client: OnectaClient,
        gateway_id: str,
        management_point_id: str,
    ) -> None:
        """Initialize the schedule command client."""
        self._client = client
        self._gateway_id = gateway_id
        self._management_point_id = management_point_id

    async def set_current(
        self,
        mode: str,
        schedule_id: str,
        *,
        enabled: bool = True,
    ) -> None:
        """Select or disable a configured schedule for an operation mode."""
        await self._client.put_management_point(
            self._gateway_id,
            self._management_point_id,
            f"schedule/{mode}/current",
            {"scheduleId": schedule_id, "enabled": enabled},
        )

    async def replace_schedules(self, mode: str, schedules: Mapping[str, Any]) -> None:
        """Replace every schedule of an operation mode.

        Daikin replaces the whole mode, so pass every schedule ID with its full
        definition. Check the data first with ScheduleState.validate_replacement
        and apply it afterwards with ScheduleState.apply_replacement.
        """
        await self._client.put_management_point(
            self._gateway_id,
            self._management_point_id,
            f"schedule/{mode}/schedules",
            dict(schedules),
        )
