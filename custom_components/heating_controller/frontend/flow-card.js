/*
 * Flow card.
 *
 * Everything the flow device and the hub decide about the shared flow, on
 * one card: warnings, how the flow target comes about (feedforward plus
 * feedback, curve plus correction to the offset) and the feedback count.
 * Entities are found by translation key; the card needs no configuration.
 */

import { DOMAIN } from "./const.js";
import { num, fixed, localeOf, isOn, withUnit } from "./format.js";
import { escapeHtml } from "./curve.js";
import {
  FLOW_CARD_ROLES,
  externalChangePending,
  minutesSince,
  minutesUntil,
  resolveIntegration,
} from "./flow.js";
import { t } from "./translations.js";

export const FLOW_CARD_TAG = "heating-controller-flow-card";

const FLOW_STYLES = `
  ha-card { padding: 12px 16px; }
  .head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .title { font-size: 1.2em; font-weight: 500; flex: 1 1 auto; }
  .warn { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px;
    border-radius: 12px; font-size: 0.85em; cursor: pointer;
    background: color-mix(in srgb, var(--error-color, #db4437) 18%, transparent);
    color: var(--error-color, #db4437); }
  .warn ha-icon { --mdc-icon-size: 16px; }
  .big { display: flex; align-items: center; gap: 12px; margin: 8px 0 4px; }
  .big .head { display: grid; justify-items: start; }
  .big .value { font-size: 2em; font-weight: 400; cursor: pointer; white-space: nowrap; }
  .big .bump {
    display: grid; font-size: 0.7em; line-height: 1.25; opacity: 0.7;
    color: var(--secondary-text-color); white-space: nowrap;
  }
  .big .source { display: grid; gap: 2px; min-width: 0; color: var(--secondary-text-color); }
  .big .rooms { font-size: 0.85em; }
  .big .rooms b { font-weight: 500; color: var(--primary-text-color); }
  .section { margin-top: 12px; }
  .section h3 { display: flex; align-items: center; gap: 4px; font-size: 0.8em; font-weight: 500; margin: 0 0 4px;
    color: var(--secondary-text-color); text-transform: uppercase; letter-spacing: 0.04em; }
  .chain + .chain { margin-top: 6px; }
  .chain { display: flex; align-items: center; gap: 4px 8px;
    font-variant-numeric: tabular-nums; }
  .term { display: grid; flex: 1 1 0; min-width: 0; text-align: center; cursor: pointer; padding: 2px 6px;
    border-radius: 6px; background: var(--secondary-background-color, rgba(127,127,127,0.1)); }
  .term.ok { background: color-mix(in srgb, var(--success-color, #43a047) 30%, transparent); }
  .term.pending { background: color-mix(in srgb, var(--warning-color, #ffa600) 30%, transparent); }
  .term .label, .term .sub { font-size: 0.7em; color: var(--secondary-text-color);
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .term > .label + span { white-space: nowrap; }
  .op { flex: none; color: var(--secondary-text-color); font-size: 1.5em; line-height: 1; }
  .note { font-size: 0.85em; color: var(--secondary-text-color); margin-top: 4px; }
  /* The heading is all capitals: centre on their height, not the line box. */
  .section h3 ha-icon { --mdc-icon-size: 14px; display: inline-flex; transform: translateY(-2px); }
  .facts { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 0.9em; }
  .facts > * { cursor: pointer; }
  .facts .k { color: var(--secondary-text-color); }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .reset { font: inherit; font-size: 0.85em; cursor: pointer; padding: 2px 10px; border-radius: 12px;
    border: 1px solid var(--divider-color); background: none; color: var(--primary-text-color); }
  .empty { color: var(--secondary-text-color); }
`;

