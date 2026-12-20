/**
 * The calibration section says why a test ended when its relay never confirmed.
 *
 * Run: npm run test:fe -- tests/frontend/calibration_unconfirmed.test.mjs
 */

import { test, expect, afterEach, vi } from "vitest";
import { makeHass } from "./helpers/hass.mjs";
import { mountCard, defineHaStubs } from "./helpers/mount.mjs";

defineHaStubs();
let card;
afterEach(() => {
  vi.restoreAllMocks();
  card?.remove();
  card = null;
});

const mount = (attributes) =>
  mountCard(makeHass({ states: { "cover.x": { state: "open", attributes } } }), {
    selectedEntity: "cover.x",
    config: {
      control_mode: "switch",
      open_switch_entity_id: "switch.o",
      close_switch_entity_id: "switch.c",
    },
    activeTab: "calibration",
  });

const message = () => card.shadowRoot.querySelector(".cal-unconfirmed");

test("names the relay that never confirmed", async () => {
  card = await mount({ calibration_unconfirmed_relay: "switch.o" });
  expect(message().textContent.trim()).toBe(
    "Calibration stopped: switch.o did not report that it switched on, so nothing was measured.",
  );
});

test("shows nothing otherwise", async () => {
  card = await mount({});
  expect(card.shadowRoot.querySelector("#cal-attribute")).toBeTruthy();
  expect(message()).toBeNull();
});
