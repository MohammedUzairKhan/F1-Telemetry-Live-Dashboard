"""Things we work out ourselves by watching the data change over time.

The game never sends "laps completed" or "projected tyre life" - these trackers
build them from the stream of packets. State (state.py) owns one of each.
"""
import math
from array import array
from bisect import bisect_left
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from packets import (
    CarTelemetryData, CarTelemetryPacket, HistoryLap, LapData, LapDataPacket,
    SessionHistoryPacket, WheelValues,
)
from packets.common import WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER, WHEEL_LABELS


# --------------------------------------------------------------------------
# Lap history
# --------------------------------------------------------------------------
@dataclass
class CompletedLap:
    lap_number: int
    lap_time_ms: int
    was_valid: bool


class LapHistory:
    def __init__(self) -> None:
        self.completed_laps: List[CompletedLap] = []
        self._previous_lap_number: Optional[int] = None
        self._previous_lap_was_invalid: bool = False

    def reset(self) -> None:
        self.completed_laps.clear()
        self._previous_lap_number = None
        self._previous_lap_was_invalid = False

    def update(self, player: LapData) -> None:
        """Call with every new Lap Data entry for the player's car."""
        lap_number_just_increased = (
            self._previous_lap_number is not None
            and player.current_lap_number > self._previous_lap_number
        )
        if lap_number_just_increased and player.last_lap_time_ms > 0:
            self.completed_laps.append(CompletedLap(
                lap_number=self._previous_lap_number,
                lap_time_ms=player.last_lap_time_ms,
                was_valid=not self._previous_lap_was_invalid,
            ))
        self._previous_lap_number = player.current_lap_number
        self._previous_lap_was_invalid = player.current_lap_invalid

    def best_valid_lap_time_ms(self) -> Optional[int]:
        valid_times = [lap.lap_time_ms for lap in self.completed_laps if lap.was_valid]
        return min(valid_times) if valid_times else None


# --------------------------------------------------------------------------
# Tyre stint: wear history and projected life
# --------------------------------------------------------------------------
# Tune these to taste.
TYRE_WEAR_LIMIT_PERCENT = 70.0          # wear level at which we call the tyre "done"
MIN_LAPS_OF_DATA_FOR_PROJECTION = 1.0   # don't project until we've watched this much driving
FIT_WINDOW_LAPS = 3.0                   # wear rate comes from only the most recent laps
MIN_LAPS_BETWEEN_SAMPLES = 0.01         # about every 5% of a lap
MIN_MEASURABLE_WEAR_PER_LAP = 0.0001      # percentage points; below this we say "no wear measured"
WEAR_DROP_THAT_MEANS_NEW_TYRES = 1.0    # percentage points


@dataclass
class WearSample:
    laps_driven: float          # session distance / track length, so it never jumps at the line
    wear_percent: WheelValues


@dataclass
class TyreProjection:
    wear_per_lap_percent: WheelValues
    laps_remaining: WheelValues             # to the wear limit; None where no wear is measurable
    worst_laps_remaining: Optional[float]
    worst_tyre_label: Optional[str]         # e.g. "RR"
    projected_total_life_laps: Optional[float]   # tyre age now + laps remaining on the worst tyre


