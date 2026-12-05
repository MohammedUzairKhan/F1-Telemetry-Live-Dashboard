"""Live track map, built from telemetry. Only Melbourne (Albert Park) for now.

Where everything comes from:
  * The track outline: every car's world position (Motion packet) put in 5 m bins by
    that car's lap distance (Lap Data), averaged over cars and laps.
  * Sectors: where your car's 'sector' field in Lap Data changes from S1 to S2 and S2 to
    S3 (FieldLapTracker.sector_start_distances_m). Nothing is hard-coded.
  * Corners: worked out from one of your complete laps (your fastest, valid if possible):
    where the track bends (heading change of the positions), helped by where you slow
    down. Each corner gets its apex (slowest point), direction (from your steering),
    braking point, minimum speed and gear, and is numbered in lap order.

The map is drawn top-down from the X and Z positions. Whether the game's axes come out
mirrored is checked against your steering: if corners you steer right into turn left on
the map, the map is flipped.
"""
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

MELBOURNE_TRACK_ID = 0
SUPPORTED_TRACKS = {MELBOURNE_TRACK_ID: "Melbourne (Albert Park)"}

BIN_M = 5.0                       # map resolution along the lap
MIN_LAP_COVERAGE = 0.9            # share of bins a lap needs to count as complete
OUTLINE_SAMPLES_PER_BIN = 40      # stop averaging a bin after this many samples

# Corner detection thresholds
CORNER_MIN_CURVATURE = 1 / 350.0  # 1/m: bends tighter than a 350 m radius
CORNER_MIN_TURN_DEG = 15.0        # ignore kinks that turn less than this overall
CORNER_MIN_LENGTH_M = 15.0
CORNER_MERGE_GAP_M = 20.0         # same-direction bends closer than this are one corner
SPEED_DIP_KPH = 25.0              # a slowdown this big is a corner even if the bend is gentle
STEER_DIRECTION_MIN = 0.02        # steering below this doesn't say which way a corner goes
BRAKE_ON = 0.2                    # brake pedal (0-1) counted as braking
BRAKE_SEARCH_M = 500.0            # look this far before the apex for the braking point


@dataclass
class LapProfile:
    """One lap of your car in BIN_M bins: what you were doing at each point."""
    bins: int
    speed_kph: List[Optional[float]] = field(default_factory=list)
    brake: List[Optional[float]] = field(default_factory=list)
    throttle: List[Optional[float]] = field(default_factory=list)
    steer: List[Optional[float]] = field(default_factory=list)
    gear: List[Optional[int]] = field(default_factory=list)
    lap_number: Optional[int] = None
    lap_time_ms: Optional[int] = None
    valid: bool = True

    def __post_init__(self) -> None:
        for name in ("speed_kph", "brake", "throttle", "steer", "gear"):
            if not getattr(self, name):
                setattr(self, name, [None] * self.bins)

    def coverage(self) -> float:
        return sum(v is not None for v in self.speed_kph) / self.bins if self.bins else 0.0

    def min_speed_between(self, start_bin: int, end_bin: int) -> Optional[float]:
        values = [self.speed_kph[i % self.bins] for i in range(start_bin, end_bin + 1)]
        values = [v for v in values if v is not None]
        return min(values) if values else None


@dataclass
class Corner:
    number: int
    start_m: float
    apex_m: float
    end_m: float
    direction: str                 # "L" or "R"
    turn_deg: float                # how much the track turns through it
    min_speed_kph: Optional[float]
    entry_speed_kph: Optional[float]
    brake_point_m: Optional[float]  # None when taken without braking
    gear: Optional[int]
    sector: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "number": self.number, "start_m": round(self.start_m, 1),
            "apex_m": round(self.apex_m, 1), "end_m": round(self.end_m, 1),
            "direction": self.direction, "turn_deg": round(self.turn_deg),
            "min_speed_kph": _round(self.min_speed_kph), "entry_speed_kph": _round(self.entry_speed_kph),
            "brake_point_m": _round(self.brake_point_m), "gear": self.gear, "sector": self.sector,
        }


def _round(value: Optional[float], decimals: int = 0):
    if value is None:
        return None
    return round(value, decimals) if decimals else int(round(value))


# --------------------------------------------------------------------------
# Pure helpers (no state): easy to test on their own
# --------------------------------------------------------------------------
def fill_gaps(values: Sequence[Optional[float]]) -> Optional[List[float]]:
    """Linear interpolation over missing bins, wrapping round the lap."""
    n = len(values)
    known = [i for i, v in enumerate(values) if v is not None]
    if not known:
        return None
    out = [0.0] * n
    for k, i in enumerate(known):
        j = known[(k + 1) % len(known)]
        gap = (j - i) % n or n
        for step in range(gap):
            f = step / gap
            out[(i + step) % n] = values[i] * (1 - f) + values[j] * f
    return out


