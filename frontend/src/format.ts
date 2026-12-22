import type { HassEntity, HomeAssistant } from "./types";

/** The locale for numbers, following the user's number format setting. */
function numberLocale(hass: HomeAssistant): string | undefined {
  switch (hass.locale?.number_format) {
    case "comma_decimal":
      return "en-US";
    case "decimal_comma":
      return "de";
    case "space_comma":
      return "fr";
    case "system":
      return undefined;
    default:
      return hass.locale?.language || hass.language;
  }
}

export function formatNumber(hass: HomeAssistant, value: number, digits: number): string {
  return new Intl.NumberFormat(numberLocale(hass), {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    useGrouping: hass.locale?.number_format !== "none",
  }).format(value);
}

/** A number with up to `digits` decimals and no trailing zeros, e.g. "20" or "7,5". */
export function formatAmount(hass: HomeAssistant, value: number, digits: number): string {
  return new Intl.NumberFormat(numberLocale(hass), {
    minimumFractionDigits: 0,
    maximumFractionDigits: digits,
    useGrouping: hass.locale?.number_format !== "none",
  }).format(value);
}

/**
 * An amount of money: "5,00 €" when `currency` is an ISO 4217 code such as "EUR",
 * otherwise the number with two decimals followed by `currency` as it is.
 */
export function formatMoney(hass: HomeAssistant, value: number, currency?: string): string {
  if (currency && /^[A-Z]{3}$/.test(currency)) {
    try {
      return new Intl.NumberFormat(numberLocale(hass), { style: "currency", currency }).format(value);
    } catch {
      // Not a currency Intl knows: written out below.
    }
  }
  return `${formatNumber(hass, value, 2)}${currency ? ` ${currency}` : ""}`;
}

/** Watts as kW with one decimal, e.g. "7,2 kW". */
export function formatKw(hass: HomeAssistant, watts: number): string {
  return `${formatNumber(hass, watts / 1000, 1)} kW`;
}

/** Minutes as "1 h 24 min" or "30 min". */
export function formatMinutes(minutes: number): string {
  const total = Math.round(minutes);
  const hours = Math.floor(total / 60);
  const rest = total % 60;
  if (!hours) {
    return `${rest} min`;
  }
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

/** The locale and the options of a time, following the user's time format setting. */
function timeStyle(hass: HomeAssistant): [string | undefined, Intl.DateTimeFormatOptions] {
  const options: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };
  const language = hass.locale?.language || hass.language;
  switch (hass.locale?.time_format) {
    case "12":
      return [language, { ...options, hourCycle: "h12" }];
    case "24":
      return [language, { ...options, hourCycle: "h23" }];
    case "system":
      return [undefined, options];
    default:
      return [language, options];
  }
}

/** "HH:MM" as the user reads times, e.g. "22:00" or "10:00 PM". */
export function formatClockTime(hass: HomeAssistant, time: string): string {
  const [hours, minutes] = time.split(":").map(Number);
  const [locale, options] = timeStyle(hass);
  return new Intl.DateTimeFormat(locale, options).format(new Date(2000, 0, 1, hours, minutes));
}

/** A time entity's "HH:MM:SS" state as "HH:MM"; undefined when not set. */
export function formatClock(state?: string): string | undefined {
  const match = /^(\d{2}):(\d{2})/.exec(state ?? "");
  return match ? `${match[1]}:${match[2]}` : undefined;
}

/** Format a Date with `options` in Home Assistant's time zone, falling back to browser time. */
function formatInZone(
  hass: HomeAssistant,
  date: Date,
  locale: string | undefined,
  options: Intl.DateTimeFormatOptions,
): string {
  const timeZone = hass.config?.time_zone;
  try {
    return new Intl.DateTimeFormat(locale, { ...options, timeZone }).format(date);
  } catch {
    return new Intl.DateTimeFormat(locale, options).format(date);
  }
}

/** Calendar day ("YYYY-MM-DD") of `date` in `timeZone`, or browser time when invalid. */
function dayKey(date: Date, timeZone?: string): string {
  const options: Intl.DateTimeFormatOptions = { year: "numeric", month: "2-digit", day: "2-digit" };
  try {
    return new Intl.DateTimeFormat("en-CA", { ...options, timeZone }).format(date);
  } catch {
    return new Intl.DateTimeFormat("en-CA", options).format(date);
  }
}

/** A Date's time ("22:00" / "10:00 PM") on Home Assistant's clock. */
export function formatTimeInZone(hass: HomeAssistant, date: Date): string {
  return formatInZone(hass, date, ...timeStyle(hass));
}

/** A date as "18 lug" (or the time, when it is today on Home Assistant's clock). */
export function formatShortDate(hass: HomeAssistant, date: Date, now: Date = new Date()): string {
  const timeZone = hass.config?.time_zone;
  if (dayKey(date, timeZone) === dayKey(now, timeZone)) {
    return formatTimeInZone(hass, date);
  }
  return formatInZone(hass, date, hass.locale?.language || hass.language, { day: "numeric", month: "short" });
}

/** A power sensor's state in W, whatever its unit; undefined when unknown. */
export function powerInWatts(stateObj?: HassEntity): number | undefined {
  if (!stateObj) {
    return undefined;
  }
  const value = Number(stateObj.state);
  if (stateObj.state === "" || !Number.isFinite(value)) {
    return undefined;
  }
  switch (stateObj.attributes.unit_of_measurement) {
    case "kW":
      return value * 1000;
    case "MW":
      return value * 1_000_000;
    default:
      return value;
  }
}

/** A numeric state, or undefined when unknown or unavailable. */
export function numericState(stateObj?: HassEntity): number | undefined {
  if (!stateObj || stateObj.state === "") {
    return undefined;
  }
  const value = Number(stateObj.state);
  return Number.isFinite(value) ? value : undefined;
}
