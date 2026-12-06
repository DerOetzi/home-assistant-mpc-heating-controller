"""Flow feedback: the flow lead rooms vote on the flow from their supply.

The feedforward (hold flow from the learned room model) says what the rooms
should need; how they are supplied over the last hours says whether the
flow serves them (see supply.py). The flow lead rooms vote: up when two are
undersupplied or one is clearly short, down when none is short or at its
limit and at least half have valves low at their target. Each vote that
holds moves feedback_k by one step, within +-FEEDBACK_LIMIT_K. The rooms
answer a step only over hours: after a step its own direction rests, the
other stays open. Up rests STEP_LOCK_UP_S; down rests until the windows of
all rated lead rooms start after that step (at most SUPPLY_LOOKBACK_S), so
the next step down is judged on the lowered flow alone. feedback_k stays
where it is as long as the rooms are supplied; there is no drift back to
zero.

It only moves while what was decided also reaches the heat source and the
heat source heats. A pause of the room heating (hot water charge, defrost)
leaves the rooms without heat: those minutes say nothing about the flow, nor
do the minutes after it in which the rooms catch up on what cooled off, as
long as the pause lasted, at most CATCH_UP_MAX_S.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from ..const import SupplyReason
from .supply import RATED, SUPPLY_LOOKBACK_S, RoomRating, vote

FEEDBACK_LIMIT_K = 3.0
# After a step up, up rests this long; down stays open.
STEP_LOCK_UP_S = 2 * 3600


class TargetLimit(StrEnum):
    """The limit of the flow target the decided value already sits at."""

    LOWER = "lower"
    UPPER = "upper"


class FeedbackFreeze(StrEnum):
    WRITE_OFF = "write_off"
    HEATING_OFF = "heating_off"
    UNREACHABLE = "unreachable"
    FALLBACK = "fallback"
    HOT_WATER = "hot_water"
    DEFROST = "defrost"
    BOOST = "boost"
    NOT_WRITTEN = "not_written"


# Freezes in which the radiators get no heat: afterwards the rooms catch up.
PAUSE_FREEZES = frozenset({FeedbackFreeze.HOT_WATER, FeedbackFreeze.DEFROST})
CATCH_UP_MAX_S = 3600.0


class FlowFeedback:
    def __init__(self) -> None:
        self.feedback_k = 0.0
        self.last_change_ts: float | None = None
        # The last step's direction (+1 up, -1 down) and time, for the lock.
        self.last_step_sign = 0
        self.last_step_ts: float | None = None
        self.frozen: FeedbackFreeze | None = None
        # The lead rooms' last ratings and their vote: +1, -1 or 0.
        self.ratings: list[RoomRating] = []
        self.vote = 0
        # The running pause and, once it ended, the catch-up after it. Not
        # stored: a start does not know how long the pause before it was.
        self._pause_since_ts: float | None = None
        self._pause_reason: FeedbackFreeze | None = None
        self.catch_up_until_ts: float | None = None
        self.catch_up_reason: FeedbackFreeze | None = None

    def catching_up(self, now_ts: float) -> bool:
        """Whether the rooms still catch up after a pause."""
        return self.catch_up_until_ts is not None and now_ts < self.catch_up_until_ts

    def track_freeze(self, frozen: FeedbackFreeze | None, now_ts: float) -> None:
        """Take why the feedback must not move now; runs pause and catch-up."""
        self.frozen = frozen
        if frozen in PAUSE_FREEZES:
            if self._pause_since_ts is None:
                self._pause_since_ts = now_ts
                self._pause_reason = frozen
            return
        if self._pause_since_ts is None:
            return
        until = now_ts + min(CATCH_UP_MAX_S, now_ts - self._pause_since_ts)
        if self.catch_up_until_ts is None or until > self.catch_up_until_ts:
            self.catch_up_until_ts = until
            self.catch_up_reason = self._pause_reason
        self._pause_since_ts = None
        self._pause_reason = None

    def supply_pause(self, now_ts: float) -> SupplyReason | None:
        """Why no room's supply can be rated now: no heat, or catching up."""
        if self._pause_since_ts is not None:
            return SupplyReason.NO_HEAT
        if self.catching_up(now_ts):
            return SupplyReason.CATCH_UP
        return None

    def update(
        self,
        ratings: Sequence[RoomRating],
        step_k: float,
        now_ts: float,
        *,
        limit: TargetLimit | None = None,
    ) -> None:
        """Take the lead rooms' ratings and step once if their vote holds.

        Not while frozen or catching up. At a limit of the target the step
        that would push further is left out: the target would not move.
        """
        self.ratings = list(ratings)
        self.vote = vote(self.ratings)
        if self.frozen is not None or self.catching_up(now_ts) or self.vote == 0:
            return
        if self.vote == self.locked_sign(now_ts):
            return
        if limit is (TargetLimit.UPPER if self.vote > 0 else TargetLimit.LOWER):
            return
        self._step(self.vote * step_k, now_ts)

    def locked_sign(self, now_ts: float) -> int:
        """The direction a step's lock still holds back: +1, -1 or 0.

        Up for STEP_LOCK_UP_S; down while a rated lead room's window still
        reaches back before the step (judged on the last ratings).
        """
        step_ts = self.last_step_ts
        if step_ts is None or self.last_step_sign == 0:
            return 0
        if self.last_step_sign > 0:
            return 1 if now_ts - step_ts < STEP_LOCK_UP_S else 0
        if now_ts - step_ts >= SUPPLY_LOOKBACK_S:
            return 0
        rated = [r for r in self.ratings if r.supply in RATED]
        if rated and all(
            r.metrics is not None
            and r.metrics.start_ts is not None
            and r.metrics.start_ts >= step_ts
            for r in rated
        ):
            return 0
        return -1

    def locked_until_ts(self, now_ts: float) -> float | None:
        """When the running lock ends; None without one or when that depends
        on the rooms' windows (down)."""
        if self.locked_sign(now_ts) != 1 or self.last_step_ts is None:
            return None
        return self.last_step_ts + STEP_LOCK_UP_S

    def _step(self, delta_k: float, now_ts: float) -> None:
        value = max(
            -FEEDBACK_LIMIT_K,
            min(FEEDBACK_LIMIT_K, round(self.feedback_k + delta_k, 3)),
        )
        if value == self.feedback_k:
            return
        self.feedback_k = value
        self.last_change_ts = now_ts
        self.last_step_sign = 1 if delta_k > 0 else -1
        self.last_step_ts = now_ts

    def reset(self, now_ts: float) -> None:
        """Back to no feedback, without a lock."""
        self.feedback_k = 0.0
        self.last_change_ts = now_ts
        self.last_step_sign = 0
        self.last_step_ts = None
        self._pause_since_ts = None
        self._pause_reason = None
        self.catch_up_until_ts = None
        self.catch_up_reason = None

    def export(self) -> dict[str, Any]:
        return {
            "feedback_k": self.feedback_k,
            "last_change_ts": self.last_change_ts,
            "last_step_sign": self.last_step_sign,
            "last_step_ts": self.last_step_ts,
        }

    def restore(self, data: dict[str, Any]) -> None:
        try:
            value = float(data.get("feedback_k", 0.0))
        except TypeError, ValueError:
            value = 0.0
        self.feedback_k = max(-FEEDBACK_LIMIT_K, min(FEEDBACK_LIMIT_K, value))
        last = data.get("last_change_ts")
        self.last_change_ts = float(last) if isinstance(last, int | float) else None
        sign = data.get("last_step_sign")
        self.last_step_sign = sign if sign in (-1, 0, 1) else 0
        step_ts = data.get("last_step_ts")
        self.last_step_ts = float(step_ts) if isinstance(step_ts, int | float) else None
