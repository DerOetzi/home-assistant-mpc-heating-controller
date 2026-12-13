// The interactive parts of the card: mode selection, comfort setpoint, eco
// offset, boost.
//
// These are plain functions rather than card methods so their dependencies are
// visible in the signature instead of hiding behind `this`. Every one of them
// takes a context object:
//
//   hass           the current Home Assistant object (for locale and states)
//   callService    (domain, service, data) => void
//   effectiveValue (stateObj) => number, the value to show right now, which is
//                  the pending local value while a write is in flight
//   setNumber      (stateObj, value) => void, the show/write/verify pipeline
//   setDragging    (bool) => void, suppresses rebuilds during a gesture
//   isDragging     () => bool
//
// Individual builders take only the slice they need.

import { MODE_COLORS, MODE_ICONS } from "./const.js";
import { num, fixed, localeOf, isOn, modeOf, modeOptions } from "./format.js";
import { t } from "./translations.js";

// The modes are one choice, not three switches, so they are rendered as a
// single segmented control rather than separate chips. Unblocking lives in the
// header: it is not a mode.
export const modeSegments = (roles, labels, { selectMode }) => {
  const row = document.createElement("div");
  row.className = "segmented";

  for (const option of modeOptions(roles.mode)) {
    if (option === "boost") continue; // has its own row
    const button = document.createElement("button");
    button.className = `segment${modeOf(roles.mode) === option ? " active" : ""}`;
    // Each segment carries its own mode colour, used for the active gradient
    // and for the hover tint -- so the colour always names the mode, never
    // just "selected".
    button.style.setProperty("--seg", MODE_COLORS[option] ?? "var(--primary-color)");
    button.innerHTML = `<ha-icon icon="${MODE_ICONS[option] ?? ""}"></ha-icon>${
      labels[option] ?? option
    }`;
    button.addEventListener("click", (ev) => {
      ev.stopPropagation();
      selectMode(option);
    });
    row.appendChild(button);
  }
  return row;
};

// While boost is active there is deliberately no click-to-toggle-off: the only
// way back is Entblocken, so the button is a plain state indicator at that
// point, not a second, competing exit.
export const boostButton = (hass, active, { selectMode }) => {
  const button = document.createElement("button");
  button.className = `boost${active ? " active" : ""}`;
  button.disabled = active;
  button.innerHTML = `<ha-icon icon="${MODE_ICONS.boost}"></ha-icon>${t(
    hass,
    "mode_boost"
  )}`;
  if (!active) {
    button.addEventListener("click", (ev) => {
      ev.stopPropagation();
      selectMode("boost");
    });
  }
  return button;
};

// A room-specific comfort condition (e.g. a desk-plug Homeoffice signal)
// lives in the header, not tucked inside the controls section -- it needs to
// be visible without expanding the card, the same as boost. Just the
// switch/indicator, no heading above it: the editor is where the entity gets
// identified, the card only shows what it currently is.
//
// `entry` is either a bare entity id or an editor-configured object
// { entity, icon_on, icon_off, label_on, label_off } -- icons/labels fall back
// to a generic An/Aus when not overridden.
//
// Writable conditions (switch/input_boolean) get the full An/Aus segmented
// control: the user can set either state directly, so both options are shown.
// Everything else (binary_sensor, schedule, ...) can only be observed, not
// set, so showing both options would offer a choice that doesn't exist --
// instead it renders as a single state pill in the same style as the boost
// button, showing only whichever state currently applies.
export const comfortConditionToggle = (hass, entry, { setBoolean, moreInfo }) => {
  const entityId = typeof entry === "string" ? entry : entry.entity;
  const stateObj = hass.states[entityId];
  if (!stateObj) return null;

  const domain = entityId.split(".")[0];
  const writable = domain === "input_boolean" || domain === "switch";
  const on = isOn(stateObj);
  const overrides = typeof entry === "string" ? {} : entry;
  const labelOn = overrides.label_on || t(hass, "condition_on");
  const labelOff = overrides.label_off || t(hass, "condition_off");

  if (!writable) {
    // Deliberately NOT the bold pill/segment shape those use: that shape
    // means "tap here to change something", which isn't true of a
    // binary_sensor. Reuses the header value tile instead -- the card's
    // existing language for "read-only, tap for details" -- tinted to still
    // carry the comfort/eco signal without implying it is a control.
    const icon = on ? overrides.icon_on : overrides.icon_off;
    const label = on ? labelOn : labelOff;
    const el = document.createElement("div");
    el.className = "value condition-indicator";
    el.style.setProperty("--seg", on ? "var(--hc-comfort)" : "var(--hc-eco)");
    el.innerHTML =
      (icon ? `<ha-icon icon="${icon}"></ha-icon>` : "") +
      `<span class="num">${label}</span>`;
    el.addEventListener("click", (ev) => {
      ev.stopPropagation();
      moreInfo(entityId);
    });
    return el;
  }

  const row = document.createElement("div");
  row.className = "segmented condition";

  const segment = (wantsOn, active, seg, icon, label) => {
    const button = document.createElement("button");
    button.className = `segment${active ? " active" : ""}`;
    button.style.setProperty("--seg", seg);
    button.innerHTML = `${icon ? `<ha-icon icon="${icon}"></ha-icon>` : ""}${label}`;
    button.addEventListener("click", (ev) => {
      ev.stopPropagation();
      setBoolean(entityId, wantsOn);
    });
    return button;
  };

  row.append(
    segment(true, on, "var(--hc-comfort)", overrides.icon_on, labelOn),
    segment(false, !on, "var(--hc-eco)", overrides.icon_off, labelOff)
  );
  return row;
};

