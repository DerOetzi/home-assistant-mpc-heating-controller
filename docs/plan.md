# Offener Umsetzungsplan (Stand 2026-11-21)

Nur was noch zu tun ist, mit den Angaben für die Umsetzung. Erledigtes steht im Code, in `mpc-guide.md` und in der Git-Historie. Getroffene Entscheidungen stehen im Skill `heating-controller` (`references/entscheidungen.md`).

## Arbeitsweise (gilt für jeden Schritt)

Pfade unten sind relativ zum Repo. Abkürzung `CC/` = `custom_components/heating_controller/`, `MPC/` = `CC/controller/mpc/`.

1. Skill `heating-controller` laden, `references/entscheidungen.md` lesen.
2. Nur einen Unterabschnitt (z. B. 4b) je Durchgang. Vorher die dort genannten Dateien ganz lesen.
3. **Stopp und Nutzer fragen**, wenn:
   - eine hier genannte Funktion, Konstante oder Datei nicht existiert oder anders aussieht als beschrieben;
   - ein bestehender Test rot wird, der laut Abschnitt nicht angepasst werden soll;
   - eine Entscheidung nötig ist, die hier nicht steht.
   Nicht raten, nicht umbauen was nicht im Abschnitt steht.
4. Dateien nur mit Edit/Write ändern. Kein `sed -i`, kein `perl -pi` (Netzlaufwerk).
5. Tests: `PYTHONDONTWRITEBYTECODE=1 ~/.venvs/heating-controller/bin/python -m pytest -q -p no:cacheprovider` (ca. 90 s), danach `~/.venvs/heating-controller/bin/ruff check .` und `ruff format --check .`.
6. Doku im selben Durchgang mitziehen: `docs/mpc-guide.md`, `README.md`, `CC/strings.json`, `CC/translations/en.json`, `CC/translations/de.json`, Skill-Dateien `references/diagnose.md` und `references/tagesauswertung.md`. Je Abschnitt steht unten, was genau.
7. Kommentare im Code englisch, wie Bestand. Keine Daten, keine „entschieden weil"-Sätze im Code.
8. Alle Räume gleichzeitig. Kein Pilot-Raum, keine Raum-Sonderfälle im Code.
9. Am Ende: Change-Set auflisten (Dateien, was geändert, Teststatus), dann stoppen. Nicht stagen, nicht committen, HA nicht neu starten. Neustart nur nach Nutzer-Okay.
10. Erledigten Abschnitt aus diesem Plan streichen. Neue Entscheidungen knapp in `references/entscheidungen.md`.
11. HA-Daten nur über MCP-Werkzeuge. Nie Datenbank direkt lesen, kein `curl` auf HA. Vorlauf-Offset nie selbst setzen.

## Zielbild

Raum regelt der TRV selbst (eigener PI, Sollwert über `climate.set_temperature` = Typ 1). Integration setzt je Raum nur Sollwert des Modus, Raumsensor-Wert als externe Temperatur, Lastausgleich in Räumen mit 2+ TRVs, `heat_available` und bei offenem Fenster Frostschutz-Soll (Fenster-Flag am TRV bleibt bei Automationen), beobachtet `pi_heating_demand`, lernt daraus UA, Kapazität (Masse; Lüften zunächst nur beobachtet), G und Sonne und regelt damit den gemeinsamen Vorlauf: Vorsteuerung aus Modell (Haltevorlauf), asymmetrische Rückkopplung auf höchsten Demand der Vorlauf-Leiträume, Boost nur nach Moduswechsel aus Kapazität. Kein Planer, keine Ventilkennlinie.

## Reihenfolge

Umgesetzt: Neustart A (15.11., Kapazität 1a–1c, Umbau TRV-Ansteuerung 2a–2g), Neustart B (16.11., Vorlauf-Rückkopplung, Raumsensor an TRV, Lastausgleich). Abschnittsnummern unten = Spalte „Abschnitt".

