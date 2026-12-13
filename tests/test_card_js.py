"""Logic tests for the shipped Lovelace card, executed in a real JS engine.

The card is plain ES2020 split across sibling modules, with no build tooling.
QuickJS has no module resolver, so the harness flattens the modules the same
way a bundler would: strip the import lines, drop the `export` keywords,
concatenate in dependency order. That only works because the modules are
side-effect free apart from the entry point, which is not loaded here.

Only DOM-free helpers are exercised — enough to pin the config round-trip,
where a silent data-loss bug lived, and the seeded detail rows.
"""

import json
import re
from pathlib import Path

import pytest

quickjs = pytest.importorskip("quickjs")

from heating_controller import frontend

_FRONTEND_DIR = Path(frontend._FRONTEND_DIR)

_MODULES = [
    "translations.js",
    "const.js",
    "format.js",
    "config.js",
    "entities.js",
    "card-styles.js",
    "editor-styles.js",
    "controls.js",
    "card.js",
    "editor.js",
    "curve.js",
    "curve-card.js",
    "rooms.js",
    "rooms-card.js",
    "flow.js",
    "flow-card.js",
    "season.js",
    "season-card.js",
    "hot-water.js",
    "hot-water-card.js",
    "circulation-card.js",
]

_IMPORT_RE = re.compile(
    r"^import\s+(?:(?P<names>\{[^}]*\})\s+from\s+)?[\"'](?P<source>[^\"']+)[\"'];\s*$",
    re.MULTILINE | re.DOTALL,
)

_DOM_STUBS = """
var window = globalThis;
var console = { info: function(){}, warn: function(){}, error: function(){} };
var customElements = { define: function(){}, get: function(){} };
var document = { createElement: function(){ return {}; } };
var HTMLElement = function(){};
HTMLElement.prototype = {};
var CustomEvent = function(){};
var setTimeout = function(){};
var clearTimeout = function(){};
"""


def _flatten(source: str) -> str:
    """Turn one ES module into plain script text."""
    without_imports = _IMPORT_RE.sub("", source)
    return re.sub(r"^export\s+", "", without_imports, flags=re.MULTILINE)


@pytest.fixture(scope="module")
def ctx() -> quickjs.Context:
    context = quickjs.Context()
    context.eval(_DOM_STUBS)
    for name in _MODULES:
        context.eval(_flatten((_FRONTEND_DIR / name).read_text(encoding="utf-8")))
    return context


def _json(ctx, expression: str):
    import json

    return json.loads(ctx.eval(f"JSON.stringify({expression})"))


def _imports_of(path: Path) -> list[tuple[str, list[str]]]:
    """[(source file, [imported names]), ...] for one module."""
    found = []
    for match in _IMPORT_RE.finditer(path.read_text(encoding="utf-8")):
        names = match.group("names") or ""
        found.append(
            (
                match.group("source"),
                [n.strip() for n in names.strip("{} \n").split(",") if n.strip()],
            )
        )
    return found


def _exports_of(path: Path) -> set[str]:
    source = path.read_text(encoding="utf-8")
    return set(
        re.findall(r"^export\s+(?:const|class|function)\s+(\w+)", source, re.MULTILINE)
    )


def test_every_import_resolves_to_an_exported_symbol() -> None:
    """The browser fails loudly on a bad import; the QuickJS harness does not.

    It strips imports before evaluating, so a typo'd or removed export would
    still pass every other test in this file and only break in production.
    """
    problems = []
    for path in sorted(_FRONTEND_DIR.glob("*.js")):
        for source, names in _imports_of(path):
            target = _FRONTEND_DIR / source.removeprefix("./")
            if not target.is_file():
                problems.append(f"{path.name}: imports missing file {source}")
                continue
            missing = set(names) - _exports_of(target)
            if missing:
                problems.append(
                    f"{path.name}: {source} does not export {sorted(missing)}"
                )
    assert not problems, "\n".join(problems)


def test_flatten_order_covers_every_module() -> None:
    """A new module that nothing lists here would silently not be tested."""
    on_disk = {p.name for p in _FRONTEND_DIR.glob("*.js")}
    assert on_disk == set(_MODULES) | {frontend.CARD_FILENAME}


def test_translations_cover_the_same_keys(ctx) -> None:
    """A key present in one language and missing in another falls back
    silently to English, which reads as a bug rather than a gap."""
    english = set(_json(ctx, "Object.keys(TRANSLATIONS.en)"))
    german = set(_json(ctx, "Object.keys(TRANSLATIONS.de)"))
    assert english == german


def test_translation_falls_back_and_substitutes(ctx) -> None:
    assert ctx.eval('t({locale: {language: "de"}}, "section_details")') == "Details"
    assert ctx.eval('t({locale: {language: "fr"}}, "status_blocked")') == "Blocked", (
        "unknown language must fall back to English, not to the key"
    )
    assert ctx.eval('t(null, "status_blocked")') == "Blocked"
    assert ctx.eval('t({}, "totally_unknown_key")') == "totally_unknown_key"
    assert (
        ctx.eval(
            't({locale: {language: "en"}}, "error_missing_entities", {missing: "mode"})'
        )
        == "This device is missing entities (mode)."
    )


def test_normalize_accepts_both_forms(ctx) -> None:
    result = _json(
        ctx,
        'normalizeItems(["sensor.a", {entity: "sensor.b", name: "B"}])',
    )
    assert result == [{"entity": "sensor.a"}, {"entity": "sensor.b", "name": "B"}]


def test_normalize_drops_broken_entries(ctx) -> None:
    """Configs damaged by an earlier version must heal, not render undefined."""
    result = _json(ctx, 'normalizeItems(["sensor.a", null, {}, undefined])')
    assert result == [{"entity": "sensor.a"}]


def test_compact_form_survives_a_second_round_trip(ctx) -> None:
    """The editor writes entries without name/icon back as bare strings.

    Mapping over that result again used to read .entity off a string, which is
    undefined — so every plain entry vanished on the next edit.
    """
    ctx.eval(
        """
        var compact = function (items) {
          return normalizeItems(items).map(function (item) {
            return !item.name && !item.icon ? item.entity : item;
          });
        };
        var once = compact(["sensor.a", {entity: "sensor.b", name: "B"}]);
        var twice = compact(once);
        """
    )
    assert _json(ctx, "once") == ["sensor.a", {"entity": "sensor.b", "name": "B"}]
    assert _json(ctx, "twice") == _json(ctx, "once")


def test_legacy_extra_entities_are_split_by_position(ctx) -> None:
    result = _json(
        ctx,
        """migrateLegacyConfig({
             device: "abc",
             extra_entities: [
               "sensor.detail",
               {entity: "sensor.head", position: "header"}
             ]
           })""",
    )
    assert result == {
        "device": "abc",
        "detail_entities": [{"entity": "sensor.detail"}],
        "header_entities": [{"entity": "sensor.head"}],
    }


def test_normalize_detail_keeps_key_and_entity_entries(ctx) -> None:
    result = _json(
        ctx,
        'normalizeDetail(["sensor.x", {key: "room_sensor"}, {entity: "sensor.y", name: "Y"}, {}, null])',
    )
    assert result == [
        {"entity": "sensor.x"},
        {"key": "room_sensor"},
        {"entity": "sensor.y", "name": "Y"},
    ]


_HASS_FIXTURE = """
var hass = {
  locale: { language: "en" },
  entities: {
    "sensor.katharina_raumtemperatur": {
      device_id: "dev", platform: "heating_controller",
      translation_key: "room_temperature", entity_id: "sensor.katharina_raumtemperatur",
    },
    "binary_sensor.katharina_heizautomatik": {
      device_id: "dev", platform: "heating_controller",
      translation_key: "heating_automation",
      entity_id: "binary_sensor.katharina_heizautomatik",
    },
    "sensor.katharina_heating_demand": {
      device_id: "dev", platform: "heating_controller",
      translation_key: "heating_demand", entity_id: "sensor.katharina_heating_demand",
    },
  },
  states: {
    "sensor.katharina_raumtemperatur": {
      entity_id: "sensor.katharina_raumtemperatur",
      state: "21.4",
      attributes: {
        used_strategy: "room_sensor", room_sensor_temp_c: 21.4,
        trv_temperatures: { "climate.gross": 21.1, "climate.klein": 21.2 },
      },
    },
    "binary_sensor.katharina_heizautomatik": {
      entity_id: "binary_sensor.katharina_heizautomatik",
      state: "on",
      attributes: {
        window_contact_entities: ["binary_sensor.fenster_a"],
      },
    },
    "sensor.katharina_heating_demand": {
      state: "0",
      attributes: { trv_target_temps: { "climate.gross": 5, "climate.klein": 5 } },
    },
    "climate.gross": { state: "heat", attributes: { friendly_name: "Heizung groß" } },
    "climate.klein": { state: "heat", attributes: { friendly_name: "Heizung klein" } },
    "binary_sensor.fenster_a": { state: "off", attributes: { friendly_name: "Fenster A" } },
  },
};
var roles = resolveRoles(hass, "dev");
"""


