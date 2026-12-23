"""Tests for bounded shared-parameter tuning."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from custom_components.kaisai_khx.adaptive import AdaptiveLearningModel
from custom_components.kaisai_khx.heat_curve import HeatCurveMode, HeatCurveSettings

START = datetime(2026, 1, 1, tzinfo=UTC)
SETTINGS = HeatCurveSettings(mode=HeatCurveMode.ADAPTIVE, prediction_horizon=4)


def observe(model, settings=SETTINGS, *, hours=48, room=20, ambient=2, water=28):
    result = None
    for i in range(hours * 4 + 1):
        result = model.observe(
            now=START + timedelta(minutes=i * 15),
            effective_ambient=ambient(i) if callable(ambient) else ambient,
            indoor_temperature=room(i) if callable(room) else room,
            water_target=water,
            settings=settings,
        )
        if result is not None:
            break
    return result


def test_waits_for_sufficient_observations():
    model = AdaptiveLearningModel()
    assert observe(model, hours=47) is None
    assert not model.ready


def test_adjusts_shared_starting_point_and_preserves_user_limits():
    model = AdaptiveLearningModel()
    result = observe(model)
    assert result == replace(SETTINGS, starting_point=30.5)
    assert result.low_limit == SETTINGS.low_limit
    assert result.high_limit == SETTINGS.high_limit
    model.accept(SETTINGS, result, START + timedelta(hours=48))
    assert not model.samples
    assert model.learning_updates == 1
    assert model.last_adjustment == {"parameter": "starting_point", "old": 30, "new": 30.5}
    assert replace(result, mode=HeatCurveMode.PREDICTIVE).starting_point == 30.5


def test_warm_room_reduces_starting_point():
    assert observe(AdaptiveLearningModel(), room=22) == replace(SETTINGS, starting_point=29.5)


def test_tolerance_prevents_room_error_tuning():
    assert observe(AdaptiveLearningModel(), room=20.8) is None
    settings = replace(SETTINGS, indoor_temperature_tolerance=0.1)
    assert observe(AdaptiveLearningModel(), settings, room=20.8) == replace(settings, starting_point=30.5)


def test_cold_weather_deficit_increases_slope():
    # Gradually warming outdoor conditions with a smaller room deficit.
    assert observe(
        AdaptiveLearningModel(),
        ambient=lambda i: -5 + i / 16,
        room=lambda i: 19 + i / 96,
    ) == replace(SETTINGS, curve=0.41)


def test_clamped_target_never_changes_limits():
    model = AdaptiveLearningModel()
    assert observe(model, water=SETTINGS.high_limit) is None
    assert not model.samples


def test_gap_and_manual_setting_change_discard_old_observations():
    model = AdaptiveLearningModel()
    observe(model, hours=24)
    model.pause()
    assert not model.samples
    assert observe(model, hours=24) is None


def test_natural_response_can_adjust_horizon(monkeypatch):
    monkeypatch.setattr(AdaptiveLearningModel, "_natural_response", lambda self: (8, 0.5))
    assert observe(AdaptiveLearningModel(), room=21) == replace(SETTINGS, prediction_horizon=5)


def test_natural_response_can_adjust_compensation_factor(monkeypatch):
    monkeypatch.setattr(AdaptiveLearningModel, "_natural_response", lambda self: (4, 0.25))
    assert observe(AdaptiveLearningModel(), room=21) == replace(SETTINGS, indoor_compensation_factor=1.1)


def test_legacy_corrections_not_migrated_and_samples_not_persisted():
    model = AdaptiveLearningModel.from_dict({"buckets": {"2.5": {"correction": 2}}})
    assert model.learning_updates == 0
    result = observe(model)
    model.accept(SETTINGS, result, START + timedelta(hours=48))
    loaded = AdaptiveLearningModel.from_dict(model.as_dict())
    assert not loaded.samples
    assert loaded.last_adjustment == model.last_adjustment
    assert loaded.last_update_time == model.last_update_time
    assert HeatCurveSettings.from_dict(result.as_dict()) == result


def test_manual_mode_does_not_optimize():
    assert observe(AdaptiveLearningModel(), replace(SETTINGS, mode=HeatCurveMode.MANUAL)) is None


def test_natural_response_identifies_known_synthetic_delay_and_gain():
    from random import Random

    from custom_components.kaisai_khx.adaptive import Observation

    random = Random(42)
    water = [28 + random.choice([-1, 0, 1]) for _ in range(73)]
    model = AdaptiveLearningModel()
    for i in range(289):
        hour = i // 4
        indoor = 21 + 0.25 * (water[max(0, hour - 6)] - 28)
        model.samples.append(Observation(START + timedelta(minutes=i * 15), 2, indoor, water[hour]))
    result = model._natural_response()
    assert result is not None
    hours, gain = result
    assert hours == 6
    assert abs(gain - 0.25) < 0.001


def test_natural_response_rejects_flat_water_target():
    model = AdaptiveLearningModel()
    observe(model, hours=72, room=21)
    assert model._natural_response() is None
