from heating_controller.control.flow import (
    FALLBACK_GRACE_S,
    ActuatorMode,
    FlowControlConfig,
    FlowController,
    FlowInputs,
    FlowSource,
    HeatingCurve,
)
from heating_controller.control.write_budget import WritePriority

# The house's Daikin curve: -13/54, 18/29, raise 2 K around 0 °C, width 4.
CURVE = HeatingCurve(-13.0, 18.0, 54.0, 29.0, bump_k=2.0, bump_width_k=4.0)
T0 = 1_800_000_000.0


def _config(**overrides) -> FlowControlConfig:
    values = {
        "mode": ActuatorMode.OFFSET,
        "minimum": -10.0,
        "maximum": 10.0,
        "step": 1.0,
        "fallback": 0.0,
        "hysteresis_k": 0.5,
        "hold_s": 1800.0,
        "threshold_c": 29.0,
    }
    values.update(overrides)
    return FlowControlConfig(**values)


def _inputs(**overrides) -> FlowInputs:
    values = {
        "outdoor_c": 8.0,
        "feedforward_flow_c": 33.0,
        "feedback_k": 1.0,
        "charge_flow_c": None,
        "actual": 0.0,
        "heating_on": True,
        "reachable": True,
    }
    values.update(overrides)
    return FlowInputs(**values)


def test_curve_matches_the_template() -> None:
    assert CURVE.flow_at(-13.0) == 54.0
    assert CURVE.flow_at(18.0) == 29.0
    assert CURVE.flow_at(25.0) == 29.0
    # 8 °C: 54 - 25/31 * 21 = 37.06
    assert CURVE.flow_at(8.0) == 37.1
    # Full raise at 0 °C, half at 1 °C.
    assert CURVE.flow_at(0.0) == round(54 - 25 / 31 * 13 + 2, 1)
    assert CURVE.flow_at(1.0) == round(54 - 25 / 31 * 14 + 1, 1)


def test_offset_brings_curve_to_feedforward_plus_feedback() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(), CURVE, T0)

    # 33 + 1 = 34 against curve 37.06 -> -3.06 -> -3
    assert decision.target_flow_c == 34.0
    assert decision.value == -3.0
    assert decision.write == -3.0
    assert decision.priority == WritePriority.NORMAL
    assert decision.source is FlowSource.LEAD


def test_offset_rounds_up_so_the_flow_stays_above_target() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(feedforward_flow_c=31.4), CURVE, T0)

    # 31.4 + 1 = 32.4 against curve 37.06 -> -4.66 -> -4, not -5
    assert decision.value == -4.0
    assert CURVE.flow_at(8.0) + decision.value >= decision.target_flow_c


def test_setpoint_mode_writes_the_flow_itself() -> None:
    controller = FlowController(
        _config(
            mode=ActuatorMode.SETPOINT,
            minimum=25,
            maximum=55,
            step=0.5,
            threshold_c=29.0,
        ),
        T0 - 3600,
    )
    decision = controller.decide(_inputs(actual=40.0), CURVE, T0)
    assert decision.write == 34.0


def test_setpoint_never_below_threshold() -> None:
    controller = FlowController(
        _config(mode=ActuatorMode.SETPOINT, minimum=20, maximum=55, threshold_c=29.0),
        T0 - 3600,
    )
    decision = controller.decide(
        _inputs(feedforward_flow_c=0.0, actual=35.0), CURVE, T0
    )

    assert decision.source is FlowSource.THRESHOLD
    assert decision.target_flow_c == 29.0
    assert decision.value == 29.0


def test_offset_never_below_threshold() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(feedforward_flow_c=0.0), CURVE, T0)

    # Threshold 29 against curve 37.06 -> -8.06 -> -8, not the -10 limit.
    assert decision.source is FlowSource.THRESHOLD
    assert decision.target_flow_c == 29.0
    assert decision.value == -8.0


def test_hold_time_and_hysteresis_keep_writes_rare() -> None:
    controller = FlowController(_config(), T0 - 3600)
    controller.written(-3.0, 0.0, T0)

    # Cloud still shows the old value: no external change, no new write.
    controller.observe_actual(0.0, T0 + 60)
    assert controller.external_change_ts is None
    held = controller.decide(_inputs(feedforward_flow_c=40.0), CURVE, T0 + 600)
    assert held.write is None
    assert held.reason == "hold"

    controller.observe_actual(-3.0, T0 + 900)
    small = controller.decide(
        _inputs(feedforward_flow_c=33.3, actual=-3.0), CURVE, T0 + 4000
    )
    assert small.write is None

    later = controller.decide(
        _inputs(feedforward_flow_c=36.0, actual=-3.0), CURVE, T0 + 4000
    )
    assert later.write == 0.0


def test_external_change_restarts_hold() -> None:
    controller = FlowController(_config(), T0 - 3600)
    controller.written(-3.0, 0.0, T0)
    controller.observe_actual(-3.0, T0 + 600)
    controller.observe_actual(2.0, T0 + 1200)

    assert controller.external_change_ts == T0 + 1200
    decision = controller.decide(_inputs(actual=2.0), CURVE, T0 + 2000)
    assert decision.write is None
    assert decision.reason == "hold"