def test_resolve_roles_maps_by_translation_key(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    assert ctx.eval("roles.roomTemp.entity_id") == "sensor.katharina_raumtemperatur"
    assert (
        ctx.eval("roles.automation.entity_id")
        == "binary_sensor.katharina_heizautomatik"
    )


def test_radiator_alert_is_quiet_without_a_cold_radiator(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    assert ctx.eval("radiatorAlert(hass, roles)") is None


def test_radiator_alert_names_the_cold_trvs(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval(
        """
hass.entities["binary_sensor.katharina_heizkorper_heizt_nicht"] = {
  entity_id: "binary_sensor.katharina_heizkorper_heizt_nicht",
  device_id: "dev", platform: "heating_controller",
  translation_key: "radiator_not_heating",
};
hass.states["binary_sensor.katharina_heizkorper_heizt_nicht"] = {
  entity_id: "binary_sensor.katharina_heizkorper_heizt_nicht",
  state: "on",
  attributes: { trv_entities: ["climate.klein"] },
};
var alertRoles = resolveRoles(hass, "dev");
var alert = radiatorAlert(hass, alertRoles);
"""
    )
    assert (
        ctx.eval("alert.entityId") == "binary_sensor.katharina_heizkorper_heizt_nicht"
    )
    assert ctx.eval("alert.text") == (
        "Radiator not heating – check or bleed it: Heizung klein"
    )


def test_managed_rows_seed_sensor_trvs_and_windows(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    keys = _json(ctx, "managedDetailRows(hass, roles).map(function(r){return r.key;})")
    assert keys == [
        "room_sensor",
        "trv:climate.gross",
        "trv:climate.klein",
        "window:binary_sensor.fenster_a",
    ]


def test_managed_row_defaults(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    rows = _json(ctx, "managedDetailRows(hass, roles)")
    by_key = {r["key"]: r for r in rows}
    assert by_key["room_sensor"]["value"] == "21.4 °C"
    assert by_key["room_sensor"]["name"] == "Sensor"
    assert by_key["trv:climate.gross"]["name"] == "Heizung groß"
    assert by_key["trv:climate.gross"]["value"] == "21.1 °C → 5 °C"
    assert by_key["window:binary_sensor.fenster_a"]["value"] == "Closed"


def test_trv_rows_show_the_valve_opening(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval(
        'hass.states["sensor.katharina_heating_demand"].attributes.trv_valve_positions'
        ' = { "climate.gross": 34.4, "climate.klein": null };'
    )
    rows = _json(ctx, "managedDetailRows(hass, roles)")
    by_key = {r["key"]: r for r in rows}
    assert by_key["trv:climate.gross"]["value"] == "21.1 °C → 5 °C · 34 %"
    assert by_key["trv:climate.klein"]["value"] == "21.2 °C → 5 °C"
    ctx.eval(
        'delete hass.states["sensor.katharina_heating_demand"].attributes.trv_valve_positions;'
    )


_ADDITIONAL_HEAT = """
hass.entities["sensor.katharina_zusatzwarme"] = {
  entity_id: "sensor.katharina_zusatzwarme",
  device_id: "dev", platform: "heating_controller",
  translation_key: "additional_heat",
};
hass.states["sensor.katharina_zusatzwarme"] = {
  entity_id: "sensor.katharina_zusatzwarme",
  state: "%s",
  attributes: { ungated_w: %s },
};
var heatRoles = resolveRoles(hass, "dev");
var heatRow = managedDetailRows(hass, heatRoles).filter(
  function(r){ return r.key === "additional_heat"; }
)[0] || null;
"""


def test_additional_heat_row_shows_the_used_gain(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval(_ADDITIONAL_HEAT % ("120.4", "120.4"))
    row = _json(ctx, "heatRow")
    assert row["entity"] == "sensor.katharina_zusatzwarme"
    assert row["name"] == "Additional heat"
    assert row["value"] == "120 W"


def test_additional_heat_row_names_what_is_still_learning(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval('hass.locale.language = "de";')
    ctx.eval(_ADDITIONAL_HEAT % ("0", "85.2"))
    row = _json(ctx, "heatRow")
    assert row["name"] == "Zusatzwärme"
    assert row["value"] == "0 W (lernt: 85 W)"
    ctx.eval('hass.locale.language = "en";')


def test_additional_heat_row_hidden_while_unknown(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval(_ADDITIONAL_HEAT % ("unknown", "null"))
    assert ctx.eval("heatRow") is None


def test_managed_rows_follow_the_language(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval('hass.locale.language = "de";')
    rows = _json(ctx, "managedDetailRows(hass, roles)")
    by_key = {r["key"]: r for r in rows}
    assert by_key["window:binary_sensor.fenster_a"]["value"] == "Geschlossen"
    ctx.eval('hass.locale.language = "en";')


def test_managed_header_rows_seed_the_room_temperature(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    rows = _json(ctx, "managedHeaderRows(hass, roles)")
    assert rows == [
        {
            "key": "room_temp",
            "entity": "sensor.katharina_raumtemperatur",
            "label": "Room temperature",
            "icon": "mdi:thermometer",
        }
    ]


def test_managed_header_rows_empty_without_a_room_temp_role(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval("var noRoomTemp = {};")
    assert _json(ctx, "managedHeaderRows(hass, noRoomTemp)") == []


def test_managed_header_rows_follow_the_language(ctx) -> None:
    ctx.eval(_HASS_FIXTURE)
    ctx.eval('hass.locale.language = "de";')
    rows = _json(ctx, "managedHeaderRows(hass, roles)")
    assert rows[0]["label"] == "Raumtemperatur"
    ctx.eval('hass.locale.language = "en";')


@pytest.mark.parametrize(
    ("status", "attributes", "value", "verdict"),
    [
        ("undersupplied", "{opening_pct: 100}", "Undersupplied · 100 % ⚠", "low"),
        ("at_limit", "{opening_pct: 88}", "At limit · 88 %", "ok"),
        ("supplied", "{opening_pct: 60}", "Supplied · 60 %", "ok"),
        ("oversupplied", "{opening_pct: 30}", "Oversupplied · 30 %", "idle"),
        ("gains", "{opening_pct: 5}", "Gains · 5 %", "idle"),
        (
            "radiator_not_heating",
            "{opening_pct: 95}",
            "Radiator not heating · 95 % ⚠",
            "low",
        ),
        (
            "not_rated",
            '{reason: "window_open", opening_pct: null}',
            "Not rated · window open",
            "",
        ),
    ],
)
def test_supply_presentation(
    ctx, status: str, attributes: str, value: str, verdict: str
) -> None:
    """Rated: state and mean valve opening; not rated: state and why."""
    result = _json(
        ctx,
        'supplyPresentation({locale: {language: "en"}}, '
        f'{{state: "{status}", attributes: {attributes}}})',
    )
    assert result["value"] == value
    assert result["verdict"] == verdict
    assert result["hint"]


def test_supply_presentation_survives_an_unknown_status(ctx) -> None:
    """A future backend state must degrade to the bare state, not to nothing."""
    result = _json(
        ctx,
        'supplyPresentation({locale: {language: "en"}}, '
        '{state: "brand_new", attributes: {}})',
    )
    assert result["value"] == "brand_new"
    assert result["verdict"] == ""
    assert "hint" not in result


@pytest.mark.parametrize(
    ("status", "attributes", "label", "title"),
    [
        (
            "oversupplied",
            "{opening_pct: 34.4}",
            "Oversupplied",
            None,
        ),
        ("at_limit", "{opening_pct: null}", "At limit", None),
        (
            "not_rated",
            '{reason: "window_open"}',
            "Not rated",
            "Not rated: ",
        ),
    ],
)
def test_supply_chip(ctx, status: str, attributes: str, label: str, title) -> None:
    """The chip: the state alone; not rated with its reason in the title."""
    result = _json(
        ctx,
        'supplyChip({locale: {language: "en"}}, '
        f'{{state: "{status}", attributes: {attributes}}}, "Not rated")',
    )
    assert result["state"] == status
    assert result["name"] == label
    if title:
        assert result["title"].startswith(title)


@pytest.mark.parametrize(
    ("status", "attributes", "mean"),
    [
        (
            "at_limit",
            '{deficit_c: 0.21, window_start: "2026-12-06T12:00:00+01:00"}',
            "Ø −0,2 K seit 12:00",
        ),
        ("supplied", "{deficit_c: -0.27}", "Ø +0,3 K"),
        ("supplied", "{deficit_c: 0.04}", "Ø ±0,0 K"),
        ("supplied", "{deficit_c: null}", None),
        ("not_rated", "{deficit_c: 0.5}", None),
        ("brand_new", "{deficit_c: 0.5}", None),
    ],
)
def test_supply_mean(ctx, status: str, attributes: str, mean) -> None:
    """The room's mean distance to target, room minus target, with the window start."""
    result = _json(
        ctx,
        'supplyMean({locale: {language: "de"}}, '
        f'{{state: "{status}", attributes: {attributes}}})',
    )
    # The test runtime may lack Intl: either decimal sign.
    assert (result.replace(".", ",") if result else result) == mean


def test_supply_chip_and_presentation_carry_the_mean(ctx) -> None:
    obj = '{state: "at_limit", attributes: {opening_pct: 97, deficit_c: 0.21}}'
    chip = _json(ctx, f'supplyChip({{locale: {{language: "en"}}}}, {obj})')
    assert chip["mean"].replace(",", ".") == "Ø −0.2 K"
    assert chip["means"].replace(",", ".") == "Ø 97 % · −0.2 K"
    assert chip["name"] == "At limit"
    shown = _json(ctx, f'supplyPresentation({{locale: {{language: "en"}}}}, {obj})')
    assert shown["value"].replace(",", ".") == "At limit · 97 % · Ø −0.2 K"


def test_supply_chip_is_null_for_an_unknown_status(ctx) -> None:
    assert (
        _json(
            ctx,
            'supplyChip({locale: {language: "en"}}, {state: "brand_new", attributes: {}})',
        )
        is None
    )


def test_number_formatting_drops_trailing_zeros(ctx) -> None:
    """`digits` is a maximum, not a fixed width -- "21 °C", not "21.0 °C"."""
    assert ctx.eval("num(21.0)") == "21"
    assert ctx.eval("num(21.45)") == "21.5"
    assert ctx.eval('num("-1.0")') == "-1"
    assert ctx.eval("num(640, 0)") == "640"


def test_number_formatting_survives_bad_input(ctx) -> None:
    assert ctx.eval('num("unavailable")') == "–"
    assert ctx.eval("num(undefined)") == "–"


def test_entity_value_rounds_numbers_with_their_unit(ctx) -> None:
    assert (
        ctx.eval(
            'entityValue({}, {state: "39", attributes: {unit_of_measurement: "%"}})'
        )
        == "39 %"
    )
    assert (
        ctx.eval(
            'entityValue({}, {state: "11.27", attributes: {unit_of_measurement: "°C"}})'
        )
        == "11.3 °C"
    )


def test_entity_value_shows_text_states_instead_of_a_dash(ctx) -> None:
    """An enum sensor (Danfoss adaptation status) used to render as "–"."""
    assert ctx.eval('entityValue({}, {state: "found", attributes: {}})') == "found"
    assert (
        ctx.eval(
            """entityValue(
                 {formatEntityState: function (s) { return "HA:" + s.state; }},
                 {state: "found", attributes: {}}
               )"""
        )
        == "HA:found"
    )


def test_entity_value_relabels_through_state_labels(ctx) -> None:
    labels = '{found: "Gefunden", none: "Keine"}'
    assert (
        ctx.eval(f'entityValue({{}}, {{state: "found", attributes: {{}}}}, {labels})')
        == "Gefunden"
    )
    # A state the map doesn't cover falls back to the plain text.
    assert (
        ctx.eval(f'entityValue({{}}, {{state: "lost", attributes: {{}}}}, {labels})')
        == "lost"
    )


def test_entity_value_keeps_a_dash_for_unavailable(ctx) -> None:
    assert (
        ctx.eval(
            'entityValue({}, {state: "unavailable", attributes: {unit_of_measurement: "%"}})'
        )
        == "– %"
    )


_BUTTON_STUB = """
var makeButtonStub = function () {
  var el = { disabled: false, innerHTML: "", _class: "", _listeners: {} };
  Object.defineProperty(el, "className", {
    get: function () { return this._class; },
    set: function (v) { this._class = v; },
  });
  el.addEventListener = function (type, fn) { this._listeners[type] = fn; };
  return el;
};
"""


def test_boost_button_selects_boost_when_inactive(ctx) -> None:
    ctx.eval(_BUTTON_STUB)
    ctx.eval(
        """
        var calls = [];
        var realCreateElement = document.createElement;
        document.createElement = function () { return makeButtonStub(); };
        var btn = boostButton({}, false, { selectMode: function (m) { calls.push(m); } });
        document.createElement = realCreateElement;
        btn._listeners.click({ stopPropagation: function () {} });
        """
    )
    assert ctx.eval("btn.disabled") is False
    assert _json(ctx, "calls") == ["boost"]


_ELEMENT_STUB = """
var makeElementStub = function () {
  var el = { disabled: false, textContent: "", innerHTML: "", _class: "", children: [],
             style: { setProperty: function () {} }, _listeners: {} };
  Object.defineProperty(el, "className", {
    get: function () { return this._class; },
    set: function (v) { this._class = v; },
  });
  el.addEventListener = function (type, fn) { this._listeners[type] = fn; };
  el.appendChild = function (child) { this.children.push(child); return child; };
  el.append = function () {
    for (var i = 0; i < arguments.length; i++) this.children.push(arguments[i]);
  };
  return el;
};
"""


def test_comfort_condition_toggle_missing_entity_returns_null(ctx) -> None:
    ctx.eval(_ELEMENT_STUB)
    ctx.eval(
        """
        var realCreateElement = document.createElement;
        document.createElement = function () { return makeElementStub(); };
        var result = comfortConditionToggle(
          { states: {} }, "switch.missing", { setBoolean: function () {}, moreInfo: function () {} }
        );
        document.createElement = realCreateElement;
        """
    )
    assert ctx.eval("result") is None


def test_comfort_condition_toggle_writable_sets_explicit_state(ctx) -> None:
    """A segmented An/Aus control must set the state its label promises, not
    toggle -- clicking An while already on must still be a no-op-safe 'on'."""
    ctx.eval(_ELEMENT_STUB)
    ctx.eval(
        """
        var calls = [];
        var hass = {
          locale: { language: "en" },
          states: { "switch.desk": { state: "on", attributes: { friendly_name: "Desk plug" } } },
        };
        var realCreateElement = document.createElement;
        document.createElement = function () { return makeElementStub(); };
        var row = comfortConditionToggle(hass, "switch.desk", {
          setBoolean: function (id, on) { calls.push([id, on]); },
          moreInfo: function () {},
        });
        document.createElement = realCreateElement;
        var onButton = row.children[0];
        var offButton = row.children[1];
        """
    )
    assert ctx.eval("onButton._class") == "segment active"
    assert ctx.eval("offButton._class") == "segment"
    ctx.eval("onButton._listeners.click({ stopPropagation: function () {} });")
    ctx.eval("offButton._listeners.click({ stopPropagation: function () {} });")
    assert _json(ctx, "calls") == [["switch.desk", True], ["switch.desk", False]]


def test_comfort_condition_toggle_uses_editor_overrides(ctx) -> None:
    """The editor lets a user override the generic An/Aus label and icon per
    condition -- those overrides must win over the translated default."""
    ctx.eval(_ELEMENT_STUB)
    ctx.eval(
        """
        var hass = {
          locale: { language: "en" },
          states: { "switch.desk": { state: "off", attributes: {} } },
        };
        var realCreateElement = document.createElement;
        document.createElement = function () { return makeElementStub(); };
        var row = comfortConditionToggle(
          hass,
          {
            entity: "switch.desk", icon_on: "mdi:briefcase", icon_off: "mdi:home",
            label_on: "Homeoffice", label_off: "Zuhause",
          },
          { setBoolean: function () {}, moreInfo: function () {} }
        );
        document.createElement = realCreateElement;
        """
    )
    assert (
        ctx.eval("row.children[0].innerHTML")
        == '<ha-icon icon="mdi:briefcase"></ha-icon>Homeoffice'
    )
    assert (
        ctx.eval("row.children[1].innerHTML")
        == '<ha-icon icon="mdi:home"></ha-icon>Zuhause'
    )
    assert ctx.eval("row.children[1]._class") == "segment active"


def test_comfort_condition_toggle_read_only_shows_single_active_state(ctx) -> None:
    """A non-writable condition (e.g. a schedule or template binary_sensor)
    offers no choice, so it must not render both options -- only whichever
    state currently applies. Styled as a header-value tile, not the
    segmented/boost pill shape, so it never reads as something you can tap
    to change."""
    ctx.eval(_ELEMENT_STUB)
    ctx.eval(
        """
        var seen = [];
        var hass = {
          locale: { language: "en" },
          states: { "binary_sensor.homeoffice": { state: "on", attributes: {} } },
        };
        var realCreateElement = document.createElement;
        document.createElement = function () { return makeElementStub(); };
        var el = comfortConditionToggle(hass, "binary_sensor.homeoffice", {
          setBoolean: function () { throw new Error("must not be called"); },
          moreInfo: function (id) { seen.push(id); },
        });
        document.createElement = realCreateElement;
        """
    )
    assert ctx.eval("el._class") == "value condition-indicator"
    assert ctx.eval("el.children.length") == 0
    assert ctx.eval("el.innerHTML") == '<span class="num">On</span>'
    ctx.eval("el._listeners.click({ stopPropagation: function () {} });")
    assert _json(ctx, "seen") == ["binary_sensor.homeoffice"]


def test_comfort_condition_toggle_read_only_reflects_off_state(ctx) -> None:
    ctx.eval(_ELEMENT_STUB)
    ctx.eval(
        """
        var hass = {
          locale: { language: "en" },
          states: { "binary_sensor.homeoffice": { state: "off", attributes: {} } },
        };
        var realCreateElement = document.createElement;
        document.createElement = function () { return makeElementStub(); };
        var el = comfortConditionToggle(
          hass,
          { entity: "binary_sensor.homeoffice", label_on: "Homeoffice", label_off: "Zuhause",
            icon_on: "mdi:briefcase", icon_off: "mdi:home" },
          { setBoolean: function () {}, moreInfo: function () {} }
        );
        document.createElement = realCreateElement;
        """
    )
    assert (
        ctx.eval("el.innerHTML")
        == '<ha-icon icon="mdi:home"></ha-icon><span class="num">Zuhause</span>'
    )


def test_boost_button_has_no_click_handler_when_active(ctx) -> None:
    """Active boost has exactly one way out (Entblocken) -- the button itself
    must not offer a second, competing toggle-off."""
    ctx.eval(_BUTTON_STUB)
    ctx.eval(
        """
        var calls = [];
        var realCreateElement = document.createElement;
        document.createElement = function () { return makeButtonStub(); };
        var btn = boostButton({}, true, { selectMode: function (m) { calls.push(m); } });
        document.createElement = realCreateElement;
        """
    )
    assert ctx.eval("btn.disabled") is True
    assert ctx.eval("typeof btn._listeners.click") == "undefined"


_CURVE = (
    "{outdoorCold: -13, outdoorWarm: 18, flowCold: 50, flowWarm: 29,"
    " bump: 2, bumpWidth: 4}"
)


def test_curve_card_follows_the_python_heating_curve(ctx) -> None:
    """The card draws the heat source's curve itself; it must agree with
    HeatingCurve.flow_at, flat ends and bump included."""
    from heating_controller.control.flow import HeatingCurve

    curve = HeatingCurve(
        outdoor_cold_c=-13,
        outdoor_warm_c=18,
        flow_cold_c=50,
        flow_warm_c=29,
        bump_k=2,
        bump_width_k=4,
    )
    for outdoor in (-20, -13, -5, -1.5, 0, 1, 2, 7, 18, 25):
        assert ctx.eval(f"curveFlowAt({_CURVE}, {outdoor})") == curve.flow_at(outdoor)


def test_curve_card_bump_follows_the_python_heating_curve(ctx) -> None:
    """The card's raise around 0 °C agrees with HeatingCurve.bump_at."""
    from heating_controller.control.flow import HeatingCurve

    curve = HeatingCurve(-13, 18, 50, 29, bump_k=2, bump_width_k=8)
    wide = _CURVE.replace("bumpWidth: 4", "bumpWidth: 8")
    for outdoor in (-5, -4, -2, -1, 0, 1, 3, 4, 7):
        assert ctx.eval(f"curveBumpAt({wide}, {outdoor})") == pytest.approx(
            curve.bump_at(outdoor)
        )


def test_curve_card_recommendation_takes_the_highest_lead_room(ctx) -> None:
    rooms = (
        "[{name: 'A', lead: true, flow_c: [40, 30]},"
        " {name: 'B', lead: true, flow_c: [42, null]},"
        " {name: 'C', lead: false, flow_c: [50, 35]}]"
    )
    # Without feedback: the curve follows what the rooms have learned.
    assert _json(ctx, f"recommendationSeries({rooms})") == [42, 30]
    assert (
        _json(ctx, "recommendationSeries([{name: 'C', lead: false, flow_c: [1]}])")
        == []
    )
    # The envelope over any room choice, lead or not, for the trial curve's ends.
    assert _json(ctx, f"envelopeSeries({rooms}, 1)") == [51, 36]
    assert _json(ctx, "envelopeSeries([], 1)") == []


def test_curve_card_tightest_point_stays_inside_the_curve(ctx) -> None:
    result = _json(
        ctx,
        "tightestPoint([-14, -13, 0, 18], [50, 50, 43, 29], [60, 45, 44, 30],"
        f" {_CURVE})",
    )
    # -14 lies beyond the curve's cold end and does not count.
    assert result == {"reserve": -1, "outdoor": 0}


def test_curve_card_covering_ends_leave_no_deficit(ctx) -> None:
    # A recommendation that bulges up to 4.8 K above the straight line
    # between its values at the curve's ends (47 at -13, 30 at 18).
    ctx.eval(
        "var COVER_X = []; var COVER_REC = [];"
        " for (var x = -15; x <= 20; x++) { COVER_X.push(x);"
        " COVER_REC.push(Math.round((47 - 17 * (x + 13) / 31"
        " + 0.02 * (x + 13) * (18 - x)) * 10) / 10); }"
    )
    ends = _json(ctx, f"coveringEnds({_CURVE}, COVER_X, COVER_REC)")
    # The ends alone would give 47 and 30; the bulge lifts both.
    assert ends == {"flowCold": 52, "flowWarm": 35}
    # Covered by the straight line alone: the raise around 0 °C does not count.
    tight = _json(
        ctx,
        f"tightestPoint(COVER_X, baseSeries(Object.assign({{}}, {_CURVE}, "
        f"{json.dumps(ends)}), COVER_X), COVER_REC, {_CURVE})",
    )
    assert tight["reserve"] >= 0
    assert _json(ctx, f"curveBaseAt({_CURVE}, 0)") == round(50 - 21 / 31 * 13, 1)
    assert _json(ctx, f"coveringEnds({_CURVE}, [0, 1], [40, 39])") is None


def test_curve_card_escapes_room_names(ctx) -> None:
    assert ctx.eval("escapeHtml('<b>\"A&B\"</b>')") == (
        "&lt;b&gt;&quot;A&amp;B&quot;&lt;/b&gt;"
    )


_ROOMS_HASS = """({
  floors: {
    og: {name: 'Obergeschoss', level: 1},
    eg: {name: 'Erdgeschoss', level: 0},
  },
  areas: {a1: {floor_id: 'eg'}, a2: {floor_id: 'eg'}, a3: {floor_id: 'og'}, a4: {}},
  devices: {
    d1: {name: 'Wohnzimmer', area_id: 'a1'},
    d2: {name: 'Esszimmer', name_by_user: 'Essen', area_id: 'a2'},
    d3: {name: 'Bad', area_id: 'a3'},
    d4: {name: 'Werkstatt', area_id: 'a4'},
    d5: {name: 'Fremd'},
  },
  entities: {
    'climate.a': {platform: 'heating_controller', translation_key: 'room_climate', device_id: 'd1'},
    'climate.b': {platform: 'heating_controller', translation_key: 'room_climate', device_id: 'd2'},
    'climate.c': {platform: 'heating_controller', translation_key: 'room_climate', device_id: 'd3'},
    'climate.d': {platform: 'heating_controller', translation_key: 'room_climate', device_id: 'd4'},
    'climate.e': {platform: 'other', translation_key: 'room_climate', device_id: 'd5'},
    'sensor.f': {platform: 'heating_controller', translation_key: 'supply', device_id: 'd1'},
  },
})"""


def test_rooms_card_finds_rooms_by_their_mode_entity(ctx) -> None:
    assert _json(ctx, f"roomDeviceIds({_ROOMS_HASS})") == ["d1", "d2", "d3", "d4"]


def test_rooms_card_groups_by_floor_level_then_configured_order(ctx) -> None:
    groups = _json(
        ctx,
        f"groupRooms({_ROOMS_HASS}, ['d3', 'd4', 'd1', 'd2'], null,"
        " ['Wohnzimmer', 'Essen'])",
    )
    assert [(g["name"], [r["name"] for r in g["rooms"]]) for g in groups] == [
        ("Erdgeschoss", ["Wohnzimmer", "Essen"]),
        ("Obergeschoss", ["Bad"]),
        ("", ["Werkstatt"]),
    ]
    # The configured order (by name or device id) wins over the integration's.
    groups = _json(
        ctx,
        f"groupRooms({_ROOMS_HASS}, ['d1', 'd2'], ['d2'], ['Wohnzimmer', 'Essen'])",
    )
    assert [r["id"] for r in groups[0]["rooms"]] == ["d2", "d1"]


def test_rooms_card_shortens_trv_names_to_what_differs(ctx) -> None:
    assert _json(
        ctx,
        "trvLabels({a: 'Heizung_Wohnzimmergross', b: 'Heizung_Wohnzimmerklein'})",
    ) == {"a": "Gross", "b": "Klein"}
    assert _json(ctx, "trvLabels({a: 'Heizung_Bad'})") == {"a": ""}


def test_rooms_card_judges_learning_states(ctx) -> None:
    assert ctx.eval("learningJudgement('ua', 'learned')") == "ok"
    assert ctx.eval("learningJudgement('ua', 'drift')") == "attention"
    assert ctx.eval("learningJudgement('capacity', 'disturbed')") == "attention"
    assert ctx.eval("learningJudgement('capacity', 'collecting')") == ""


_ROOMS_RENDER_SETUP = """
HTMLElement.prototype.attachShadow = function () {
  this.shadowRoot = { innerHTML: '', querySelectorAll: function () { return []; } };
  return this.shadowRoot;
};
var E = {}, S = {}, DEV = {flow: {name: 'Vorlauf'}};
function add(device, key, id, state, attributes) {
  E[id] = {entity_id: id, platform: 'heating_controller', translation_key: key, device_id: device};
  S[id] = {entity_id: id, state: String(state), attributes: attributes || {}};
}
function room(d, name, area, o) {
  DEV[d] = {name: name, area_id: area};
  add(d, 'room_climate', 'climate.' + d, 'auto', {preset_mode: o.mode, temperature: o.soll});
  add(d, 'heating_automation', 'switch.' + d, 'on', {window_contact_entities: ['binary_sensor.' + d + '_win']});
  S['binary_sensor.' + d + '_win'] = {entity_id: 'binary_sensor.' + d + '_win', state: o.win ? 'on' : 'off', attributes: {}};
  add(d, 'room_temperature', 'sensor.' + d + '_t', o.t);
  add(d, 'supply', 'sensor.' + d + '_supply', o.supply, {opening_pct: o.dem, reason: o.reason, deficit_c: o.deficit, window_start: '2026-12-06T12:00:00+01:00'});
  var valves = {}, targets = {};
  o.valves.forEach(function (v, i) {
    var id = 'climate.' + d + i;
    valves[id] = v; targets[id] = o.soll;
    S[id] = {entity_id: id, state: 'heat', attributes: {friendly_name: 'Heizung_' + name + ['gross', 'klein'][i]}};
  });
  // The first TRV reports its valve opening on its own sensor, the second on none.
  var valveEntities = {};
  valveEntities['climate.' + d + '0'] = 'sensor.' + d + '0_pi_heating_demand';
  add(d, 'heating_demand', 'sensor.' + d + '_dem', o.dem,
      {trv_valve_positions: valves, trv_target_temps: targets, trv_valve_position_entities: valveEntities});
  add(d, 'gated_hold_flow_temperature', 'sensor.' + d + '_gh', o.gh, {flow_gate_closed: !!o.gate, calculation_target_temperature_c: o.soll});
  add(d, 'hold_flow_temperature', 'sensor.' + d + '_h', o.h);
  add(d, 'boost_flow_temperature', 'sensor.' + d + '_b', o.b, {boost_active: false});
  add(d, 'radiator_not_heating', 'binary_sensor.' + d + '_rnh', o.rnh ? 'on' : 'off');
  add(d, 'ua_learning_status', 'sensor.' + d + '_uas', o.uas, {learned_gain_w: 120.4, gain_sigma_w: 31, gain_determined: true});
  add(d, 'ua_factor', 'sensor.' + d + '_uaf', 0.523);
  add(d, 'capacity_learning_status', 'sensor.' + d + '_cs', 'collecting');
  add(d, 'capacity_factor', 'sensor.' + d + '_cf', 1.0412);
  add(d, 'additional_heat', 'sensor.' + d + '_ah', 85,
      {profile_determined: [true, false], sun_determined: {s: true}, residual_rms_w: 44});
}
room('wz', 'Wohnzimmer', 'a1', {mode: 'comfort', t: 21.2, soll: 21.5, supply: 'undersupplied', dem: 92, deficit: 0.3, gh: 41.3, h: 41.3, b: 0, valves: [95, 88], uas: 'learned'});
room('ka', 'Katharina', 'a2', {mode: 'eco', t: 20.8, soll: 21, supply: 'not_rated', reason: 'window_open', dem: 0, gh: 30, h: 33.4, b: 44.2, valves: [20], uas: 'drift', gate: true, win: true, rnh: true});
add('flow', 'hold_flow_curves', 'sensor.curves', 'ok', {rooms: [{name: 'Wohnzimmer', lead: true}, {name: 'Katharina', lead: false}]});
add('flow', 'flow_target', 'sensor.soll', 41.3, {source: 'lead', room: 'Wohnzimmer'});
add('flow', 'flow_feedback', 'sensor.fb', 3, {vote: 1, rooms: {undersupplied: ['Katharina']}});
var ROOMS_HASS = {
  entities: E, states: S, devices: DEV,
  areas: {a1: {floor_id: 'eg'}, a2: {floor_id: 'og'}},
  floors: {eg: {name: 'Erdgeschoss', level: 0}, og: {name: 'Obergeschoss', level: 1}},
  locale: {language: 'de'},
  formatEntityState: function (s) { return s.state; },
};
function renderRooms(view) {
  var card = new HeatingControllerRoomsCard();
  card.setConfig({views: [view]});
  card.hass = ROOMS_HASS;
  return card.shadowRoot.innerHTML;
}
"""


@pytest.mark.parametrize("view", ["supply", "radiators", "learning"])
def test_rooms_card_renders_every_view(ctx, view) -> None:
    ctx.eval(_ROOMS_RENDER_SETUP)
    html = ctx.eval(f"renderRooms('{view}')")
    assert "Erdgeschoss" in html and "Obergeschoss" in html
    assert html.index("Wohnzimmer") < html.index("Katharina")
    for broken in ("undefined", "NaN", "null"):
        assert broken not in html
    # Narrow cards stack each room into a tile captioned by the column names.
    assert f'<table class="view-{view} floor-tabbed">' in html
    # Floor tabs for the stacked layout; the first floor is picked, the other hidden there.
    assert 'data-floor="eg" aria-pressed="true">Erdgeschoss<' in html
    assert 'data-floor="og" aria-pressed="false">Obergeschoss<' in html
    assert html.count('class="other-floor"') == 1
    assert f"table.view-{view} tr.other-floor" in html
    assert f"table.view-{view} thead {{ display: none; }}" in html
    assert f"table.view-{view} td:empty {{ display: none; }}" in html
    assert 'data-label="Raum"' in html
    # The feedback marker sits behind the room name, not in a value column.
    feedback = html.index("mdi:arrow-up-down")
    assert html.index("Katharina") < feedback < html.index("</td>", feedback)
    assert ">Rückkopplung<" in html
    # The lead room that sets the flow gets its own marker behind the name.
    lead = html.index("mdi:thermometer-chevron-up")
    assert html.index("Wohnzimmer") < lead < html.index("</td>", lead)
    assert ">Leitraum<" in html
    if view == "supply":
        # The chip names the state; opening and distance, both window means, below.
        assert 'class="chip undersupplied">Unterversorgt<' in html
        assert re.search(r'class="sub">Ø 92 % · −0[.,]3 K<', html)
        assert re.search(r'title="[^"]*Ø −0[.,]3 K seit 12:00"', html)
        assert 'class="flow-room"' in html and 'class="muted"' in html
        assert ">44.2\u00a0°C<" in html or ">44,2\u00a0°C<" in html
        # The target opens the room's target temperature.
        assert 'data-entity="climate.wz"' in html
    elif view == "radiators":
        assert ">Gross<" in html and ">Klein<" in html
        # Two TRVs: one tile each, captioned by their labels; one TRV: "Ventil".
        assert 'class="multi-valve"' in html
        assert 'data-label="Ventil"' in html
        # A valve opens its valve-position sensor; a TRV without one opens itself.
        assert 'class="valve" data-entity="sensor.wz0_pi_heating_demand"' in html
        assert 'class="valve" data-entity="climate.wz1"' in html
        # The target opens the TRV whose target it shows.
        assert '<td data-label="Soll" data-entity="climate.wz0"' in html
        assert "mdi:window-open-variant" in html and "mdi:radiator-off" in html
    else:
        assert "✓ learned" in html and "⚠ drift" in html
        assert "\u00a0W<" in html
        assert "✓ / 1/2 / 1/1" in html


_FLOW_RENDER_SETUP = """
HTMLElement.prototype.attachShadow = function () {
  this.shadowRoot = { innerHTML: '', activeElement: null,
    querySelectorAll: function () { return []; }, querySelector: function () { return null; } };
  return this.shadowRoot;
};
var FE = {}, FS = {};
function fadd(id, key, state, attributes) {
  FE[id] = {entity_id: id, platform: 'heating_controller', translation_key: key, device_id: 'flow'};
  FS[id] = {entity_id: id, state: String(state), attributes: attributes || {}};
}
fadd('sensor.soll', 'flow_target', 41.5, {source: 'lead', room: 'Rebekka', feedforward_flow_c: 38.5,
  feedback_k: 3.0, threshold_c: 31, measured_correction_k: 0, measured_correction_frozen_reason: 'settling',
  boost_flow_c: null, reason: ''});
fadd('sensor.fb', 'flow_feedback', 3.0, {vote: 1, rooms: {undersupplied: ['Rebekka', 'Duschbad'],
  at_limit: [], supplied: ['Esszimmer'], oversupplied: ['Dani'], gains: [], radiator_not_heating: [],
  not_rated: []}, locked_direction: 1, frozen: false, last_change: '2026-11-22T10:41:11+00:00'});
fadd('sensor.kurve', 'flow_curve', 39.1);
fadd('sensor.ist', 'flow_actuator_actual', 2);
fadd('sensor.stell', 'flow_actuator_target', 3, {last_error: null});
fadd('sensor.curves', 'hold_flow_curves', 'ok', {outdoor_temperature_c: null});
fadd('switch.write', 'flow_write', 'on');
fadd('button.reset', 'flow_feedback_reset', 'unknown');
fadd('binary_sensor.reach', 'heat_source_reachable', 'off');
var FLOW_HASS = {entities: FE, states: FS, locale: {language: 'de'},
  formatEntityState: function (s) { return s.state; }};
function renderFlow() {
  var card = new HeatingControllerFlowCard();
  card.setConfig({});
  card.hass = FLOW_HASS;
  return card.shadowRoot.innerHTML;
}
"""


def test_flow_card_renders(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    html = ctx.eval("renderFlow()")
    for broken in ("undefined", "NaN", "null", "flow_"):
        assert broken not in html.replace("heating-controller-flow", "")
    assert "Wärmeerzeuger nicht erreichbar" in html and "Außentemperatur fehlt" in html
    assert '<span>Leitraum</span><span class="rooms">Rebekka</span>' in html
    FS = "FLOW_HASS.states['sensor.curves'].attributes"
    ctx.eval(
        FS
        + ".rooms = [{name: 'Wohnzimmer', lead: true}, {name: 'Esszimmer', lead: false},"
        " {name: 'Rebekka', lead: true}]"
    )
    assert (
        '<span>Leiträume</span><span class="rooms">Wohnzimmer, <b>Rebekka</b></span>'
        in ctx.eval("renderFlow()")
    )
    ctx.eval("delete " + FS + ".rooms")
    assert "Korrektur pausiert: Wärmeerzeuger stellt ein" in html
    # The vote and the lead rooms it rests on, by supply.
    assert ">Abstimmung</span> hoch<" in html
    assert ">Unterversorgt</span> Rebekka, Duschbad<" in html
    assert ">Überversorgt</span> Dani<" in html
    assert "Am Limit" not in html and "Esszimmer<" not in html
    assert ">Hoch gesperrt</span> gesperrt<" in html
    FB = "FLOW_HASS.states['sensor.fb'].attributes"
    ctx.eval(
        FB
        + ".locked_direction = -1; "
        + FB
        + ".vote = 0; "
        + FB
        + ".locked_until = new Date(Date.now() + 25 * 60000 - 1000).toISOString()"
    )
    html_down = ctx.eval("renderFlow()")
    assert ">Runter gesperrt</span> gesperrt noch 25 min<" in html_down
    assert ">Abstimmung</span> halten<" in html_down
    ctx.eval(
        FB
        + ".locked_direction = 1; "
        + FB
        + ".vote = 1; delete "
        + FB
        + ".locked_until"
    )
    assert "Leitraum Esszimmer" not in html and "Rückkopplung</h3>" in html
    # The feedback block sits between the two chains.
    assert (
        html.index("Rückkopplung</h3>")
        < html.index("Steuerung</h3>")
        < html.index(">Basis<")
    )
    # Control: base + correction = corrected base; lead target − corrected
    # base = need → offset.
    assert (
        ">Basis bereinigt</span><span>39.1\u00a0°C<" in html
        and ">Bedarf</span><span>+2.4\u00a0K<" in html
    )
    assert (
        'class="term pending" data-entity="sensor.stell"' in html
        and '>Offset</span><span>+3.0\u00a0K</span><span class="sub">Ist +2.0\u00a0K<'
        in html
    )
    assert "Effektiv" not in html and "Reserve" not in html
    ctx.eval("FLOW_HASS.states['sensor.ist'].state = '3'")
    html_ok = ctx.eval("renderFlow()")
    assert (
        'class="term ok" data-entity="sensor.stell"' in html_ok
        and 'class="sub"' not in html_ok
    )
    ctx.eval("FLOW_HASS.states['sensor.ist'].state = '2'")
    assert "Berechnung" in html and "Schwelle" not in html
    # Switches, heating season and settings are not on this card.
    assert "data-toggle" not in html and "data-number" not in html
    assert "Schalter" not in html and "Heizsaison" not in html


def test_external_change_stands_until_the_next_write(ctx) -> None:
    at = "'2026-11-30T12:11:06+01:00'"
    assert ctx.eval(f"externalChangePending({at}, {at})") is True
    assert ctx.eval(f"externalChangePending({at}, '2026-11-30T10:41:06+01:00')") is True
    assert (
        ctx.eval(f"externalChangePending({at}, '2026-11-30T12:21:06+01:00')") is False
    )
    assert ctx.eval(f"externalChangePending({at}, null)") is True
    assert ctx.eval("externalChangePending(null, null)") is False


_SEASON_RENDER_SETUP = """
var SE = {}, SS = {};
function sadd(id, key, state, attributes, extra) {
  SE[id] = {entity_id: id, platform: 'heating_controller', translation_key: key, device_id: 'hub'};
  SS[id] = Object.assign({entity_id: id, state: String(state), attributes: attributes || {}}, extra || {});
}
var SEASON_ATTRS = {demand_hours_24h: 4.5, on_threshold_h: 6, hold_threshold_h: 2, off_after_h: 48,
  last_demand: new Date(Date.now() - 3 * 3600000).toISOString(), heating_on: true,
  heat_source_entity: 'climate.wp'};
sadd('binary_sensor.ein', 'heating_season_switch_on', 'off', SEASON_ATTRS);
sadd('binary_sensor.aus', 'heating_season_switch_off', 'off', SEASON_ATTRS);
sadd('binary_sensor.anf', 'lead_heating_demand', 'on',
  {hold_flow_temperature_c: 41, flow_threshold_c: 30, rooms: ['Wohnzimmer', 'Rebekka']},
  {last_changed: new Date(Date.now() - 2 * 3600000).toISOString()});
sadd('sensor.stunden', 'heating_demand_hours_24h', 4.5);
sadd('sensor.letzte', 'heating_season_last_demand', 'x');
sadd('number.ein', 'heating_season_on_threshold_h', 6);
sadd('number.halt', 'heating_season_hold_threshold_h', 2);
sadd('sensor.halte', 'lead_hold_flow_temperature', 41, {room: 'Rebekka', rooms: ['Wohnzimmer', 'Rebekka']});
sadd('sensor.reserve', 'hold_flow_reserve', -1.5);
SS['climate.wp'] = {entity_id: 'climate.wp', state: 'heat', attributes: {}};
var SEASON_HASS = {entities: SE, states: SS, locale: {language: 'de'}};
function renderSeason() {
  var card = new HeatingControllerSeasonCard();
  card.setConfig({});
  card.hass = SEASON_HASS;
  return card.shadowRoot.innerHTML;
}
"""


def test_season_card_renders(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    ctx.eval(_SEASON_RENDER_SETUP)
    html = ctx.eval("renderSeason()")
    for broken in ("undefined", "NaN", "null", "season_"):
        assert broken not in html
    assert "Heizsaison" in html and "Heizgrenze</h3>" in html
    # Heat | Off: the current mode is marked, the other asks before switching.
    assert 'class="heat active" data-entity="climate.wp"' in html
    assert 'data-mode="off" data-target="climate.wp"' in html
    # Hold flow against the threshold decides the demand.
    assert ">Haltevorlauf</span><span>41.0\u00a0°C<" in html
    assert '<span class="op">≥</span>' in html and ">Ja<" in html
    assert "Leiträume: Wohnzimmer, <b>Rebekka</b>" in html
    assert "Reserve zur Kurve</span> −1.5\u00a0K" in html
    assert "Seit</span> vor 2 h" in html
    # 4.5 h on the 24 h bar with ticks at the hold and switch-on thresholds.
    assert "width:" + str(4.5 / 24 * 100) + "%" in html
    assert "Halten 2.0\u00a0h" in html and "Ein 6.0\u00a0h" in html
    assert "Letzte Anforderung</span> vor 3 h" in html
    assert "Ausschalten empfohlen</span> in 45 h" in html
    assert "empfohlen<" not in html.split("Heizgrenze")[0]


def test_season_card_shows_the_automatic_switch(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    ctx.eval(_SEASON_RENDER_SETUP)
    ctx.eval("sadd('switch.auto', 'heating_season_auto', 'on');")
    ctx.eval(
        "sadd('binary_sensor.aus', 'heating_season_switch_off', 'on', SEASON_ATTRS);"
    )
    html = ctx.eval("renderSeason()")
    for broken in ("undefined", "NaN", "null", "season_"):
        assert broken not in html
    assert 'class="auto on" data-auto-toggle="switch.auto"' in html
    assert ">Automatik</button>" in html
    # With the automatic on the hub switches instead of recommending.
    assert "Wird ausgeschaltet" in html
    assert "Schaltet aus</span> in 45 h" in html
    # A hand switch knows it turns the automatic off.
    assert 'data-target="climate.wp" data-auto="switch.auto"' in html

    ctx.eval("sadd('switch.auto', 'heating_season_auto', 'off');")
    html = ctx.eval("renderSeason()")
    assert 'class="auto" data-auto-toggle="switch.auto"' in html
    assert "Ausschalten empfohlen<" in html
    ctx.eval("SS['binary_sensor.ein'].state = 'on'; SS['climate.wp'].state = 'off'")
    ctx.eval("SEASON_ATTRS.heating_on = false")
    html_on = ctx.eval("renderSeason()")
    assert "Einschalten empfohlen" in html_on
    assert 'class="off active"' in html_on and 'data-mode="heat"' in html_on
    assert "Ausschalten empfohlen" not in html_on


def test_season_hours_helpers(ctx) -> None:
    assert ctx.eval("hoursPosition(12)") == 50
    assert ctx.eval("hoursPosition(30)") == 100
    assert ctx.eval("hoursPosition(null)") is None
    assert ctx.eval(
        "hoursUntilOff('2026-11-20T00:00:00Z', 48, Date.parse('2026-11-21T00:00:00Z'))"
    ) == pytest.approx(24)
    assert ctx.eval("hoursUntilOff(null, 48, 0)") is None


_HOT_WATER_RENDER_SETUP = """
var HE = {}, HS = {};
function hadd(id, key, state, attributes, extra) {
  HE[id] = {entity_id: id, platform: 'heating_controller', translation_key: key, device_id: 'hw'};
  HS[id] = Object.assign({entity_id: id, state: String(state), attributes: attributes || {}}, extra || {});
}
var NUMBER_ATTRS = {min: 30, max: 70, step: 1, unit_of_measurement: '°C'};
hadd('sensor.ww_soll', 'hot_water_target', 50, {mode: 'normal', manual: 'auto', last_written: 50,
  last_write: new Date(Date.now() - 5 * 60000).toISOString(), last_error: null, heating_season: true,
  water_heater_entity: 'water_heater.ww', tank_temperature_entity: 'sensor.speicher'});
hadd('sensor.ww_phase', 'hot_water_phase', 'charge_window');
hadd('select.ww_modus', 'hot_water_mode', 'auto', {options: ['auto', 'normal', 'surplus']});
hadd('switch.ww_boost', 'hot_water_boost', 'off');
hadd('binary_sensor.ww_ladung', 'hot_water_charging', 'on');
hadd('sensor.ww_legio', 'legionella_status', 'idle', {last_start: null, last_success: null,
  failure: null, outlet_ok: false, return_ok: false});
hadd('binary_sensor.ww_legio_fail', 'legionella_failed', 'off');
hadd('button.ww_legio', 'legionella_start', 'unknown');
['normal', 'surplus', 'boost', 'night', 'window', 'heating_night', 'heating_window', 'legionella']
  .forEach(function (key, i) { hadd('number.ww_' + key, 'hot_water_' + key, 40 + i, NUMBER_ATTRS); });
HS['number.ww_legionella'].state = '70';
hadd('sensor.ww_zirk', 'circulation_reason', 'cooled', {pump_entity: 'switch.pumpe',
  return_entity: 'sensor.ruecklauf', outlet_entity: null});
hadd('switch.ww_haupt', 'circulation_main', 'on');
hadd('switch.ww_dauer', 'circulation_continuous', 'off');
HS['water_heater.ww'] = {entity_id: 'water_heater.ww', state: 'heat_pump',
  attributes: {temperature: 50, current_temperature: 44, operation_list: ['off', 'heat_pump', 'performance']}};
HS['sensor.kalt'] = {entity_id: 'sensor.kalt', state: '12.34', attributes: {unit_of_measurement: '°C', friendly_name: 'Kaltwasser Zulauf'}};
HS['binary_sensor.zapfung'] = {entity_id: 'binary_sensor.zapfung', state: 'off', attributes: {}};
HS['sensor.speicher'] = {entity_id: 'sensor.speicher', state: '43.5', attributes: {}};
HS['switch.pumpe'] = {entity_id: 'switch.pumpe', state: 'on', attributes: {},
  last_changed: new Date(Date.now() - 3 * 60000).toISOString()};
HS['sensor.ruecklauf'] = {entity_id: 'sensor.ruecklauf', state: '38.2', attributes: {}};
var HW_HASS = {entities: HE, states: HS, locale: {language: 'de'},
  formatEntityState: function (stateObj, state) { return 'F:' + (state === undefined ? stateObj.state : state); }};
function renderCard(Card, config) {
  var card = new Card();
  card.setConfig(config || {});
  card.hass = HW_HASS;
  return card.shadowRoot.innerHTML;
}
"""


def test_hot_water_card_renders(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    ctx.eval(_HOT_WATER_RENDER_SETUP)
    html = ctx.eval("renderCard(HeatingControllerHotWaterCard)")
    for broken in ("undefined", "NaN", "null", "hw_"):
        assert broken not in html
    assert ">Warmwasser<" in html and "Speicher</h3>" in html
    # Charging chip, no legionella warning.
    assert "Ladung läuft" in html and "fehlgeschlagen" not in html
    # Mode: the chosen option is marked, the others select theirs.
    assert 'class="active" data-entity="select.ww_modus">F:auto<' in html
    assert 'data-option="surplus" data-target="select.ww_modus">F:surplus<' in html
    assert 'class="pill boost" data-toggle="switch.ww_boost"' in html
    # Tank from its own sensor, charging marks it pending; phase in HA wording.
    assert 'class="term pending" data-entity="sensor.speicher"' in html
    assert ">43.5\u00a0°C<" in html and ">50.0\u00a0°C<" in html
    assert ">F:charge_window<" in html
    assert "Erzeuger steht auf</span> 50.0\u00a0°C" in html
    assert "Geschrieben</span> 50.0\u00a0°C · vor 5 min" in html
    # Legionella idle: start offered, no outlet/return checks.
    assert 'data-press="button.ww_legio"' in html and "Auslass" not in html
    # Heating season charge window marks its own number; 70 is at max.
    assert (
        'class="name active" data-entity="number.ww_heating_window">Ladefenster Heizperiode<'
        in html
    )
    assert 'data-set="number.ww_normal" data-value="39"' in html
    assert 'data-set="number.ww_legionella" data-value="69"' in html
    assert "disabled>+<" in html.split('data-entity="number.ww_legionella"')[1]
    assert "disabled>" not in html.split('data-entity="number.ww_legionella"')[0]
    assert "<details>" in html


def test_hot_water_card_legionella_running(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    ctx.eval(_HOT_WATER_RENDER_SETUP)
    ctx.eval(
        "HS['sensor.ww_legio'].state = 'running'; HS['sensor.ww_legio'].attributes.outlet_ok = true;"
    )
    ctx.eval(
        "HS['binary_sensor.ww_legio_fail'].state = 'on'; HS['sensor.ww_soll'].attributes.last_error = 'timeout';"
    )
    ctx.eval(
        "HS['sensor.ww_soll'].attributes.heating_season = false; HS['sensor.ww_phase'].state = 'night';"
    )
    html = ctx.eval("renderCard(HeatingControllerHotWaterCard)")
    assert "data-press" not in html
    assert 'class="chip warn"' in html
    assert ">Auslass</span><span>✓<" in html and ">Rücklauf</span><span>✗<" in html
    assert 'class="error"' in html and "timeout" in html
    assert 'class="name active" data-entity="number.ww_night">Sparbetrieb<' in html


def test_hot_water_active_number(ctx) -> None:
    assert ctx.eval("activeNumber('night', true)") == "heating_night"
    assert ctx.eval("activeNumber('charge_window', false)") == "window"
    assert ctx.eval("activeNumber('boost', true)") == "boost"
    assert ctx.eval("activeNumber('x', true)") is None
    assert ctx.eval("steppedValue('46', {min: 30, max: 70, step: 1}, 1)") == 47
    assert ctx.eval("steppedValue('70', {min: 30, max: 70, step: 1}, 1)") is None
    assert ctx.eval("steppedValue('unknown', {}, 1)") is None


def test_circulation_card_renders(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    ctx.eval(_HOT_WATER_RENDER_SETUP)
    html = ctx.eval("renderCard(HeatingControllerCirculationCard)")
    for broken in ("undefined", "NaN", "null", "circ_"):
        assert broken not in html
    assert ">Zirkulation<" in html
    assert 'class="pill on" data-toggle="switch.ww_haupt"' in html
    assert 'class="pill" data-toggle="switch.ww_dauer"' in html
    assert 'class="term ok" data-entity="switch.pumpe"' in html and ">Läuft<" in html
    assert ">F:cooled<" in html and ">38.2\u00a0°C<" in html
    # The reason stands in a row of its own, before pump and loop.
    assert html.index(">F:cooled<") < html.index("switch.pumpe") < html.index(">38.2")
    assert "Auslass" not in html
    assert "Geschaltet</span> vor 3 min" in html


def test_cards_show_empty_without_device(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    ctx.eval(_HOT_WATER_RENDER_SETUP)
    ctx.eval("HW_HASS = {entities: {}, states: {}, locale: {language: 'de'}}")
    assert "Kein Warmwasser-Gerät" in ctx.eval(
        "renderCard(HeatingControllerHotWaterCard)"
    )
    assert "Keine Zirkulation" in ctx.eval(
        "renderCard(HeatingControllerCirculationCard)"
    )


def test_cards_show_extra_entities_and_heater_modes(ctx) -> None:
    ctx.eval(_FLOW_RENDER_SETUP)
    ctx.eval(_HOT_WATER_RENDER_SETUP)
    html = ctx.eval(
        "renderCard(HeatingControllerHotWaterCard, {entities: ['sensor.kalt', {entity: 'sensor.fehlt'}]})"
    )
    assert 'class="chain extra"' in html
    assert (
        'data-entity="sensor.kalt"><span class="label">Kaltwasser Zulauf</span><span>12.3 °C<'
        in html
    )
    assert "sensor.fehlt" not in html
    # Heater operation modes: current marked, the others switch.
    assert 'class="active" data-entity="water_heater.ww">F:heat_pump<' in html
    assert 'data-heater-mode="off" data-target="water_heater.ww">F:off<' in html
    assert 'data-heater-mode="performance"' in html
    html = ctx.eval(
        "renderCard(HeatingControllerCirculationCard, {entities: [{entity: 'binary_sensor.zapfung', name: 'Zapfung'}]})"
    )
    assert ">Zapfung</span><span>F:off<" in html
    assert (
        ctx.eval("renderCard(HeatingControllerCirculationCard)").count("chain extra")
        == 1
    )


def test_flow_card_notes_the_bump_under_the_target(ctx) -> None:
    """The raise is only a note under the lead target in the head; the
    calculation goes on with the lead target."""
    ctx.eval(_FLOW_RENDER_SETUP)
    assert "Erhöhung" not in ctx.eval("renderFlow()")
    ctx.eval(
        "var A = FLOW_HASS.states['sensor.soll'].attributes;"
        " A.curve_bump_k = 1.5; A.expected_flow_c = 43.0;"
    )
    html = ctx.eval("renderFlow()")
    assert (
        '<span class="bump"><span>Erhöhung 0 °C</span><span>+1.5\u00a0K</span></span>'
        in html
    )
    assert html.index('class="bump"') < html.index("Berechnung")
    assert html.count("Erhöhung") == 1
    assert ">Leit-Soll</span><span>41.5\u00a0°C<" in html
    assert ">Bedarf</span><span>+2.4\u00a0K<" in html


_CURVE_RENDER_SETUP = """
function stubElement() {
  var parts = {};
  var el = {innerHTML: '', style: {}, dataset: {}, children: [], value: '', open: false,
    classList: {add: function(){}, remove: function(){}, toggle: function(){}},
    appendChild: function (child) { this.children.push(child); return child; },
    addEventListener: function(){}, setAttribute: function(){}, removeAttribute: function(){},
    querySelectorAll: function () { return []; },
    querySelector: function (sel) { return parts[sel] || (parts[sel] = stubElement()); }};
  return el;
}
document.createElement = function () { return stubElement(); };
var localStorage = {getItem: function () { return null; }, setItem: function(){}};
HTMLElement.prototype.attachShadow = function () {
  this.shadowRoot = stubElement();
  return this.shadowRoot;
};
var CE = {}; var CS = {};
function cadd(id, key, state, attributes) {
  CE[id] = {entity_id: id, device_id: 'flowdev', platform: 'heating_controller',
    translation_key: key};
  CS[id] = {entity_id: id, state: String(state), attributes: attributes || {}};
}
var CX = []; for (var x = -15; x <= 20; x++) CX.push(x);
cadd('sensor.curves', 'hold_flow_curves', 40, {outdoor_c: CX, feedback_k: 3,
  outdoor_temperature_c: 0, rooms: [{name: 'Rebekka', lead: true,
  flow_c: CX.map(function (x) { return 44 - 0.6 * x; })}]});
cadd('sensor.soll', 'flow_target', 45.5, {measured_correction_k: -1.7});
cadd('number.oc', 'flow_curve_outdoor_cold', -13);
cadd('number.ow', 'flow_curve_outdoor_warm', 18);
cadd('number.fc', 'flow_curve_flow_cold', 51);
cadd('number.fw', 'flow_curve_flow_warm', 31);
cadd('number.b', 'flow_curve_bump', 2);
cadd('number.bw', 'flow_curve_bump_width', 8);
var CURVE_HASS = {entities: CE, states: CS, locale: {language: 'de'}};
var CURVE_CARD = new HeatingControllerCurveCard();
CURVE_CARD.setConfig({entity: 'sensor.curves'});
CURVE_CARD.hass = CURVE_HASS;
"""


def test_curve_card_draws_the_base_and_leaves_feedback_out(ctx) -> None:
    ctx.eval(_CURVE_RENDER_SETUP)
    root = "CURVE_CARD.shadowRoot.querySelector"
    readout = ctx.eval(f"{root}('.readout').innerHTML")
    summary = ctx.eval(f"{root}('.summary').innerHTML")
    svg = ctx.eval(f"{root}('svg').innerHTML")
    # At 0 °C: base 51 - 20/31*13 = 42.6, the raise only as a note.
    assert "Heizkurve 42.6" in readout or "Heizkurve 42,6" in readout
    assert 'class="note">Erhöhung um 0 °C +2' in readout
    # Recommendation without feedback: Rebekka's 44.0 at 0 °C, not 47.0.
    assert "Empfehlung 44" in readout and "Empfehlung 47" not in readout
    assert 'class="bump"' in svg
    assert "Rückkopplung +3" in summary and "Ist-Korrektur −1" in summary
    # The trial curve has no raise fields any more.
    fields = ctx.eval(
        "CURVE_CARD.shadowRoot.querySelector('.experiment-box .fields').children"
        ".map(function (c) { return c.children.length ? c.children[0].textContent"
        " || '' : ''; }).length"
    )
    assert fields == 2


def test_room_climate_mode_helpers(ctx) -> None:
    climate = (
        "{attributes: {preset_mode: 'comfort',"
        " preset_modes: ['comfort', 'eco'], window_frost: %s}}"
    )
    assert ctx.eval(f"modeOf({climate % 'false'})") == "comfort"
    assert _json(ctx, f"modeOptions({climate % 'false'})") == ["comfort", "eco"]
    assert ctx.eval(f"displayModeOf({climate % 'false'})") == "comfort"
    # An open window forces frost protection; the mode stays.
    assert ctx.eval(f"displayModeOf({climate % 'true'})") == "frost_protection"
    assert _json(ctx, "modeOptions(undefined)") == []
