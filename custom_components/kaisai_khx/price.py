"""Conservative space-heating price shifting using published prices and measured heat."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from math import exp, floor, isfinite
from typing import Any

from .operation import CopMap

HORIZON_HOURS = 12
PRICE_PERIOD_SUPPORT = 0.75
MIN_BLOCKS = 24
MAX_BLOCKS = 168
BLOCK_HOURS = 2
COMFORT_MARGIN = 0.1
COP_BOOST_PENALTY = 0.05
MAX_FIT_ERROR = 0.35
LOSS_SAFETY_FACTOR = 1.25
OUTDOOR_SAFETY_MARGIN = 2
UNFORECASTED_HORIZON = 2
ADAPTIVE_SETTLE_HOURS = 12
ADAPTIVE_WINDOW_HOURS = 72
ADAPTIVE_CYCLE_DAYS = 14


def adaptive_observation_window(now: datetime, cycle_start: datetime) -> bool:
    """Reserve time for the normal adaptive controller to obtain clean evidence."""
    elapsed = max(0, (now - cycle_start).total_seconds() / 3600)
    return elapsed % (ADAPTIVE_CYCLE_DAYS * 24) < ADAPTIVE_WINDOW_HOURS


def price_storage_key(entry_id: str) -> str:
    return f"kaisai_khx.price.{entry_id}"


def finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class PriceSlot:
    start: datetime
    end: datetime
    price: float


def parse_prices(attributes: dict[str, Any], unit: str | None) -> list[PriceSlot]:
    """Accept published EDS slots only, with timezone-aware timestamps."""
    normalized = (unit or "").lower().replace(" ", "")
    factor = {
        "dkk/kwh": 1,
        "dkk/mwh": 0.001,
        "dkk/wh": 1000,
        "øre/kwh": 0.01,
        "øre/mwh": 0.00001,
        "øre/wh": 10,
    }.get(normalized)
    if factor is None:
        return []
    points: dict[datetime, float] = {}
    for key in ("raw_today", "raw_tomorrow"):
        if key == "raw_tomorrow" and attributes.get("tomorrow_valid") is False:
            continue
        rows = attributes.get(key)
        if not isinstance(rows, (list, tuple)):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            stamp = row.get("hour", row.get("start"))
            try:
                dt = stamp if isinstance(stamp, datetime) else datetime.fromisoformat(stamp)
                if dt.utcoffset() is None:
                    continue
                # Normalize before arithmetic, including DST transitions.
                dt = dt.astimezone(UTC)
            except (TypeError, ValueError):
                continue
            price = finite(row.get("price"))
            if price is not None:
                points[dt] = price * factor
    ordered = sorted(points.items())
    # If any quarter-hour evidence exists, preserve gaps rather than turning a
    # missing quarter-hour into an artificial hourly price.
    if len(ordered) < 2:
        return []
    quarter_hour = timedelta(minutes=15)
    hourly = timedelta(hours=1)
    if any(start.minute % 15 != 0 or start.second or start.microsecond for start, _ in ordered):
        return []
    duration = quarter_hour if any(start.minute for start, _ in ordered) else hourly
    if not any(right[0] - left[0] == duration for left, right in pairwise(ordered)):
        return []
    return [PriceSlot(start, start + duration, price) for start, price in ordered]


def upcoming(slots: list[PriceSlot], now: datetime) -> list[PriceSlot]:
    """Return contiguous available prices, never invent missing future data."""
    result = []
    for slot in slots:
        if slot.end <= now:
            continue
        if not result and not slot.start <= now < slot.end:
            break
        if result and result[-1].end != slot.start:
            break
        if slot.start >= now + timedelta(hours=HORIZON_HOURS):
            break
        result.append(slot)
    return result


@dataclass(frozen=True)
class PricePeriod:
    start: datetime
    end: datetime
    price: float
    slots: tuple[PriceSlot, ...]

    def supports(self, reference: float, *, cheaper: bool) -> bool:
        seconds = sum(
            (min(slot.end, self.end) - max(slot.start, self.start)).total_seconds()
            for slot in self.slots
            if (slot.price < reference if cheaper else slot.price > reference)
        )
        return seconds >= PRICE_PERIOD_SUPPORT * (self.end - self.start).total_seconds()


def price_periods(slots: list[PriceSlot], now: datetime, hours: float) -> list[PricePeriod]:
    """Full, aligned multi-hour windows; never fill gaps or act on a single quarter-hour."""
    duration = timedelta(hours=hours)
    seconds = duration.total_seconds()
    start = datetime.fromtimestamp(floor(now.timestamp() / seconds) * seconds, UTC)
    result = []
    while start + duration <= now + timedelta(hours=HORIZON_HOURS):
        end = start + duration
        relevant = tuple(slot for slot in slots if slot.start < end and slot.end > start)
        cursor = start
        price_sum = 0.0
        for slot in relevant:
            left, right = max(slot.start, start), min(slot.end, end)
            if left != cursor:
                break
            price_sum += (right - left).total_seconds() * slot.price
            cursor = right
        if cursor != end:
            break
        result.append(PricePeriod(start, end, price_sum / seconds, relevant))
        start = end
    return result


@dataclass
class ThermalModel:
    """Fit Q = C*dT + H*degree-hours over measured two-hour blocks."""

    blocks: list[list[float]] = field(default_factory=list)
    previous: tuple[datetime, float, float, float] | None = None
    elapsed: float = 0
    heat: float = 0
    degrees: float = 0
    initial_room: float | None = None
    cop_heat: float = 0
    cop_power: float = 0

    def pause(self) -> None:
        self.previous = None
        self.elapsed = self.heat = self.degrees = 0
        self.initial_room = None

    def observe(
        self,
        now: datetime,
        room: float | None,
        outdoor: float | None,
        heat: float | None,
        power: float | None,
        max_gap: float,
    ) -> None:
        if any(v is None or not isfinite(v) for v in (room, outdoor, heat, power)):
            self.pause()
            return
        if heat < 0 or power < 0 or room <= outdoor:
            self.pause()
            return
        previous = self.previous
        if previous is not None:
            last, old_room, old_outdoor, old_heat = previous
            hours = (now - last).total_seconds() / 3600
            if 0 < hours <= max_gap / 3600:
                if self.initial_room is None:
                    self.initial_room = old_room
                self.elapsed += hours
                self.heat += (old_heat + heat) / 2 * hours
                self.degrees += ((old_room - old_outdoor) + (room - outdoor)) / 2 * hours
                if power > 0.1 and 1 <= heat / power <= 8:
                    # Exponential memory of recent valid delivered heat/electricity.
                    decay = exp(-hours / 48)
                    self.cop_heat = self.cop_heat * decay + heat * hours
                    self.cop_power = self.cop_power * decay + power * hours
                if self.elapsed >= BLOCK_HOURS:
                    self.blocks.append([room - self.initial_room, self.degrees, self.heat])
                    self.blocks = self.blocks[-MAX_BLOCKS:]
                    self.elapsed = self.heat = self.degrees = 0
                    self.initial_room = room
            elif hours != 0:
                self.pause()
        self.previous = (now, room, outdoor, heat)

    @property
    def cop(self) -> float | None:
        return self.cop_heat / self.cop_power if self.cop_power >= 1 else None

    def fit(self) -> tuple[float, float] | None:
        if len(self.blocks) < MIN_BLOCKS:
            return None
        xx = sum(x * x for x, _, _ in self.blocks)
        zz = sum(z * z for _, z, _ in self.blocks)
        xz = sum(x * z for x, z, _ in self.blocks)
        xy = sum(x * y for x, _, y in self.blocks)
        zy = sum(z * y for _, z, y in self.blocks)
        det = xx * zz - xz * xz
        if xx < 0.2 or zz <= 0 or det <= 0.1 * xx * zz:
            return None
        capacity = (xy * zz - zy * xz) / det
        loss = (zy * xx - xy * xz) / det
        if not (1 <= capacity <= 200 and 0.02 <= loss <= 5):
            return None
        error = sum(abs(y - capacity * x - loss * z) for x, z, y in self.blocks)
        if error > MAX_FIT_ERROR * sum(y for _, _, y in self.blocks):
            return None
        return capacity, loss


@dataclass(frozen=True)
class PriceDecision:
    status: str
    offset: float = 0
    saving_percent: float | None = None
    saving_per_kwh: float | None = None
    comparison_price: float | None = None
    baseline_cop: float | None = None
    boosted_cop: float | None = None
    comparison_cop: float | None = None


def decide(
    *,
    prices: list[PriceSlot],
    now: datetime,
    room: float | None,
    outdoor: float | None,
    model: ThermalModel,
    settings: Any,
    forecast: list[tuple[datetime, float]] | None = None,
    cop_map: CopMap | None = None,
    base_flow: float | None = None,
) -> PriceDecision:
    """Shift heat only with evidence, usable futures and a protected comfort band."""
    if not settings.price_enabled:
        return PriceDecision("disabled")
    if room is None or outdoor is None:
        return PriceDecision("temperature_unavailable")
    low, high = settings.price_room_min, settings.price_room_max
    if not low <= settings.indoor_target <= high:
        return PriceDecision("invalid_comfort_band")
    if room <= low or room >= high:
        return PriceDecision("comfort_priority")
    future = price_periods(prices, now, settings.price_period_hours)
    if len(future) < 2:
        return PriceDecision("prices_unavailable")
    fit, cop = model.fit(), model.cop
    if fit is None or cop is None:
        return PriceDecision("learning")
    capacity, loss = fit
    learned_base = cop_map.estimate(outdoor, base_flow) if cop_map else None
    base_cop = learned_base or cop
    boost_flow = min(settings.high_limit, base_flow + settings.price_max_boost) if base_flow is not None else None
    learned_boost = (
        cop_map.estimate(outdoor, boost_flow)
        if cop_map
        and learned_base
        and base_flow is not None
        and boost_flow is not None
        and cop_map.key(outdoor, base_flow) != cop_map.key(outdoor, boost_flow)
        else None
    )
    boosted_cop = min(base_cop, learned_boost) if learned_boost is not None else base_cop / (1 + COP_BOOST_PENALTY)
    current_period = future[0]
    if (current_period.end - now).total_seconds() < settings.price_ramp_interval_minutes * 60:
        if room <= low + COMFORT_MARGIN or room >= high - COMFORT_MARGIN:
            return PriceDecision("comfort_priority")
        return PriceDecision("normal")
    current = current_period.price / base_cop
    # Compare sustainable price periods, using condition-specific COP when observed.
    for period in future[1:]:
        hours = (period.start - now).total_seconds() / 3600
        later_outdoor = min(
            (temperature for timestamp, temperature in (forecast or []) if period.start <= timestamp < period.end),
            default=outdoor,
        )
        later_flow = (
            max(settings.low_limit, min(settings.high_limit, base_flow + settings.curve * (outdoor - later_outdoor)))
            if base_flow is not None
            else None
        )
        later_cop = (cop_map.estimate(later_outdoor, later_flow) if cop_map else None) or base_cop
        later = period.price / later_cop
        retention = exp(-loss / capacity * (hours + settings.price_period_hours / 2))
        if later < current:
            if not (
                current_period.supports(period.price, cheaper=False)
                and period.supports(current_period.price, cheaper=True)
            ):
                continue
            temperatures = [temp for timestamp, temp in (forecast or []) if now <= timestamp <= period.start]
            if hours > UNFORECASTED_HORIZON and not temperatures:
                return PriceDecision("comfort_priority")
            cold = min([outdoor, *temperatures]) - OUTDOOR_SAFETY_MARGIN
            predicted = cold + (room - cold) * exp(-LOSS_SAFETY_FACTOR * loss / capacity * hours)
            saving = current - later
            percent = 100 * saving / max(abs(current), abs(later), 0.01)
            if room <= low + COMFORT_MARGIN or predicted < low + COMFORT_MARGIN:
                return PriceDecision("comfort_priority")
            if percent >= settings.price_min_saving and settings.price_max_reduction > 0:
                return PriceDecision(
                    "reducing",
                    -settings.price_max_reduction,
                    percent,
                    saving,
                    period.price,
                    base_cop,
                    boosted_cop,
                    later_cop,
                )
            break
        if later > current:
            if not (
                current_period.supports(period.price, cheaper=True)
                and period.supports(current_period.price, cheaper=False)
            ):
                continue
            # A higher leaving-water temperature and storage loss must earn back their cost.
            # Penalize even negative prices rather than rewarding inefficient operation.
            stored_cost = current + abs(current) * (base_cop / boosted_cop / retention - 1)
            saving = later - stored_cost
            percent = 100 * saving / max(abs(later), abs(stored_cost), 0.01)
            if (
                percent >= settings.price_min_saving
                and settings.indoor_target - COMFORT_MARGIN <= room < high - COMFORT_MARGIN
                and settings.price_max_boost > 0
            ):
                return PriceDecision(
                    "preheating",
                    settings.price_max_boost,
                    percent,
                    saving,
                    period.price,
                    base_cop,
                    boosted_cop,
                    later_cop,
                )

    if room <= low + COMFORT_MARGIN or room >= high - COMFORT_MARGIN:
        return PriceDecision("comfort_priority")
    return PriceDecision("normal", baseline_cop=base_cop, boosted_cop=boosted_cop)


@dataclass
class HeatingCost:
    """Estimated metered space-heating cost at published EDS rates."""

    day: str = ""
    month: str = ""
    today: float = 0
    monthly: float = 0
    today_hours: float = 0
    month_hours: float = 0
    today_energy: float = 0
    month_energy: float = 0
    today_price_hours: float = 0
    month_price_hours: float = 0
    previous: tuple[datetime, float, PriceSlot] | None = None

    def observe(
        self, now: datetime, local_now: datetime, power: float | None, slot: PriceSlot | None, max_gap: float
    ) -> None:
        day = local_now.date().isoformat()
        day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        month_start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        if self.day != day:
            self.day, self.today, self.today_hours = day, 0, 0
            self.today_energy = self.today_price_hours = 0
        if self.month != day[:7]:
            self.month, self.monthly, self.month_hours = day[:7], 0, 0
            self.month_energy = self.month_price_hours = 0
        if power is None or power < 0 or slot is None:
            self.previous = None
            return
        if self.previous is not None:
            old, old_power, old_slot = self.previous
            seconds = (now - old).total_seconds()
            if 0 < seconds <= max_gap:
                # Allocate energy only to known price intervals, including transitions.
                for part in (old_slot,) if old_slot == slot else (old_slot, slot):
                    start, end = max(old, part.start), min(now, part.end)
                    day_hours = max(0, (end - max(start, day_start)).total_seconds()) / 3600
                    month_hours = max(0, (end - max(start, month_start)).total_seconds()) / 3600
                    average_power = (old_power + power) / 2
                    price_per_hour = average_power * part.price
                    self.today_energy += average_power * day_hours
                    self.month_energy += average_power * month_hours
                    self.today_price_hours += part.price * day_hours
                    self.month_price_hours += part.price * month_hours
                    self.today += price_per_hour * day_hours
                    self.monthly += price_per_hour * month_hours
                    self.today_hours += day_hours
                    self.month_hours += month_hours
        self.previous = (now, power, slot)

    @property
    def timing_saving_today(self) -> float | None:
        """Same measured energy spread evenly across covered intervals, not a causal saving."""
        if not self.today_hours:
            return None
        return self.today_energy * self.today_price_hours / self.today_hours - self.today

    @property
    def timing_saving_month(self) -> float | None:
        if not self.month_hours:
            return None
        return self.month_energy * self.month_price_hours / self.month_hours - self.monthly
