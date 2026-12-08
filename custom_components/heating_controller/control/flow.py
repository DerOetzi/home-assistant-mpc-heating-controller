"""Flow temperature control: the heat source's curve and its actuator.

The heat source either follows its own weather-compensated curve with an
offset (Daikin "leaving water offset") or takes a fixed flow setpoint. In
both cases the target is the flow the flow lead rooms need to hold their
setpoint (feedforward) plus the feedback, raised for a room that recovers
after a mode change and around a planned hot-water charge, and never below
the lowest flow the heat source usefully delivers. In offset mode the
offset is the target minus the corrected base: the curve's straight line
plus the measured correction (how far the heat source really lands off
what it aims at). The heat source's own raise around 0 °C stays out of
target and offset: the heat source adds it on top by itself. It is known
here only for what the heat source aims at (measured correction, defrost
and charge detection) and for the expected flow. The controller
decides what to write and when; the caller writes and reports back.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import StrEnum

from .write_budget import WritePriority

# How long the lead flow or the outdoor value may be missing before the
# fallback is written. Right after a start or reload the rooms have no
# estimate yet; a fallback then would cost two writes for nothing.
FALLBACK_GRACE_S = 300.0
# The feedback may lift the target at most this far above the feedforward.
FEEDFORWARD_HEADROOM_K = 6.0


class ActuatorMode(StrEnum):
    OFFSET = "offset"
    SETPOINT = "setpoint"


class FlowSource(StrEnum):
    LEAD = "lead"
    BOOST = "boost"
    CHARGE = "charge"
    THRESHOLD = "threshold"
    FALLBACK = "fallback"


@dataclass(frozen=True)
class HeatingCurve:
    """Two points and an optional bump around 0 °C (Daikin [4.A]).

    The base is the straight line through the two points, flat beyond them.
    The heat source adds the bump to it and to a fixed setpoint alike: full
    at 0 °C, linearly down to nothing at ±width/2.
    """

    outdoor_cold_c: float
    outdoor_warm_c: float
    flow_cold_c: float
    flow_warm_c: float
    bump_k: float = 0.0
    bump_width_k: float = 0.0

    def base_at(self, outdoor_c: float) -> float | None:
        """The straight line's flow for an outdoor value, None if undefined."""
        if self.outdoor_cold_c == self.outdoor_warm_c:
            return None
        clamped = max(self.outdoor_cold_c, min(self.outdoor_warm_c, outdoor_c))
        slope = (self.flow_warm_c - self.flow_cold_c) / (
            self.outdoor_warm_c - self.outdoor_cold_c
        )
        return round(self.flow_cold_c + slope * (clamped - self.outdoor_cold_c), 1)

    def flow_at(self, outdoor_c: float) -> float | None:
        """What the heat source aims at without offset: base plus bump."""
        base = self.base_at(outdoor_c)
        return None if base is None else round(base + self.bump_at(outdoor_c), 1)

    def bump_at(self, outdoor_c: float | None) -> float:
        """The heat source's raise around 0 °C at an outdoor value."""
        if outdoor_c is None or self.bump_width_k <= 0:
            return 0.0
        return self.bump_k * max(0.0, 1 - abs(outdoor_c) / (self.bump_width_k / 2))


@dataclass(frozen=True)
class FlowControlConfig:
    mode: ActuatorMode
    minimum: float
    maximum: float
    step: float
    fallback: float
    hysteresis_k: float
    hold_s: float
    # Lowest target: below it the heat source does not usefully heat.
    threshold_c: float


@dataclass(frozen=True)
class FlowInputs:
    outdoor_c: float | None
    # Highest hold flow of the flow lead rooms; None while unknown.
    feedforward_flow_c: float | None
    # Flow the rooms need around a planned hot-water charge; None outside.
    charge_flow_c: float | None
    # The actuator's current value as the heat source reports it.
    actual: float | None
    heating_on: bool | None
    reachable: bool
    feedback_k: float = 0.0
    # Recovery flow of the lead rooms after a mode change; None without.
    boost_flow_c: float | None = None
    # The radiators' design flow; caps what the feedback may ask for.
    design_flow_c: float | None = None
    # Offset mode: how far the heat source's measured flow lies above its
    # effective curve; the offset is computed against curve plus this.
    correction_k: float = 0.0


