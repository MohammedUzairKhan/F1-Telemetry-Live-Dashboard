"""Things we work out ourselves by watching the data change over time.

The game never sends "laps completed" or "projected tyre life" - these trackers
build them from the stream of packets. State (state.py) owns one of each.
"""
from dataclasses import dataclass
from typing import List, Optional

from packets import LapData, WheelValues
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
