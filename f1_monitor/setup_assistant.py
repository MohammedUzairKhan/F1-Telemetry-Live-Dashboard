"""Setup assistant: watch how the car behaves, then suggest setup changes for a goal.

Two parts:

1. HandlingTracker measures, lap by lap, what the car is doing: lock-ups and wheelspin
   (from the Motion Ex slip ratios), understeer and oversteer on corner entry, mid-corner
   and exit (front against rear slip angles), tyre and brake temperatures, and how much
   of the lap is spent flat out.
2. build_advice turns the last few laps of those measurements into "symptoms" (with a
   severity), then into setup changes. The goal you pick decides which symptoms matter
   most and which fixes are preferred:

   - pace:          a balanced car with tyres in their window, wing level to suit the track
   - tyre_wear:     cooler tyres, even wear front to rear, less sliding and wheelspin
   - driveability:  fewer lock-ups, less wheelspin, no snap oversteer

The suggestions are rules of thumb from how the F1 games' setup options behave, not a
physics model. Make one or two changes at a time, drive a few laps, and see what the
assistant says next: it starts a fresh measurement when it sees the setup change.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from packets import CarSetupData, CarTelemetryData, LapData, MotionExData

# --------------------------------------------------------------------------
# Goals
# --------------------------------------------------------------------------
GOALS: Dict[str, str] = {
    "pace": "Optimised pace",
    "tyre_wear": "Optimised tyre wear",
    "driveability": "Optimised driveability",
}
GOAL_DESCRIPTIONS: Dict[str, str] = {
    "pace": "Fastest lap: balanced car, tyres in their window, wing to suit the track.",
    "tyre_wear": "Longer stints: cooler tyres, even wear, less sliding and wheelspin.",
    "driveability": "Easier to drive: fewer lock-ups, less wheelspin, no snap oversteer.",
}
DEFAULT_GOAL = "pace"

# --------------------------------------------------------------------------
# Thresholds. Tune these to taste.
# --------------------------------------------------------------------------
LOCK_SLIP_RATIO = -0.20           # a wheel turning this much slower than the road = locking
SPIN_SLIP_RATIO = 0.20            # a driven wheel turning this much faster = spinning
MIN_BRAKE_FOR_LOCK_PCT = 10.0
MIN_THROTTLE_FOR_SPIN_PCT = 20.0
EVENT_GAP_S = 0.4                 # a new lock-up / wheelspin event needs this much grip in between
MIN_CORNER_SPEED_KPH = 60.0
MIN_CORNER_STEER = 0.08           # |steering input| above this counts as cornering
ENTRY_BRAKE_PCT = 5.0             # braking while turning = corner entry
EXIT_THROTTLE_PCT = 50.0          # on the power while turning = corner exit
MIN_PHASE_SAMPLES = 60            # about a second of cornering before judging a phase

UNDERSTEER_DEG = 0.8              # front slip angle exceeds rear by this much = understeer
OVERSTEER_DEG = 0.8               # rear exceeds front by this much = oversteer
BALANCE_SEVERE_DEG = 3.0

TYRE_SURFACE_WINDOW_C = (85.0, 105.0)     # roughly where the game's slick tyres work best
WEAR_IMBALANCE_RATIO = 1.25               # one axle wearing 25% faster than the other
POWER_TRACK_FULL_THROTTLE = 0.62          # share of the lap flat out
TWISTY_TRACK_FULL_THROTTLE = 0.42
FRONT_BRAKES_HOT_C = 1050.0

ANALYSIS_LAPS = 3                 # how many recent laps the advice looks at
MIN_LAPS_FOR_ADVICE = 0.5
MAX_SUGGESTIONS = 6


# --------------------------------------------------------------------------
# Measuring: one bucket per lap
# --------------------------------------------------------------------------
@dataclass
class PhaseBalance:
    """Running sum of (front slip angle - rear slip angle) for one cornering phase."""
    total_deg: float = 0.0
    samples: int = 0

    def add(self, value_deg: float) -> None:
        self.total_deg += value_deg
        self.samples += 1

    def merge(self, other: "PhaseBalance") -> None:
        self.total_deg += other.total_deg
        self.samples += other.samples

    @property
    def average_deg(self) -> Optional[float]:
        return self.total_deg / self.samples if self.samples >= MIN_PHASE_SAMPLES else None


@dataclass
class LapHandling:
    """Everything measured during one lap (or part of one)."""
    lap_number: int
    distance_m: float = 0.0
    samples: int = 0
    full_throttle_samples: int = 0
    top_speed_kph: float = 0.0
    front_lockups: int = 0
    rear_lockups: int = 0
    wheelspins: int = 0
    entry: PhaseBalance = field(default_factory=PhaseBalance)
    mid: PhaseBalance = field(default_factory=PhaseBalance)
    exit: PhaseBalance = field(default_factory=PhaseBalance)
    surface_temp_sum: List[float] = field(default_factory=lambda: [0.0] * 4)   # FL FR RL RR
    peak_brake_temp: List[float] = field(default_factory=lambda: [0.0] * 4)

    def merge(self, other: "LapHandling") -> None:
        self.distance_m += other.distance_m
        self.samples += other.samples
        self.full_throttle_samples += other.full_throttle_samples
        self.top_speed_kph = max(self.top_speed_kph, other.top_speed_kph)
        self.front_lockups += other.front_lockups
        self.rear_lockups += other.rear_lockups
        self.wheelspins += other.wheelspins
        self.entry.merge(other.entry)
        self.mid.merge(other.mid)
        self.exit.merge(other.exit)
        for i in range(4):
            self.surface_temp_sum[i] += other.surface_temp_sum[i]
            self.peak_brake_temp[i] = max(self.peak_brake_temp[i], other.peak_brake_temp[i])

    def average_surface_temps(self) -> Optional[List[float]]:
        if not self.samples:
            return None
        return [total / self.samples for total in self.surface_temp_sum]


def _setup_fingerprint(setup: Optional[CarSetupData]) -> Optional[Tuple]:
    if setup is None or setup.is_empty:
        return None
    raw = setup.raw
    # Fuel load drops every lap, so it is left out: only changes made in the garage count.
    return (raw.front_wing, raw.rear_wing, raw.on_throttle, raw.off_throttle,
            round(raw.front_camber, 2), round(raw.rear_camber, 2),
            round(raw.front_toe, 2), round(raw.rear_toe, 2),
            raw.front_suspension, raw.rear_suspension, raw.front_anti_roll_bar,
            raw.rear_anti_roll_bar, raw.front_suspension_height, raw.rear_suspension_height,
            raw.brake_pressure, raw.brake_bias, raw.engine_braking,
            round(raw.front_left_tyre_pressure, 1), round(raw.rear_left_tyre_pressure, 1))


class HandlingTracker:
    """Fed with every Motion Ex packet (about 60 a second, player's car only)."""

    MAX_LAPS_KEPT = 8

    def __init__(self) -> None:
        self.laps: List[LapHandling] = []
        self.setup_changes_seen = 0
        self._setup_fingerprint: Optional[Tuple] = None
        self._previous_time_s: Optional[float] = None
        self._front_locked_since: Optional[float] = None
        self._rear_locked_since: Optional[float] = None
        self._spinning_since: Optional[float] = None
        self._front_last_lock_s = -1e9
        self._rear_last_lock_s = -1e9
        self._last_spin_s = -1e9

    def reset(self) -> None:
        changes = self.setup_changes_seen
        self.__init__()
        self.setup_changes_seen = changes

    def note_setup(self, setup: Optional[CarSetupData]) -> bool:
        """Start measuring afresh when the setup changes. Returns True if it changed."""
        fingerprint = _setup_fingerprint(setup)
        if fingerprint is None:
            return False
        if self._setup_fingerprint is not None and fingerprint != self._setup_fingerprint:
            self.reset()
            self._setup_fingerprint = fingerprint
            self.setup_changes_seen += 1
            return True
        self._setup_fingerprint = fingerprint
        return False

    def _bucket(self, lap_number: int) -> LapHandling:
        if not self.laps or self.laps[-1].lap_number != lap_number:
            self.laps.append(LapHandling(lap_number=lap_number))
            del self.laps[:-self.MAX_LAPS_KEPT]
        return self.laps[-1]

    def update(self, session_time_s: float, motion: MotionExData,
               telemetry: Optional[CarTelemetryData], lap: Optional[LapData]) -> None:
        if telemetry is None or lap is None:
            return
        dt = 0.0
        if self._previous_time_s is not None:
            dt = min(max(session_time_s - self._previous_time_s, 0.0), 0.2)
        self._previous_time_s = session_time_s
        if lap.raw.pit_status != 0:
            return   # pit lane driving says nothing about the setup

        bucket = self._bucket(lap.current_lap_number)
        speed = telemetry.speed_kph
        throttle, brake = telemetry.throttle_pct, telemetry.brake_pct
        bucket.samples += 1
        bucket.distance_m += speed / 3.6 * dt
        bucket.top_speed_kph = max(bucket.top_speed_kph, speed)
        if throttle >= 98.0:
            bucket.full_throttle_samples += 1
        for i, value in enumerate(telemetry.tyre_surface_temperature_c.display_order()):
            bucket.surface_temp_sum[i] += value or 0.0
        for i, value in enumerate(telemetry.brake_temperature_c.display_order()):
            bucket.peak_brake_temp[i] = max(bucket.peak_brake_temp[i], value or 0.0)

        slip = motion.wheel_slip_ratio
        moving = speed > 30
        # ---- lock-ups (each axle) ----
        front_locked = moving and brake >= MIN_BRAKE_FOR_LOCK_PCT and \
            min(slip.front_left, slip.front_right) <= LOCK_SLIP_RATIO
        rear_locked = moving and brake >= MIN_BRAKE_FOR_LOCK_PCT and \
            min(slip.rear_left, slip.rear_right) <= LOCK_SLIP_RATIO
        if front_locked:
            if session_time_s - self._front_last_lock_s > EVENT_GAP_S:
                bucket.front_lockups += 1
            self._front_last_lock_s = session_time_s
        if rear_locked:
            if session_time_s - self._rear_last_lock_s > EVENT_GAP_S:
                bucket.rear_lockups += 1
            self._rear_last_lock_s = session_time_s
        # ---- wheelspin (rear wheels drive) ----
        spinning = moving and throttle >= MIN_THROTTLE_FOR_SPIN_PCT and \
            max(slip.rear_left, slip.rear_right) >= SPIN_SLIP_RATIO
        if spinning:
            if session_time_s - self._last_spin_s > EVENT_GAP_S:
                bucket.wheelspins += 1
            self._last_spin_s = session_time_s

        # ---- balance in corners ----
        if speed >= MIN_CORNER_SPEED_KPH and abs(telemetry.steer) >= MIN_CORNER_STEER:
            angles = motion.wheel_slip_angle_rad
            front = (abs(angles.front_left) + abs(angles.front_right)) / 2
            rear = (abs(angles.rear_left) + abs(angles.rear_right)) / 2
            balance_deg = (front - rear) * 57.2958   # + understeer, - oversteer
            if brake >= ENTRY_BRAKE_PCT:
                bucket.entry.add(balance_deg)
            elif throttle >= EXIT_THROTTLE_PCT:
                bucket.exit.add(balance_deg)
            else:
                bucket.mid.add(balance_deg)

    def recent(self, laps: int = ANALYSIS_LAPS) -> Optional[LapHandling]:
        """The last few laps merged into one, or None if nothing has been measured."""
        if not self.laps:
            return None
        combined = LapHandling(lap_number=self.laps[-1].lap_number)
        for bucket in self.laps[-(laps + 1):]:   # the lap in progress plus `laps` before it
            combined.merge(bucket)
        return combined


# --------------------------------------------------------------------------
# Setup parameters the assistant can change
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class SetupParameter:
    key: str
    label: str
    step: float            # one click in the setup screen
    minimum: float
    maximum: float
    decimals: int = 0
    unit: str = ""
    max_steps: int = 3     # never suggest more than this many clicks at once

    def current_value(self, setup: Optional[CarSetupData]) -> Optional[float]:
        if setup is None or setup.is_empty:
            return None
        if self.key == "front_tyre_pressure":
            p = setup.tyre_pressure_psi
            return (p.front_left + p.front_right) / 2
        if self.key == "rear_tyre_pressure":
            p = setup.tyre_pressure_psi
            return (p.rear_left + p.rear_right) / 2
        return float(getattr(setup, self.key))

    def format(self, value: Optional[float]) -> str:
        if value is None:
            return "--"
        return f"{value:.{self.decimals}f}{self.unit}"


# Ranges are roughly those of the F1 25 setup screen; values are clamped to them.
PARAMETERS: Dict[str, SetupParameter] = {p.key: p for p in [
    SetupParameter("front_wing", "Front wing", 1, 0, 50),
    SetupParameter("rear_wing", "Rear wing", 1, 0, 50),
    SetupParameter("diff_on_throttle_pct", "Differential on throttle", 5, 10, 100, unit="%"),
    SetupParameter("diff_off_throttle_pct", "Differential off throttle", 5, 10, 100, unit="%"),
    SetupParameter("front_camber_deg", "Front camber", 0.1, -3.5, -2.5, decimals=2, unit="°"),
    SetupParameter("rear_camber_deg", "Rear camber", 0.1, -2.2, -0.7, decimals=2, unit="°"),
    SetupParameter("front_toe_deg", "Front toe-out", 0.01, 0.0, 0.5, decimals=2, unit="°"),
    SetupParameter("rear_toe_deg", "Rear toe-in", 0.01, 0.0, 0.5, decimals=2, unit="°"),
    SetupParameter("front_suspension", "Front suspension", 1, 1, 41),
    SetupParameter("rear_suspension", "Rear suspension", 1, 1, 41),
    SetupParameter("front_anti_roll_bar", "Front anti-roll bar", 1, 1, 21),
    SetupParameter("rear_anti_roll_bar", "Rear anti-roll bar", 1, 1, 21),
    SetupParameter("brake_pressure_pct", "Brake pressure", 1, 80, 100, unit="%", max_steps=5),
    SetupParameter("brake_bias_pct", "Front brake bias", 1, 50, 70, unit="%"),
    SetupParameter("engine_braking_pct", "Engine braking", 10, 0, 100, unit="%", max_steps=2),
    SetupParameter("front_tyre_pressure", "Front tyre pressures", 0.1, 22.5, 29.5,
                   decimals=1, unit=" psi", max_steps=8),
    SetupParameter("rear_tyre_pressure", "Rear tyre pressures", 0.1, 20.5, 26.5,
                   decimals=1, unit=" psi", max_steps=8),
]}


# --------------------------------------------------------------------------
# Symptoms: what the measurements say is wrong (or worth exploiting)
# --------------------------------------------------------------------------
@dataclass
class Symptom:
    key: str
    severity: float        # 0 (barely) to 1 (clearly)
    description: str


def _scaled(value: float, start: float, full: float) -> float:
    """0 at `start`, 1 at `full`, clamped (works for falling scales too)."""
    if full == start:
        return 1.0
    return max(0.0, min(1.0, (value - start) / (full - start)))


def find_symptoms(handling: LapHandling, laps_covered: float,
                  wear_per_lap: Optional[List[float]]) -> List[Symptom]:
    """wear_per_lap: % per lap for FL FR RL RR, or None if not known yet."""
    found: List[Symptom] = []
    per_lap = max(laps_covered, 0.2)

    # Lock-ups and wheelspin, as events per lap
    for key, count, what in (("front_lockups", handling.front_lockups, "front lock-ups"),
                             ("rear_lockups", handling.rear_lockups, "rear lock-ups"),
                             ("wheelspin", handling.wheelspins, "wheelspin moments")):
        rate = count / per_lap
        if rate >= 0.3:
            found.append(Symptom(key, 0.3 + 0.7 * _scaled(rate, 0.3, 3.0),
                                 f"{rate:.1f} {what} per lap"))

    # Balance per cornering phase
    for phase_name, phase in (("entry", handling.entry), ("mid", handling.mid),
                              ("exit", handling.exit)):
        balance = phase.average_deg
        if balance is None:
            continue
        label = {"entry": "on corner entry", "mid": "mid-corner", "exit": "on corner exit"}[phase_name]
        if balance >= UNDERSTEER_DEG:
            found.append(Symptom(f"{phase_name}_understeer",
                                 0.3 + 0.7 * _scaled(balance, UNDERSTEER_DEG, BALANCE_SEVERE_DEG),
                                 f"understeer {label} (fronts slide {balance:.1f}° more than rears)"))
        elif balance <= -OVERSTEER_DEG:
            found.append(Symptom(f"{phase_name}_oversteer",
                                 0.3 + 0.7 * _scaled(-balance, OVERSTEER_DEG, BALANCE_SEVERE_DEG),
                                 f"oversteer {label} (rears slide {-balance:.1f}° more than fronts)"))

    # Tyre temperatures per axle
    temps = handling.average_surface_temps()
    if temps:
        low, high = TYRE_SURFACE_WINDOW_C
        for axle, pair in (("front", temps[0:2]), ("rear", temps[2:4])):
            average = sum(pair) / 2
            if average > high:
                found.append(Symptom(f"{axle}_tyres_hot", 0.3 + 0.7 * _scaled(average, high, high + 15),
                                     f"{axle} tyres running hot ({average:.0f} °C surface average)"))
            elif 0 < average < low:
                found.append(Symptom(f"{axle}_tyres_cold", 0.3 + 0.7 * _scaled(average, low, low - 20),
                                     f"{axle} tyres running cold ({average:.0f} °C surface average)"))

    # Wear front against rear
    if wear_per_lap and all(w is not None for w in wear_per_lap):
        front = (wear_per_lap[0] + wear_per_lap[1]) / 2
        rear = (wear_per_lap[2] + wear_per_lap[3]) / 2
        if front > 0.01 and rear > 0.01:
            if front / rear >= WEAR_IMBALANCE_RATIO:
                found.append(Symptom("front_wear_faster", 0.3 + 0.7 * _scaled(front / rear, 1.25, 2.0),
                                     f"fronts wearing faster ({front:.2f} vs {rear:.2f} % per lap)"))
            elif rear / front >= WEAR_IMBALANCE_RATIO:
                found.append(Symptom("rear_wear_faster", 0.3 + 0.7 * _scaled(rear / front, 1.25, 2.0),
                                     f"rears wearing faster ({rear:.2f} vs {front:.2f} % per lap)"))

    # Brakes
    front_brake_peak = max(handling.peak_brake_temp[0:2])
    if front_brake_peak >= FRONT_BRAKES_HOT_C:
        found.append(Symptom("front_brakes_hot", _scaled(front_brake_peak, FRONT_BRAKES_HOT_C, 1250),
                             f"front brakes peaking at {front_brake_peak:.0f} °C"))

    # What kind of track this is (only meaningful over most of a lap)
    if handling.samples and laps_covered >= 0.8:
        flat_out = handling.full_throttle_samples / handling.samples
        if flat_out >= POWER_TRACK_FULL_THROTTLE:
            found.append(Symptom("power_track", 0.3 + 0.7 * _scaled(flat_out, 0.62, 0.8),
                                 f"{flat_out:.0%} of the lap flat out: top speed matters"))
        elif flat_out <= TWISTY_TRACK_FULL_THROTTLE:
            found.append(Symptom("twisty_track", 0.3 + 0.7 * _scaled(flat_out, 0.42, 0.25),
                                 f"only {flat_out:.0%} of the lap flat out: downforce matters"))
    return found


# --------------------------------------------------------------------------
# Rules: symptom -> setup changes (in clicks), weighted by goal
# --------------------------------------------------------------------------
# How much each goal cares about each symptom. Missing = ignored for that goal.
GOAL_WEIGHTS: Dict[str, Dict[str, float]] = {
    "pace": {
        "entry_understeer": 1.0, "mid_understeer": 1.0, "exit_understeer": 1.0,
        "entry_oversteer": 1.0, "mid_oversteer": 1.0, "exit_oversteer": 1.0,
        "front_tyres_hot": 0.7, "rear_tyres_hot": 0.7,
        "front_tyres_cold": 0.9, "rear_tyres_cold": 0.9,
        "front_lockups": 0.7, "rear_lockups": 0.7, "wheelspin": 0.7,
        "power_track": 0.8, "twisty_track": 0.8,
        "front_brakes_hot": 0.3,
    },
    "tyre_wear": {
        "front_tyres_hot": 1.0, "rear_tyres_hot": 1.0,
        "front_wear_faster": 1.0, "rear_wear_faster": 1.0,
        "wheelspin": 0.9, "front_lockups": 0.8, "rear_lockups": 0.8,
        "mid_understeer": 0.7, "exit_oversteer": 0.7, "entry_oversteer": 0.5,
        "entry_understeer": 0.5, "exit_understeer": 0.4, "mid_oversteer": 0.5,
        "front_tyres_cold": 0.4, "rear_tyres_cold": 0.4,
        "front_brakes_hot": 0.3,
    },
    "driveability": {
        "front_lockups": 1.0, "rear_lockups": 1.0, "wheelspin": 1.0,
        "entry_oversteer": 0.9, "exit_oversteer": 0.9, "mid_oversteer": 0.7,
        "entry_understeer": 0.5, "mid_understeer": 0.5, "exit_understeer": 0.4,
        "front_tyres_cold": 0.6, "rear_tyres_cold": 0.6,
        "front_brakes_hot": 0.5,
    },
}

# Not problems: things about the track worth adjusting for once the car is sorted.
OPPORTUNITIES = {"power_track", "twisty_track"}

Change = Tuple[str, float]   # (parameter key, clicks: + raises the value, - lowers it)

# The same symptom can be fixed differently depending on the goal: e.g. hot tyres are fixed
# with pressures only for pace (camber is grip), but with camber and toe too for tyre wear.
RULES: Dict[str, Dict[str, List[Change]]] = {
    "front_lockups": {
        "pace": [("brake_bias_pct", -1)],
        "*": [("brake_bias_pct", -1), ("brake_pressure_pct", -3)],
    },
    "rear_lockups": {
        "*": [("brake_bias_pct", +1), ("engine_braking_pct", -1), ("diff_off_throttle_pct", +1)],
    },
    "wheelspin": {
        "pace": [("diff_on_throttle_pct", -1), ("rear_anti_roll_bar", -1)],
        "tyre_wear": [("diff_on_throttle_pct", -1), ("rear_anti_roll_bar", -1),
                      ("rear_suspension", -2)],
        "*": [("diff_on_throttle_pct", -2), ("rear_suspension", -2), ("rear_anti_roll_bar", -1),
              ("rear_wing", +1)],
    },
    "entry_understeer": {
        "*": [("diff_off_throttle_pct", -1), ("front_wing", +1), ("front_anti_roll_bar", -1)],
    },
    "entry_oversteer": {
        "*": [("diff_off_throttle_pct", +1), ("engine_braking_pct", -1), ("brake_bias_pct", +1)],
    },
    "mid_understeer": {
        "*": [("front_wing", +1), ("front_anti_roll_bar", -1), ("front_suspension", -2)],
    },
    "mid_oversteer": {
        "*": [("rear_wing", +1), ("rear_anti_roll_bar", -1), ("front_anti_roll_bar", +1)],
    },
    "exit_understeer": {
        "*": [("diff_on_throttle_pct", +1), ("front_wing", +1)],
    },
    "exit_oversteer": {
        "*": [("diff_on_throttle_pct", -1), ("rear_wing", +1), ("rear_suspension", -2)],
    },
    "front_tyres_hot": {
        "pace": [("front_tyre_pressure", -6)],
        "*": [("front_tyre_pressure", -6), ("front_camber_deg", +1), ("front_toe_deg", -1)],
    },
    "rear_tyres_hot": {
        "pace": [("rear_tyre_pressure", -6)],
        "*": [("rear_tyre_pressure", -6), ("rear_camber_deg", +1), ("rear_toe_deg", -1),
              ("rear_anti_roll_bar", -1)],
    },
    "front_tyres_cold": {
        "pace": [("front_tyre_pressure", +6), ("front_camber_deg", -1)],
        "*": [("front_tyre_pressure", +6)],
    },
    "rear_tyres_cold": {
        "pace": [("rear_tyre_pressure", +6), ("rear_camber_deg", -1)],
        "*": [("rear_tyre_pressure", +6)],
    },
    "front_wear_faster": {
        "*": [("front_camber_deg", +1), ("front_toe_deg", -1), ("front_anti_roll_bar", -1),
              ("front_tyre_pressure", -4)],
    },
    "rear_wear_faster": {
        "*": [("diff_on_throttle_pct", -1), ("rear_camber_deg", +1), ("rear_toe_deg", -1),
              ("rear_anti_roll_bar", -1), ("rear_tyre_pressure", -4)],
    },
    "front_brakes_hot": {
        "*": [("brake_bias_pct", -1)],
    },
    # Track character: only used for pace. Both wings move together to keep the balance.
    "power_track": {
        "pace": [("front_wing", -2), ("rear_wing", -2)],
    },
    "twisty_track": {
        "pace": [("front_wing", +2), ("rear_wing", +2)],
    },
}

# Why each kind of change helps, shown next to the suggestion.
EFFECTS: Dict[Tuple[str, int], str] = {
    ("front_wing", +1): "more front grip", ("front_wing", -1): "less drag, more top speed",
    ("rear_wing", +1): "more rear stability and traction", ("rear_wing", -1): "less drag, more top speed",
    ("diff_on_throttle_pct", -1): "smoother power delivery on exit",
    ("diff_on_throttle_pct", +1): "more drive and rotation on exit",
    ("diff_off_throttle_pct", +1): "more stable on turn-in",
    ("diff_off_throttle_pct", -1): "more rotation on turn-in",
    ("front_camber_deg", +1): "flatter front tyres: less heat and wear",
    ("front_camber_deg", -1): "more front cornering grip and heat",
    ("rear_camber_deg", +1): "flatter rear tyres: less heat and wear, better traction",
    ("rear_camber_deg", -1): "more rear cornering grip and heat",
    ("front_toe_deg", -1): "less front scrub and heat",
    ("rear_toe_deg", -1): "less rear scrub and heat",
    ("front_suspension", -1): "softer front: more mechanical grip",
    ("rear_suspension", -1): "softer rear: more traction",
    ("front_anti_roll_bar", -1): "softer front: more front grip mid-corner",
    ("front_anti_roll_bar", +1): "stiffer front: calmer rear",
    ("rear_anti_roll_bar", -1): "softer rear: more rear grip and traction",
    ("brake_pressure_pct", -1): "less force at the wheels: harder to lock",
    ("brake_bias_pct", -1): "moves braking rearward: fronts lock less",
    ("brake_bias_pct", +1): "moves braking forward: rears lock less",
    ("engine_braking_pct", -1): "less rear braking from the engine",
    ("front_tyre_pressure", -1): "cooler fronts, bigger contact patch",
    ("front_tyre_pressure", +1): "warms the fronts up",
    ("rear_tyre_pressure", -1): "cooler rears, bigger contact patch",
    ("rear_tyre_pressure", +1): "warms the rears up",
}


@dataclass
class Suggestion:
    parameter: SetupParameter
    clicks: int
    current: Optional[float]
    suggested: Optional[float]
    reasons: List[str]
    score: float
    at_limit: bool = False

    @property
    def change_text(self) -> str:
        p = self.parameter
        delta = self.clicks * p.step
        delta_text = f"{delta:+.{p.decimals}f}{p.unit}"
        if self.current is None:
            return f"{delta_text} ({self.clicks:+d} click{'s' if abs(self.clicks) != 1 else ''})"
        return f"{p.format(self.current)} -> {p.format(self.suggested)} ({delta_text})"

    @property
    def effect(self) -> str:
        return EFFECTS.get((self.parameter.key, 1 if self.clicks > 0 else -1), "")


@dataclass
class SetupAdvice:
    goal: str
    ready: bool
    message: str
    laps_covered: float = 0.0
    symptoms: List[Symptom] = field(default_factory=list)
    suggestions: List[Suggestion] = field(default_factory=list)
    setup: Optional[CarSetupData] = None
    stats: Dict[str, Optional[float]] = field(default_factory=dict)


def _suggestions_for(goal: str, symptoms: List[Symptom],
                     setup: Optional[CarSetupData]) -> List[Suggestion]:
    weights = GOAL_WEIGHTS[goal]
    totals: Dict[str, float] = {}
    reasons: Dict[str, List[Tuple[float, str]]] = {}
    # Problems first, then opportunities (track character), which never undo a fix:
    # e.g. on a power track with oversteer, the rear wing is not lowered.
    ordered_symptoms = sorted(symptoms, key=lambda s: s.key in OPPORTUNITIES)
    for symptom in ordered_symptoms:
        weight = weights.get(symptom.key)
        rule = RULES.get(symptom.key, {})
        changes = rule.get(goal, rule.get("*"))
        if not weight or not changes:
            continue
        strength = weight * symptom.severity
        for key, clicks in changes:
            if symptom.key in OPPORTUNITIES and totals.get(key, 0.0) * clicks < 0:
                continue
            totals[key] = totals.get(key, 0.0) + clicks * strength
            reasons.setdefault(key, []).append((strength, symptom.description))

    suggestions = []
    for key, total in totals.items():
        parameter = PARAMETERS[key]
        clicks = int(round(total))
        if clicks == 0 and abs(total) >= 0.35:      # a clear, if mild, signal: one click
            clicks = 1 if total > 0 else -1
        clicks = max(-parameter.max_steps, min(parameter.max_steps, clicks))
        if clicks == 0:
            continue    # the symptoms pull this setting both ways, or only weakly
        current = parameter.current_value(setup)
        suggested = None
        at_limit = False
        if current is not None:
            target = current + clicks * parameter.step
            suggested = max(parameter.minimum, min(parameter.maximum, target))
            suggested = round(suggested, parameter.decimals)
            if abs(suggested - current) < parameter.step / 2:
                at_limit = True    # already as far as it goes
            else:
                clicks = int(round((suggested - current) / parameter.step))
        ordered = [text for _, text in sorted(reasons[key], key=lambda pair: -pair[0])]
        # Rank by the most important problem the change addresses, plus a bonus for each
        # other problem it also helps with.
        strengths = sorted((strength for strength, _ in reasons[key]), reverse=True)
        score = strengths[0] + 0.25 * sum(strengths[1:]) + 0.01 * abs(total)
        suggestions.append(Suggestion(parameter, clicks, current, suggested,
                                      list(dict.fromkeys(ordered)), score, at_limit))
    suggestions.sort(key=lambda s: (s.at_limit, -s.score))
    return [s for s in suggestions if not s.at_limit][:MAX_SUGGESTIONS] + \
        [s for s in suggestions if s.at_limit][:2]


def build_advice(goal: str, tracker: HandlingTracker, setup: Optional[CarSetupData],
                 track_length_m: Optional[float],
                 wear_per_lap: Optional[List[float]]) -> SetupAdvice:
    if goal not in GOALS:
        goal = DEFAULT_GOAL
    if setup is not None and setup.is_empty:
        setup = None
    handling = tracker.recent()
    if handling is None:
        return SetupAdvice(goal, False, "Waiting for Motion Ex packets (the per-wheel slip data). "
                                        "Drive a few corners.", setup=setup)
    lap_length = track_length_m or 5000.0
    laps_covered = handling.distance_m / lap_length
    stats = {
        "front_lockups": handling.front_lockups, "rear_lockups": handling.rear_lockups,
        "wheelspins": handling.wheelspins,
        "entry_balance_deg": handling.entry.average_deg, "mid_balance_deg": handling.mid.average_deg,
        "exit_balance_deg": handling.exit.average_deg,
        "full_throttle_share": (handling.full_throttle_samples / handling.samples
                                if handling.samples else None),
        "top_speed_kph": handling.top_speed_kph,
    }
    temps = handling.average_surface_temps()
    if temps:
        stats.update({f"surface_temp_{w}_c": t for w, t in zip(("fl", "fr", "rl", "rr"), temps)})
    if laps_covered < MIN_LAPS_FOR_ADVICE:
        return SetupAdvice(goal, False,
                           f"Collecting data: {laps_covered:.1f} / {MIN_LAPS_FOR_ADVICE:.1f} laps "
                           f"driven{' since the setup changed' if tracker.setup_changes_seen else ''}.",
                           laps_covered=laps_covered, setup=setup, stats=stats)
    symptoms = find_symptoms(handling, laps_covered, wear_per_lap)
    symptoms.sort(key=lambda s: -s.severity * GOAL_WEIGHTS[goal].get(s.key, 0.1))
    suggestions = _suggestions_for(goal, symptoms, setup)
    if suggestions and not suggestions[0].at_limit:
        message = (f"Based on the last {laps_covered:.1f} laps. Try the top one or two changes, "
                   f"then drive again.")
    elif symptoms:
        message = "Nothing this goal needs to change. The other findings are listed for reference."
    else:
        message = "The car looks well balanced for this goal. No changes suggested."
    if setup is None:
        message += " (No Car Setups packet yet, so changes are shown in clicks.)"
    return SetupAdvice(goal, True, message, laps_covered, symptoms, suggestions, setup, stats)


class SetupAssistant:
    """What TelemetryState owns: the chosen goal and the handling measurements."""

    def __init__(self) -> None:
        self.goal = DEFAULT_GOAL
        self.tracker = HandlingTracker()

    def reset(self) -> None:
        self.tracker.reset()

    def set_goal(self, goal: str) -> None:
        if goal not in GOALS:
            raise ValueError(f"unknown goal {goal!r}; choose from {', '.join(GOALS)}")
        self.goal = goal

    def cycle_goal(self) -> None:
        keys = list(GOALS)
        self.goal = keys[(keys.index(self.goal) + 1) % len(keys)]