| Abschnitt | Was | Bedingung für Start |
|---|---|---|
| 1d | Kapazität beobachten | läuft, Daten ab Neustart A |
| 3 | Restpunkte Neustart B | sofort |
| 4a | Gewinne auswerten | parallel, kein Code |
| 5 | Test Boiler-Modus TRV | läuft 06.12.–13.12., dann Nutzer entscheiden lassen |
| 4b, 4c | Gewinne im Lerner, Vorsteuerung mit Gewinnen + Boost, Neustart C | Nutzer hat 4a freigegeben, 3 läuft stabil |
| 6 | Ladeplan | nur wenn Nutzer nach 6a Bedarf bestätigt |
| 7 | Simulationen | nach 4c und Nutzer-Okay |

Laufende Beobachtung: Abschnitt „Beobachten".

## 1. Kapazität

### 1d. Auswirkungen prüfen (kein Code)

Wenige Tage, Moduswechsel selten (nur Dani, Urlaub) — Ergebnis eher Plausibilität als Bewertung. In Tagesauswertung je Raum:
- `sensor.<raum>_kapazitatsfaktor` Verlauf; Zustände und `last_stretch_*` am Kapazitäts-Lernstatus.
- Überschwingen über Soll nach Aufheizen (> 0,3 K) melden.
- Abkühl-Schätzung (`estimated`) gegen Aufheiz-Schätzung je Raum. Liegt Abkühlen dauerhaft > Faktor 2 über Aufheizen: an Nutzer melden.
- Daten ab Neustart A nicht mit davor mischen.

## 3. Restpunkte Neustart B

- Nutzer zeigen, was `current_temperature` am TRV mit externem Raumsensor anzeigt.

## 4. Gewinne und Sonne

Stand: Nacht-Regression `[UA, G]`, Stunden-Profil, Sonne je Fläche (Open-Meteo GTI) lernen und sind sichtbar (`sensor.<raum>_zusatzwarme`, UA-Lernstatus-Attribute, Karte). Wirken noch nicht.

Modell (je Raum, W): `C · dT/dt = P_hk − UA · (T − T_a) + G + g(Block, Tagesart) + Σ s_f · Ī_f + Σ w_o · Ĩ_o`. Ein Term wirkt nur, wenn bestimmt, sonst 0.

### 4a. Auswertung (kein Code)

Eigener Abschnitt der Tagesauswertung, alle 10 Räume, per MCP (`ha_get_state` auf `sensor.<raum>_ua_lernstatus`, `sensor.<raum>_zusatzwarme`, Attribut-Verläufe mit `significant_changes_only=false`):

| Ebene | Lesen | Plausibel wenn |
|---|---|---|
| Nacht | `learned_gain_w`, `gain_sigma_w`, `gain_fit_points`, `gain_determined`, `regression_ua_factor` | Schlafzimmer G ≈ 100–150 W; `regression_ua_factor` nahe `ua_factor` |
| Stunde | Profil Werktag/sonst, Sonnenkoeffizienten, `last_hour_outcome` | Süd-/Westräume `s > 0`, Nord ≈ 0, Schlafzimmer tagsüber negativ, Esszimmer Abendblock positiv |
| Güte | `residual_rms_w`; Anteil gesperrter Stunden | RMS deutlich unter 10 % Norm-Heizlast |

Ergebnis: Tabelle je Raum (bestimmt ja/nein je Term, Wert, auffällig) + Empfehlung „4b/4c freigeben / warten". Gewinne aller Räume am 21.11. zurückgesetzt (`recalibrate reset_gains`): nur Daten ab dann werten. Nachtpunkte prüfen über Verlauf `last_mean_heating_w` gegen `last_mean_room_c − last_mean_outdoor_c` am UA-Lernstatus.

Offen: Vor Neustart A stieg die Nacht-Heizleistung kaum mit der Temperaturdifferenz (kälteste Nächte mit der niedrigsten Leistung), danach etwa doppelt so viel je K. Klären, ob Ventilfahrweise der alten Ansteuerung oder Leistungsschätzung aus Ventilöffnung. Betrifft auch UA-Faktor vor A.

