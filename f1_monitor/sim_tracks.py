"""Tracks for the simulator: where a car is and how fast it goes at each point of a lap.

Two layouts:
  * AUSTRIA_LIKE: the simulator's original made-up track (a list of corners with
    target speeds, about the size of the Red Bull Ring). Its positions are a circle.
  * MELBOURNE_LIKE: a rough sketch of Albert Park's shape (5,278 m, track ID 0).
    It is NOT the real circuit geometry, just a closed loop with 14 corners in
    roughly Albert Park's order and directions. Speeds come from the curvature, so the corners a car slows for
    are where the track actually bends, which is what the track map has to find.
"""
import math
from typing import List, Optional, Sequence, Tuple

TOP_SPEED_KPH = 318
BRAKING_MS2 = 38.0
ACCELERATION_MS2 = 11.0
LATERAL_GRIP_MS2 = 40.0        # ~4 g of cornering grip
WHEELBASE_M = 3.6
FULL_LOCK_RAD = 0.35           # front wheel angle at steer = 1.0


class SimTrack:
    """A lap sampled every metre: speed (m/s), braking flag, steer (-1 left .. 1 right), x, z."""

    def __init__(self, name: str, track_id: int, length_m: int,
                 sector_starts_m: Tuple[float, float],
                 speed_mps: Sequence[float], braking: Sequence[bool],
                 steer: Sequence[float], xs: Sequence[float], zs: Sequence[float]) -> None:
        self.name = name
        self.track_id = track_id
        self.length_m = length_m
        self.sector_starts_m = sector_starts_m
        self._speed = list(speed_mps)
        self._braking = list(braking)
        self._steer = list(steer)
        self._xs = list(xs)
        self._zs = list(zs)

    def _index(self, distance_m: float) -> int:
        return int(distance_m) % len(self._speed)

    def speed_at(self, distance_m: float) -> Tuple[float, bool]:
        """(speed m/s, braking) for a perfect driver."""
        i = self._index(max(0.0, distance_m))
        return self._speed[i], self._braking[i]

    def steer_at(self, distance_m: float) -> float:
        return self._steer[self._index(distance_m)]

    def position_at(self, distance_m: float, offset_m: float = 0.0) -> Tuple[float, float]:
        """World (x, z) at a lap distance; offset_m moves sideways (+ = to the right)."""
        n = len(self._xs)
        position = distance_m % n
        i = int(position)
        f = position - i
        j = (i + 1) % n
        x = self._xs[i] + (self._xs[j] - self._xs[i]) * f
        z = self._zs[i] + (self._zs[j] - self._zs[i]) * f
        if offset_m:
            dx, dz = self._xs[j] - self._xs[i], self._zs[j] - self._zs[i]
            norm = math.hypot(dx, dz) or 1.0
            # right of the direction of travel, in a map drawn with x right and z down
            x, z = x - dz / norm * offset_m, z + dx / norm * offset_m
        return x, z


# --------------------------------------------------------------------------
# The original made-up track: corner list -> speeds; positions on a circle
# --------------------------------------------------------------------------
AUSTRIA_CORNERS = [(330, 95), (1120, 80), (1540, 110), (2020, 160), (2560, 130), (3020, 150),
                   (3520, 185), (4020, 170)]


def _corner_list_track(name: str, track_id: int, length_m: int, sector_starts_m,
                       corners: List[Tuple[float, float]]) -> SimTrack:
    speeds, braking = [], []
    for d in range(length_m):
        best, brake = TOP_SPEED_KPH / 3.6, False
        for corner_m, corner_kph in corners:
            corner = corner_kph / 3.6
            ahead = (corner_m - d) % length_m
            behind = (d - corner_m) % length_m
            approach = math.sqrt(corner * corner + 2 * BRAKING_MS2 * ahead)
            exit_speed = math.sqrt(corner * corner + 2 * ACCELERATION_MS2 * behind)
            if approach < best:
                best, brake = approach, True
            if exit_speed < best:
                best, brake = exit_speed, False
        speeds.append(best)
        braking.append(brake)
    radius = length_m / (2 * math.pi)
    xs = [radius * math.cos(2 * math.pi * d / length_m) for d in range(length_m)]
    zs = [radius * math.sin(2 * math.pi * d / length_m) for d in range(length_m)]
    return SimTrack(name, track_id, length_m, sector_starts_m, speeds, braking,
                    [0.0] * length_m, xs, zs)


