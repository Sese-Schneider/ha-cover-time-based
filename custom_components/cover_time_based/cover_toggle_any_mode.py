"""Either-button toggle mode cover."""

from .cover_toggle_mode import ToggleModeCover


class ToggleAnyModeCover(ToggleModeCover):
    """Cover controlled by toggle relays that stop on EITHER button.

    On this hardware (e.g. Bubendorff MG motors) any pulse halts a moving
    motor, whichever direction relay it comes from, and does NOT reverse it.
    Reversing therefore takes two presses: one to stop, one to move the new
    way.

    Stop re-pulses the last-used direction relay, as in ToggleModeCover, rather
    than the opposite one: if the motor has already stopped at its limit, that
    pulse drives it into the limit it is resting on instead of away from it.

    Only the travel wall-press handler differs from ToggleModeCover, whose tilt
    handler already stops a moving tilt motor on either tilt button.
    """

    async def _handle_external_state_change(
        self, entity_id, old_val, new_val, *, new_state=None
    ):
        """Either-button: any press while moving stops; from idle it starts the
        movement that way.

        Decisions key off the physical-motion helpers
        ``_motor_opening``/``_motor_closing`` (see ``ToggleBaseCover._motor_opening``
        for why physical motion, not the cover-level direction).
        """
        if entity_id not in (self._open_switch_entity_id, self._close_switch_entity_id):
            return
        if self._ignore_external_toggle_edge(
            entity_id, new_val, "_handle_external_state_change"
        ):
            return

        if self._motor_opening() or self._motor_closing():
            self._log("_handle_external_state_change :: press while moving, stopping")
            await self.async_stop_cover(supersede=False)
        elif entity_id == self._open_switch_entity_id:
            self._log("_handle_external_state_change :: external open press")
            await self.async_open_cover()
        else:
            self._log("_handle_external_state_change :: external close press")
            await self.async_close_cover()
