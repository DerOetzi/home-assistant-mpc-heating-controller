import pytest
from heating_controller.const import RoomSupply, SupplyReason
from heating_controller.control.flow_feedback import (
    CATCH_UP_MAX_S,
    FEEDBACK_LIMIT_K,
    STEP_LOCK_UP_S,
    FeedbackFreeze,
    FlowFeedback,
    TargetLimit,
)
from heating_controller.control.supply import (
    SUPPLY_LOOKBACK_S,
    RoomRating,
    SupplyMetrics,
)

T0 = 1_800_000_000.0
STEP = 1.0


def _r(
    supply: RoomSupply,
    deficit: float = 0.3,
    room: str = "A",
    start_ts: float | None = T0 - 5 * 3600,
) -> RoomRating:
    return RoomRating(room, supply, SupplyMetrics(1.0, deficit, 50, 0.5, 0.0, start_ts))


def _down(start_ts: float, other_start_ts: float | None = None) -> list[RoomRating]:
    """Down vote with the rooms' windows starting at the given times."""
    other = start_ts if other_start_ts is None else other_start_ts
    return [
        _r(RoomSupply.OVERSUPPLIED, room="A", start_ts=start_ts),
        _r(RoomSupply.SUPPLIED, room="B", start_ts=other),
    ]


UP = [_r(RoomSupply.UNDERSUPPLIED, room="A"), _r(RoomSupply.UNDERSUPPLIED, room="B")]
DOWN = _down(T0 - 5 * 3600)
HOLD = [_r(RoomSupply.SUPPLIED, room="A")]


def _update(feedback, ratings, ts, frozen=None, limit=None):
    feedback.track_freeze(frozen, ts)
    feedback.update(ratings, STEP, ts, limit=limit)


def test_vote_steps_up_and_down():
    feedback = FlowFeedback()
    _update(feedback, UP, T0)
    assert feedback.feedback_k == 1.0
    assert feedback.vote == 1
    _update(feedback, DOWN, T0 + 60)
    assert feedback.feedback_k == 0.0
    assert feedback.last_step_sign == -1


def test_hold_keeps_the_value_without_drift():
    feedback = FlowFeedback()
    _update(feedback, UP, T0)
    for i in range(1, 24 * 60):
        _update(feedback, HOLD, T0 + i * 60)
    assert feedback.feedback_k == 1.0


def test_lock_holds_own_direction_only():
    feedback = FlowFeedback()
    _update(feedback, UP, T0)
    _update(feedback, UP, T0 + STEP_LOCK_UP_S - 1)
    assert feedback.feedback_k == 1.0
    assert feedback.locked_sign(T0 + 60) == 1
    assert feedback.locked_until_ts(T0 + 60) == T0 + STEP_LOCK_UP_S
    _update(feedback, UP, T0 + STEP_LOCK_UP_S)
    assert feedback.feedback_k == 2.0
    # Down stays open after a step up.
    step_ts = T0 + STEP_LOCK_UP_S + 60
    _update(feedback, DOWN, step_ts)
    assert feedback.feedback_k == 1.0
    # Up is open again right after a step down.
    _update(feedback, UP, step_ts + 60)
    assert feedback.feedback_k == 2.0


def test_down_waits_for_windows_after_the_step():
    feedback = FlowFeedback()
    _update(feedback, DOWN, T0)
    assert feedback.feedback_k == -1.0
    # Hours later, but one room's window still reaches back before the step.
    later = T0 + 6 * 3600
    _update(feedback, _down(T0 + 60, other_start_ts=T0 - 600), later)
    assert feedback.feedback_k == -1.0
    assert feedback.locked_sign(later) == -1
    assert feedback.locked_until_ts(later) is None
    # Both windows start after the step: the next step down goes.
    _update(feedback, _down(T0 + 60), later + 60)
    assert feedback.feedback_k == -2.0


def test_down_lock_ends_after_lookback():
    feedback = FlowFeedback()
    _update(feedback, DOWN, T0)
    stale = _down(T0 - 600)
    _update(feedback, stale, T0 + SUPPLY_LOOKBACK_S - 60)
    assert feedback.feedback_k == -1.0
    _update(feedback, stale, T0 + SUPPLY_LOOKBACK_S)
    assert feedback.feedback_k == -2.0


def test_down_lock_without_rated_rooms():
    feedback = FlowFeedback()
    _update(feedback, DOWN, T0)
    feedback.update([], STEP, T0 + 3600)
    assert feedback.locked_sign(T0 + 3600) == -1


def test_limit_of_feedback_and_target():
    feedback = FlowFeedback()
    for i in range(5):
        _update(feedback, UP, T0 + i * STEP_LOCK_UP_S)
    assert feedback.feedback_k == FEEDBACK_LIMIT_K
    feedback = FlowFeedback()
    _update(feedback, UP, T0, limit=TargetLimit.UPPER)
    assert feedback.feedback_k == 0.0
    _update(feedback, DOWN, T0 + 60, limit=TargetLimit.UPPER)
    assert feedback.feedback_k == -1.0
    _update(feedback, _down(T0 + 120), T0 + 3600, limit=TargetLimit.LOWER)
    assert feedback.feedback_k == -1.0


@pytest.mark.parametrize("freeze", list(FeedbackFreeze))
def test_frozen_does_not_step(freeze):
    feedback = FlowFeedback()
    _update(feedback, UP, T0, frozen=freeze)
    assert feedback.feedback_k == 0.0
    assert feedback.frozen is freeze


def test_pause_then_catch_up():
    feedback = FlowFeedback()
    _update(feedback, UP, T0, frozen=FeedbackFreeze.HOT_WATER)
    assert feedback.supply_pause(T0) is SupplyReason.NO_HEAT
    _update(feedback, UP, T0 + 1200)
    # 20 min pause: 20 min catch-up, no steps meanwhile.
    assert feedback.supply_pause(T0 + 1200) is SupplyReason.CATCH_UP
    assert feedback.catch_up_reason is FeedbackFreeze.HOT_WATER
    assert feedback.feedback_k == 0.0
    _update(feedback, UP, T0 + 2400)
    assert feedback.supply_pause(T0 + 2400) is None
    assert feedback.feedback_k == 1.0


def test_catch_up_is_capped():
    feedback = FlowFeedback()
    feedback.track_freeze(FeedbackFreeze.DEFROST, T0)
    feedback.track_freeze(None, T0 + 5 * 3600)
    assert feedback.catch_up_until_ts == T0 + 5 * 3600 + CATCH_UP_MAX_S


def test_export_restore_and_reset():
    feedback = FlowFeedback()
    _update(feedback, UP, T0)
    restored = FlowFeedback()
    restored.restore(feedback.export())
    assert restored.feedback_k == 1.0
    assert restored.locked_sign(T0 + 60) == 1
    restored.reset(T0 + 120)
    assert restored.feedback_k == 0.0
    assert restored.locked_sign(T0 + 180) == 0
    garbage = FlowFeedback()
    garbage.restore({"feedback_k": "x", "last_step_sign": 7, "last_step_ts": "y"})
    assert garbage.feedback_k == 0.0
    assert garbage.last_step_sign == 0
    clamped = FlowFeedback()
    clamped.restore({"feedback_k": 9})
    assert clamped.feedback_k == FEEDBACK_LIMIT_K