# --------------------------------------------------------------------------
# Geometry-based track: waypoints -> smooth loop -> curvature -> speeds
# --------------------------------------------------------------------------
# Rough Albert Park sketch, clockwise from the start line, as straights ("S", length)
# and corners ("R"/"L", radius, degrees). Lengths are in metres before scaling the
# lap to MELBOURNE_LENGTH_M; they were picked so the loop closes on itself.
MELBOURNE_SEGMENTS = [
    ("S", 300), ("R", 60, 70), ("S", 30), ("L", 90, 50), ("S", 250), ("R", 25, 90),
    ("S", 60), ("L", 70, 50), ("S", 300), ("R", 150, 70), ("S", 200), ("R", 50, 90),
    ("S", 150), ("L", 90, 60), ("S", 120), ("R", 80, 60), ("S", 200), ("R", 250, 20),
    ("S", 80), ("L", 200, 50), ("S", 400), ("L", 250, 40), ("S", 30), ("R", 120, 60),
    ("S", 150), ("R", 45, 90), ("S", 350), ("R", 70, 60), ("S", 813),
]
MELBOURNE_LENGTH_M = 5278
MELBOURNE_SECTOR_STARTS_M = (1640.0, 3400.0)   # made up: roughly thirds of the lap


def _trace_segments(segments, length_m: int):
    """Walk the segments in 0.25 m steps and return x, z sampled every metre.

    Heading starts "up the map" (towards -z); a right turn turns clockwise in a map
    drawn with x right and z down. Any closing gap is spread evenly over the lap.
    """
    raw_length = sum(s[1] if s[0] == "S" else s[1] * math.radians(s[2]) for s in segments)
    scale = length_m / raw_length
    step = 0.25
    x = z = 0.0
    heading = -math.pi / 2
    points = [(0.0, 0.0)]
    for segment in segments:
        if segment[0] == "S":
            count, turn = int(round(segment[1] * scale / step)), 0.0
        else:
            radius, angle = segment[1] * scale, math.radians(segment[2])
            count = int(round(radius * angle / step))
            turn = (angle / count) * (1 if segment[0] == "R" else -1)
        for _ in range(count):
            heading += turn
            x += step * math.cos(heading)
            z += step * math.sin(heading)
            points.append((x, z))
    gap_x, gap_z = points[-1]
    total = len(points) - 1
    per_metre = total / length_m
    xs, zs = [], []
    for d in range(length_m):
        i = min(total, int(round(d * per_metre)))
        xs.append(points[i][0] - gap_x * i / total)
        zs.append(points[i][1] - gap_z * i / total)
    return xs, zs


def _signed_curvature(xs, zs, half_window: int = 8) -> List[float]:
    """1/radius at each metre; + = turning right in a map drawn with x right and z down."""
    n = len(xs)
    out = []
    for i in range(n):
        a, b, c = (i - half_window) % n, i, (i + half_window) % n
        h1 = math.atan2(zs[b] - zs[a], xs[b] - xs[a])
        h2 = math.atan2(zs[c] - zs[b], xs[c] - xs[b])
        turn = (h2 - h1 + math.pi) % (2 * math.pi) - math.pi
        out.append(turn / half_window)
    return out


def _geometry_track(name: str, track_id: int, length_m: int, sector_starts_m,
                    segments) -> SimTrack:
    xs, zs = _trace_segments(segments, length_m)
    curvature = _signed_curvature(xs, zs)
    top = TOP_SPEED_KPH / 3.6
    limit = [min(top, math.sqrt(LATERAL_GRIP_MS2 / abs(k))) if k else top for k in curvature]
    n = length_m
    # Forward (traction) then backward (braking) passes, three laps round so the loop closes.
    forward = limit[:]
    for step in range(1, 3 * n):
        i, prev = step % n, (step - 1) % n
        forward[i] = min(forward[i], math.sqrt(forward[prev] ** 2 + 2 * ACCELERATION_MS2))
    speed = forward[:]
    for step in range(3 * n - 2, -1, -1):
        i, nxt = step % n, (step + 1) % n
        speed[i] = min(speed[i], math.sqrt(speed[nxt] ** 2 + 2 * BRAKING_MS2))
    braking = [speed[i] < forward[i] - 0.05 for i in range(n)]
    steer = [max(-1.0, min(1.0, WHEELBASE_M * k / FULL_LOCK_RAD)) for k in curvature]
    return SimTrack(name, track_id, length_m, sector_starts_m, speed, braking, steer, xs, zs)


_CACHE = {}


def get_track(name: str) -> SimTrack:
    if name not in _CACHE:
        if name == "austria":
            _CACHE[name] = _corner_list_track("austria", 17, 4318, (1380.0, 2890.0), AUSTRIA_CORNERS)
        elif name == "melbourne":
            _CACHE[name] = _geometry_track("melbourne", 0, MELBOURNE_LENGTH_M,
                                           MELBOURNE_SECTOR_STARTS_M, MELBOURNE_SEGMENTS)
        else:
            raise ValueError(f"unknown simulator track {name!r} (austria or melbourne)")
    return _CACHE[name]


TRACK_NAMES = ("austria", "melbourne")


def lap_time_s(track: SimTrack) -> float:
    return sum(1.0 / track.speed_at(d)[0] for d in range(track.length_m))


def describe(track: SimTrack) -> Optional[str]:
    return f"{track.name}: {track.length_m} m, ideal lap {lap_time_s(track):.1f} s"
