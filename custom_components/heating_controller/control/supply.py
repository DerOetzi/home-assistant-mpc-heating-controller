"""Room supply: how the flow supplies a room, judged from what the room does.

A TRV's opening is the output of its own controller, not a measurement of
supply: it swings with the TRV's limit cycle, a second TRV can leave the
first to carry the room alone, a throttled valve or air keeps it wide open.
So a room is judged over a window of SUPPLY_WINDOW_S of valid time, longer
than a TRV cycle, by its result: how far it is short of its target on
average, whether its valves stood saturated for most of the window, and
whether it still rises. The opening of a room is the mean of its TRVs weighted by their
radiators' design output: a large radiator with reserve counts for more
than a small one at its limit.

- Undersupplied: on average clearly short, valves saturated most of the
  time, and the room does not rise: the flow is too low.
- At its limit: valves open high on average and the room not undersupplied:
  the flow holds it, there is no reserve for a lower one.
- Oversupplied: valves low on average, the room at its target: the flow can
  drop.
- Gains: well above its target (sun, people, cooking): says nothing about
  the flow.
- Supplied: anything else.

A radiator the radiator check finds not heating, a room that is excluded
right now (window, frost protection, boost) and a window with too little
valid time are not rated. Rated lead rooms vote on the flow: up when two are
undersupplied or one is clearly short, down when none is short or at its
limit and at least half are oversupplied.

The window is kept in buckets of SUPPLY_BUCKET_S and can be stored: a restart
leaves a gap, not an empty window. Time that does not count (a pause of the
room heating, the catch-up after it, a restart) stretches the window back,
at most SUPPLY_LOOKBACK_S, so pauses do not leave it short of data.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ..const import RoomSupply, SupplyReason

# The window: this much valid time, the newest first, reaching back at most
# SUPPLY_LOOKBACK_S.
SUPPLY_WINDOW_S = 5 * 3600
SUPPLY_LOOKBACK_S = 8 * 3600
SUPPLY_BUCKET_S = 300
# A tick stands for the time since the one before it, at most this long: a
# longer gap (restart, stalled loop) is time nobody saw.
SUPPLY_MAX_TICK_S = 300.0
# Without this share of the window valid the room is not rated.
SUPPLY_MIN_COVERAGE = 2 / 3
# The trend of the room: a line through the last TREND_S, rated only with
# this share of it valid.
TREND_S = 90 * 60
TREND_MIN_COVERAGE = 2 / 3
# A room rising at least this fast catches up on its own; slower is the room
# sensors' step per hour or noise.
RISING_C_PER_H = 0.1
# Undersupplied: this far short on average, with the room opening at or above
# SATURATED_PCT for at least this share of the valid time.
UNDER_DEFICIT_C = 0.2
SATURATED_PCT = 90.0
UNDER_SATURATED_SHARE = 0.7
# The room opening on average: at or above AT_LIMIT_PCT the room has no
# reserve, at or below OVER_PCT the flow can drop.
AT_LIMIT_PCT = 85.0
OVER_PCT = 50.0
# At its limit only while not above the target on average: a room above it
# with open valves is supplied and does not hold the flow up.
AT_LIMIT_MIN_DEFICIT_C = 0.0
# Oversupplied only while not short on average by more than this.
OVER_MAX_DEFICIT_C = 0.1
# Further above the target on average than this: gains, not the flow.
GAINS_C = 0.5
# One undersupplied lead room this far short on average raises the flow on
# its own; else it takes UP_MIN_ROOMS.
UP_ALONE_DEFICIT_C = 0.5
UP_MIN_ROOMS = 2


# The states that take part in the vote.
RATED = frozenset(
    {
        RoomSupply.UNDERSUPPLIED,
        RoomSupply.AT_LIMIT,
        RoomSupply.SUPPLIED,
        RoomSupply.OVERSUPPLIED,
    }
)


@dataclass(frozen=True)
class TrvOpening:
    """One TRV's opening and the weight of its radiator."""

    demand_pct: float | None
    weight_w: float


def room_opening_pct(trvs: Sequence[TrvOpening]) -> float | None:
    """The room's opening: its TRVs' mean weighted by their radiators.

    None if one TRV's opening is unknown. Without a usable weight on every
    TRV they count alike.
    """
    if not trvs or any(trv.demand_pct is None for trv in trvs):
        return None
    weights = (
        [trv.weight_w for trv in trvs]
        if all(trv.weight_w > 0 for trv in trvs)
        else [1.0] * len(trvs)
    )
    total = sum(
        weight * float(trv.demand_pct or 0.0)
        for weight, trv in zip(weights, trvs, strict=True)
    )
    return total / sum(weights)


