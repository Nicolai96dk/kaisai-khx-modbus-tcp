"""Price feed, thermal identification and conservative comfort rules."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.kaisai_khx.heat_curve import HeatCurveSettings, calculate_heat_curve
from custom_components.kaisai_khx.price import (
    HeatingCost,
    PriceSlot,
    ThermalModel,
    decide,
    parse_prices,
    upcoming,
)

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
SETTINGS = HeatCurveSettings(price_enabled=True)


def slots(*prices, minutes=60):
    return [
        PriceSlot(NOW + timedelta(minutes=i * minutes), NOW + timedelta(minutes=(i + 1) * minutes), price)
        for i, price in enumerate(prices)
    ]


def fitted_model():
    # 20 kWh/K heat capacity, 0.1 kW/K loss; independent temperature variation.
    blocks = [[delta, degrees, 20 * delta + 0.1 * degrees] for delta in (-0.1, 0.1, 0.2) for degrees in (40, 50)] * 4
    return ThermalModel(blocks=blocks, cop_heat=12, cop_power=4)


def decision(prices, *, room=21.0, model=None, settings=SETTINGS):
    return decide(prices=prices, now=NOW, room=room, outdoor=5, model=model or fitted_model(), settings=settings)


def test_published_prices_and_units():
    raw = {"raw_today": [{"hour": slot.start.isoformat(), "price": slot.price} for slot in slots(100, -50, 200)]}
    assert [slot.price for slot in parse_prices(raw, "øre/kWh")] == [1, -0.5, 2]
    assert parse_prices(raw, "EUR/kWh") == []
    assert parse_prices({"raw_today": [{"hour": NOW.replace(tzinfo=None), "price": 1}]}, "DKK/kWh") == []


def test_tomorrow_invalid_and_missing_quarter_hour():
    all_slots = slots(1, 2, 3, 4, minutes=15)
    rows = [{"hour": slot.start, "price": slot.price} for slot in all_slots]
    parsed = parse_prices({"raw_today": rows[:2], "raw_tomorrow": rows[2:], "tomorrow_valid": False}, "DKK/kWh")
    assert len(parsed) == 2
    parsed = parse_prices({"raw_today": [rows[0], rows[1], rows[3]]}, "DKK/kWh")
    assert [slot.price for slot in upcoming(parsed, NOW)] == [1, 2]
    assert parsed[-1].end == all_slots[-1].end


def test_dst_repeated_hour_is_distinct():
    local = ZoneInfo("Europe/Copenhagen")
    a = datetime(2026, 10, 25, 2, tzinfo=local, fold=0)
    b = datetime(2026, 10, 25, 2, tzinfo=local, fold=1)
    rows = [{"hour": a, "price": 1}, {"hour": b, "price": 2}]
    parsed = parse_prices({"raw_today": rows}, "DKK/kWh")
    assert len(parsed) == 2
    assert parsed[0].end == parsed[1].start


def test_fit_and_insufficient_evidence():
    assert fitted_model().fit() == pytest.approx((20, 0.1))
    assert ThermalModel().fit() is None
    assert ThermalModel(blocks=[[0, 40, 4]] * 48).fit() is None


def test_thermal_observation_does_not_bridge_invalid_data():
    model = ThermalModel()
    model.observe(NOW, 21, 5, 2, 0.5, 60)
    model.observe(NOW + timedelta(seconds=30), 21, 5, 2, 0.5, 60)
    assert model.elapsed > 0
    model.observe(NOW + timedelta(seconds=60), None, 5, 2, 0.5, 60)
    assert model.elapsed == 0
    assert model.previous is None
    assert not model.blocks


def test_decision_preheat_reduce_and_bounds():
    boost = decision(slots(0.5, 0.5, 2, 2))
    assert boost.status == "preheating"
    assert boost.offset == 2
    assert boost.saving_per_kwh > 0
    reduction = decision(slots(2, 2, 0.5, 0.5), room=21.2)
    assert reduction.status == "reducing"
    assert reduction.offset == -2
    assert decision(slots(2, 2, 0.5, 0.5), room=20.72).offset == 0
    assert decision(slots(0.5, 0.5, 2, 2), room=21.25).offset == 0
    bounded = calculate_heat_curve(SETTINGS, -30, indoor_correction=boost.offset, step=0.5)
    assert bounded.target == SETTINGS.high_limit


def test_fallbacks_and_no_forecasted_prices():
    assert decision(slots(1)).status == "prices_unavailable"
    assert decision(slots(1, 1, 2, 2), settings=replace(SETTINGS, price_enabled=False)).status == "disabled"
    assert decision(slots(1, 1, 2, 2), model=ThermalModel()).status == "learning"
    assert decision(slots(1, 1, 2, 2), room=None).status == "temperature_unavailable"
    assert decision(slots(1, 1, 1.01, 1.01)).offset == 0
    assert decision(slots(1, 1, 2, 2), settings=replace(SETTINGS, indoor_target=22)).status == "invalid_comfort_band"
    assert decision(slots(1, 1, 2, 2), settings=replace(SETTINGS, price_max_boost=0)).offset == 0


def test_cost_across_price_intervals_and_no_gap_invention():
    cost = HeatingCost()
    first, second = slots(1, 3)
    a = NOW + timedelta(minutes=59)
    b = NOW + timedelta(minutes=61)
    cost.observe(a, a, 2, first, 180)
    cost.observe(b, b, 2, second, 180)
    assert cost.today == pytest.approx(2 / 60 * 4)
    assert cost.today_hours == pytest.approx(2 / 60)
    late = b + timedelta(minutes=5)
    cost.observe(late, late, 2, second, 180)
    assert cost.today == pytest.approx(2 / 60 * 4)


def test_cost_across_local_midnight():
    local = ZoneInfo("Europe/Copenhagen")
    midnight = datetime(2027, 1, 1, tzinfo=local).astimezone(UTC)
    a, b = midnight - timedelta(minutes=1), midnight + timedelta(minutes=1)
    cost = HeatingCost(day="2026-12-31", month="2026-12", today=10, monthly=100)
    first = PriceSlot(midnight - timedelta(hours=1), midnight, 1)
    second = PriceSlot(midnight, midnight + timedelta(hours=1), 3)
    cost.observe(a, a.astimezone(local), 2, first, 180)
    cost.observe(b, b.astimezone(local), 2, second, 180)
    assert cost.today == pytest.approx(0.1)
    assert cost.monthly == pytest.approx(0.1)


def test_price_settings_persist_and_validate():
    settings = SETTINGS.with_value("price_room_min", 20.5)
    assert HeatCurveSettings.from_dict(settings.as_dict()) == settings
    assert settings.with_value("price_enabled", False).price_enabled is False
    with pytest.raises(ValueError):
        settings.with_value("price_room_min", 23)
    with pytest.raises(ValueError):
        settings.with_value("price_max_boost", 10)


def test_timing_savings_are_even_use_reference_not_claimed_energy_savings():
    cost = HeatingCost(
        today=5,
        monthly=5,
        today_hours=2,
        month_hours=2,
        today_energy=4,
        month_energy=4,
        today_price_hours=4,
        month_price_hours=4,
    )
    # 4 kWh evenly across prices 1 and 3 would cost DKK 8.
    assert cost.timing_saving_today == 3
    assert cost.timing_saving_month == 3
    assert HeatingCost().timing_saving_today is None


def test_periodic_clean_adaptive_observation_window():
    from custom_components.kaisai_khx.price import adaptive_observation_window

    assert adaptive_observation_window(NOW, NOW)
    assert adaptive_observation_window(NOW + timedelta(hours=71), NOW)
    assert not adaptive_observation_window(NOW + timedelta(hours=72), NOW)
    assert adaptive_observation_window(NOW + timedelta(days=14), NOW)


def test_long_price_periods_reject_isolated_cheap_or_expensive_quarter():
    assert decision(slots(0, *([2] * 15), minutes=15)).offset == 0
    assert decision(slots(8, *([2] * 15), minutes=15)).offset == 0
    assert decision(slots(*([0.5] * 8), *([2] * 8), minutes=15)).offset > 0


def test_measured_cop_at_higher_flow_can_make_boost_uneconomical():
    from custom_components.kaisai_khx.operation import CopMap

    prices = slots(0.9, 0.9, 1.2, 1.2)
    assert decision(prices).offset > 0
    cop_map = CopMap(
        buckets={
            CopMap.key(5, 30): [12, 4, 4],
            CopMap.key(5, 32): [7.2, 4, 4],
        }
    )
    result = decide(
        prices=prices,
        now=NOW,
        room=21,
        outdoor=5,
        model=fitted_model(),
        settings=SETTINGS,
        base_flow=30,
        cop_map=cop_map,
    )
    assert result.offset == 0
