"""Compressor observations, measured COP by operating condition and gentle price offsets."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from math import floor, isfinite
from typing import Any

COP_OUTDOOR_BIN = 5
COP_FLOW_BIN = 2
COP_MIN_HOURS = 2
COP_MIN_ENERGY = 1
COP_MAX_BUCKET_HOURS = 100
COP_SETTLE_MINUTES = 15
RAMP_STEP = 0.5


@dataclass
class CompressorMonitor:
    """Count only verified starts and complete runs; never bridge communication gaps."""

    starts: int = 0
    day: str = ""
    starts_today: int = 0
    complete_runs: int = 0
    total_run_minutes: float = 0
    last_run_minutes: float | None = None
    last_run_end: datetime | None = None
    previous: datetime | None = None
    running: bool | None = None
    run_started: datetime | None = None
    complete: bool = False

    def pause(self) -> None:
        self.previous = self.run_started = None
        self.running = None
        self.complete = False

    def observe(self, now: datetime, day: str, running: bool | None, max_gap: float) -> None:
        if self.day != day:
            self.day, self.starts_today = day, 0
        if running is None:
            self.pause()
            return
        if self.previous is None or not 0 <= (now - self.previous).total_seconds() <= max_gap:
            self.pause()
        if running and self.running is not True:
            self.run_started = now
            self.complete = self.running is False
            if self.complete:
                self.starts += 1
                self.starts_today += 1
        elif not running and self.running is True:
            if self.complete and self.run_started is not None:
                duration = (now - self.run_started).total_seconds() / 60
                self.last_run_minutes = duration
                self.last_run_end = now
                self.total_run_minutes += duration
                self.complete_runs += 1
            self.run_started = None
            self.complete = False
        self.running, self.previous = running, now

    @property
    def run_minutes(self) -> float | None:
        if self.running is True and self.run_started is not None and self.previous is not None:
            return (self.previous - self.run_started).total_seconds() / 60
        return 0.0 if self.running is False else None

    @property
    def average_run_minutes(self) -> float | None:
        return self.total_run_minutes / self.complete_runs if self.complete_runs else None

    def recent_short_run(self, now: datetime, minimum: float, recovery_minutes: float) -> bool:
        return bool(
            self.last_run_minutes is not None
            and self.last_run_minutes < minimum
            and self.last_run_end is not None
            and 0 <= (now - self.last_run_end).total_seconds() < recovery_minutes * 60
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            key: getattr(self, key)
            for key in ("starts", "day", "starts_today", "complete_runs", "total_run_minutes", "last_run_minutes")
        }


@dataclass
class CopMap:
    """Energy-weighted observations in outdoor/actual leaving-water temperature bins."""

    buckets: dict[str, list[float]] = field(default_factory=dict)
    previous: tuple[datetime, str, float, float] | None = None
    stable_since: datetime | None = None

    @staticmethod
    def key(outdoor: float, flow: float) -> str:
        return f"{floor(outdoor / COP_OUTDOOR_BIN)}:{floor(flow / COP_FLOW_BIN)}"

    def pause(self) -> None:
        self.previous = None
        self.stable_since = None

    def observe(
        self,
        now: datetime,
        outdoor: float | None,
        flow: float | None,
        heat: float | None,
        power: float | None,
        running: bool | None,
        max_gap: float,
    ) -> None:
        if (
            running is not True
            or outdoor is None
            or flow is None
            or heat is None
            or power is None
            or not all(isfinite(x) for x in (outdoor, flow, heat, power))
            or not -40 <= outdoor <= 45
            or not 10 <= flow <= 70
            or power <= 0.1
            or not 1 <= heat / power <= 8
        ):
            self.pause()
            return
        key = self.key(outdoor, flow)
        previous = self.previous
        if previous is None or not 0 < (now - previous[0]).total_seconds() <= max_gap:
            self.stable_since = now
        elif (
            self.stable_since is not None
            and (now - self.stable_since).total_seconds() >= COP_SETTLE_MINUTES * 60
            and key == previous[1]
        ):
            hours = (now - previous[0]).total_seconds() / 3600
            values = self.buckets.setdefault(key, [0.0, 0.0, 0.0])
            decay = min(1.0, COP_MAX_BUCKET_HOURS / max(values[2] + hours, COP_MAX_BUCKET_HOURS))
            values[0] = values[0] * decay + (heat + previous[2]) / 2 * hours
            values[1] = values[1] * decay + (power + previous[3]) / 2 * hours
            values[2] = values[2] * decay + hours
        self.previous = (now, key, heat, power)

    def estimate(self, outdoor: float | None, flow: float | None) -> float | None:
        if outdoor is None or flow is None or not isfinite(outdoor) or not isfinite(flow):
            return None
        values = self.buckets.get(self.key(outdoor, flow))
        if values and values[2] >= COP_MIN_HOURS and values[1] >= COP_MIN_ENERGY:
            return values[0] / values[1]
        return None

    @property
    def ready_buckets(self) -> int:
        return sum(hours >= COP_MIN_HOURS and energy >= COP_MIN_ENERGY for _, energy, hours in self.buckets.values())


@dataclass
class PriceRamp:
    """Limit discretionary price changes; comfort, disabled mode and invalid inputs bypass the ramp."""

    offset: float = 0
    changed: datetime | None = None
    direction: int = 0
    direction_since: datetime | None = None

    def reset(self) -> None:
        self.offset = 0
        self.changed = self.direction_since = None
        self.direction = 0

    def apply(
        self,
        decision: Any,
        now: datetime,
        settings: Any,
        *,
        running: bool | None,
        run_minutes: float | None,
        target_step: float,
        room: float | None = None,
        comfort_margin: float = 0.1,
        recent_short_run: bool = False,
    ) -> Any:
        if decision.status not in ("preheating", "reducing", "normal"):
            self.reset()
            return decision
        if room is not None and (
            (self.offset > 0 and room >= settings.price_room_max - comfort_margin)
            or (self.offset < 0 and room <= settings.price_room_min + comfort_margin)
        ):
            self.reset()
        if decision.status == "normal" and not self.offset:
            return decision
        if recent_short_run:
            self.reset()
            return replace(
                decision,
                status="compressor_short_run",
                offset=0,
                saving_percent=None,
                saving_per_kwh=None,
                comparison_price=None,
            )
        if running is None:
            self.reset()
            return replace(
                decision,
                status="compressor_unavailable",
                offset=0,
                saving_percent=None,
                saving_per_kwh=None,
                comparison_price=None,
            )
        if running is False:
            self.reset()
            return replace(
                decision,
                status="compressor_idle",
                offset=0,
                saving_percent=None,
                saving_per_kwh=None,
                comparison_price=None,
            )
        if run_minutes is None or run_minutes < settings.price_min_run_minutes:
            self.reset()
            return replace(
                decision,
                status="compressor_settling",
                offset=0,
                saving_percent=None,
                saving_per_kwh=None,
                comparison_price=None,
            )
        wanted = decision.offset
        if self.offset < -settings.price_max_reduction or self.offset > settings.price_max_boost:
            self.reset()
        # Never keep a setback without a currently validated cooling prediction.
        if self.offset < 0 and wanted >= 0:
            # Release the setback immediately, but retain direction timing.
            self.offset = 0
            self.changed = now
            return replace(decision, status="ramping", offset=0, saving_percent=None, saving_per_kwh=None)
        direction = (wanted > 0) - (wanted < 0)
        if self.offset and direction and direction != self.direction:
            wanted = 0
        elif direction and self.direction and direction != self.direction and self.direction_since is not None:
            if (now - self.direction_since).total_seconds() < settings.price_direction_hold_minutes * 60:
                wanted = 0
        if (
            self.changed is not None
            and (now - self.changed).total_seconds() < settings.price_ramp_interval_minutes * 60
        ):
            return replace(
                decision,
                status="holding",
                offset=self.offset,
                saving_percent=decision.saving_percent if direction == self.direction and self.offset else None,
                saving_per_kwh=decision.saving_per_kwh if direction == self.direction and self.offset else None,
                comparison_price=decision.comparison_price if direction == self.direction else None,
            )
        step = max(RAMP_STEP, target_step)
        delta = max(-step, min(step, wanted - self.offset))
        if delta:
            self.offset = round(self.offset + delta, 4)
            self.changed = now
            actual_direction = (self.offset > 0) - (self.offset < 0)
            if actual_direction and actual_direction != self.direction:
                self.direction = actual_direction
                self.direction_since = now
        status = decision.status if self.offset == decision.offset else "ramping"
        return replace(
            decision,
            status=status,
            offset=self.offset,
            saving_percent=decision.saving_percent if direction == self.direction and self.offset else None,
            saving_per_kwh=decision.saving_per_kwh if direction == self.direction and self.offset else None,
        )
