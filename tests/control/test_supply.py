import pytest
from heating_controller.const import RoomSupply, SupplyReason
from heating_controller.control.supply import (
    AT_LIMIT_PCT,
    OVER_PCT,
    SUPPLY_BUCKET_S,
    SUPPLY_LOOKBACK_S,
    SUPPLY_WINDOW_S,
    RoomRating,
    SupplyMetrics,
    SupplyWindow,
    TrvOpening,
    rate_room,
    room_opening_pct,
    vote,
)

T0 = 1_800_000_000.0  # a multiple of the bucket length
TARGET = 21.0


def _fill(window, start, seconds, opening, room, target=TARGET, tick=60):
    """Tick once a minute; opening and room may be functions of the time."""
    ts = start
    while ts < start + seconds:
        o = opening(ts) if callable(opening) else opening
        r = room(ts) if callable(room) else room
        window.add(ts, o, None if r is None else target - r, r)
        ts += tick
    return ts


def _rate(window, now, **kwargs):
    return rate_room("A", window.metrics(now), **kwargs).supply


def _metrics(deficit, opening, saturated=0.0, trend=0.0, coverage=1.0):
    return SupplyMetrics(coverage, deficit, opening, saturated, trend)


# Room opening


def test_room_opening_weighs_by_radiator():
    # Window radiator at 99 %, a larger towel radiator at 7 %: reserve left.
    opening = room_opening_pct([TrvOpening(99, 500), TrvOpening(7, 700)])
    assert opening == pytest.approx((99 * 500 + 7 * 700) / 1200)
    assert opening < 50


def test_room_opening_unknown_trv_is_unknown():
    assert room_opening_pct([TrvOpening(50, 500), TrvOpening(None, 500)]) is None
    assert room_opening_pct([]) is None


def test_room_opening_without_weights_counts_alike():
    assert room_opening_pct([TrvOpening(100, 0), TrvOpening(0, 800)]) == 50


# Window


def test_window_means_and_coverage():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 60, 20.8)
    m = window.metrics(now)
    assert m.coverage == pytest.approx(1.0, abs=0.01)
    assert m.opening_pct == pytest.approx(60)
    assert m.deficit_c == pytest.approx(0.2)
    assert m.saturated_share == 0
    assert m.trend_c_per_h == pytest.approx(0, abs=1e-9)


def test_window_drops_old_buckets():
    window = SupplyWindow()
    now = _fill(
        window,
        T0,
        2 * SUPPLY_WINDOW_S,
        lambda t: 100 if t < T0 + SUPPLY_WINDOW_S else 20,
        21,
    )
    assert window.metrics(now).opening_pct == pytest.approx(20)


def test_invalid_ticks_lower_coverage():
    window = SupplyWindow()
    now = _fill(
        window, T0, SUPPLY_WINDOW_S, lambda t: None if t < T0 + 2 * 3600 else 40, 21
    )
    assert window.metrics(now).coverage == pytest.approx(0.6, abs=0.01)
    assert _rate(window, now) is RoomSupply.NOT_RATED


def test_window_reaches_back_over_pauses():
    window = SupplyWindow()
    # 3 h at 30 %, a 2 h pause, 2 h at 90 %: the window takes all 5 h valid.
    now = _fill(
        window,
        T0,
        7 * 3600,
        lambda t: 30 if t < T0 + 3 * 3600 else None if t < T0 + 5 * 3600 else 90,
        21,
    )
    m = window.metrics(now)
    assert m.coverage == pytest.approx(1.0, abs=0.01)
    assert m.opening_pct == pytest.approx((3 * 30 + 2 * 90) / 5, abs=0.5)
    assert m.start_ts == T0
    assert _rate(window, now) is not RoomSupply.NOT_RATED


def test_window_takes_only_the_newest_valid_time():
    window = SupplyWindow()
    now = _fill(window, T0, 7 * 3600, lambda t: 100 if t < T0 + 2 * 3600 else 20, 21)
    m = window.metrics(now)
    assert m.opening_pct == pytest.approx(20)
    assert m.start_ts == pytest.approx(now - SUPPLY_WINDOW_S, abs=SUPPLY_BUCKET_S)


def test_window_reaches_back_at_most_lookback():
    window = SupplyWindow()
    now = _fill(window, T0, 9 * 3600, lambda t: 50 if t < T0 + 2 * 3600 else None, 21)
    m = window.metrics(now)
    assert m.coverage == pytest.approx(0.2, abs=0.02)
    assert m.start_ts >= now - SUPPLY_LOOKBACK_S


def test_trend_follows_room():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 100, lambda t: 20 + 0.3 * (t - T0) / 3600)
    assert window.metrics(now).trend_c_per_h == pytest.approx(0.3, abs=0.01)


def test_trend_only_after_step():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 100, 20)
    assert window.metrics(now, trend_since_ts=now - 1800).trend_c_per_h is None


def test_export_restore_keeps_window_and_drops_old():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 70, 20.9)
    data = window.export()
    restored = SupplyWindow()
    restored.restore(data, now + 600)
    assert restored.metrics(now + 600).opening_pct == pytest.approx(70)
    assert restored.metrics(now + 600).coverage == pytest.approx(
        window.metrics(now).coverage
    )
    later = SupplyWindow()
    later.restore(data, now + SUPPLY_LOOKBACK_S + SUPPLY_BUCKET_S)
    assert later.metrics(now + SUPPLY_LOOKBACK_S + SUPPLY_BUCKET_S).coverage == 0


