/**
 * Tests the card's 10s limit on waiting for "ha-entity-picker" to register.
 *
 * Kept in its own file because the element must not be registered, and the
 * default loadCardHelpers stub registers it for the rest of a file.
 *
 * Run: npm run test:fe -- tests/frontend/card_lifecycle_picker_timeout.test.mjs
 */

import { test, expect, afterEach, vi } from "vitest";
import { makeHass } from "./helpers/hass.mjs";
import { mountCard } from "./helpers/mount.mjs"; // NOTE: no defineHaStubs in this file

let card;
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  card?.remove();
  card = null;
});

test("a picker that never registers is given up on after 10s, and the card loads anyway", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  window.loadCardHelpers = vi.fn(async () => {
    throw new Error("no helpers");
  });
  vi.useFakeTimers();
  const hass = makeHass();
  card = await mountCard(hass);

  await vi.advanceTimersByTimeAsync(9999);
  expect(warn).not.toHaveBeenCalled();
  expect(hass.callWS).not.toHaveBeenCalled();

  await vi.advanceTimersByTimeAsync(1);
  expect(warn).toHaveBeenCalledWith("[cover-time-based-card] ha-entity-picker not available");
  expect(hass.callWS).toHaveBeenCalledWith({ type: "config/entity_registry/list" });
});
