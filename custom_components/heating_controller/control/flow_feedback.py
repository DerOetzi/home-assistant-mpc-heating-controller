"""Flow feedback: the flow lead rooms vote on the flow from their supply.

The feedforward (hold flow from the learned room model) says what the rooms
should need; how they are supplied over the last hours says whether the
flow serves them (see supply.py). The flow lead rooms vote: up when two are
undersupplied or one is clearly short, down when none is short or at its
limit and at least half have valves low at their target. Each vote that
holds moves feedback_k by one step, within +-FEEDBACK_LIMIT_K. The rooms
answer a step only over hours: for a lock after a step its own direction
rests, the other stays open. feedback_k stays where it is as long as the
rooms are supplied; there is no drift back to zero.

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
from .supply import RoomRating, vote

FEEDBACK_LIMIT_K = 3.0
# After a step its own direction rests this long, the other stays open.
STEP_LOCK_UP_S = 2 * 3600
STEP_LOCK_DOWN_S = 3 * 3600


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

    def lock_s(self, sign: int) -> float:
        """How long a step in this direction locks its own direction."""
        return float(STEP_LOCK_UP_S if sign > 0 else STEP_LOCK_DOWN_S)

    def locked_sign(self, now_ts: float) -> int:
        """The direction a step's lock still holds back: +1, -1 or 0."""
        if (
            self.last_step_ts is None
            or self.last_step_sign == 0
            or now_ts - self.last_step_ts >= self.lock_s(self.last_step_sign)
        ):
            return 0
        return self.last_step_sign

    def locked_until_ts(self, now_ts: float) -> float | None:
        """When the running lock ends; None without one."""
        if self.locked_sign(now_ts) == 0 or self.last_step_ts is None:
            return None
        return self.last_step_ts + self.lock_s(self.last_step_sign)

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