@dataclass
class _Bucket:
    """Time sums of one bucket; means are sums over valid_s."""

    start_ts: float
    valid_s: float = 0.0
    opening_s: float = 0.0
    deficit_s: float = 0.0
    room_s: float = 0.0
    saturated_s: float = 0.0

    def export(self) -> list[float]:
        return [
            self.start_ts,
            round(self.valid_s, 1),
            round(self.opening_s, 1),
            round(self.deficit_s, 2),
            round(self.room_s, 2),
            round(self.saturated_s, 1),
        ]


@dataclass(frozen=True)
class SupplyMetrics:
    """What the window says about the room."""

    coverage: float
    deficit_c: float | None
    opening_pct: float | None
    saturated_share: float | None
    # K per hour; None without enough valid time for a line.
    trend_c_per_h: float | None
    # Start of the oldest bucket the window takes; None without valid time.
    start_ts: float | None = None


class SupplyWindow:
    """A room's ticks over the last SUPPLY_LOOKBACK_S, in buckets."""

    def __init__(self) -> None:
        self._buckets: dict[float, _Bucket] = {}
        self._last_ts: float | None = None

    def add(
        self,
        now_ts: float,
        opening_pct: float | None,
        deficit_c: float | None,
        room_c: float | None,
    ) -> None:
        """Count one tick; one without opening, deficit or room is not valid.

        The tick stands for the time since the one before, at most
        SUPPLY_MAX_TICK_S.
        """
        dt = (
            0.0
            if self._last_ts is None
            else max(0.0, min(SUPPLY_MAX_TICK_S, now_ts - self._last_ts))
        )
        self._last_ts = now_ts
        self._prune(now_ts)
        if dt == 0.0 or opening_pct is None or deficit_c is None or room_c is None:
            return
        start = now_ts - now_ts % SUPPLY_BUCKET_S
        bucket = self._buckets.setdefault(start, _Bucket(start))
        bucket.valid_s += dt
        bucket.opening_s += opening_pct * dt
        bucket.deficit_s += deficit_c * dt
        bucket.room_s += room_c * dt
        if opening_pct >= SATURATED_PCT:
            bucket.saturated_s += dt

    def _prune(self, now_ts: float) -> None:
        oldest = now_ts - SUPPLY_LOOKBACK_S
        for start in [s for s in self._buckets if s + SUPPLY_BUCKET_S <= oldest]:
            del self._buckets[start]

    def metrics(
        self, now_ts: float, trend_since_ts: float | None = None
    ) -> SupplyMetrics:
        """The window's means and the room's trend.

        The window takes the newest buckets until SUPPLY_WINDOW_S of valid
        time are in. The trend only uses buckets that start at or after
        trend_since_ts: after a step of the flow the room answers the new
        flow.
        """
        self._prune(now_ts)
        seen = sorted(
            (b for b in self._buckets.values() if b.start_ts <= now_ts and b.valid_s),
            key=_start,
            reverse=True,
        )
        buckets: list[_Bucket] = []
        valid_s = 0.0
        for bucket in seen:
            if valid_s >= SUPPLY_WINDOW_S:
                break
            buckets.append(bucket)
            valid_s += bucket.valid_s
        coverage = min(1.0, valid_s / SUPPLY_WINDOW_S)
        if not valid_s:
            return SupplyMetrics(coverage, None, None, None, None)
        trend_from = now_ts - TREND_S
        if trend_since_ts is not None:
            trend_from = max(trend_from, trend_since_ts)
        return SupplyMetrics(
            coverage=coverage,
            deficit_c=sum(b.deficit_s for b in buckets) / valid_s,
            opening_pct=sum(b.opening_s for b in buckets) / valid_s,
            saturated_share=sum(b.saturated_s for b in buckets) / valid_s,
            trend_c_per_h=_trend_c_per_h(
                sorted((b for b in buckets if b.start_ts >= trend_from), key=_start)
            ),
            start_ts=buckets[-1].start_ts,
        )

    def export(self) -> dict[str, Any]:
        return {
            "buckets": [b.export() for b in sorted(self._buckets.values(), key=_start)]
        }

    def restore(self, data: Any, now_ts: float) -> None:
        """Take stored buckets; old ones and ones from the future are dropped."""
        self._buckets.clear()
        self._last_ts = None
        rows = data.get("buckets") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return
        for row in rows:
            bucket = _bucket_from(row)
            if bucket is not None and bucket.start_ts <= now_ts:
                self._buckets[bucket.start_ts] = bucket
        self._prune(now_ts)