def test_restore_drops_future_and_garbage():
    window = SupplyWindow()
    window.restore(
        {"buckets": [[T0 + 3600, 300, 300 * 50, 0, 300 * 21, 0], "x", [1, 2]]},
        T0,
    )
    assert window.metrics(T0).coverage == 0
    window.restore(None, T0)
    assert window.metrics(T0).coverage == 0


def test_restart_gap_is_not_bridged():
    window = SupplyWindow()
    now = _fill(window, T0, 3600, 50, 21)
    window.add(now + 7200, 50, 0, 21)
    # The tick after the gap stands for at most five minutes.
    assert window.metrics(now + 7200).coverage == pytest.approx(
        (3600 + 300 - 60) / SUPPLY_WINDOW_S, abs=0.01
    )


# Rating


def test_limit_cycle_is_not_undersupplied():
    # Bedroom: valve swings 1 -> 98 -> 1 over 4.5 h, room 20.4 .. 22.2.
    period = 4.5 * 3600

    def phase(t):
        return ((t - T0) % period) / period

    window = SupplyWindow()
    now = _fill(
        window,
        T0,
        SUPPLY_WINDOW_S,
        lambda t: 98 if phase(t) < 0.35 else 1,
        lambda t: 20.4 + 1.8 * min(phase(t), 1 - phase(t)) * 2,
    )
    assert _rate(window, now) is not RoomSupply.UNDERSUPPLIED


def test_saturated_short_and_flat_is_undersupplied():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 100, 20.6)
    assert _rate(window, now) is RoomSupply.UNDERSUPPLIED


def test_saturated_short_but_rising_is_at_limit():
    window = SupplyWindow()
    now = _fill(
        window, T0, SUPPLY_WINDOW_S, 100, lambda t: 20.0 + 0.15 * (t - T0) / 3600
    )
    assert _rate(window, now) is RoomSupply.AT_LIMIT


def test_throttled_radiator_at_target_is_at_limit():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 99, 21.0)
    assert _rate(window, now) is RoomSupply.AT_LIMIT


def test_open_valves_above_target_are_supplied():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 99, 21.2)
    assert _rate(window, now) is RoomSupply.SUPPLIED


def test_open_valves_far_above_target_are_gains():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 99, 21.7)
    assert _rate(window, now) is RoomSupply.GAINS


def test_open_valves_just_below_target_are_at_limit():
    assert rate_room("A", _metrics(0.05, 95)).supply is RoomSupply.AT_LIMIT
    assert rate_room("A", _metrics(-0.05, 95)).supply is RoomSupply.SUPPLIED


def test_low_valves_at_target_are_oversupplied():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 30, 21.1)
    assert _rate(window, now) is RoomSupply.OVERSUPPLIED


def test_gains_do_not_count_as_oversupplied():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 5, 21.8)
    assert _rate(window, now) is RoomSupply.GAINS


def test_middle_is_supplied():
    window = SupplyWindow()
    now = _fill(window, T0, SUPPLY_WINDOW_S, 70, 21.0)
    assert _rate(window, now) is RoomSupply.SUPPLIED


def test_excluded_and_radiator_not_heating():
    m = _metrics(0.5, 100, 1.0)
    assert (
        rate_room("A", m, excluded=SupplyReason.WINDOW_OPEN).supply
        is RoomSupply.NOT_RATED
    )
    assert (
        rate_room("A", m, excluded=SupplyReason.WINDOW_OPEN).reason
        is SupplyReason.WINDOW_OPEN
    )
    assert (
        rate_room("A", m, radiator_not_heating=True).supply
        is RoomSupply.RADIATOR_NOT_HEATING
    )


def test_unknown_trend_is_not_undersupplied():
    m = SupplyMetrics(1.0, 0.5, 100, 1.0, None)
    assert rate_room("A", m).supply is RoomSupply.AT_LIMIT


# Vote


def _r(supply, deficit=0.3):
    return RoomRating("A", supply, _metrics(deficit, 50))


UN, LIM, SUP, OVR, GN = (
    RoomSupply.UNDERSUPPLIED,
    RoomSupply.AT_LIMIT,
    RoomSupply.SUPPLIED,
    RoomSupply.OVERSUPPLIED,
    RoomSupply.GAINS,
)


@pytest.mark.parametrize(
    ("ratings", "expected"),
    [
        ([_r(UN), _r(SUP)], 0),
        ([_r(UN), _r(UN), _r(OVR)], 1),
        ([_r(UN, 0.5), _r(SUP)], 1),
        ([_r(OVR), _r(OVR), _r(SUP), _r(SUP)], -1),
        ([_r(OVR), _r(SUP), _r(SUP)], 0),
        ([_r(OVR), _r(OVR), _r(LIM)], 0),
        ([_r(OVR), _r(GN), _r(GN)], -1),
        ([_r(OVR), _r(RoomSupply.NOT_RATED), _r(RoomSupply.RADIATOR_NOT_HEATING)], -1),
        ([_r(RoomSupply.RADIATOR_NOT_HEATING, 1.0), _r(SUP)], 0),
        ([], 0),
    ],
)
def test_vote(ratings, expected):
    assert vote(ratings) == expected


def test_at_limit_threshold_is_above_over():
    assert OVER_PCT < AT_LIMIT_PCT