Offen: UA-Ziel hängt an ΔT. Nacht-Heizleistung je Raum ≈ `k · (ΔT − ΔT0)`, ΔT0 3–9 K (Gewinne im Faktor): Ziel steigt mit Kälte, Faktor läuft Witterung hinterher, Haltevorlauf bei Kälte zu tief, Rückkopplung trägt Rest. Nacht 24.11. (−5 °C) fällt heraus: gleiche Leistung wie bei +0,8 °C, Ventile weiter zu; macht Regression unbrauchbar (G negativ und „bestimmt“ u. a. Esszimmer, Flur EG, Schlafzimmer). Vor 4b: Ausreißer aus Nacht-Regression halten. Befund 24.11.: Vorlauf-Mittel, Abtauen, WW-Ladungen wie 23.11.; Außen fiel in der Nacht von −2 auf −6 °C (Daikin, Netatmo +1 → −3,4) nach mildem Sonnentag, 23.11. Nacht konstant 0…+1. Vermutung: Hülle hinkt Außentemperatur Stunden hinterher, Bilanz mit momentaner Außentemperatur überschätzt Verlust bei fallender Außentemperatur → Ziel zu tief. Kandidaten: Nächte mit Außen-Trend > ~3 K aus UA-Schritt und Regression nehmen, oder gedämpfte Außentemperatur (Zeitkonstante Hülle) in Bilanz.

### 4b. Gewinne im Lerner

Vorher `MPC/models/gains.py` absichern:
- `gain_determined` nur, wenn Regressions-UA (`_night.theta[0]`) nicht an `MIN_UA_FACTOR`/`MAX_UA_FACTOR · base_ua` steht. An der Grenze fängt G den Fehler der Steigung auf.
- Stunden-Ebene (`learning/gain_hour.py`, `unexplained_w`) zieht `steady_gain_w` nur mit dieser Prüfung ab; sonst 0.
- Sonnenterm für Nord-Fenster (`window_north`) und Nord-Wand: diffuses Licht auf Nord folgt fast nur der Tageszeit und ist vom Profil nicht trennbar. Weglassen oder nur Direktanteil nutzen — Nutzer entscheidet.
- Tests (`tests/controller/mpc/models/test_gains.py`, `test_gain_hours.py`): Regressions-UA an Untergrenze → `gain_determined` False, `steady_gain_w` 0; Stunden-Rest ohne G in dem Fall.

`MPC/learner.py` + `MPC/learning/`:
- UA-Ziel in `_balance_stretch` nach `stored_heat_j`: `gain_j = steady_gain_w · window_duration_s` (0 ohne Gewinn-Modell), `target_ua = (heat_j − stored_heat_j + gain_j) / temperature_difference_ks`. `STORAGE_DOMINATED`-Prüfung und `add_night_point(...)` weiter **ohne** Gewinn. Grenzen 0,15/2 bleiben.
- Sprung- und Lüften-Strecken (`learning/capacity_jump.py` `estimate_stretch`): `gain_w_at(ts)` in `LearningContext` (`breakdown(...).total_w` mit `profile_index_at`, `sun_source`), in Wärmebilanz `+ gain · dt`.
- Abkühlstrecken lernen wie Aufheizstrecken (Ausgang `learned`) **nur wenn `gain_determined`**; sonst weiter `estimated`.
- `LearningContext.sun_free`: sind alle Sonnen-Terme bestimmt und `sun` nicht `None` → `True`.

Tests (`test_learner.py`): UA-Ziel mit G = 50 W, Bilanz 300 W, ΔT 15 K, Drift 0 → `last_target_factor == (350/15)/base_ua`; Abkühlstrecke mit Gewinn 100 W bestimmt → C ±20 %, `learned`; Gewinn unbestimmt → `estimated`; Sonnen-Terme bestimmt + 200 W/m² → Strecke zugelassen.

### 4c. Vorsteuerung mit Gewinnen und Boost (Neustart C)

