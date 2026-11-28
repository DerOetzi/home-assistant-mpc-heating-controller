/*
 * Circulation card.
 *
 * Whether the circulation pump runs and why, its loop temperatures, the main
 * switch and the continuous run. Entities are found by translation key, the
 * pump and loop sensors through the reason sensor's attributes; the card
 * needs no configuration.
 */

import { fixed, localeOf, withUnit, num } from "./format.js";
import { escapeHtml } from "./curve.js";
import { minutesSince, resolveIntegration } from "./flow.js";
import { CIRCULATION_CARD_ROLES } from "./hot-water.js";
import { HOT_WATER_STYLES, extraTerms } from "./hot-water-card.js";
import { t } from "./translations.js";

export const CIRCULATION_CARD_TAG = "heating-controller-circulation-card";

export class HeatingControllerCirculationCard extends HTMLElement {
  static getStubConfig() {
    return {};
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._html = null;
  }

  setConfig(config) {
    this._config = { ...(config ?? {}) };
    this._html = null;
    if (this._hass) this._render();
  }

  getCardSize() {
    return 3;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _c(value) {
    return withUnit(fixed(value, 1, localeOf(this._hass)), "°C");
  }

  _term(stateObj, label, value, state = "") {
    const entity = stateObj ? ` data-entity="${escapeHtml(stateObj.entity_id)}"` : "";
    return `<span class="term${state ? ` ${state}` : ""}"${entity}><span class="label">${escapeHtml(label)}</span><span>${value}</span></span>`;
  }

  _stateLabel(stateObj) {
    if (!stateObj) return "–";
    return escapeHtml(this._hass.formatEntityState ? this._hass.formatEntityState(stateObj) : stateObj.state);
  }

  _ago(iso) {
    const minutes = minutesSince(iso, Date.now());
    if (minutes === null) return "–";
    const hass = this._hass;
    if (minutes < 60) return t(hass, "season_ago_min", { value: minutes });
    if (minutes < 48 * 60) return t(hass, "season_ago_h", { value: Math.round(minutes / 60) });
    return t(hass, "season_ago_d", { value: num(minutes / 1440, 1, localeOf(hass)) });
  }

  _render() {
    if (!this._hass || !this._config) return;
    const hass = this._hass;
    const roles = resolveIntegration(hass, CIRCULATION_CARD_ROLES);
    const title = escapeHtml(this._config.title ?? t(hass, "circ_title"));
    let head = "";
    let content;
    if (!roles.reason) {
      content = `<div class="empty">${t(hass, "circ_empty")}</div>`;
    } else {
      head = `${this._switch(roles.main, "mdi:power", "circ_main")}${this._switch(
        roles.continuous,
        "mdi:all-inclusive",
        "circ_continuous"
      )}`;
      content = this._loop(roles.reason);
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
    root.querySelectorAll("[data-entity]").forEach((element) =>
      element.addEventListener("click", (event) => {
        event.stopPropagation();
        this._moreInfo(element.dataset.entity);
      })
    );
    root.querySelectorAll("[data-toggle]").forEach((element) =>
      element.addEventListener("click", () => {
        this._hass.callService("switch", "toggle", { entity_id: element.dataset.toggle });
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

  _switch(stateObj, icon, key) {
    if (!stateObj) return "";
    const on = stateObj.state === "on";
    return `<button type="button" class="pill${on ? " on" : ""}" data-toggle="${escapeHtml(
      stateObj.entity_id
    )}" title="${escapeHtml(t(this._hass, `${key}_${on ? "on" : "off"}`))}"><ha-icon icon="${icon}"></ha-icon>${escapeHtml(
      t(this._hass, key)
    )}</button>`;
  }

  // Pump and reason, then the loop temperatures.
  _loop(reason) {
    const hass = this._hass;
    const attrs = reason.attributes ?? {};
    const pump = attrs.pump_entity ? hass.states[attrs.pump_entity] : undefined;
    const ret = attrs.return_entity ? hass.states[attrs.return_entity] : undefined;
    const outlet = attrs.outlet_entity ? hass.states[attrs.outlet_entity] : undefined;
    const running = pump?.state === "on";
    const terms = [];
    if (pump) {
      terms.push(
        this._term(pump, t(hass, "circ_pump"), escapeHtml(t(hass, running ? "circ_pump_on" : "circ_pump_off")), running ? "ok" : "")
      );
    }
    if (outlet) terms.push(this._term(outlet, t(hass, "circ_outlet"), this._c(outlet.state)));
    if (ret) terms.push(this._term(ret, t(hass, "circ_return"), this._c(ret.state)));
    const extras = extraTerms(hass, this._config.entities, this._term.bind(this));
    const since = pump?.last_changed
      ? `<div class="facts"><span data-entity="${escapeHtml(pump.entity_id)}"><span class="k">${escapeHtml(
          t(hass, "circ_switched")
        )}</span> ${this._ago(pump.last_changed)}</span></div>`
      : "";
    // The reason gets a row of its own: its texts are too long to share one.
    const reasonRow = `<div class="chain">${this._term(reason, t(hass, "circ_reason"), this._stateLabel(reason))}</div>`;
    return `<div class="section">${reasonRow}<div class="chain extra">${terms.join("")}</div>${
      extras ? `<div class="chain extra">${extras}</div>` : ""
    }${since}</div>`;
  }
}