def test_no_write_without_the_actuator_value() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(actual=None), CURVE, T0)

    assert decision.value == -3.0
    assert decision.write is None
    assert decision.reason == "actuator_missing"


def test_cloud_outage_is_no_external_change() -> None:
    # The cloud drops the actuator together with the outdoor value: the
    # fallback must not go out, and the old value coming back is ours.
    controller = FlowController(_config(), T0 - 3600)
    controller.written(5.0, 6.0, T0 - 1800)
    controller.observe_actual(5.0, T0 - 1200)
    controller.observe_actual(None, T0)
    ts = _enter_fallback(controller, outdoor_c=None, actual=None)
    fallback = controller.decide(_inputs(outdoor_c=None, actual=None), CURVE, ts)
    assert fallback.source is FlowSource.FALLBACK
    assert fallback.write is None

    controller.observe_actual(5.0, ts + 300)
    assert controller.external_change_ts is None
    back = controller.decide(_inputs(actual=5.0), CURVE, ts + 300)
    assert back.write == -3.0
    assert back.priority == WritePriority.REQUIRED


def _enter_fallback(controller: FlowController, **overrides) -> float:
    """Missing values from T0 until the grace has passed; returns that time."""
    controller.decide(_inputs(**overrides), CURVE, T0)
    return T0 + FALLBACK_GRACE_S


def test_fallback_when_lead_value_missing() -> None:
    controller = FlowController(_config(fallback=0.0), T0 - 3600)
    ts = _enter_fallback(controller, feedforward_flow_c=None, actual=-3.0)
    decision = controller.decide(
        _inputs(feedforward_flow_c=None, actual=-3.0), CURVE, ts
    )

    assert decision.source is FlowSource.FALLBACK
    assert decision.write == 0.0
    assert decision.priority == WritePriority.REQUIRED

    controller.written(0.0, -3.0, ts)
    again = controller.decide(
        _inputs(feedforward_flow_c=None, actual=-3.0), CURVE, ts + 60
    )
    assert again.write is None


def test_fallback_when_outdoor_missing_in_offset_mode() -> None:
    controller = FlowController(_config(), T0 - 3600)
    ts = _enter_fallback(controller, outdoor_c=None, actual=2.0)
    decision = controller.decide(_inputs(outdoor_c=None, actual=2.0), CURVE, ts)
    assert decision.source is FlowSource.FALLBACK
    assert decision.write == 0.0


def test_fallback_waits_out_a_start() -> None:
    # Right after a start or reload the rooms have no estimate yet.
    controller = FlowController(_config(), T0)
    first = controller.decide(_inputs(feedforward_flow_c=None, actual=2.0), CURVE, T0)
    assert first.source is FlowSource.FALLBACK
    assert first.value == 0.0
    assert first.write is None
    assert first.reason == "fallback_wait"

    # Lead value arrives within the grace: no urgent write, hold applies.
    decision = controller.decide(_inputs(actual=2.0), CURVE, T0 + 60)
    assert decision.write is None
    assert decision.reason == "hold"


def test_fallback_grace_restarts_after_values_return() -> None:
    controller = FlowController(_config(), T0 - 3600)
    controller.decide(_inputs(feedforward_flow_c=None, actual=2.0), CURVE, T0)
    controller.decide(_inputs(actual=2.0), CURVE, T0 + 240)
    decision = controller.decide(
        _inputs(feedforward_flow_c=None, actual=2.0), CURVE, T0 + 300
    )
    assert decision.write is None
    assert decision.reason == "fallback_wait"


def test_leaving_fallback_is_not_held() -> None:
    controller = FlowController(_config(), T0 - 3600)
    ts = _enter_fallback(controller, feedforward_flow_c=None, actual=-3.0)
    controller.decide(_inputs(feedforward_flow_c=None, actual=-3.0), CURVE, ts)
    controller.written(0.0, -3.0, ts)
    decision = controller.decide(_inputs(actual=0.0), CURVE, ts + 120)

    assert decision.write == -3.0
    assert decision.priority == WritePriority.REQUIRED


def test_charge_raise_goes_out_at_once() -> None:
    controller = FlowController(_config(), T0 - 3600)
    controller.written(-3.0, 0.0, T0)
    decision = controller.decide(
        _inputs(actual=-3.0, charge_flow_c=40.0), CURVE, T0 + 60
    )

    assert decision.source is FlowSource.CHARGE
    assert decision.write == 3.0
    assert decision.priority == WritePriority.REQUIRED


def test_nothing_while_heating_off_or_unreachable() -> None:
    controller = FlowController(_config(), T0 - 3600)
    assert controller.decide(_inputs(heating_on=False), CURVE, T0).write is None
    assert controller.decide(_inputs(reachable=False), CURVE, T0).write is None


def test_clamped_to_actuator_range() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(feedforward_flow_c=60.0), CURVE, T0)
    assert decision.value == 10.0


