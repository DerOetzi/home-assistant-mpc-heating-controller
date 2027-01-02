// Value formatting and small state helpers.

// Formats for the viewer, not for the machine: a German user gets "21,5" and a
// bare "21" instead of "21.5"/"21.0". `digits` is the maximum, not a fixed
// width, so trailing zeros disappear. Falls back to the plain number if the
// runtime has no Intl (which is the case in the QuickJS test harness).
export const num = (value, digits = 1, locale) => {
  const parsed = Number.parseFloat(value);
  if (!Number.isFinite(parsed)) return "–";
  const factor = 10 ** digits;
  const rounded = Math.round(parsed * factor) / factor;
  try {
    return rounded.toLocaleString(locale, { maximumFractionDigits: digits });
  } catch (err) {
    return String(rounded);
  }
};

// A number with exactly `digits` decimals in the locale's decimal sign.
export const fixed = (value, digits = 1, locale) => {
  const parsed = Number.parseFloat(value);
  if (!Number.isFinite(parsed)) return "–";
  let sign = ".";
  try {
    sign = (1.5).toLocaleString(locale).replace(/\d/g, "") || ".";
  } catch (err) {
    sign = ".";
  }
  return parsed.toFixed(digits).replace(".", sign);
};

// A formatted number with its unit; "–" stays bare.
export const withUnit = (text, unit) => (unit && text !== "–" ? `${text}\u00a0${unit}` : text);

export const localeOf = (hass) => hass?.locale?.language;

// The value of a hand-added row. A number is rounded and gets its unit; any
// other state (an enum like "found") is shown as text, relabelled through the
// row's optional `state_labels` map, else in HA's own wording. unavailable/
// unknown stay "–" like a broken number always has.
export const entityValue = (hass, stateObj, stateLabels) => {
  const state = stateObj.state;
  if (stateLabels && Object.prototype.hasOwnProperty.call(stateLabels, state)) {
    return String(stateLabels[state]);
  }
  const unit = stateObj.attributes.unit_of_measurement ?? "";
  const isNumber = Number.isFinite(Number.parseFloat(state));
  if (!isNumber && state !== "unavailable" && state !== "unknown") {
    return hass.formatEntityState ? hass.formatEntityState(stateObj) : state;
  }
  return `${num(state, unit === "%" || unit === "ppm" ? 0 : 1, localeOf(hass))} ${unit}`;
};

export const isOn = (stateObj) => stateObj?.state === "on";

// The room climate carries the room's mode as its preset. An open window
// forces frost protection without changing the mode.
export const modeOf = (climate) => climate?.attributes?.preset_mode;
export const modeOptions = (climate) => climate?.attributes?.preset_modes ?? [];
export const displayModeOf = (climate) =>
  climate?.attributes?.window_frost ? "frost_protection" : modeOf(climate);
// HVAC mode auto: the comfort conditions choose the mode, nothing holds it.
export const isAutomatic = (climate) => climate?.state === "auto";

// Until the controller runs the room climate is unavailable: neither automatic
// nor held by hand.
export const isStarting = (climate) => climate?.state === "unavailable";
