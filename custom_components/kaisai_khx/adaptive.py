"""Conservative passive tuning of the shared heat-curve settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from math import isfinite, sqrt
from statistics import mean
from typing import Any, Final

from .heat_curve import INDOOR_FACTOR_MAX, HeatCurveMode, HeatCurveSetting, HeatCurveSettings, valid_temperature

ADAPTIVE_STORAGE_VERSION: Final = 1
SAMPLE_INTERVAL: Final = timedelta(minutes=15)
MAX_GAP: Final = timedelta(minutes=30)
OBSERVATION_WINDOW: Final = timedelta(hours=72)
MIN_OBSERVATION: Final = timedelta(hours=48)
STARTING_POINT_STEP: Final = 0.5
CURVE_STEP: Final = 0.01
HORIZON_STEP: Final = 1
INDOOR_FACTOR_STEP: Final = 0.1
MIN_OUTDOOR_SPAN: Final = 5.0
MIN_SLOPE_CORRELATION: Final = 0.55
MIN_ERROR_SLOPE: Final = 0.05
MIN_DELAYED_PAIRS: Final = 24
MIN_RESPONSE_HOURLY_SAMPLES: Final = 48
MIN_RESPONSE_PAIRS: Final = 18
MIN_RESPONSE_TRANSITIONS: Final = 6
MIN_WATER_CHANGE: Final = 0.5
MIN_WATER_SPAN: Final = 1.0
MAX_RESPONSE_AMBIENT_SPAN: Final = 1.0
MIN_RESPONSE_CORRELATION: Final = 0.65
MIN_RESPONSE_CORRELATION_MARGIN: Final = 0.1
MIN_HORIZON_DIFFERENCE: Final = 2
MIN_GAIN_DIFFERENCE: Final = 0.2
RESPONSE_GAIN_TARGET: Final = 0.5


def evidence_rules() -> dict[str, float | int]:
    """Read-only thresholds for the evidence diagnostic sensor."""
    return {
        "minimum_delayed_pairs": MIN_DELAYED_PAIRS,
        "minimum_outdoor_span_c": MIN_OUTDOOR_SPAN,
        "minimum_slope_correlation": MIN_SLOPE_CORRELATION,
        "minimum_room_error_slope": MIN_ERROR_SLOPE,
        "minimum_response_hourly_samples": MIN_RESPONSE_HOURLY_SAMPLES,
        "minimum_response_pairs": MIN_RESPONSE_PAIRS,
        "minimum_water_transitions": MIN_RESPONSE_TRANSITIONS,
        "minimum_water_change_c": MIN_WATER_CHANGE,
        "minimum_water_span_c": MIN_WATER_SPAN,
        "maximum_ambient_span_c": MAX_RESPONSE_AMBIENT_SPAN,
        "minimum_response_correlation": MIN_RESPONSE_CORRELATION,
        "minimum_response_correlation_margin": MIN_RESPONSE_CORRELATION_MARGIN,
        "minimum_horizon_difference_hours": MIN_HORIZON_DIFFERENCE,
        "minimum_gain_difference": MIN_GAIN_DIFFERENCE,
        "response_gain_target": RESPONSE_GAIN_TARGET,
    }


def adaptive_storage_key(entry_id: str) -> str:
    return f"kaisai_khx.adaptive_learning.{entry_id}"


@dataclass(frozen=True, slots=True)
class Observation:
    time: datetime
    ambient: float
    indoor: float
    water: float


def _regression(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Return slope and Pearson correlation, or zero for constant inputs."""
    x0, y0 = mean(xs), mean(ys)
    xx = sum((x - x0) ** 2 for x in xs)
    yy = sum((y - y0) ** 2 for y in ys)
    xy = sum((x - x0) * (y - y0) for x, y in zip(xs, ys, strict=True))
    return (xy / xx, xy / sqrt(xx * yy)) if xx > 0 and yy > 0 else (0.0, 0.0)