`MPC/controller.py`:
- `gain_w(ts)` und `_gain_schedule_w(now_ts)` (7 Stundenwerte: jetzt, dann Mitte der nächsten 6 vollen Stunden), einmal je `compute()`.
- `_calculate_hold_flow_temperature_c(mpc_input, gain_w)`: `hold_power_w = max(0, loss(Soll, außen) − gain_w)` → `emitter.calculate_recommended_flow_temperature_c`. Öffentliche `calculate_hold_flow_temperature_c` (Kurven-Endpunkte) ohne Gewinn.
- Prognose: Haltevorlauf zusätzlich für +1 h aus Außenprognose (Open-Meteo-Abruf in `CC/irradiance.py` um Temperatur erweitern) und Gewinn-Fahrplan; `lead_feedforward_flow` = max(jetzt, +1 h).
- Boost (`_calculate_recovery_flow`): `_simulate_room_temperature_c` bekommt `gains_w`; Kapazität Masse. Lüften-Kapazität erst nach Nutzer-Freigabe (eigener Schritt, nicht hier).
- Sonnen-Prognose fehlt → Sonne 0, G/Profil bleiben (Test).
- Nach Umstellung springt `lead_feedforward_flow`; `feedback_k` einmalig um Differenz alt/neu korrigieren, damit Vorlauf-Ziel stetig bleibt.

Tests: Haltevorlauf sinkt bei G = 200 W; Boost mit Gewinnen niedriger; Sonnenquelle `None` → wie ohne Sonne; öffentliche Kurvenfunktion unverändert; Ziel stetig bei Umstellung.

Doku: `mpc-guide.md` „Gains and sun", „Flow control"; Offset-Empfehlung neu bewerten.

## 5. Test Boiler-Modus TRV (06.12.–13.12.)

Alle 13 `select.heizung_*_heating_system_mode` seit 06.12. 22:42 `boiler_heating` (davor 21:05–22:42 `default_heating`, davor `auto_system` mit `heat_available` stets an). Laut Danfoss kappt Boiler-Modus Wärmeanforderung an Kessel (`heat_required`) bei Raum > Soll −0,5 K; Wirkung aufs Ventil undokumentiert. Issue Z2M #33483 berichtet schnellere Reaktion und schnelleres Schließen am Soll.

Tagesauswertung je Raum, Testnächte gegen Nächte 01.–06.12.:
- Ventilöffnung um Soll: fällt sie knapp über Soll auf 0, öffnet sie wieder erst unter Soll −0,5 K (Zweipunkt)?
- Takten je TRV, Raumfehler (Raumsensor gegen Soll), Überschwingen nach Aufheizen.
- `heat_required` je TRV mit Ventilöffnung vergleichen.
- Vorlauf: `feedback_k`, Pendeln; UA-/Kapazitäts-Lernstatus (Demand-basiert) auf Ausreißer.

Am 13.12. Ergebnis an Nutzer, Entscheidung `boiler_heating` oder `default_heating` (alle TRVs gleich) in `entscheidungen.md`. Zurück: alle 13 Selects auf `default_heating`.

## Beobachten (laufend, Tagesauswertung)

Laufend:
- Ventiltakten je TRV (Faktor 1) seit Neustart A; bei Takten Faktor-Empfehlung an Nutzer.
- Fenster-Ablauf; UA-Lernstatus `valve_position_missing` in ruhigen Nächten (TRV 75 min still).
- Ab Neustart B: Raumfehler je Raum (Raumsensor gegen Modus-Soll) mit externem Raumwert; bleibender Fehler > 0,3 K → melden. Schreibzahl `trv_external_writes` (Akku), Lastmittel `load_room_mean` in 2-TRV-Räumen: TRV-Öffnungen sollen sich angleichen.
- Vorlauf: `feedback_k` am Anschlag ±3 K oder Pendeln (runter→hoch < 6 h) → melden. Hochschritte nur durch Duschbad (Ein-Raum-Regel ≥ 0,5 K) beobachten; Räume dauerhaft `at_limit` oder `insufficient_data` prüfen.
- Lüften-Kapazität: Werte je Raum sammeln, nach einigen Wochen Nutzer fragen, ob sie Boost bekommt.
- Ladungs-Dips zählen (6a).
- UA-Einschwingen nach Neustart A; Werte vor/nach nicht mischen.
- Strecken ab Sonne 2 h unter: Starts vor 22:00 auf Drift prüfen.