class TyreStintTracker:
    def __init__(self) -> None:
        self.samples: List[WearSample] = []
        self.projection: Optional[TyreProjection] = None
        self._compound_id: Optional[int] = None
        self._previous_tyre_age_laps: Optional[int] = None

    def reset(self) -> None:
        self.samples.clear()
        self.projection = None

    @property
    def laps_of_data(self) -> float:
        if len(self.samples) < 2:
            return 0.0
        return self.samples[-1].laps_driven - self.samples[0].laps_driven

    def update(
        self,
        wear_percent: WheelValues,
        compound_id: int,
        tyre_age_laps: int,
        laps_driven: Optional[float],
    ) -> None:
        """Call whenever new tyre wear arrives. laps_driven = total session distance / track length."""
        if self._is_new_set_of_tyres(wear_percent, compound_id, tyre_age_laps, laps_driven):
            self.reset()
        self._compound_id = compound_id
        self._previous_tyre_age_laps = tyre_age_laps

        if laps_driven is None:
            return  # can't place this reading on the distance axis yet
        if self.samples and laps_driven < self.samples[-1].laps_driven + MIN_LAPS_BETWEEN_SAMPLES:
            return  # too soon after the last sample
        self.samples.append(WearSample(laps_driven=laps_driven, wear_percent=wear_percent))
        self._recompute_projection(tyre_age_laps)

    # ----------------------------------------------------------------------
    def _is_new_set_of_tyres(self, wear, compound_id, tyre_age_laps, laps_driven) -> bool:
        if self._compound_id is not None and compound_id != self._compound_id:
            return True
        if self._previous_tyre_age_laps is not None and tyre_age_laps < self._previous_tyre_age_laps:
            return True
        if self.samples:
            last = self.samples[-1]
            for attribute in WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER:
                if getattr(wear, attribute) < getattr(last.wear_percent, attribute) - WEAR_DROP_THAT_MEANS_NEW_TYRES:
                    return True
            if laps_driven is not None and laps_driven < last.laps_driven - 0.5:
                return True  # e.g. session restart
        return False

    def _recompute_projection(self, tyre_age_laps: int) -> None:
        latest = self.samples[-1]
        window = [s for s in self.samples if s.laps_driven >= latest.laps_driven - FIT_WINDOW_LAPS]
        span_laps = window[-1].laps_driven - window[0].laps_driven
        if span_laps < MIN_LAPS_OF_DATA_FOR_PROJECTION:
            self.projection = None
            return

        laps_axis = [s.laps_driven for s in window]
        slopes = {}
        remaining = {}
        for attribute in WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER:
            wear_series = [getattr(s.wear_percent, attribute) for s in window]
            slope = _least_squares_slope(laps_axis, wear_series)
            slopes[attribute] = slope
            if slope >= MIN_MEASURABLE_WEAR_PER_LAP:
                current_wear = getattr(latest.wear_percent, attribute)
                remaining[attribute] = max(0.0, (TYRE_WEAR_LIMIT_PERCENT - current_wear) / slope)
            else:
                remaining[attribute] = None

        measurable = {a: v for a, v in remaining.items() if v is not None}
        if measurable:
            worst_attribute = min(measurable, key=measurable.get)
            worst_laps_remaining = measurable[worst_attribute]
            worst_label = WHEEL_LABELS[worst_attribute]
            total_life = tyre_age_laps + worst_laps_remaining
        else:
            worst_laps_remaining = worst_label = total_life = None

        self.projection = TyreProjection(
            wear_per_lap_percent=WheelValues(**slopes),
            laps_remaining=WheelValues(**remaining),
            worst_laps_remaining=worst_laps_remaining,
            worst_tyre_label=worst_label,
            projected_total_life_laps=total_life,
        )


def _least_squares_slope(xs: List[float], ys: List[float]) -> float:
    """Gradient of the best-fit straight line through the points."""
    count = len(xs)
    mean_x = sum(xs) / count
    mean_y = sum(ys) / count
    variance_x = sum((x - mean_x) ** 2 for x in xs)
    if variance_x == 0:
        return 0.0
    covariance = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    return covariance / variance_x


# --------------------------------------------------------------------------
# Every car's laps: lap and sector times, plus a speed/time trace over distance
# --------------------------------------------------------------------------
# A lap is stored as a "trace": time, speed, throttle and brake sampled every
# TRACE_STEP_M metres along the lap. Comparing two laps is then just comparing two
# arrays point by point, and the live delta is "my time here" minus "their time here".
TRACE_STEP_M = 10.0
TRACE_MAX_START_M = 60.0      # a lap whose first sample is further in than this was joined mid-lap
FLASHBACK_REWIND_M = 5.0      # lap distance going back by more than this means a flashback
ACTIVE_RESULT_STATUSES = range(2, 8)  # Lap Data result status: 0 invalid, 1 inactive, 2+ in the session