@dataclass(slots=True)
class AdaptiveLearningModel:
    """Observe naturally occurring changes; never inject experimental setpoints."""

    samples: list[Observation] = field(default_factory=list)
    total_samples: int = 0
    learning_updates: int = 0
    last_update_time: datetime | None = None
    last_room_error: float | None = None
    room_error_slope: float | None = None
    room_error_correlation: float | None = None
    estimated_response_hours: int | None = None
    estimated_response_gain: float | None = None
    last_adjustment: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, stored: dict[str, Any] | None) -> AdaptiveLearningModel:
        # Legacy bucket corrections are deliberately not imported. They cannot
        # be converted uniquely into a single curve. Existing sliders survive.
        if not isinstance(stored, dict) or stored.get("model") != "shared_parameters":
            return cls()
        model = cls()
        for key in ("total_samples", "learning_updates"):
            value = stored.get(key)
            if type(value) is int and value >= 0:
                setattr(model, key, value)
        try:
            timestamp = datetime.fromisoformat(stored["last_update_time"])
            if timestamp.tzinfo is not None:
                model.last_update_time = timestamp
        except (KeyError, TypeError, ValueError):
            pass
        model.last_room_error = valid_temperature(stored.get("last_room_error"))
        adjustment = stored.get("last_adjustment")
        if (
            isinstance(adjustment, dict)
            and adjustment.get("parameter")
            in ("starting_point", "curve", "prediction_horizon", "indoor_compensation_factor")
            and all(valid_temperature(adjustment.get(k)) is not None for k in ("old", "new"))
        ):
            model.last_adjustment = adjustment
        return model

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": "shared_parameters",
            "total_samples": self.total_samples,
            "learning_updates": self.learning_updates,
            "last_update_time": self.last_update_time.isoformat() if self.last_update_time else None,
            "last_room_error": self.last_room_error,
            "last_adjustment": self.last_adjustment,
        }

    def diagnostics(self) -> dict[str, Any]:
        return {**self.as_dict(), "retained_sample_count": len(self.samples), "evidence_rules": evidence_rules()}

    def pause(self) -> None:
        """Invalidate the observation window across gaps or setting changes."""
        self.samples.clear()
        self.room_error_slope = None
        self.room_error_correlation = None
        self.estimated_response_hours = None
        self.estimated_response_gain = None

    @property
    def ready(self) -> bool:
        return bool(self.samples and self.samples[-1].time - self.samples[0].time >= MIN_OBSERVATION)

    def observe(
        self,
        *,
        now: datetime,
        effective_ambient: float,
        indoor_temperature: float,
        water_target: float,
        settings: HeatCurveSettings,
    ) -> HeatCurveSettings | None:
        """Return at most one bounded slider adjustment after sustained evidence."""
        if settings.mode is not HeatCurveMode.ADAPTIVE:
            self.pause()
            return None
        if now.tzinfo is None:
            raise ValueError("Observation time must be timezone aware")
        if any(valid_temperature(v) is None for v in (effective_ambient, indoor_temperature, water_target)):
            self.pause()
            return None
        if not settings.low_limit < water_target < settings.high_limit:
            self.pause()
            return None
        if self.samples:
            gap = now - self.samples[-1].time
            if gap < timedelta(0) or gap > MAX_GAP:
                self.pause()
            elif gap < SAMPLE_INTERVAL:
                return None
        self.samples.append(Observation(now, effective_ambient, indoor_temperature, water_target))
        self.total_samples += 1
        self.samples = [s for s in self.samples if now - s.time <= OBSERVATION_WINDOW]
        if not self.ready:
            return None
        if self.last_update_time and now - self.last_update_time < MIN_OBSERVATION:
            return None

        # Relate today's room error to the earlier effective ambient input.
        # Select hourly observations to avoid overweighting closely spaced data.
        lag = timedelta(hours=settings.prediction_horizon)
        pairs = []
        for sample in self.samples[::4]:
            reference = min(self.samples, key=lambda s: abs(s.time - (sample.time - lag)))
            if abs(reference.time - (sample.time - lag)) <= MAX_GAP:
                pairs.append((reference.ambient, settings.indoor_target - sample.indoor))
        if len(pairs) < MIN_DELAYED_PAIRS:
            return None
        xs, errors = map(list, zip(*pairs, strict=True))
        error = mean(errors)
        self.last_room_error = round(error, 2)
        slope, correlation = _regression(xs, errors)
        self.room_error_slope = round(slope, 4)
        self.room_error_correlation = round(correlation, 3)
        candidates: list[tuple[HeatCurveSetting, float]] = []
        # A persistent deficit as the weather gets colder calls for a steeper
        # curve; require a meaningful outdoor span and consistent direction.
        if (
            max(xs) - min(xs) >= MIN_OUTDOOR_SPAN
            and abs(correlation) >= MIN_SLOPE_CORRELATION
            and abs(slope) >= MIN_ERROR_SLOPE
            and max(map(abs, errors)) > settings.indoor_temperature_tolerance
        ):
            candidates.append(("curve", round(settings.curve + (-CURVE_STEP if slope > 0 else CURVE_STEP), 2)))
        # Require both halves of the delayed observation window to agree.
        middle = len(errors) // 2
        if abs(error) > settings.indoor_temperature_tolerance and all(
            e * error > 0 and abs(e) >= settings.indoor_temperature_tolerance / 2
            for e in (mean(errors[:middle]), mean(errors[middle:]))
        ):
            candidates.append(
                (
                    "starting_point",
                    round(settings.starting_point + (STARTING_POINT_STEP if error > 0 else -STARTING_POINT_STEP), 2),
                )
            )

        # Estimate building response only from natural variation. The lag is
        # a heuristic for the forecast horizon, not an identified physical model.
        response = self._natural_response()
        self.estimated_response_hours = response[0] if response is not None else None
        self.estimated_response_gain = round(response[1], 4) if response is not None else None
        if response is not None:
            hours, gain = response
            if abs(hours - settings.prediction_horizon) >= MIN_HORIZON_DIFFERENCE:
                direction = HORIZON_STEP if hours > settings.prediction_horizon else -HORIZON_STEP
                candidates.append(("prediction_horizon", settings.prediction_horizon + direction))
            if gain > 0 and settings.indoor_compensation_limit > 0:
                desired = min(INDOOR_FACTOR_MAX, RESPONSE_GAIN_TARGET / gain)
                if abs(desired - settings.indoor_compensation_factor) >= MIN_GAIN_DIFFERENCE:
                    direction = (
                        INDOOR_FACTOR_STEP if desired > settings.indoor_compensation_factor else -INDOOR_FACTOR_STEP
                    )
                    candidates.append(
                        ("indoor_compensation_factor", round(settings.indoor_compensation_factor + direction, 2))
                    )

        for parameter, value in candidates:
            try:
                updated = settings.with_value(parameter, value)
            except ValueError:
                continue
            if updated != settings:
                return updated
        return None

    def _natural_response(self) -> tuple[int, float] | None:
        """Estimate lag and gain from natural water changes in stable weather."""
        # Indexed lag estimates are only meaningful with regular observations.
        hourly = self.samples[::4]
        if len(hourly) < MIN_RESPONSE_HOURLY_SAMPLES or any(
            not timedelta(minutes=55) <= b.time - a.time <= timedelta(minutes=65) for a, b in pairwise(hourly)
        ):
            return None
        fits = []
        for lag in range(1, 13):
            pairs = []
            for i in range(1, len(hourly) - lag):
                first, second, later = hourly[i - 1], hourly[i], hourly[i + lag]
                previous_later = hourly[i + lag - 1]
                ambient = [sample.ambient for sample in hourly[i - 1 : i + lag + 1]]
                if max(ambient) - min(ambient) <= MAX_RESPONSE_AMBIENT_SPAN:
                    # Compare like-for-like hourly changes, not cumulative room
                    # displacement (which biases the estimate toward long lags).
                    pairs.append((second.water - first.water, later.indoor - previous_later.indoor))
            if len(pairs) < MIN_RESPONSE_PAIRS:
                continue
            xs, ys = map(list, zip(*pairs, strict=True))
            if (
                max(xs) - min(xs) < MIN_WATER_SPAN
                or sum(abs(x) >= MIN_WATER_CHANGE for x in xs) < MIN_RESPONSE_TRANSITIONS
            ):
                continue
            gain, corr = _regression(xs, ys)
            if gain > 0 and isfinite(gain):
                fits.append((corr, lag, gain))
        if not fits:
            return None
        corr, lag, gain = max(fits)
        competing = [other for other, hours, _ in fits if abs(hours - lag) >= MIN_HORIZON_DIFFERENCE]
        if corr < MIN_RESPONSE_CORRELATION or (competing and corr - max(competing) < MIN_RESPONSE_CORRELATION_MARGIN):
            return None
        return lag, gain

    def accept(self, old: HeatCurveSettings, new: HeatCurveSettings, now: datetime) -> None:
        """Record a committed slider change and wait for a fresh response."""
        for parameter in ("starting_point", "curve", "prediction_horizon", "indoor_compensation_factor"):
            before, after = getattr(old, parameter), getattr(new, parameter)
            if before != after:
                self.last_adjustment = {"parameter": parameter, "old": before, "new": after}
                break
        self.last_update_time = now
        self.learning_updates += 1
        self.pause()