export class HeatingControllerFlowCard extends HTMLElement {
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
    return 6;
  }

  getGridOptions() {
    return { columns: "full", min_columns: 6 };
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  // ---------- helpers ----------

  _n(value, digits = 1) {
    return num(value, digits, localeOf(this._hass));
  }

  _signed(value, digits = 1) {
    const number = Number(value);
    if (value === null || value === undefined || !Number.isFinite(number)) return "–";
    return `${number > 0 ? "+" : number < 0 ? "−" : "±"}${this._n(Math.abs(number), digits)}`;
  }

  // Box values: one decimal with unit, °C for flows and K for differences.
  _c(value) {
    return withUnit(fixed(value, 1, localeOf(this._hass)), "°C");
  }

  _k(value) {
    const number = Number(value);
    if (value === null || value === undefined || value === "" || !Number.isFinite(number)) return "–";
    const sign = number > 0.04 ? "+" : number < -0.04 ? "−" : "±";
    return withUnit(`${sign}${fixed(Math.abs(number), 1, localeOf(this._hass))}`, "K");
  }

  _term(stateObj, label, value, state = "", sub = "") {
    const entity = stateObj ? ` data-entity="${escapeHtml(stateObj.entity_id)}"` : "";
    const below = sub ? `<span class="sub">${escapeHtml(sub)}</span>` : "";
    return `<span class="term${state ? ` ${state}` : ""}"${entity}><span class="label">${escapeHtml(label)}</span><span>${value}</span>${below}</span>`;
  }

  _fact(stateObj, label, value) {
    const entity = stateObj ? ` data-entity="${escapeHtml(stateObj.entity_id)}"` : "";
    return `<span${entity}><span class="k">${escapeHtml(label)}</span> ${value}</span>`;
  }

  _ago(iso) {
    const minutes = minutesSince(iso, Date.now());
    if (minutes === null) return "–";
    const hass = this._hass;
    if (minutes < 60) return t(hass, "flow_ago_min", { value: minutes });
    if (minutes < 48 * 60) return t(hass, "flow_ago_h", { value: Math.round(minutes / 60) });
    return t(hass, "flow_ago_d", { value: Math.round(minutes / 1440) });
  }

  _state(stateObj) {
    if (!stateObj) return "–";
    return escapeHtml(this._hass.formatEntityState ? this._hass.formatEntityState(stateObj) : stateObj.state);
  }

  // ---------- render ----------

  _render() {
    if (!this._hass || !this._config) return;
    const hass = this._hass;
    const roles = resolveIntegration(hass, FLOW_CARD_ROLES);
    const title = escapeHtml(this._config.title ?? t(hass, "flow_title"));
    let content;
    if (!roles.target) {
      content = `<div class="empty">${t(hass, "flow_empty")}</div>`;
    } else {
      content = [
        this._summary(roles),
        this._derivation(roles),
      ].join("");
    }
    const html = `<style>${FLOW_STYLES}</style>
      <ha-card>
        <div class="head"><div class="title">${title}</div>${this._warnings(roles)}</div>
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
    root.querySelectorAll("[data-press]").forEach((element) =>
      element.addEventListener("click", () => {
        if (!window.confirm(t(this._hass, "flow_reset_confirm"))) return;
        this._hass.callService("button", "press", { entity_id: element.dataset.press });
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

  _warnings(roles) {
    const hass = this._hass;
    const chips = [];
    const chip = (entityId, icon, text) =>
      chips.push(
        `<span class="warn"${entityId ? ` data-entity="${escapeHtml(entityId)}"` : ""}><ha-icon icon="${icon}"></ha-icon>${escapeHtml(text)}</span>`
      );
    if (roles.reachable && roles.reachable.state === "off") {
      chip(roles.reachable.entity_id, "mdi:lan-disconnect", t(hass, "flow_warn_unreachable"));
    }
    if (roles.curves && roles.curves.attributes?.outdoor_temperature_c == null) {
      chip(roles.curves.entity_id, "mdi:thermometer-off", t(hass, "flow_warn_outdoor"));
    }
    const cold = Object.values(hass.entities ?? {}).filter(
      (entry) =>
        entry.platform === DOMAIN &&
        entry.translation_key === "radiator_not_heating" &&
        isOn(hass.states[entry.entity_id])
    );
    if (cold.length) {
      chip(
        cold[0].entity_id,
        "mdi:radiator-off",
        t(hass, "flow_warn_radiator", { count: cold.length })
      );
    }
    return chips.join("");
  }

  _summary(roles) {
    const hass = this._hass;
    const attrs = roles.target.attributes ?? {};
    const source = attrs.source;
    // Line one: what sets the flow and why it holds; line two: the rooms behind it,
    // the one that sets it in bold.
    let rooms = [];
    if (source === "lead") {
      // The flow lead rooms, from the hold flow curves (each room carries its lead flag).
      const curveRooms = roles.curves?.attributes?.rooms;
      rooms = Array.isArray(curveRooms)
        ? curveRooms.filter((entry) => entry.lead).map((entry) => entry.name)
        : [attrs.room];
    } else if (source === "boost") {
      rooms = [attrs.boost_room];
    }
    rooms = rooms.filter(Boolean);
    const setter = source === "boost" ? attrs.boost_room : attrs.room;
    const sourceKey =
      source === "lead" && rooms.length === 1 ? "flow_source_lead_one" : `flow_source_${source}`;
    let sourceText = source ? t(hass, sourceKey) : "";
    if (attrs.reason) sourceText += ` · ${t(hass, `flow_reason_${attrs.reason}`)}`;
    const roomsText = rooms
      .map((name) => (name === setter && rooms.length > 1 ? `<b>${escapeHtml(name)}</b>` : escapeHtml(name)))
      .join(", ");
    const value = Number.isFinite(Number.parseFloat(roles.target.state))
      ? `${this._n(roles.target.state)} °C`
      : this._state(roles.target);
    // The heat source adds its raise around 0 °C on top by itself: only a note.
    const bump = Number(attrs.curve_bump_k ?? 0);
    const bumpNote =
      Number.isFinite(bump) && bump >= 0.05
        ? `<span class="bump"><span>${t(hass, "flow_bump_note")}</span><span>${this._k(bump)}</span></span>`
        : "";
    return `<div class="big"><span class="head"><span class="value" data-entity="${escapeHtml(
      roles.target.entity_id
    )}">${value}</span>${bumpNote}</span><span class="source"><span>${sourceText}</span>${
      roomsText ? `<span class="rooms">${roomsText}</span>` : ""
    }</span></div>`;
  }

  _derivation(roles) {
    const hass = this._hass;
    const attrs = roles.target.attributes ?? {};
    const parts = [];
    // Target: feedforward plus feedback, beside a boost.
    parts.push(
      `<div class="chain">${this._term(roles.target, t(hass, "flow_feedforward"), this._c(attrs.feedforward_flow_c))}<span class="op">+</span>${this._term(
        roles.feedback,
        t(hass, "flow_feedback"),
        this._k(attrs.feedback_k)
      )}<span class="op">=</span>${this._term(
        roles.target,
        t(hass, "flow_lead_target"),
        this._c(Number(attrs.feedforward_flow_c) + Number(attrs.feedback_k))
      )}${
        attrs.boost_flow_c != null
          ? `<span class="op">·</span>${this._term(
              roles.target,
              t(hass, "flow_boost", { room: attrs.boost_room ?? "" }),
              this._c(attrs.boost_flow_c)
            )}`
          : ""
      }</div>`
    );
    // The feedback right under the term it explains.
    parts.push(this._feedbackSection(roles));
    parts.push(this._control(roles));
    const frozen = attrs.measured_correction_frozen_reason;
    const notes = [];
    if (frozen) notes.push(t(hass, "flow_correction_frozen", { reason: t(hass, `flow_correction_${frozen}`) }));
    const write = roles.actuatorTarget?.attributes ?? {};
    if (write.last_error) notes.push(`${t(hass, "flow_write_error")}: ${escapeHtml(write.last_error)}`);
    if (externalChangePending(write.external_change, write.last_write)) {
      notes.push(t(hass, "flow_external_change", { ago: this._ago(write.external_change) }));
    }
    return `<div class="section"><h3>${t(hass, "flow_section_derivation")}</h3>${parts.join("")}${
      notes.length ? `<div class="note">${notes.join(" · ")}</div>` : ""
    }</div>`;
  }

  // Control: curve plus measured correction is what the heat source gives
  // without offset; the target minus that is the need, rounded up to the offset.
  _control(roles) {
    const hass = this._hass;
    const attrs = roles.target.attributes ?? {};
    const target = Number.parseFloat(roles.target.state);
    const curve = Number.parseFloat(roles.curve?.state);
    const correction = Number(attrs.measured_correction_k ?? 0);
    const op = (sign) => `<span class="op">${sign}</span>`;
    const rows = [];
    let need = null;
    if (Number.isFinite(curve) && Number.isFinite(target)) {
      const base = curve + correction;
      need = target - base;
      rows.push(
        `<div class="chain">${this._term(roles.curve, t(hass, "flow_curve"), this._c(curve))}${op("+")}${this._term(
          roles.target,
          t(hass, "flow_correction"),
          this._k(correction)
        )}${op("=")}${this._term(roles.target, t(hass, "flow_base"), this._c(base))}</div>`
      );
    }
    const wanted = roles.actuatorTarget?.state;
    const actual = roles.actuatorActual?.state;
    const same =
      Number.isFinite(Number(wanted)) &&
      Number.isFinite(Number(actual)) &&
      Math.abs(Number(wanted) - Number(actual)) < 1e-6;
    // While it differs, the actual offset goes on a small line below, so the box keeps its width.
    const offset = this._term(
      roles.actuatorTarget,
      t(hass, "flow_offset"),
      this._k(wanted),
      same ? "ok" : "pending",
      same || !roles.actuatorActual ? "" : `${t(hass, "flow_actual")} ${this._k(actual)}`
    );
    rows.push(
      `<div class="chain">${
        need === null
          ? this._term(roles.target, t(hass, "flow_lead_target"), this._c(target))
          : `${this._term(roles.target, t(hass, "flow_lead_target"), this._c(target))}${op("−")}${this._term(
              roles.target,
              t(hass, "flow_base"),
              this._c(curve + correction)
            )}${op("=")}${this._term(roles.target, t(hass, "flow_need"), this._k(need))}`
      }${op("→")}${offset}</div>`
    );
    return `<div class="section"><h3>${t(hass, "flow_section_control")}</h3>${rows.join("")}</div>`;
  }

  _feedbackSection(roles) {
    const hass = this._hass;
    const feedback = roles.feedback;
    if (!feedback) return "";
    const attrs = feedback.attributes ?? {};
    const vote = Number(attrs.vote) || 0;
    const facts = [
      this._fact(
        feedback,
        t(hass, "flow_vote"),
        t(hass, vote > 0 ? "flow_vote_up" : vote < 0 ? "flow_vote_down" : "flow_vote_hold")
      ),
    ];
    // The flow lead rooms that decide: short, at their limit, with headroom.
    const rooms = attrs.rooms ?? {};
    for (const state of ["undersupplied", "at_limit", "oversupplied"]) {
      const names = rooms[state] ?? [];
      if (names.length) {
        facts.push(this._fact(feedback, t(hass, `supply_${state}`), escapeHtml(names.join(", "))));
      }
    }
    const locked = Number(attrs.locked_direction) || 0;
    if (locked) {
      const lockLeft = minutesUntil(attrs.locked_until, Date.now());
      facts.push(
        this._fact(
          feedback,
          t(hass, locked > 0 ? "flow_locked_up" : "flow_locked_down"),
          lockLeft === null ? t(hass, "flow_locked") : t(hass, "flow_locked_left", { value: lockLeft })
        )
      );
    }
    if (attrs.frozen) {
      facts.push(
        this._fact(feedback, t(hass, "flow_frozen"), t(hass, `flow_freeze_${attrs.frozen_reason}`))
      );
    }
    if (attrs.catch_up_until) {
      facts.push(
        this._fact(
          feedback,
          t(hass, "flow_catch_up"),
          `${t(hass, `flow_freeze_${attrs.catch_up_reason}`)}`
        )
      );
    }
    facts.push(this._fact(feedback, t(hass, "flow_last_change"), this._ago(attrs.last_change)));
    const reset = roles.reset
      ? `<button type="button" class="reset" data-press="${escapeHtml(roles.reset.entity_id)}">${t(
          hass,
          "flow_reset"
        )}</button>`
      : "";
    return `<div class="section"><h3>${t(hass, "flow_section_feedback")}</h3><div class="facts">${facts.join("")}</div>${
      reset ? `<div class="row" style="margin-top:6px">${reset}</div>` : ""
    }</div>`;
  }
}
