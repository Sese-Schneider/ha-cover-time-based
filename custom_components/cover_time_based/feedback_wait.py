"""One wait for a relay to report that it switched on.

A leaf module, so every mixin module can import it at load time.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass(eq=False)
class FeedbackWait:
    """A drive whose relay has yet to confirm it.

    Opened as the drive is commanded, so a stop, a removal or a report that
    lands before the waiting task has run still finds it. Everything the wait
    collects lives here: one left over from an earlier drive cannot pick up a
    later drive's reports.
    """

    entity_id: str
    # When the relay was commanded (monotonic), and how long it has from then.
    since: float
    timeout: float
    # Whether the relay read off when commanded: an on after that is new.
    was_off: bool
    # Resolved by the confirming report with the time it carried, if any.
    future: asyncio.Future
    # How many presses the drive makes; see _wait_for_relay_echo.
    presses: int = 1
    # The time each ON seen during the wait carried, if any.
    ons_seen: list[float | None] = field(default_factory=list)
    # The task that waits, and then starts the move or gives it up.
    task: asyncio.Task | None = None

    @property
    def confirmed(self) -> bool:
        return self.future.done() and not self.future.cancelled()
