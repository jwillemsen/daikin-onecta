"""Exceptions raised by the Daikin Onecta client."""

from enum import StrEnum

from .rate_limit import RateLimit


class OnectaError(Exception):
    """Base exception for Daikin Onecta errors."""


class ScheduleValidationReason(StrEnum):
    """Why a schedule replacement was refused before it was sent."""

    UNAVAILABLE = "unavailable"
    """No schedule, it cannot be changed, or the cloud lacks a definition."""
    INVALID = "invalid"
    """An unknown mode or schedule ID, or malformed schedule data."""
    INCOMPLETE = "incomplete"
    """A schedule of a replaced mode is missing; Daikin would delete it."""
    READ_ONLY = "read_only"
    """A schedule that Daikin marks read-only was changed."""
    UNSUPPORTED_ACTION = "unsupported_action"
    """An action sets a type that the mode does not list."""


class ScheduleValidationError(OnectaError):
    """Raised when schedule data cannot replace the current schedules."""

    def __init__(
        self,
        reason: ScheduleValidationReason,
        *,
        mode: str | None = None,
        schedule_id: str | None = None,
        action_type: str | None = None,
    ) -> None:
        """Initialize the error with the refused part of the schedule data."""
        details = ", ".join(
            f"{name} {value}"
            for name, value in (("mode", mode), ("schedule", schedule_id), ("action type", action_type))
            if value is not None
        )
        super().__init__(f"Schedule replacement refused: {reason}" + (f" ({details})" if details else ""))
        self.reason = reason
        self.mode = mode
        self.schedule_id = schedule_id
        self.action_type = action_type


class OnectaAccessTokenError(OnectaError):
    """Raised when an OAuth access token cannot provide an account ID."""


class OnectaRequestError(OnectaError):
    """Base exception for a failed request to the Daikin Onecta API."""

    def __init__(self, message: str, *, method: str, path: str) -> None:
        """Initialize the request error with safe request context."""
        super().__init__(message)
        self.method = method
        self.path = path


class OnectaConnectionError(OnectaRequestError):
    """Raised when communication with the Daikin Onecta API fails."""


class OnectaAuthenticationError(OnectaRequestError):
    """Raised when authentication with the Daikin Onecta API fails."""

    def __init__(self, status: int, *, method: str, path: str) -> None:
        """Initialize the authentication error."""
        super().__init__(
            f"Daikin Onecta API authentication failed with HTTP {status}",
            method=method,
            path=path,
        )
        self.status = status


class OnectaRateLimitError(OnectaRequestError):
    """Raised when the Daikin Onecta API rate limit is exceeded."""

    def __init__(self, rate_limit: RateLimit, *, method: str, path: str) -> None:
        """Initialize the rate limit error."""
        super().__init__("Daikin Onecta API rate limit exceeded", method=method, path=path)
        self.rate_limit = rate_limit
        self.retry_after = rate_limit.retry_after


class OnectaApiError(OnectaRequestError):
    """Raised when the Daikin Onecta API returns an unexpected response."""

    def __init__(self, status: int, message: str, *, method: str, path: str) -> None:
        """Initialize the API error."""
        super().__init__(
            f"Daikin Onecta API returned HTTP {status}: {message}",
            method=method,
            path=path,
        )
        self.status = status
        self.message = message


class OnectaResponseError(OnectaApiError):
    """Raised when a successful API response has an invalid body."""
