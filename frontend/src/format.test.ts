import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { formatClockTime, formatShortDate, formatTimeInZone } from "./format";
import type { HomeAssistant } from "./types";

function hass(language: string, timeZone?: string): HomeAssistant {
  return {
    states: {},
    entities: {},
    devices: {},
    language,
    locale: { language, number_format: "language" },
    config: timeZone ? { time_zone: timeZone } : undefined,
    callService: async () => undefined,
    formatEntityState: (obj) => obj.state,
  };
}

describe("timezone formatting", () => {
  test("formats times on Home Assistant's clock regardless of browser timezone", () => {
    // 2026-11-10T21:30:00Z is 22:30 in Europe/Rome (UTC+1) and 16:30 in America/New_York (UTC-5).
    const instant = new Date("2026-11-10T21:30:00Z");
    assert.equal(formatTimeInZone(hass("en-GB", "Europe/Rome"), instant), "22:30");
    assert.equal(formatTimeInZone(hass("en-GB", "America/New_York"), instant), "16:30");
  });

  test("decides today vs earlier date in Home Assistant's time zone", () => {
    // 2026-11-10T23:30:00Z is 2026-11-11 00:30 in Rome, but still 2026-11-10 18:30 in New York.
    const event = new Date("2026-11-10T23:30:00Z");
    const now = new Date("2026-11-11T08:00:00Z");
    // In Rome both are on Nov 11 -> shows time.
    assert.equal(formatShortDate(hass("en-GB", "Europe/Rome"), event, now), "00:30");
    // In New York event is Nov 10 while now is Nov 11 -> shows short date.
    assert.equal(formatShortDate(hass("en-GB", "America/New_York"), event, now), "10 Nov");
  });

  test("falls back cleanly when the configured time zone is unknown", () => {
    const instant = new Date("2026-11-10T21:30:00Z");
    assert.ok(formatTimeInZone(hass("en-GB", "Not/A_Zone"), instant).length > 0);
  });
});

describe("time format setting", () => {
  const instant = new Date("2026-11-10T21:30:00Z");
  const withFormat = (language: string, time_format?: string): HomeAssistant => {
    const base = hass(language, "Europe/Rome");
    return { ...base, locale: { ...base.locale, time_format } };
  };
  // Some ICU versions put a narrow no-break space before AM/PM.
  const plain = (text: string) => text.replace(/\s/g, " ");

  test("24 hours in a language that writes 12", () => {
    assert.equal(formatTimeInZone(withFormat("en", "24"), instant), "22:30");
    assert.equal(formatClockTime(withFormat("en", "24"), "00:15"), "00:15");
  });

  test("12 hours in a language that writes 24", () => {
    assert.equal(plain(formatTimeInZone(withFormat("it", "12"), instant)), "10:30 PM");
    assert.equal(plain(formatClockTime(withFormat("it", "12"), "00:15")), "12:15 AM");
  });

  test("the language decides when the setting follows it or is missing", () => {
    for (const setting of ["language", undefined]) {
      assert.equal(formatClockTime(withFormat("it", setting), "22:30"), "22:30");
      assert.equal(plain(formatClockTime(withFormat("en", setting), "22:30")), "10:30 PM");
    }
  });
});
