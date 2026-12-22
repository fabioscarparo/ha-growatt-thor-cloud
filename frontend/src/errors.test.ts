import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { errorMessage } from "./errors";
import type { HomeAssistant } from "./types";

const TEXTS: Record<string, string> = {
  "component.growatt_thor_cloud.exceptions.off_peak_slots_max.message": "Off-peak accetta al massimo {max} fasce",
};

function hass(load?: HomeAssistant["loadBackendTranslation"]): HomeAssistant {
  return { loadBackendTranslation: load } as HomeAssistant;
}

const italian = hass(async () => (key, values) => (TEXTS[key] ?? "").replace("{max}", String(values?.max)));
const error = {
  message: "Validation error: Off-peak allows at most 5 slots",
  translation_domain: "growatt_thor_cloud",
  translation_key: "off_peak_slots_max",
  translation_placeholders: { max: "5" },
};

describe("message of a failed action", () => {
  test("is in the user's language, with its values", async () => {
    assert.equal(await errorMessage(italian, error), "Off-peak accetta al massimo 5 fasce");
  });

  test("falls back to the English one", async () => {
    const failing = hass(async () => {
      throw new Error("offline");
    });
    assert.equal(await errorMessage(italian, { ...error, translation_key: "unknown" }), error.message);
    assert.equal(await errorMessage(failing, error), error.message);
    assert.equal(await errorMessage(hass(), error), error.message);
    assert.equal(await errorMessage(italian, { message: "Connection lost" }), "Connection lost");
  });

  test("copes with errors that are not Home Assistant's", async () => {
    assert.equal(await errorMessage(italian, "timeout"), "timeout");
    assert.equal(await errorMessage(italian, undefined), "undefined");
  });
});
