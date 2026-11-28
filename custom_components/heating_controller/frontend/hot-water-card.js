/*
 * Hot water card.
 *
 * Tank against the target the control sets and the phase that sets it, the
 * mode (automatic, normal, surplus) and the boost, the legionella cycle, and
 * folded below the temperature of every phase to set. Entities are found by
 * translation key; the card needs no configuration.
 */

import { fixed, localeOf, withUnit, num, entityValue } from "./format.js";
import { escapeHtml } from "./curve.js";
import { minutesSince, resolveIntegration } from "./flow.js";
import {
  HOT_WATER_CARD_ROLES,
  HOT_WATER_NUMBERS,
  activeNumber,
  steppedValue,
} from "./hot-water.js";
import { t } from "./translations.js";

export const HOT_WATER_CARD_TAG = "heating-controller-hot-water-card";

// Shared with the circulation card.
export const HOT_WATER_STYLES = `
  ha-card { padding: 12px 16px; }
  .head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .title { font-size: 1.2em; font-weight: 500; flex: 1 1 auto; }
  .chip { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px;
    border-radius: 12px; font-size: 0.85em; cursor: pointer;
    background: color-mix(in srgb, var(--state-water_heater-color, #ff8100) 25%, transparent); }
  .chip.warn { background: color-mix(in srgb, var(--error-color, #db4437) 25%, transparent); }
  .chip ha-icon { --mdc-icon-size: 16px; }
  .toggle { display: inline-flex; border: 1px solid var(--divider-color); border-radius: 16px;
    overflow: hidden; }
  .toggle button { font: inherit; font-size: 0.9em; padding: 4px 12px; border: none;
    background: none; color: var(--primary-text-color); cursor: pointer; }
  .toggle button.active { cursor: default; color: var(--text-primary-color, #fff);
    background: var(--primary-color, #03a9f4); }
  .pill { display: inline-flex; align-items: center; gap: 4px; font: inherit; font-size: 0.9em;
    padding: 4px 10px; border: 1px solid var(--divider-color); border-radius: 16px;
    background: none; color: var(--secondary-text-color); cursor: pointer; }
  .pill ha-icon { --mdc-icon-size: 16px; }
  .pill.on { color: var(--text-primary-color, #fff); border-color: transparent;
    background: var(--primary-color, #03a9f4); }
  .pill.boost.on { background: var(--state-water_heater-color, #ff8100); }
  .section { margin-top: 12px; }
  .section h3 { display: flex; align-items: center; gap: 8px; font-size: 0.8em; font-weight: 500;
    margin: 0 0 4px; color: var(--secondary-text-color); text-transform: uppercase;
    letter-spacing: 0.04em; }
  .section h3 .pill { text-transform: none; letter-spacing: normal; margin-left: auto; }
  .chain { display: flex; align-items: center; gap: 4px 8px; font-variant-numeric: tabular-nums; }
  .term { display: grid; flex: 1 1 0; min-width: 0; text-align: center; cursor: pointer; padding: 2px 6px;
    border-radius: 6px; background: var(--secondary-background-color, rgba(127,127,127,0.1)); }
  .term.ok { background: color-mix(in srgb, var(--success-color, #43a047) 30%, transparent); }
  .term.pending { background: color-mix(in srgb, var(--warning-color, #ffa600) 30%, transparent); }
  .term.bad { background: color-mix(in srgb, var(--error-color, #db4437) 30%, transparent); }
  .term .label { font-size: 0.7em; color: var(--secondary-text-color);
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .term > span:last-child { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .op { flex: none; color: var(--secondary-text-color); font-size: 1.5em; line-height: 1; }
  .chain.extra { margin-top: 6px; flex-wrap: wrap; }
  .chain.extra .term { flex-basis: 5.5em; }
  .line { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; margin-top: 6px; }
  .line .facts { margin-top: 0; }
  .facts { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 0.9em; margin-top: 6px; }
  .facts > * { cursor: pointer; }
  .facts .k { color: var(--secondary-text-color); }
  .error { color: var(--error-color, #db4437); }
  details { margin-top: 12px; }
  summary { cursor: pointer; font-size: 0.8em; font-weight: 500; color: var(--secondary-text-color);
    text-transform: uppercase; letter-spacing: 0.04em; }
  .numbers { display: grid; grid-template-columns: 1fr auto; gap: 2px 8px; align-items: center;
    margin-top: 6px; }
  .numbers .name { cursor: pointer; padding: 2px 6px; border-radius: 6px; }
  .numbers .name.active { font-weight: 500;
    background: color-mix(in srgb, var(--state-water_heater-color, #ff8100) 25%, transparent); }
  .stepper { display: inline-flex; align-items: center; gap: 4px; font-variant-numeric: tabular-nums; }
  .stepper span { min-width: 4.5em; text-align: center; }
  .stepper button { font: inherit; width: 28px; height: 28px; border-radius: 50%; cursor: pointer;
    border: 1px solid var(--divider-color); background: none; color: var(--primary-text-color); }
  .stepper button:disabled { opacity: 0.3; cursor: default; }
  .empty { color: var(--secondary-text-color); }
`;