## Raum-Climate Restpunkte

- Entblocken-Button und `binary_sensor.<raum>_heizautomatik` entfernen: Karte braucht vom Sensor noch `window_contact_entities` und `comfort_condition_entities` — erst ans Climate hängen.

## 6. Ladeplan Warmwasser (zurückgestellt bis Bedarf belegt)

Ziel: Ladungen vorhersagen, Vorlauf vorher und in der Erholung anheben, gefährdete Räume dosiert vorheizen.

Voraussetzung: Neustart A und B eingeschwungen.

### 6a. Bedarf zählen (kein Code, Tagesauswertung)

- Ladungen über Warmwasser-Steuerung (`sensor.warmwasser_*`, per `ha_search`) und Speichertemperatur finden.
- Je Ladung: Start, Dauer, Art (Nachtende, Ladefenster, Legionellen, Nachladen, PV, nach Dusche), je Raum größter Abstand unter Soll von Ladungsbeginn bis 60 min nach Ende.
- Mindestens 3 Wochen, darin 2 Legionellen-Zyklen. Ergebnis: wie oft Dip > 0,2 K, welche Räume, welche Art. Nutzer entscheidet: kein Bedarf (Abschnitt streichen, Stub `charge_flow_c` bleibt) / nur Vorlauf (6b + 6d mit festem Fenster 30 min vor bis 60 min nach, Anhebung `charge_raise_max`) / voll (6b–6d).

**Ist-Stand (vor 6b prüfen):** `CC/hub.py` `charge_flow_c` Stub; `CC/control/flow.py` `FlowInputs.charge_flow_c`, `FlowSource.CHARGE`, Pflicht-Schreiben fertig; `CC/flow_device.py` Zahl `charge_raise_max` (Entity da, wirkungslos bis 6d; Getter beim Bau anlegen); `CC/control/hot_water.py` `HotWaterConfig`, `HotWaterController.decide`, `ChargeDetector`; `CC/control/legionella.py` `LegionellaController._windows`; `CC/hot_water_device.py` Store, `tank_c`, `charging`.

### 6b. `CC/control/charge_plan.py` (reines Python)

`planned_charges(now, tank_c, config, legionella_windows, rates, horizon_s=6 h) -> list[PlannedCharge(start_ts, duration_s, kind, certain)]`, `ChargeKind` = `night_end`, `charge_window`, `legionella`, `reheat` (letzteres `certain=False`). Speicher-Prognose linear mit `cooling_k_per_h` (Start 0,5), Dauer `(Ziel − Prognose) / charge_k_per_min · 60 + 300` s (Start 0,25). `ChargeRateLearner`: Abkühlrate Median der letzten 48 Stunden ohne Ladung/Zapfung (Zapfung = > 1 K in 15 min), Laderate Mittel der letzten 10 Ladungen; Raten im Store des `hot_water`-Subentrys. Sensor `sensor.warmwasser_naechste_ladung`. PV-/Nach-Dusch-Ladungen nicht planbar.

Tests `tests/control/test_charge_plan.py`: Zapf-Stunde ignoriert; Nachtende 39 °C → Ladung, 45 °C → keine; Ladefenster; Legionellen immer; Reheat unsicher; `tank_c=None` → leer; Dauer-Formel.

### 6c. Vorheizen je Raum

Kurzzeitige Anhebung des geschriebenen Sollwerts um `lift` (0,5-K-Schritte, Deckel 1 K) vor sicheren Ladungen ≤ 90 min voraus. `lift` aus Simulation (Masse-Kapazität, Gewinne): Raum bei Ladungsende ≥ Soll − 0,2 K. Anhebung läuft am Modus-Soll vorbei (Lerner sieht keinen Sprung); UA-Strecke endet bei Vorheizbeginn, nächste ab Ende + 1 h. Attribute `charge_preheat_lift`, `charge_preheat_from`, `charge_at_risk`.