def smooth(values: List[float], half_window: int) -> List[float]:
    """Moving average, wrapping round the lap."""
    n = len(values)
    if half_window <= 0 or n == 0:
        return list(values)
    width = 2 * half_window + 1
    total = sum(values[i % n] for i in range(-half_window, half_window + 1))
    out = []
    for i in range(n):
        out.append(total / width)
        total += values[(i + half_window + 1) % n] - values[(i - half_window) % n]
    return out


def signed_curvature(xs: List[float], zs: List[float], half_window: int = 3) -> List[float]:
    """1/m at each bin; + = turning clockwise in a map drawn with x right and z down."""
    n = len(xs)
    out = []
    for i in range(n):
        a, c = (i - half_window) % n, (i + half_window) % n
        h1 = math.atan2(zs[i] - zs[a], xs[i] - xs[a])
        h2 = math.atan2(zs[c] - zs[i], xs[c] - xs[i])
        turn = (h2 - h1 + math.pi) % (2 * math.pi) - math.pi
        out.append(turn / (half_window * BIN_M))
    return out


def detect_corners(profile: LapProfile, xs: List[float], zs: List[float],
                   sector_starts_m: Sequence[Optional[float]] = (None, None)
                   ) -> Tuple[List[Corner], bool]:
    """Find the corners of a lap. Returns (corners in lap order, map_is_mirrored).

    xs/zs are the outline (one point per bin, gaps already filled).
    """
    n = profile.bins
    speed = fill_gaps(profile.speed_kph)
    if speed is None or n < 20:
        return [], False
    speed = smooth(speed, 2)
    steer = smooth(fill_gaps(profile.steer) or [0.0] * n, 3)
    brake = fill_gaps(profile.brake) or [0.0] * n
    curvature = smooth(signed_curvature(xs, zs), 2)

    # Work from the fastest point (surely a straight) so no corner wraps round the end.
    offset = max(range(n), key=lambda i: speed[i])
    order = [(offset + k) % n for k in range(n)]

    def bending(i: int) -> int:
        """+1 / -1 for a bend right / left on the map, 0 for straight."""
        k = curvature[i]
        return 0 if abs(k) < CORNER_MIN_CURVATURE else (1 if k > 0 else -1)

    # 1. runs of bins that bend the same way
    regions: List[List[int]] = []   # [first k, last k, sign]
    for k, i in enumerate(order):
        sign = bending(i)
        if sign == 0:
            continue
        if regions and regions[-1][2] == sign and k - regions[-1][1] <= CORNER_MERGE_GAP_M / BIN_M:
            regions[-1][1] = k
        else:
            regions.append([k, k, sign])

    # 2. big slowdowns that the bend test missed (a tight corner with a short, sharp turn)
    for k in range(1, n - 1):
        i = order[k]
        if not (speed[i] <= speed[order[k - 1]] and speed[i] < speed[order[k + 1]]):
            continue
        before = max(speed[order[j]] for j in range(max(0, k - int(400 / BIN_M)), k))
        if before - speed[i] < SPEED_DIP_KPH:
            continue
        if any(r[0] - 2 <= k <= r[1] + 2 for r in regions):
            continue
        sign = 1 if steer[i] >= 0 else -1
        regions.append([max(0, k - 2), min(n - 1, k + 2), sign])
    regions.sort()

    found = []
    mirror_votes = 0
    previous_last = 0
    for first, last, sign in regions:
        length_m = (last - first + 1) * BIN_M
        turn_deg = abs(math.degrees(sum(curvature[order[k]] for k in range(first, last + 1)) * BIN_M))
        is_dip = (max(speed[order[j]] for j in range(max(0, first - int(400 / BIN_M)), first + 1))
                  - min(speed[order[k]] for k in range(first, last + 1))) >= SPEED_DIP_KPH
        if not is_dip and (length_m < CORNER_MIN_LENGTH_M or turn_deg < CORNER_MIN_TURN_DEG):
            continue
        apex_k = min(range(first, last + 1), key=lambda k: speed[order[k]])
        # Flat-out bends have no speed minimum to speak of: use the tightest point instead.
        if max(speed[order[k]] for k in range(first, last + 1)) - speed[order[apex_k]] < 3:
            apex_k = max(range(first, last + 1), key=lambda k: abs(curvature[order[k]]))
        apex = order[apex_k]
        mean_steer = sum(steer[order[k]] for k in range(first, last + 1)) / (last - first + 1)
        if abs(mean_steer) >= STEER_DIRECTION_MIN:
            steer_sign = 1 if mean_steer > 0 else -1
            mirror_votes += 1 if steer_sign != sign else -1
        else:
            steer_sign = None
        # braking point: start of the last braking run before the apex (after the last corner)
        brake_point = None
        k = apex_k
        limit = max(0, previous_last, apex_k - int(BRAKE_SEARCH_M / BIN_M))
        previous_last = last
        while k > limit and brake[order[k]] < BRAKE_ON:
            k -= 1
        if brake[order[k]] >= BRAKE_ON and k > limit:
            while k > limit and brake[order[k - 1]] >= BRAKE_ON:
                k -= 1
            brake_point = order[k] * BIN_M
        entry_from = max(0, first - int(300 / BIN_M))
        entry_speed = max(speed[order[j]] for j in range(entry_from, first + 1))
        gear = profile.gear[apex]
        found.append((steer_sign, sign, Corner(
            number=0, start_m=order[first] * BIN_M, apex_m=apex * BIN_M, end_m=order[last] * BIN_M,
            direction="",
            turn_deg=turn_deg, min_speed_kph=speed[apex], entry_speed_kph=entry_speed,
            brake_point_m=brake_point, gear=gear, sector=sector_of(apex * BIN_M, sector_starts_m))))

    # Your steering says which way a corner really goes. Where it disagrees with the
    # map's bends for most corners, the map is mirrored (the game's axes are flipped).
    mirrored = mirror_votes > 0
    corners: List[Corner] = []
    for steer_sign, map_sign, corner in found:
        true_sign = steer_sign if steer_sign is not None else (-map_sign if mirrored else map_sign)
        corner.direction = "R" if true_sign > 0 else "L"
        corners.append(corner)
    corners.sort(key=lambda c: c.apex_m)
    for number, corner in enumerate(corners, start=1):
        corner.number = number
    return corners, mirrored