def test_feedback_capped_at_feedforward_plus_headroom() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(feedback_k=9.0), CURVE, T0)

    # 33 + 9 = 42 is cut to 33 + 6 = 39.
    assert decision.target_flow_c == 39.0


def test_feedback_capped_at_design_flow() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(feedback_k=5.0, design_flow_c=35.0), CURVE, T0)
    assert decision.target_flow_c == 35.0


def test_bounds_follow_threshold_and_actuator_range() -> None:
    controller = FlowController(_config(maximum=1.0), T0 - 3600)
    bounds = controller.bounds(_inputs(), CURVE)

    # Curve 37.1 + offset 1 is below 33 + 6.
    assert bounds.lower_c == 29.0
    assert round(bounds.upper_c, 2) == 38.1
    assert controller.bounds(_inputs(feedforward_flow_c=None), CURVE) is None


def test_boost_raises_the_target() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(boost_flow_c=42.0), CURVE, T0)

    assert decision.source is FlowSource.BOOST
    assert decision.target_flow_c == 42.0

    lower = controller.decide(_inputs(boost_flow_c=30.0), CURVE, T0)
    assert lower.source is FlowSource.LEAD


def test_measured_correction_lifts_the_offset_past_the_hysteresis() -> None:
    controller = FlowController(_config(), T0 - 3600)
    # 33 + 1 = 34 against curve 37.06 -> -3.06: actual -3 is within the band.
    assert controller.decide(_inputs(actual=-3.0), CURVE, T0).write is None

    # The heat source lands 1 K below curve plus offset: -2.06 -> -2.
    decision = controller.decide(_inputs(actual=-3.0, correction_k=-1.0), CURVE, T0)
    assert decision.target_flow_c == 34.0
    assert decision.write == -2.0


def test_measured_correction_moves_the_upper_bound() -> None:
    controller = FlowController(_config(maximum=2.0), T0 - 3600)
    plain = controller.bounds(_inputs(feedforward_flow_c=38.0), CURVE)
    corrected = controller.bounds(
        _inputs(feedforward_flow_c=38.0, correction_k=-1.0), CURVE
    )
    assert plain is not None and corrected is not None
    assert corrected.upper_c == round(plain.upper_c - 1.0, 6)


def test_base_is_the_straight_line_without_bump() -> None:
    assert CURVE.base_at(0.0) == round(54 - 25 / 31 * 13, 1)
    assert CURVE.flow_at(0.0) == round(CURVE.base_at(0.0) + 2, 1)
    assert CURVE.base_at(25.0) == 29.0


def test_bump_stays_out_of_target_and_offset() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(outdoor_c=0.0), CURVE, T0)

    # Lead target 33 + 1 = 34 against the base 43.5 -> -9.5 -> -9. The heat
    # source aims at base + bump + offset = 36.5 and adds the bump itself.
    assert CURVE.bump_at(0.0) == 2.0
    assert decision.target_flow_c == 34.0
    assert decision.value == -9.0
    assert decision.bump_k == 2.0
    assert decision.expected_flow_c == 36.0


def test_bump_fades_out_at_half_the_width() -> None:
    assert CURVE.bump_at(1.0) == 1.0
    assert CURVE.bump_at(-2.0) == 0.0
    assert CURVE.bump_at(5.0) == 0.0
    assert CURVE.bump_at(None) == 0.0
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(_inputs(outdoor_c=1.0), CURVE, T0)
    assert decision.target_flow_c == 34.0
    assert decision.bump_k == 1.0
    assert decision.expected_flow_c == 35.0


def test_setpoint_mode_writes_the_target_the_heat_source_adds_the_bump() -> None:
    controller = FlowController(
        _config(mode=ActuatorMode.SETPOINT, minimum=25, maximum=55, step=0.5),
        T0 - 3600,
    )
    decision = controller.decide(_inputs(outdoor_c=0.0, actual=40.0), CURVE, T0)
    assert decision.target_flow_c == 34.0
    assert decision.write == 34.0
    assert decision.expected_flow_c == 36.0


def test_actuator_bound_against_the_corrected_base() -> None:
    controller = FlowController(_config(maximum=1.0), T0 - 3600)
    bounds = controller.bounds(_inputs(outdoor_c=0.0, feedforward_flow_c=40.0), CURVE)
    # Base 43.5 + offset 1 is below 40 + 6.
    assert round(bounds.upper_c, 2) == 44.5
    decision = controller.decide(
        _inputs(outdoor_c=0.0, feedforward_flow_c=45.0), CURVE, T0
    )
    assert decision.target_flow_c == 44.5
    assert decision.value == 1.0
    assert decision.expected_flow_c == 46.5


def test_boost_target_gets_the_bump_from_the_heat_source_too() -> None:
    controller = FlowController(_config(), T0 - 3600)
    decision = controller.decide(
        _inputs(outdoor_c=0.0, boost_flow_c=45.0), CURVE, T0
    )
    assert decision.source is FlowSource.BOOST
    assert decision.target_flow_c == 45.0
    assert decision.expected_flow_c == 47.0
