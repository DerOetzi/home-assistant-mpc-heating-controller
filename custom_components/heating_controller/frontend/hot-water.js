// DOM-free logic of the hot water and circulation cards: which entities they
// show and which temperature number sets the target now.

// The phase temperatures, in the order the card lists them.
export const HOT_WATER_NUMBERS = [
  "normal",
  "surplus",
  "boost",
  "night",
  "window",
  "heating_night",
  "heating_window",
  "legionella",
];

// translation_key -> role, for the hot water device (one per integration).
// "hot_water_boost" is both a switch and a number, so both take their domain.
export const HOT_WATER_CARD_ROLES = {
  hot_water_target: "target",
  hot_water_phase: "phase",
  hot_water_mode: "mode",
  "switch:hot_water_boost": "boost",
  hot_water_charging: "charging",
  legionella_status: "legionella",
  legionella_failed: "legionellaFailed",
  legionella_start: "legionellaStart",
  ...Object.fromEntries(
    HOT_WATER_NUMBERS.map((key) => [`number:hot_water_${key}`, `number_${key}`])
  ),
};

export const CIRCULATION_CARD_ROLES = {
  circulation_main: "main",
  circulation_continuous: "continuous",
  circulation_reason: "reason",
};

// The number whose value the phase takes; in the heating season the charge
// window and the night take their own. Null for an unknown phase.
export const activeNumber = (phase, heatingSeason) =>
  ({
    legionella: "legionella",
    boost: "boost",
    surplus: "surplus",
    charge_window: heatingSeason ? "heating_window" : "window",
    night: heatingSeason ? "heating_night" : "night",
    normal: "normal",
  })[phase] ?? null;

// A number one step up or down, kept inside its range; null if it would leave it.
export const steppedValue = (value, attributes, direction) => {
  const step = Number(attributes?.step) || 1;
  const min = Number(attributes?.min);
  const max = Number(attributes?.max);
  const current = Number.parseFloat(value);
  if (!Number.isFinite(current)) return null;
  const next = Math.round((current + direction * step) / step) * step;
  if ((Number.isFinite(min) && next < min) || (Number.isFinite(max) && next > max)) return null;
  return next;
};