def sector_of(distance_m: float, sector_starts_m: Sequence[Optional[float]]) -> str:
    s2, s3 = (list(sector_starts_m) + [None, None])[:2]
    if s3 is not None and distance_m >= s3:
        return "S3"
    if s2 is not None and distance_m >= s2:
        return "S2"
    return "S1" if s2 is not None else ""


# --------------------------------------------------------------------------
# The live map
# --------------------------------------------------------------------------
class TrackMap:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.track_id: Optional[int] = None
        self.length_m: Optional[float] = None
        self.bins = 0
        self._sum_x: List[float] = []
        self._sum_z: List[float] = []
        self._count: List[int] = []
        self.current: Optional[LapProfile] = None
        self.best: Optional[LapProfile] = None
        self.last: Optional[LapProfile] = None
        self.corners: List[Corner] = []
        self.mirrored = False
        self._corners_from: Optional[int] = None    # lap number the corners came from
        self._player_lap_number: Optional[int] = None
        self._player_lap_invalid = False

    # ---- setup ---------------------------------------------------------------
    @property
    def supported(self) -> bool:
        return self.track_id in SUPPORTED_TRACKS

    @property
    def track_name(self) -> str:
        if self.track_id is None:
            return ""
        return SUPPORTED_TRACKS.get(self.track_id, f"track ID {self.track_id}")

    def set_track(self, track_id: Optional[int], length_m: Optional[float]) -> None:
        if track_id == self.track_id and (not length_m or length_m == self.length_m):
            return
        self.reset()
        self.track_id = track_id
        if not self.supported or not length_m:
            return
        self.length_m = float(length_m)
        self.bins = int(math.ceil(self.length_m / BIN_M))
        self._sum_x = [0.0] * self.bins
        self._sum_z = [0.0] * self.bins
        self._count = [0] * self.bins

    def _bin(self, lap_distance_m: float) -> Optional[int]:
        if not self.bins or lap_distance_m < 0 or lap_distance_m >= self.length_m:
            return None
        return min(self.bins - 1, int(lap_distance_m / BIN_M))

    # ---- feeding it ------------------------------------------------------------
    def add_positions(self, motion_packet, lap_packet) -> None:
        """Every car's position goes into the outline at its lap distance."""
        if not self.bins or lap_packet is None:
            return
        for index, (motion, lap) in enumerate(zip(motion_packet.cars, lap_packet.cars)):
            if lap.raw.result_status < 2 or (motion.world_position_x == 0 and motion.world_position_z == 0):
                continue
            b = self._bin(lap.lap_distance_m)
            if b is None or self._count[b] >= OUTLINE_SAMPLES_PER_BIN:
                continue
            self._sum_x[b] += motion.world_position_x
            self._sum_z[b] += motion.world_position_z
            self._count[b] += 1

    def add_telemetry(self, lap, telemetry) -> None:
        """Your car's speed, pedals, steering and gear at its lap distance."""
        if self.current is None or lap is None or telemetry is None:
            return
        b = self._bin(lap.lap_distance_m)
        if b is None:
            return
        p = self.current
        p.speed_kph[b] = float(telemetry.speed_kph)
        p.brake[b] = telemetry.brake_pct / 100.0
        p.throttle[b] = telemetry.throttle_pct / 100.0
        p.steer[b] = telemetry.steer
        p.gear[b] = telemetry.gear

    def update_lap(self, lap, sector_starts_m: Sequence[Optional[float]]) -> None:
        """Called with your Lap Data entry: notices when you start a new lap."""
        if not self.bins or lap is None:
            return
        number = lap.current_lap_number
        if self._player_lap_number is None:
            self._player_lap_number = number
            self.current = LapProfile(self.bins, lap_number=number)
        elif number != self._player_lap_number:
            finished = self.current
            if finished is not None and number == self._player_lap_number + 1:
                finished.lap_time_ms = lap.last_lap_time_ms or None
                finished.valid = not self._player_lap_invalid
                self._finish(finished, sector_starts_m)
            self._player_lap_number = number
            self.current = LapProfile(self.bins, lap_number=number)
        self._player_lap_invalid = lap.current_lap_invalid
        if self.corners:
            for corner in self.corners:   # sectors may have been found after the corners
                corner.sector = sector_of(corner.apex_m, sector_starts_m)

    def _finish(self, profile: LapProfile, sector_starts_m) -> None:
        if profile.coverage() < MIN_LAP_COVERAGE or not profile.lap_time_ms:
            return
        self.last = profile
        if self.best is None or _better(profile, self.best):
            self.best = profile
        if self._corners_from != self.best.lap_number:
            self.redetect(sector_starts_m)

    def redetect(self, sector_starts_m=(None, None)) -> None:
        outline = self.outline()
        if self.best is None or outline is None:
            return
        xs, zs = outline
        self.corners, self.mirrored = detect_corners(self.best, xs, zs, sector_starts_m)
        self._corners_from = self.best.lap_number

    # ---- reading it ----------------------------------------------------------
    def outline(self) -> Optional[Tuple[List[float], List[float]]]:
        """(xs, zs), one point per bin, gaps filled; None until enough of the lap is seen."""
        if not self.bins or sum(c > 0 for c in self._count) < self.bins * 0.25:
            return None
        xs = fill_gaps([sx / c if c else None for sx, c in zip(self._sum_x, self._count)])
        zs = fill_gaps([sz / c if c else None for sz, c in zip(self._sum_z, self._count)])
        return xs, zs

    def outline_coverage(self) -> float:
        return sum(c > 0 for c in self._count) / self.bins if self.bins else 0.0

    def corner_min_speed(self, profile: Optional[LapProfile], corner: Corner) -> Optional[float]:
        if profile is None:
            return None
        first, last = int(corner.start_m / BIN_M), int(corner.end_m / BIN_M)
        if last < first:
            last += self.bins
        return profile.min_speed_between(first, last)

    def next_corner(self, lap_distance_m: float) -> Optional[Tuple[Corner, float]]:
        """The next corner whose apex is ahead of you, and how far it is (m)."""
        if not self.corners or self.length_m is None:
            return None
        best = None
        for corner in self.corners:
            ahead = (corner.apex_m - lap_distance_m) % self.length_m
            if best is None or ahead < best[1]:
                best = (corner, ahead)
        return best

    def corner_at(self, lap_distance_m: float) -> Optional[Corner]:
        for corner in self.corners:
            start, end = corner.start_m, corner.end_m
            inside = start <= lap_distance_m <= end if start <= end else (
                lap_distance_m >= start or lap_distance_m <= end)
            if inside:
                return corner
        return None


def _better(a: LapProfile, b: LapProfile) -> bool:
    """Valid laps beat invalid ones; then the quicker lap."""
    if a.valid != b.valid:
        return a.valid
    return (a.lap_time_ms or 1 << 30) < (b.lap_time_ms or 1 << 30)