const LEGIONELLA_ACTIVE = ["waiting", "running"];

// The card's own `entities:` (an id or { entity, name }) as value tiles; one
// that does not exist is left out. Shared with the circulation card.
export const extraTerms = (hass, entries, term) =>
  (Array.isArray(entries) ? entries : [])
    .map((entry) => (typeof entry === "string" ? { entity: entry } : entry ?? {}))
    .map(({ entity, name }) => {
      const stateObj = entity ? hass.states[entity] : undefined;
      if (!stateObj) return "";
      return term(
        stateObj,
        name || stateObj.attributes?.friendly_name || entity,
        escapeHtml(entityValue(hass, stateObj).trim())
      );
    })
    .join("");

export class HeatingControllerHotWaterCard extends HTMLElement {
  static getStubConfig() {
    return {};
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._html = null;
    this._numbersOpen = false;
    // entity_id -> { value, since }: written, not yet reported back.
    this._pending = {};
  }

  setConfig(config) {
    this._config = { ...(config ?? {}) };
    this._html = null;
    if (this._hass) this._render();
  }

  getCardSize() {
    return 5;
  }

  getGridOptions() {
    return { columns: "full", min_columns: 6 };
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  // ---------- helpers ----------

  _c(value) {
    return withUnit(fixed(value, 1, localeOf(this._hass)), "°C");
  }

  _term(stateObj, label, value, state = "") {
    const entity = stateObj ? ` data-entity="${escapeHtml(stateObj.entity_id)}"` : "";
    return `<span class="term${state ? ` ${state}` : ""}"${entity}><span class="label">${escapeHtml(label)}</span><span>${value}</span></span>`;
  }

  _fact(stateObj, label, value, extraClass = "") {
    const entity = stateObj ? ` data-entity="${escapeHtml(stateObj.entity_id)}"` : "";
    return `<span${entity}${extraClass ? ` class="${extraClass}"` : ""}><span class="k">${escapeHtml(
      label
    )}</span> ${value}</span>`;
  }

  // An enum state in Home Assistant's wording (the entity's translations).
  _stateLabel(stateObj, state = stateObj?.state) {
    if (!stateObj || state === undefined || state === null) return "–";
    return escapeHtml(this._hass.formatEntityState ? this._hass.formatEntityState(stateObj, state) : state);
  }

  _ago(iso) {
    const minutes = minutesSince(iso, Date.now());
    if (minutes === null) return "–";
    const hass = this._hass;
    if (minutes < 60) return t(hass, "season_ago_min", { value: minutes });
    if (minutes < 48 * 60) return t(hass, "season_ago_h", { value: Math.round(minutes / 60) });
    return t(hass, "season_ago_d", { value: num(minutes / 1440, 1, localeOf(hass)) });
  }

  // The value written last until the entity reports anything new.
  _value(stateObj) {
    const pending = this._pending[stateObj.entity_id];
    if (pending === undefined) return stateObj.state;
    if (pending.since !== stateObj.last_updated) {
      delete this._pending[stateObj.entity_id];
      return stateObj.state;
    }
    return pending.value;
  }

  // ---------- render ----------

  _render() {
    if (!this._hass || !this._config) return;
    const hass = this._hass;
    const roles = resolveIntegration(hass, HOT_WATER_CARD_ROLES);
    const title = escapeHtml(this._config.title ?? t(hass, "hw_title"));
    let head = "";
    let content;
    if (!roles.target) {
      content = `<div class="empty">${t(hass, "hw_empty")}</div>`;
    } else {
      head = `${this._chips(roles)}${this._mode(roles.mode)}${this._boost(roles.boost)}`;
      content = [this._tank(roles), this._legionella(roles), this._numbers(roles)].join("");
    }
    const html = `<style>${HOT_WATER_STYLES}</style>
      <ha-card>
        <div class="head"><div class="title">${title}</div>${head}</div>
        ${content}
      </ha-card>`;
    if (html === this._html) return;
    this._html = html;
    this.shadowRoot.innerHTML = html;
    this._bind();
  }

  _bind() {
    const root = this.shadowRoot;
    const hass = this._hass;
    root.querySelectorAll("[data-entity]").forEach((element) =>
      element.addEventListener("click", (event) => {
        event.stopPropagation();
        this._moreInfo(element.dataset.entity);
      })
    );
    root.querySelectorAll("[data-option]").forEach((element) =>
      element.addEventListener("click", () => {
        hass.callService("select", "select_option", {
          entity_id: element.dataset.target,
          option: element.dataset.option,
        });
      })
    );
    root.querySelectorAll("[data-heater-mode]").forEach((element) =>
      element.addEventListener("click", () => {
        const mode = element.dataset.heaterMode;
        if (mode === "off" && !window.confirm(t(hass, "hw_heater_off_confirm"))) return;
        hass.callService("water_heater", "set_operation_mode", {
          entity_id: element.dataset.target,
          operation_mode: mode,
        });
      })
    );
    root.querySelectorAll("[data-toggle]").forEach((element) =>
      element.addEventListener("click", () => {
        hass.callService("switch", "toggle", { entity_id: element.dataset.toggle });
      })
    );
    root.querySelectorAll("[data-press]").forEach((element) =>
      element.addEventListener("click", () => {
        if (!window.confirm(t(hass, "hw_legionella_confirm"))) return;
        hass.callService("button", "press", { entity_id: element.dataset.press });
      })
    );
    root.querySelectorAll("[data-set]").forEach((element) =>
      element.addEventListener("click", () => {
        const value = Number(element.dataset.value);
        const entityId = element.dataset.set;
        this._pending[entityId] = { value, since: hass.states[entityId]?.last_updated };
        hass.callService("number", "set_value", { entity_id: entityId, value });
        this._render();
      })
    );
    root.querySelectorAll("details").forEach((element) =>
      element.addEventListener("toggle", () => {
        this._numbersOpen = element.open;
      })
    );
  }

  _moreInfo(entityId) {
    this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        detail: { entityId },
        bubbles: true,
        composed: true,
      })
    );
  }

  // ---------- sections ----------

  _chips(roles) {
    const hass = this._hass;
    const chip = (stateObj, icon, text, warn = false) =>
      `<span class="chip${warn ? " warn" : ""}" data-entity="${escapeHtml(stateObj.entity_id)}"><ha-icon icon="${icon}"></ha-icon>${escapeHtml(
        text
      )}</span>`;
    const chips = [];
    if (roles.charging?.state === "on") chips.push(chip(roles.charging, "mdi:water-boiler", t(hass, "hw_charging")));
    if (roles.legionellaFailed?.state === "on")
      chips.push(chip(roles.legionellaFailed, "mdi:bacteria-outline", t(hass, "hw_legionella_failed"), true));
    return chips.join("");
  }

  // Automatic | Normal | Surplus; the chosen one is marked.
  _mode(mode) {
    if (!mode) return "";
    const id = escapeHtml(mode.entity_id);
    const buttons = (mode.attributes?.options ?? []).map((option) => {
      const active = mode.state === option;
      return `<button type="button"${active ? ` class="active" data-entity="${id}"` : ` data-option="${escapeHtml(
        option
      )}" data-target="${id}"`}>${this._stateLabel(mode, option)}</button>`;
    });
    return `<span class="toggle">${buttons.join("")}</span>`;
  }

  _boost(boost) {
    if (!boost) return "";
    const on = boost.state === "on";
    return `<button type="button" class="pill boost${on ? " on" : ""}" data-toggle="${escapeHtml(
      boost.entity_id
    )}" title="${escapeHtml(t(this._hass, on ? "hw_boost_on" : "hw_boost_off"))}"><ha-icon icon="mdi:fire"></ha-icon>${escapeHtml(
      t(this._hass, "hw_boost")
    )}</button>`;
  }

  // Tank → target, beside it the phase; below the last write.
  _tank(roles) {
    const hass = this._hass;
    const target = roles.target;
    const attrs = target.attributes ?? {};
    const heater = attrs.water_heater_entity ? hass.states[attrs.water_heater_entity] : undefined;
    const tankSensor = attrs.tank_temperature_entity ? hass.states[attrs.tank_temperature_entity] : undefined;
    const tankValue = tankSensor ? tankSensor.state : heater?.attributes?.current_temperature;
    const tank = Number.parseFloat(tankValue);
    const goal = Number.parseFloat(target.state);
    const reached = Number.isFinite(tank) && Number.isFinite(goal) && tank >= goal;
    const charging = roles.charging?.state === "on";
    const chain = `<div class="chain">${this._term(tankSensor ?? heater, t(hass, "hw_tank"), this._c(tankValue), charging ? "pending" : reached ? "ok" : "")}<span class="op">→</span>${this._term(
      target,
      t(hass, "hw_target"),
      this._c(target.state)
    )}${roles.phase ? this._term(roles.phase, t(hass, "hw_phase"), this._stateLabel(roles.phase)) : ""}</div>`;
    const extras = extraTerms(hass, this._config.entities, this._term.bind(this));
    const facts = [];
    if (heater) {
      facts.push(
        this._fact(heater, t(hass, "hw_heater"), this._c(heater.attributes?.temperature))
      );
    }
    if (attrs.last_write) {
      facts.push(
        this._fact(
          target,
          t(hass, "hw_last_write"),
          `${this._c(attrs.last_written)} · ${this._ago(attrs.last_write)}`
        )
      );
    }
    if (attrs.last_error) {
      facts.push(this._fact(target, t(hass, "hw_error"), escapeHtml(attrs.last_error), "error"));
    }
    return `<div class="section"><h3>${t(hass, "hw_section_tank")}</h3>${chain}${
      extras ? `<div class="chain extra">${extras}</div>` : ""
    }<div class="line">${this._heaterMode(heater)}${
      facts.length ? `<div class="facts">${facts.join("")}</div>` : ""
    }</div></div>`;
  }

  // The heater's own operation modes (e.g. off | heat pump | performance);
  // the current one is marked, switching off asks first.
  _heaterMode(heater) {
    const modes = heater?.attributes?.operation_list;
    if (!Array.isArray(modes) || modes.length < 2) return "";
    const id = escapeHtml(heater.entity_id);
    const buttons = modes.map((mode) => {
      const active = heater.state === mode;
      return `<button type="button"${
        active ? ` class="active" data-entity="${id}"` : ` data-heater-mode="${escapeHtml(mode)}" data-target="${id}"`
      }>${this._stateLabel(heater, mode)}</button>`;
    });
    return `<span class="toggle">${buttons.join("")}</span>`;
  }

  _legionella(roles) {
    const status = roles.legionella;
    if (!status) return "";
    const hass = this._hass;
    const attrs = status.attributes ?? {};
    const state = status.state;
    const stateClass = state === "done" ? "ok" : state === "failed" ? "bad" : LEGIONELLA_ACTIVE.includes(state) ? "pending" : "";
    const check = (ok) => (ok ? "✓" : "✗");
    const terms = [this._term(status, t(hass, "hw_legionella_state"), this._stateLabel(status), stateClass)];
    if (LEGIONELLA_ACTIVE.includes(state) || state === "failed") {
      terms.push(
        this._term(status, t(hass, "hw_legionella_outlet"), check(attrs.outlet_ok), attrs.outlet_ok ? "ok" : ""),
        this._term(status, t(hass, "hw_legionella_return"), check(attrs.return_ok), attrs.return_ok ? "ok" : "")
      );
    }
    const facts = [
      this._fact(status, t(hass, "hw_legionella_last_start"), this._ago(attrs.last_start)),
      this._fact(status, t(hass, "hw_legionella_last_success"), this._ago(attrs.last_success)),
    ];
    const start =
      roles.legionellaStart && !LEGIONELLA_ACTIVE.includes(state)
        ? `<button type="button" class="pill" data-press="${escapeHtml(
            roles.legionellaStart.entity_id
          )}"><ha-icon icon="mdi:play"></ha-icon>${escapeHtml(t(hass, "hw_legionella_start"))}</button>`
        : "";
    return `<div class="section"><h3>${t(hass, "hw_section_legionella")}${start}</h3><div class="chain">${terms.join(
      ""
    )}</div><div class="facts">${facts.join("")}</div></div>`;
  }

  // Every phase temperature with − and +; the one that sets the target now is marked.
  _numbers(roles) {
    const hass = this._hass;
    const attrs = roles.target.attributes ?? {};
    const active = activeNumber(roles.phase?.state, attrs.heating_season === true);
    const rows = HOT_WATER_NUMBERS.map((key) => {
      const number = roles[`number_${key}`];
      if (!number) return "";
      const id = escapeHtml(number.entity_id);
      const value = this._value(number);
      const button = (direction, glyph) => {
        const next = steppedValue(value, number.attributes, direction);
        return next === null
          ? `<button type="button" disabled>${glyph}</button>`
          : `<button type="button" data-set="${id}" data-value="${next}">${glyph}</button>`;
      };
      return `<span class="name${key === active ? " active" : ""}" data-entity="${id}">${escapeHtml(
        t(hass, `hw_number_${key}`)
      )}</span><span class="stepper">${button(-1, "−")}<span>${this._c(value)}</span>${button(1, "+")}</span>`;
    }).join("");
    if (!rows) return "";
    return `<details${this._numbersOpen ? " open" : ""}><summary>${t(hass, "hw_section_numbers")}</summary><div class="numbers">${rows}</div></details>`;
  }
}
