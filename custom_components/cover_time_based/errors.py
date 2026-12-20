"""Exceptions raised by time-based cover entities.

A leaf module, so every mixin module can import it at load time without
importing another mixin module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.exceptions import HomeAssistantError

if TYPE_CHECKING:
    from .feedback_wait import FeedbackWait


class CoverNotConfiguredError(HomeAssistantError):
    """A command refused because the cover is missing required configuration."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__(
            f"Cover not configured: missing {', '.join(missing)}. "
            "Please configure using the Cover Time Based card."
        )
        self.missing = missing


class RelayNotConfirmedError(HomeAssistantError):
    """A relay did not report switching on within the feedback wait."""

    def __init__(self, wait: FeedbackWait) -> None:
        super().__init__(f"{wait.entity_id} did not report that it switched on")
        self.wait = wait