export const comfortSlider = (
  stateObj,
  { hass, effectiveValue, setNumber, setDragging, isDragging }
) => {
  const { min, max, step } = stateObj.attributes;
  const value = effectiveValue(stateObj);
  // The left cap holds icon and value and is always filled, so the readout
  // never sits on empty track. Only the part right of it is draggable.
  const CAP = 92;

  const track = document.createElement("div");
  track.className = "slider";
  track.title = `${num(min, 1, localeOf(hass))}–${num(max, 1, localeOf(hass))} °C`;

  const fill = document.createElement("div");
  fill.className = "slider-fill";

  const label = document.createElement("div");
  label.className = "slider-label";
  label.innerHTML = `<ha-icon icon="${MODE_ICONS.comfort}"></ha-icon><span></span>`;
  const readout = label.querySelector("span");

  // Shows what the finger is on, not what the server has -- snapped to step,
  // because a bar that lands between two settable values lies about where it
  // will end up.
  const show = (v) => {
    const snapped = Math.min(max, Math.max(min, Math.round(v / step) * step));
    const fraction = max > min ? (snapped - min) / (max - min) : 0;
    fill.style.width = `calc(${CAP}px + (100% - ${CAP}px) * ${fraction})`;
    readout.textContent = `${num(snapped, 1, localeOf(hass))} °C`;
  };
  show(value);

  const valueAt = (clientX) => {
    const rect = track.getBoundingClientRect();
    const span = rect.width - CAP;
    if (span <= 0) return value;
    const fraction = (clientX - rect.left - CAP) / span;
    return min + Math.min(1, Math.max(0, fraction)) * (max - min);
  };

  track.addEventListener("click", (ev) => ev.stopPropagation());
  track.addEventListener("pointerdown", (ev) => {
    ev.stopPropagation();
    // Card-wide, not local: a rebuild triggered by any other entity would
    // replace this element and the gesture would end mid-drag.
    setDragging(true);
    track.setPointerCapture(ev.pointerId);
    show(valueAt(ev.clientX));
  });
  track.addEventListener("pointermove", (ev) => {
    if (!isDragging()) return;
    show(valueAt(ev.clientX));
  });
  const finish = (ev) => {
    if (!isDragging()) return;
    setDragging(false);
    setNumber(stateObj, valueAt(ev.clientX));
  };
  track.addEventListener("pointerup", finish);
  track.addEventListener("pointercancel", finish);

  track.append(fill, label);
  return track;
};

export const ecoStepper = (stateObj, { hass, effectiveValue, setNumber }) => {
  const { min, max, step } = stateObj.attributes;
  const value = effectiveValue(stateObj);

  const box = document.createElement("div");
  box.className = "stepper";
  box.addEventListener("click", (ev) => ev.stopPropagation());

  const button = (glyph, delta, disabled) => {
    const el = document.createElement("button");
    el.textContent = glyph;
    el.disabled = disabled;
    el.addEventListener("click", (ev) => {
      ev.stopPropagation();
      setNumber(stateObj, value + delta);
    });
    return el;
  };

  const readout = document.createElement("span");
  readout.innerHTML = `<ha-icon icon="${MODE_ICONS.eco}"></ha-icon>${num(
    value,
    1,
    localeOf(hass)
  )} °C`;

  box.append(
    button("−", -step, value - step < min),
    readout,
    button("+", step, value + step > max)
  );
  return box;
};

