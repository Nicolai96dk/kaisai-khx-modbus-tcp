"""Compressor observation, condition-specific COP and price adjustment pacing."""

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.kaisai_khx.heat_curve import HeatCurveSettings
from custom_components.kaisai_khx.operation import CompressorMonitor, CopMap, PriceRamp
from custom_components.kaisai_khx.price import PriceDecision

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
SETTINGS = HeatCurveSettings(price_enabled=True)


def test_compressor_observes_only_verified_complete_runs():
    monitor = CompressorMonitor()
    monitor.observe(NOW, "2026-12-23", True, 60)
    monitor.observe(NOW + timedelta(seconds=30), "2026-12-23", False, 60)
    assert monitor.starts == monitor.complete_runs == 0
    monitor.observe(NOW + timedelta(minutes=1), "2026-12-23", True, 60)
    for i in range(2, 31):
        monitor.observe(NOW + timedelta(minutes=i), "2026-12-23", True, 60)
    assert monitor.run_minutes == 29
    monitor.observe(NOW + timedelta(minutes=31), "2026-12-23", False, 60)
    assert monitor.starts == monitor.complete_runs == 1
    assert monitor.average_run_minutes == 30
    restored = CompressorMonitor(**monitor.as_dict())
    assert restored.average_run_minutes == 30
    restored.observe(NOW + timedelta(days=1), "2026-12-24", True, 60)
    assert restored.starts == 1
    assert restored.starts_today == 0
    assert restored.run_minutes == 0


def test_compressor_does_not_invent_transitions_across_gaps():
    monitor = CompressorMonitor()
    monitor.observe(NOW, "2026-12-23", False, 60)
    monitor.observe(NOW + timedelta(minutes=1), "2026-12-23", True, 60)
    monitor.observe(NOW + timedelta(minutes=5), "2026-12-23", False, 60)
    assert monitor.starts == 1
    assert monitor.complete_runs == 0
    monitor.pause()
    monitor.observe(NOW + timedelta(minutes=6), "2026-12-23", True, 60)
    assert monitor.starts == 1


def test_verified_short_run_triggers_recovery_guard():
    monitor = CompressorMonitor()
    monitor.observe(NOW, "2026-12-23", False, 60)
    monitor.observe(NOW + timedelta(minutes=1), "2026-12-23", True, 60)
    monitor.observe(NOW + timedelta(minutes=2), "2026-12-23", False, 60)
    assert monitor.recent_short_run(NOW + timedelta(minutes=3), 20, 60)
    assert not monitor.recent_short_run(NOW + timedelta(minutes=62), 20, 60)


def test_cop_map_uses_measured_energy_after_settling_and_requires_evidence():
    model = CopMap()
    for i in range(151):
        model.observe(NOW + timedelta(minutes=i), 5, 30, 3, 1, True, 60)
    assert model.estimate(5, 30) == pytest.approx(3)
    assert model.estimate(5, 32) is None
    assert model.estimate(0, 30) is None
    assert model.ready_buckets == 1
    assert CopMap(buckets=model.buckets).estimate(5, 30) == pytest.approx(3)
    # A non-heating interval cannot be integrated into a COP bucket.
    old_hours = sum(row[2] for row in model.buckets.values())
    model.observe(NOW + timedelta(minutes=151), 5, 30, None, None, None, 60)
    model.observe(NOW + timedelta(minutes=152), 5, 30, 3, 1, True, 60)
    assert sum(row[2] for row in model.buckets.values()) == old_hours


def apply(ramp, decision, minute, *, running=True, run_minutes=30, **kwargs):
    return ramp.apply(
        decision,
        NOW + timedelta(minutes=minute),
        SETTINGS,
        running=running,
        run_minutes=run_minutes,
        target_step=0.5,
        **kwargs,
    )


def test_ramp_waits_for_stable_compressor_and_limits_steps():
    ramp = PriceRamp()
    boost = PriceDecision("preheating", 2)
    assert apply(ramp, boost, 0, running=False).status == "compressor_idle"
    assert apply(ramp, boost, 1, run_minutes=5).offset == 0
    assert apply(ramp, boost, 20).offset == 0.5
    assert apply(ramp, boost, 49).offset == 0.5
    assert apply(ramp, boost, 50).offset == 1
    assert apply(ramp, boost, 80).offset == 1.5
    assert apply(ramp, boost, 110).offset == 2


def test_ramp_reverses_via_zero_and_comfort_bypasses_hold():
    ramp = PriceRamp()
    boost, reduce = PriceDecision("preheating", 2), PriceDecision("reducing", -2)
    assert apply(ramp, boost, 0).offset == 0.5
    assert apply(ramp, reduce, 10).offset == 0.5
    assert apply(ramp, reduce, 30).offset == 0
    assert apply(ramp, reduce, 59).offset == 0
    assert apply(ramp, reduce, 60).offset == -0.5
    assert apply(ramp, PriceDecision("comfort_priority"), 61).offset == 0
    assert apply(ramp, boost, 62, recent_short_run=True).status == "compressor_short_run"


def test_reduction_is_released_without_safe_price_opportunity():
    ramp = PriceRamp()
    assert apply(ramp, PriceDecision("reducing", -2), 0).offset == -0.5
    assert apply(ramp, PriceDecision("normal"), 1).offset == 0
    assert apply(ramp, PriceDecision("preheating", 2), 31).offset == 0
    assert apply(ramp, PriceDecision("preheating", 2), 60).offset == 0.5


def test_unsafe_held_boost_is_not_retained_at_upper_comfort_margin():
    ramp = PriceRamp()
    assert apply(ramp, PriceDecision("preheating", 2), 0, room=21).offset == 0.5
    assert apply(ramp, PriceDecision("reducing", -2), 1, room=21.25).offset <= 0