def _start(bucket: _Bucket) -> float:
    return bucket.start_ts


def _bucket_from(row: Any) -> _Bucket | None:
    if not isinstance(row, list) or len(row) != 6:
        return None
    if not all(isinstance(v, int | float) for v in row):
        return None
    bucket = _Bucket(*(float(v) for v in row))
    if bucket.valid_s <= 0 or bucket.valid_s > SUPPLY_BUCKET_S + SUPPLY_MAX_TICK_S:
        return None
    return bucket


def _trend_c_per_h(buckets: Sequence[_Bucket]) -> float | None:
    """Least-squares slope of the room over the buckets' mid times."""
    points = [
        (b.start_ts + SUPPLY_BUCKET_S / 2, b.room_s / b.valid_s)
        for b in buckets
        if b.valid_s
    ]
    if sum(b.valid_s for b in buckets) < TREND_MIN_COVERAGE * TREND_S:
        return None
    n = len(points)
    if n < 2:
        return None
    mean_t = sum(t for t, _ in points) / n
    mean_c = sum(c for _, c in points) / n
    var = sum((t - mean_t) ** 2 for t, _ in points)
    if var == 0:
        return None
    cov = sum((t - mean_t) * (c - mean_c) for t, c in points)
    return cov / var * 3600


@dataclass(frozen=True)
class RoomRating:
    """One room's supply and why."""

    room: str
    supply: RoomSupply
    metrics: SupplyMetrics | None
    # What keeps the room out (window, boost, too little data …); None if rated.
    reason: SupplyReason | None = None


def rate_room(
    room: str,
    metrics: SupplyMetrics,
    *,
    excluded: SupplyReason | None = None,
    radiator_not_heating: bool = False,
) -> RoomRating:
    """The room's supply from its window."""
    if excluded is not None:
        return RoomRating(room, RoomSupply.NOT_RATED, metrics, excluded)
    if radiator_not_heating:
        return RoomRating(room, RoomSupply.RADIATOR_NOT_HEATING, metrics)
    if (
        metrics.coverage < SUPPLY_MIN_COVERAGE
        or metrics.deficit_c is None
        or metrics.opening_pct is None
        or metrics.saturated_share is None
    ):
        return RoomRating(
            room, RoomSupply.NOT_RATED, metrics, SupplyReason.INSUFFICIENT_DATA
        )
    if (
        metrics.deficit_c >= UNDER_DEFICIT_C
        and metrics.saturated_share >= UNDER_SATURATED_SHARE
        and metrics.trend_c_per_h is not None
        and metrics.trend_c_per_h < RISING_C_PER_H
    ):
        return RoomRating(room, RoomSupply.UNDERSUPPLIED, metrics)
    if (
        metrics.opening_pct >= AT_LIMIT_PCT
        and metrics.deficit_c >= AT_LIMIT_MIN_DEFICIT_C
    ):
        return RoomRating(room, RoomSupply.AT_LIMIT, metrics)
    if metrics.deficit_c < -GAINS_C:
        return RoomRating(room, RoomSupply.GAINS, metrics)
    if metrics.opening_pct <= OVER_PCT and metrics.deficit_c <= OVER_MAX_DEFICIT_C:
        return RoomRating(room, RoomSupply.OVERSUPPLIED, metrics)
    return RoomRating(room, RoomSupply.SUPPLIED, metrics)


def vote(ratings: Iterable[RoomRating]) -> int:
    """The lead rooms' vote on the flow: +1 up, -1 down, 0 hold."""
    rated = [r for r in ratings if r.supply in RATED]
    under = [r for r in rated if r.supply is RoomSupply.UNDERSUPPLIED]
    if len(under) >= UP_MIN_ROOMS or any(
        r.metrics is not None
        and r.metrics.deficit_c is not None
        and r.metrics.deficit_c >= UP_ALONE_DEFICIT_C
        for r in under
    ):
        return 1
    if under or any(r.supply is RoomSupply.AT_LIMIT for r in rated):
        return 0
    over = sum(r.supply is RoomSupply.OVERSUPPLIED for r in rated)
    if over and 2 * over >= len(rated):
        return -1
    return 0
