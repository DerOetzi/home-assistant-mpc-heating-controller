import pytest
from heating_controller.const import RoomSupply, SupplyReason
from heating_controller.control.flow_feedback import (
    CATCH_UP_MAX_S,
    FEEDBACK_LIMIT_K,
    STEP_LOCK_DOWN_S,
    STEP_LOCK_UP_S,
    FeedbackFreeze,
    FlowFeedback,
    TargetLimit,
)
from heating_controller.control.supply import RoomRating, SupplyMetrics

T0 = 1_800_000_000.0
STEP = 1.0


def _r(supply: RoomSupply, deficit: float = 0.3, room: str = "A") -> RoomRating:
    return RoomRating(room, supply, SupplyMetrics(1.0, deficit, 50, 0.5, 0.0))


UP = [_r(RoomSupply.UNDERSUPPLIED, room="A"), _r(RoomSupply.UNDERSUPPLIED, room="B")]
DOWN = [_r(RoomSupply.OVERSUPPLIED, room="A"), _r(RoomSupply.SUPPLIED, room="B")]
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
    _update(feedback, DOWN, T0 + STEP_LOCK_UP_S + 60)
    assert feedback.feedback_k == 1.0
    _update(feedback, DOWN, T0 + STEP_LOCK_UP_S + STEP_LOCK_DOWN_S)
    assert feedback.feedback_k == 1.0
    _update(feedback, DOWN, T0 + STEP_LOCK_UP_S + 60 + STEP_LOCK_DOWN_S)
    assert feedback.feedback_k == 0.0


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
    _update(feedback, DOWN, T0 + 60 + STEP_LOCK_DOWN_S, limit=TargetLimit.LOWER)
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