### 6d. Hub, Deploy, Doku

`charge_flow_c` = min(max Ladevorlauf aller Räume, Vorlauf-Ziel + `numbers["charge_raise_max"]`), `None` außerhalb Fenster. Rückkopplung friert in Ladung ohnehin ein. Tests `test_hub.py`. Doku „Hot-water charges", „Flow control". Nach Neustart eine Zwangsladung beobachten.

## 7. Simulationen (`tools/`, offline, nicht in Integration)

Zwei Fragen, ein Zwilling: (a) Absenkung bei Abwesenheit — Strom-Ersparnis vs. Aufholen je Startzeit/Dauer/Tiefe/Tagestyp; (b) gezieltes Überheizen +X K und Auskühlen bis −Y K (Pendeln, PV-gekoppelt) vs. Halten. Ergebnis je HTML-Heatmap. Ändert nichts in HA.

**Vor Beginn Nutzer fragen:** Zwilling ähnelt abgelehntem „Offline-Prüfstand" — gilt Ablehnung auch hier?

Eckpunkte (Details bei Beginn gegen dann aktuellen Code neu festlegen):
- Ablage `tools/absenk_sim/`, Tests `tests/tools/`, kein `homeassistant`-Import, nutzt `MPC/models/` (keine Kopie der Physik).
- Raum = 1R1C mit gelernten Parametern (UA, Kapazität Masse, Gewinne), TRV als PI-Nachbildung auf Typ-1-Soll (Danfoss-Verhalten aus Verläufen Demand vs. Abstand fitten), gemeinsamer Vorlauf wie Integration (Vorsteuerung + Rückkopplung).
- Eingaben per MCP in `rooms.json`; Wetter Open-Meteo-Archiv 3 Winter, Offset zum Daikin-Fühler, Tagestypen nach Temperatur × Sonne; COP aus Datenblatt, Skalierung gegen Daikin-Strom (2-h-Summen, ohne WW/Abtauen/Ausfall).
- Validierung zuerst: 10 vergangene Tage nachspielen, RMSE je Raum, getrennt lange Abkühlstrecken. **Halt** nach Validierung und nach COP-Fit (Restfehler an Nutzer; Ersparnis kleiner als Restfehler = nicht unterscheidbar).
- Sensitivität Kapazität × 0,5/1/2. Takten/Mindestmodulation markieren, nicht modellieren.
- Vorher `_simulate_room_temperature_c` (`controller.py`): Konvergenzabbruch bei < 0,001 K je 150-s-Schritt hängt an Kapazität (≈ Kapazität × 6,7·10⁻⁶ W, Esszimmer ×1 ≈ 33 W). Kleine Nettoleistung (Vorlauf +1 K, kleine Sprünge, Auskühlen) gilt fälschlich als eingeschwungen. Boost unberührt (geprüft). Schwelle auf Leistung umstellen oder streichen — auch Voraussetzung für modellbasierte Wirkzeit der Rückkopplung.
- Ergebnis berührt „Keine Tag/Nacht-Absenkung" bzw. „WP-Heizbetrieb schaltet Nutzer" — Bewertung trifft Nutzer.

## Später / offen (eigenes Design, nicht ungefragt)

- Lüften-Kapazität mit Wirkung (Boost nach Lüften, Bäder) — nach Beobachtung, Nutzer entscheidet.
- Experimente im Betrieb: Überheizen +1–2 K mit Auskühlen, Absenkung bei Abwesenheit — nach 7 bzw. auf Zuruf.
- Ladefenster verschieben (PV, Raumlast).
- Sonnenschutz Daikin-Außenfühler fürs Frühjahr — Nutzer regelt selbst.
- Karte: Boost und Ladeplan anzeigen — nach Betrieb entscheiden.
- Heizkörperlüfter-Faktor, Flur-EG-Sonderfall, Nachbarraum-Kopplung.