// The supply sensor judges the room on the last hours, like the flow feedback.
const SUPPLY_VERDICTS = {
  undersupplied: "low",
  radiator_not_heating: "low",
  at_limit: "ok",
  supplied: "ok",
  oversupplied: "idle",
  gains: "idle",
  not_rated: "",
};
const SUPPLY_WARN = new Set(["undersupplied", "radiator_not_heating"]);

// What the rating rests on, as means over the window: with withOpening the
// valve opening, then the room's distance to its target (room minus target),
// and with withTime the window start ("Ø 97 % · −0,2 K since 12:00"). null if
// not rated or nothing known. The window start keeps the time of the Home
// Assistant zone.
export const supplyMean = (hass, stateObj, withOpening = false, withTime = true) => {
  const state = stateObj?.state;
  if (!(state in SUPPLY_VERDICTS) || state === "not_rated") return null;
  const locale = localeOf(hass);
  const { deficit_c: deficit, opening_pct: opening, window_start: start } =
    stateObj.attributes ?? {};
  const parts = [];
  if (withOpening && opening !== null && opening !== undefined && Number.isFinite(Number(opening))) {
    parts.push(`${num(opening, 0, locale)} %`);
  }
  const value = Number.parseFloat(deficit);
  if (deficit !== null && deficit !== undefined && Number.isFinite(value)) {
    const offset = -value;
    const sign = Math.round(offset * 10) === 0 ? "±" : offset < 0 ? "−" : "+";
    parts.push(`${sign}${fixed(Math.abs(offset), 1, locale)} K`);
  }
  if (!parts.length) return null;
  const time =
    withTime && typeof start === "string" ? start.match(/T(\d{2}:\d{2})/)?.[1] : null;
  const shown = parts.join(" · ");
  return time
    ? t(hass, "supply_mean_since", { value: shown, time })
    : t(hass, "supply_mean", { value: shown });
};

// Returns { state, name, title, mean, means, meansSince } for a supply chip,
// or null for an unknown state. name: the state alone (not rated:
// notRatedLabel, why in the title). The means it rests on, see supplyMean:
// mean the distance to target with the window start, means opening and
// distance (a short line under the chip), meansSince both with the start.
export const supplyChip = (hass, stateObj, notRatedLabel = "–") => {
  const state = stateObj?.state;
  if (!(state in SUPPLY_VERDICTS)) return null;
  const { reason } = stateObj.attributes ?? {};
  const name = state === "not_rated" ? notRatedLabel : t(hass, `supply_${state}`);
  const title =
    state === "not_rated" && reason
      ? `${t(hass, "supply_not_rated")}: ${t(hass, `supply_reason_${reason}`)}`
      : t(hass, `supply_hint_${state}`);
  return {
    state,
    name,
    title,
    mean: supplyMean(hass, stateObj),
    means: supplyMean(hass, stateObj, true, false),
    meansSince: supplyMean(hass, stateObj, true),
  };
};

// Returns { value, verdict, hint } for the supply row; the caller renders it
// with the same row builder the detail sensors use. Rated: state and mean
// valve opening; not rated: state and why.
export const supplyPresentation = (hass, stateObj) => {
  const status = stateObj.state;
  if (!(status in SUPPLY_VERDICTS)) {
    return { value: status ?? "", verdict: "" };
  }
  const { reason, opening_pct: opening } = stateObj.attributes;
  let value = t(hass, `supply_${status}`);
  if (status === "not_rated") {
    if (reason) value += ` · ${t(hass, `supply_reason_${reason}`)}`;
  } else if (opening !== null && opening !== undefined) {
    value += ` · ${num(opening, 0, localeOf(hass))} %`;
  }
  const mean = supplyMean(hass, stateObj);
  if (mean) value += ` · ${mean}`;
  if (SUPPLY_WARN.has(status)) value += " ⚠";
  return {
    value,
    verdict: SUPPLY_VERDICTS[status],
    hint: t(hass, `supply_hint_${status}`),
  };
};