@dataclass(frozen=True)
class FeedbackBounds:
    """Where feedforward plus feedback is cut off."""

    lower_c: float
    upper_c: float


@dataclass(frozen=True)
class FlowDecision:
    target_flow_c: float | None
    value: float | None
    source: FlowSource | None
    # What to write now; None writes nothing.
    write: float | None = None
    priority: WritePriority = WritePriority.NORMAL
    reason: str = ""
    # The heat source's raise around 0 °C, added by the heat source on top of
    # the target; and the flow expected with it.
    bump_k: float = 0.0
    expected_flow_c: float | None = None


class FlowController:
    def __init__(self, config: FlowControlConfig, now_ts: float) -> None:
        self.config = config
        # A start counts as a write: no change before the hold time, so a
        # restart does not hand the heat source a burst of new values.
        self.last_write_ts = now_ts
        self.last_written: float | None = None
        self.external_change_ts: float | None = None
        self._fallback_active = False
        self._missing_since: float | None = None
        self._charge_active = False
        self._before_write: float | None = None

    def _round(self, value: float) -> float:
        cfg = self.config
        # Up to the next step: the flow never falls below the target. The
        # epsilon keeps values on a step where they are.
        stepped = math.ceil(value / cfg.step - 1e-9) * cfg.step
        return max(cfg.minimum, min(cfg.maximum, round(stepped, 3)))

    def observe_actual(self, actual: float | None, now_ts: float) -> None:
        """Take the actuator's value; a change not ours restarts the hold.

        A cloud reports a write only with its next poll; until then the old
        value is not a change by someone else.
        """
        if actual is None or self.last_written is None:
            return
        if math.isclose(actual, self.last_written):
            self._before_write = None
            return
        if self._before_write is not None and math.isclose(actual, self._before_write):
            return
        self.external_change_ts = now_ts
        self.last_write_ts = now_ts
        self.last_written = actual
        self._before_write = None

    def written(self, value: float, actual: float | None, now_ts: float) -> None:
        self._before_write = actual
        self.last_written = value
        self.last_write_ts = now_ts

    def _held(self, now_ts: float) -> bool:
        return now_ts - self.last_write_ts < self.config.hold_s

    def _curve_flow(self, inputs: FlowInputs, curve: HeatingCurve) -> float | None:
        """The corrected base: the curve's straight line plus the measured
        correction. The bump stays out; the heat source adds it on top."""
        if inputs.outdoor_c is None:
            return None
        flow = curve.base_at(inputs.outdoor_c)
        return None if flow is None else flow + inputs.correction_k

    def bounds(self, inputs: FlowInputs, curve: HeatingCurve) -> FeedbackBounds | None:
        """Limits of feedforward plus feedback; None without a feedforward.

        Up to the feedforward plus headroom, what the actuator can reach and
        the radiators' design flow; never below the threshold.
        """
        cfg = self.config
        ff = inputs.feedforward_flow_c
        if ff is None:
            return None
        upper = ff + FEEDFORWARD_HEADROOM_K
        if cfg.mode is ActuatorMode.OFFSET:
            curve_flow = self._curve_flow(inputs, curve)
            if curve_flow is None:
                return None
            upper = min(upper, curve_flow + cfg.maximum)
        else:
            upper = min(upper, cfg.maximum)
        if inputs.design_flow_c is not None:
            upper = min(upper, inputs.design_flow_c)
        return FeedbackBounds(cfg.threshold_c, max(cfg.threshold_c, upper))

    def decide(
        self, inputs: FlowInputs, curve: HeatingCurve, now_ts: float
    ) -> FlowDecision:
        decision = self._decide(inputs, curve, now_ts)
        if decision.target_flow_c is not None:
            bump = curve.bump_at(inputs.outdoor_c)
            decision = replace(
                decision,
                bump_k=round(bump, 2),
                expected_flow_c=round(decision.target_flow_c + bump, 1),
            )
        if inputs.actual is None and decision.write is not None:
            # Without the actuator's value the write does not reach it, and
            # the value coming back later would look like a change by someone
            # else.
            return replace(
                decision,
                write=None,
                priority=WritePriority.NORMAL,
                reason="actuator_missing",
            )
        return decision

    def _decide(
        self, inputs: FlowInputs, curve: HeatingCurve, now_ts: float
    ) -> FlowDecision:
        if inputs.heating_on is False:
            return FlowDecision(None, None, None, reason="heating_off")
        if not inputs.reachable:
            return FlowDecision(None, None, None, reason="unreachable")
        curve_flow = self._curve_flow(inputs, curve)
        needs_curve = self.config.mode is ActuatorMode.OFFSET
        bounds = self.bounds(inputs, curve)
        if (
            inputs.feedforward_flow_c is None
            or bounds is None
            or (needs_curve and curve_flow is None)
        ):
            return self._decide_fallback(inputs, curve_flow, now_ts)
        self._missing_since = None
        target, source = self._lead_target(
            inputs, inputs.feedforward_flow_c, bounds.upper_c
        )
        raw = target - curve_flow if needs_curve and curve_flow is not None else target
        return self._decide_write(inputs, round(target, 1), source, raw, now_ts)

    def _lead_target(
        self, inputs: FlowInputs, feedforward_c: float, upper_c: float
    ) -> tuple[float, FlowSource]:
        """The highest flow asked for: lead, boost, charge, or the threshold."""
        target = min(feedforward_c + inputs.feedback_k, upper_c)
        source = FlowSource.LEAD
        for flow_c, flow_source in (
            (inputs.boost_flow_c, FlowSource.BOOST),
            (inputs.charge_flow_c, FlowSource.CHARGE),
        ):
            if flow_c is not None and flow_c > target:
                target, source = flow_c, flow_source
        if target < self.config.threshold_c:
            return self.config.threshold_c, FlowSource.THRESHOLD
        return target, source

    def _decide_write(
        self,
        inputs: FlowInputs,
        target_c: float,
        source: FlowSource,
        raw: float,
        now_ts: float,
    ) -> FlowDecision:
        """Write the value unless it is there, too close, or held back."""
        cfg = self.config
        value = self._round(raw)
        charge_now = source is FlowSource.CHARGE
        # Entering or leaving a charge window, or leaving the fallback, is
        # not held back: the raise has to be there before the pause.
        urgent = charge_now != self._charge_active or self._fallback_active
        self._charge_active = charge_now
        self._fallback_active = False

        if _same(inputs.actual, value):
            return FlowDecision(target_c, value, source)
        if inputs.actual is not None and not urgent:
            # Against the unrounded need: rounding up alone would turn every
            # tenth above the step into a write.
            needed = max(cfg.minimum, min(cfg.maximum, raw))
            if abs(needed - inputs.actual) < cfg.hysteresis_k:
                return FlowDecision(target_c, value, source, reason="hysteresis")
            if self._held(now_ts):
                return FlowDecision(target_c, value, source, reason="hold")
        return FlowDecision(
            target_c,
            value,
            source,
            write=value,
            priority=WritePriority.REQUIRED if urgent else WritePriority.NORMAL,
            reason="charge" if urgent and charge_now else "",
        )

    def _decide_fallback(
        self, inputs: FlowInputs, curve_flow: float | None, now_ts: float
    ) -> FlowDecision:
        """No feedforward: the fixed fallback value, after a grace time."""
        cfg = self.config
        self._charge_active = False
        needs_curve = cfg.mode is ActuatorMode.OFFSET
        target = (
            None
            if curve_flow is None
            else curve_flow + (cfg.fallback if needs_curve else 0.0)
        )
        value = self._round(cfg.fallback)
        if self._missing_since is None:
            self._missing_since = now_ts
        if (
            not self._fallback_active
            and now_ts - self._missing_since < FALLBACK_GRACE_S
        ):
            return FlowDecision(
                target, value, FlowSource.FALLBACK, reason="fallback_wait"
            )
        # Once written, sent again only after the hold time: the cloud
        # shows the new value with its next poll.
        already = self.last_written is not None and math.isclose(
            self.last_written, value
        )
        write = (
            None
            if _same(inputs.actual, value)
            or (self._fallback_active and already and self._held(now_ts))
            else value
        )
        self._fallback_active = True
        return FlowDecision(
            target,
            value,
            FlowSource.FALLBACK,
            write=write,
            priority=WritePriority.REQUIRED,
            reason="fallback",
        )


def _same(actual: float | None, value: float) -> bool:
    return actual is not None and math.isclose(actual, value)