class LapTrace:
    """One lap resampled onto a fixed distance grid: index i is at i * step_m metres."""

    def __init__(self, step_m: float, time_ms, speed_kph, throttle_pct, brake_pct) -> None:
        self.step_m = float(step_m)
        self.time_ms = array("f", time_ms)
        self.speed_kph = array("f", speed_kph)
        self.throttle_pct = array("f", throttle_pct)
        self.brake_pct = array("f", brake_pct)

    def __len__(self) -> int:
        return len(self.time_ms)

    @property
    def length_m(self) -> float:
        return (len(self.time_ms) - 1) * self.step_m

    def distances(self) -> List[float]:
        return [i * self.step_m for i in range(len(self.time_ms))]

    def time_at(self, distance_m: float) -> Optional[float]:
        """Lap time (ms) when this lap passed distance_m, interpolated. None if off the end."""
        if len(self.time_ms) < 2 or distance_m < 0 or distance_m > self.length_m:
            return None
        position = distance_m / self.step_m
        index = min(int(position), len(self.time_ms) - 2)
        fraction = position - index
        return self.time_ms[index] + (self.time_ms[index + 1] - self.time_ms[index]) * fraction

    def to_dict(self) -> Dict[str, object]:
        return {
            "step_m": self.step_m,
            "time_ms": [round(v, 1) for v in self.time_ms],
            "speed_kph": [round(v, 1) for v in self.speed_kph],
            "throttle_pct": [round(v, 1) for v in self.throttle_pct],
            "brake_pct": [round(v, 1) for v in self.brake_pct],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "LapTrace":
        count = len(data["time_ms"])
        return cls(float(data["step_m"]), data["time_ms"], data["speed_kph"],
                   data.get("throttle_pct") or [0.0] * count,
                   data.get("brake_pct") or [0.0] * count)


class LiveLapSamples:
    """Raw samples of the lap being driven now, in the order they arrived."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.distance_m: List[float] = []
        self.time_ms: List[float] = []
        self.speed_kph: List[float] = []
        self.throttle_pct: List[float] = []
        self.brake_pct: List[float] = []

    def __len__(self) -> int:
        return len(self.distance_m)

    def add(self, distance_m: float, time_ms: float, speed: float, throttle: float,
            brake: float) -> None:
        if self.distance_m and distance_m <= self.distance_m[-1]:
            if distance_m > self.distance_m[-1] - FLASHBACK_REWIND_M:
                return  # standing still or a tiny wobble backwards: keep the line monotonic
            keep = bisect_left(self.distance_m, distance_m)   # flashback: forget the rewound part
            for series in (self.distance_m, self.time_ms, self.speed_kph,
                           self.throttle_pct, self.brake_pct):
                del series[keep:]
        self.distance_m.append(distance_m)
        self.time_ms.append(time_ms)
        self.speed_kph.append(speed)
        self.throttle_pct.append(throttle)
        self.brake_pct.append(brake)

    def time_at(self, distance_m: float) -> Optional[float]:
        if not self.distance_m or distance_m < self.distance_m[0] or distance_m > self.distance_m[-1]:
            return None
        index = bisect_left(self.distance_m, distance_m)
        if index == 0 or self.distance_m[index] == distance_m:
            return self.time_ms[index]
        d0, d1 = self.distance_m[index - 1], self.distance_m[index]
        t0, t1 = self.time_ms[index - 1], self.time_ms[index]
        return t0 + (t1 - t0) * (distance_m - d0) / (d1 - d0)

    def to_trace(self, lap_time_ms: Optional[int], length_m: Optional[float],
                 step_m: float = TRACE_STEP_M) -> Optional[LapTrace]:
        """Resample onto the distance grid. Pins the start to (0 m, 0 ms) and the end to
        (track length, lap time) so the trace's total matches the official lap time."""
        return resample_trace(self.distance_m, self.time_ms, self.speed_kph,
                              self.throttle_pct, self.brake_pct, lap_time_ms, length_m, step_m)


def resample_trace(distance_m, time_ms, speed_kph, throttle_pct, brake_pct,
                   lap_time_ms: Optional[int], length_m: Optional[float],
                   step_m: float = TRACE_STEP_M) -> Optional[LapTrace]:
    """Turn raw (distance, time, speed...) samples of one lap into a LapTrace."""
    if len(distance_m) < 2:
        return None
    distances = list(distance_m)
    channels = [list(time_ms), list(speed_kph), list(throttle_pct), list(brake_pct)]
    if distances[0] > 0:
        # Back-fill the line crossing from the first sample's speed. (At a race start the
        # clock is already running when a car crosses the line, so it isn't always 0.)
        speed_mps = channels[1][0] / 3.6
        crossing_ms = channels[0][0] - (distances[0] / speed_mps * 1000 if speed_mps > 1 else 0)
        distances.insert(0, 0.0)
        channels[0].insert(0, max(0.0, crossing_ms))
        for channel in channels[1:]:
            channel.insert(0, channel[0])
    length = float(length_m) if length_m else distances[-1]
    if lap_time_ms and lap_time_ms > channels[0][-1]:
        # Pin the finish: the official lap time at the line (or just past the last sample,
        # if the last sample is already beyond the nominal track length).
        length = max(length, distances[-1] + 0.1)
        distances.append(length)
        channels[0].append(float(lap_time_ms))
        for channel in channels[1:]:
            channel.append(channel[-1])
    points = int(math.ceil(length / step_m)) + 1   # the last point is at or just past the line
    resampled = [[0.0] * points for _ in channels]
    source = 0
    for i in range(points):
        target = i * step_m
        while source < len(distances) - 2 and distances[source + 1] < target:
            source += 1
        d0, d1 = distances[source], distances[source + 1]
        fraction = 0.0 if d1 <= d0 else max(0.0, min(1.0, (target - d0) / (d1 - d0)))
        for channel, out in zip(channels, resampled):
            out[i] = channel[source] + (channel[source + 1] - channel[source]) * fraction
    return LapTrace(step_m, *resampled)


@dataclass
class LapRecord:
    lap_number: int
    lap_time_ms: int
    sector1_time_ms: int
    sector2_time_ms: int
    sector3_time_ms: int
    is_valid: bool
    trace: Optional[LapTrace] = None

    @property
    def sector_times_ms(self) -> Tuple[int, int, int]:
        return self.sector1_time_ms, self.sector2_time_ms, self.sector3_time_ms


class CarLaps:
    """One car's completed laps plus the lap it is driving now."""

    def __init__(self, car_index: int) -> None:
        self.car_index = car_index
        self.reset()

    def reset(self) -> None:
        self.laps: Dict[int, LapRecord] = {}
        self.live = LiveLapSamples()
        self.live_lap_number: Optional[int] = None
        self.live_started_at_line = False
        self.latest: Optional[LapData] = None

    # ---- feeding --------------------------------------------------------------
    def update(self, lap: LapData, telemetry: Optional[CarTelemetryData],
               track_length_m: Optional[float]) -> None:
        previous = self.latest
        if previous is not None and lap.current_lap_number != previous.current_lap_number:
            if lap.current_lap_number > previous.current_lap_number:
                self._finish_lap(previous, lap.last_lap_time_ms, track_length_m)
            else:  # went back a lap: flashback over the line, or a restart
                for number in [n for n in self.laps if n >= lap.current_lap_number]:
                    del self.laps[number]
            self.live.clear()
            self.live_lap_number = None
        self.latest = lap

        if lap.lap_distance_m < 0 or lap.current_lap_number == 0:
            return  # before the line (on the grid, or leaving the pits)
        if self.live_lap_number is None:
            self.live_lap_number = lap.current_lap_number
            self.live_started_at_line = lap.lap_distance_m <= TRACE_MAX_START_M
        speed = throttle = brake = 0.0
        if telemetry is not None:
            speed, throttle, brake = telemetry.speed_kph, telemetry.throttle_pct, telemetry.brake_pct
        self.live.add(lap.lap_distance_m, lap.current_lap_time_ms, speed, throttle, brake)

    def _finish_lap(self, previous: LapData, lap_time_ms: int,
                    track_length_m: Optional[float]) -> None:
        if lap_time_ms <= 0:
            return
        s1, s2 = previous.sector1_time_ms, previous.sector2_time_ms
        s3 = lap_time_ms - s1 - s2 if s1 and s2 and lap_time_ms > s1 + s2 else 0
        trace = None
        if self.live_started_at_line and self.live_lap_number == previous.current_lap_number:
            trace = self.live.to_trace(lap_time_ms, track_length_m)
        existing = self.laps.get(previous.current_lap_number)
        if existing is not None:   # Session History got there first: keep its times
            existing.trace = existing.trace or trace
            return
        self.laps[previous.current_lap_number] = LapRecord(
            lap_number=previous.current_lap_number, lap_time_ms=lap_time_ms,
            sector1_time_ms=s1, sector2_time_ms=s2, sector3_time_ms=s3,
            is_valid=not previous.current_lap_invalid, trace=trace)

    def apply_history(self, history_laps: List[HistoryLap]) -> None:
        """Session History is the game's own record, so its times win. Traces are kept."""
        current = self.latest.current_lap_number if self.latest else None
        for entry in history_laps:
            if current is not None and entry.lap_number >= current:
                continue  # not finished as far as Lap Data is concerned (or rewound)
            record = self.laps.get(entry.lap_number)
            self.laps[entry.lap_number] = LapRecord(
                lap_number=entry.lap_number, lap_time_ms=entry.lap_time_ms,
                sector1_time_ms=entry.sector1_time_ms, sector2_time_ms=entry.sector2_time_ms,
                sector3_time_ms=entry.sector3_time_ms, is_valid=entry.is_valid,
                trace=record.trace if record else None)

    # ---- reading ----------------------------------------------------------------
    def completed_laps(self) -> List[LapRecord]:
        return [self.laps[n] for n in sorted(self.laps)]

    def best_lap(self, needs_trace: bool = False) -> Optional[LapRecord]:
        """Fastest valid lap (optionally only laps with a trace)."""
        candidates = [lap for lap in self.laps.values()
                      if lap.is_valid and (lap.trace is not None or not needs_trace)]
        return min(candidates, key=lambda lap: lap.lap_time_ms) if candidates else None

    def best_sectors_ms(self) -> Tuple[Optional[int], Optional[int], Optional[int]]:
        """Fastest time in each sector over all valid laps."""
        best: List[Optional[int]] = [None, None, None]
        for lap in self.laps.values():
            if not lap.is_valid:
                continue
            for i, value in enumerate(lap.sector_times_ms):
                if value and (best[i] is None or value < best[i]):
                    best[i] = value
        return best[0], best[1], best[2]


class FieldLapTracker:
    """CarLaps for all 22 car slots, fed from the all-car Lap Data and Telemetry packets."""

    def __init__(self) -> None:
        self.cars = [CarLaps(i) for i in range(22)]
        self.sector_start_distances_m: List[Optional[float]] = [None, None]  # where S2 and S3 begin

    def reset(self) -> None:
        for car in self.cars:
            car.reset()
        self.sector_start_distances_m = [None, None]

    def update(self, lap_packet: LapDataPacket, telemetry_packet: Optional[CarTelemetryPacket],
               track_length_m: Optional[float]) -> None:
        player_index = lap_packet.header.player_car_index
        for index, lap in enumerate(lap_packet.cars):
            if lap.raw.result_status not in ACTIVE_RESULT_STATUSES:
                continue
            car = self.cars[index]
            previous = car.latest
            telemetry = None
            if telemetry_packet is not None and index < len(telemetry_packet.cars):
                telemetry = telemetry_packet.cars[index]
            car.update(lap, telemetry, track_length_m)
            if (index == player_index and previous is not None
                    and lap.raw.sector in (1, 2) and previous.raw.sector == lap.raw.sector - 1
                    and lap.current_lap_number == previous.current_lap_number):
                self.sector_start_distances_m[lap.raw.sector - 1] = lap.lap_distance_m

    def apply_history(self, packet: SessionHistoryPacket) -> None:
        if 0 <= packet.car_index < len(self.cars):
            self.cars[packet.car_index].apply_history(packet.laps)

    def active_car_indices(self) -> List[int]:
        return [car.car_index for car in self.cars if car.latest is not None]
