"""A fake F1 25 session for trying the monitor without the game.

Sends the same UDP packets the game does (Motion, Session, Participants, Lap Data, Car
Telemetry, Car Status, Car Damage, Session History, Car Setups, Motion Ex) for a handful of
cars lapping a made-up track roughly the size of the Red Bull Ring, or a rough sketch of
Melbourne (see sim_tracks.py). Run the monitor, then in another window:

    python simulator.py                  # 6 cars, real time, to 127.0.0.1:20778
    python simulator.py --speed 4        # four times faster
    python simulator.py --cars 10 --laps 5
    python simulator.py --handling lockups   # give your car a problem for the setup assistant
    python simulator.py --track melbourne   # for the track map

The packets match the F1 25 layout for every field the monitor reads; fields it doesn't
read are zero.
"""
import argparse
import math
import random
import socket
import struct
import time
from dataclasses import dataclass, field
from typing import Iterator, List, Tuple

from packets.car_setups import CAR_SETUP_STRUCT, TRAILER_STRUCT as SETUPS_TRAILER
from packets.car_status import LEADING_STRUCT as CAR_STATUS_STRUCT
from packets.car_damage import LEADING_STRUCT as CAR_DAMAGE_STRUCT
from packets.car_telemetry import CAR_TELEMETRY_STRUCT, TRAILER_STRUCT as TELEMETRY_TRAILER
from packets.header import HEADER_STRUCT, PacketId
from packets.lap_data import LAP_DATA_STRUCT, TRAILER_STRUCT as LAP_TRAILER
from packets.motion_ex import EXPECTED_PACKET_SIZE as MOTION_EX_SIZE, LEADING_STRUCT as MOTION_EX_STRUCT
from packets.motion import CAR_MOTION_STRUCT
from packets.session import SESSION_START_STRUCT
from packets.session_history import LAP_STRUCT as HISTORY_LAP_STRUCT, SUMMARY_STRUCT
from sim_tracks import AUSTRIA_CORNERS, TRACK_NAMES, SimTrack, get_track

CARS_IN_PACKET = 22
TRACK_LENGTH_M = 4318
TICK_HZ = 60
CORNERS = AUSTRIA_CORNERS
DRIVER_NAMES = ["VERSTAPPEN", "NORRIS", "LECLERC", "PLAYER", "HAMILTON", "PIASTRI",
                "RUSSELL", "SAINZ", "ALONSO", "GASLY", "OCON", "ALBON"]
TEAMS = [2, 8, 1, 3, 1, 8, 0, 3, 4, 5, 7, 3]
PARTICIPANT_ENTRY_SIZE = 57          # F1 25
CAR_STATUS_ENTRY_SIZE = 55
CAR_DAMAGE_ENTRY_SIZE = 46
CORNER_ZONE_M = 120      # steering from this far before a corner to this far after it
APEX_ZONE_M = 30         # coasting through the middle of the corner


@dataclass(frozen=True)
class HandlingProfile:
    """How the player's car behaves, so the setup assistant has something to find."""
    entry_balance_deg: float = 0.0    # + understeer, - oversteer
    mid_balance_deg: float = 0.0
    exit_balance_deg: float = 0.0
    front_lock_chance: float = 0.0    # per braking zone
    rear_lock_chance: float = 0.0
    spin_chance: float = 0.0          # per corner exit
    front_surface_c: int = 95
    rear_surface_c: int = 90
    rear_wear_factor: float = 1.0     # >1: rears wear faster than normal


HANDLING_PROFILES = {
    "neutral": HandlingProfile(),
    "lockups": HandlingProfile(front_lock_chance=0.8, rear_lock_chance=0.1),
    "oversteer": HandlingProfile(entry_balance_deg=-1.5, exit_balance_deg=-2.5, spin_chance=0.7),
    "understeer": HandlingProfile(entry_balance_deg=2.0, mid_balance_deg=2.5, exit_balance_deg=1.2),
    "hot_tyres": HandlingProfile(front_surface_c=108, rear_surface_c=116, rear_wear_factor=1.8),
}
DEFAULT_SETUP = (25, 22, 60, 55, -3.0, -1.6, 0.05, 0.20, 20, 10, 10, 8, 20, 50, 100, 56, 50,
                 22.5, 22.5, 26.0, 26.0, 6, 50.0)


def corner_offset_m(distance_m: float) -> float:
    """Signed distance to the nearest corner (negative before it, positive after it)."""
    best = None
    for corner_m, _ in CORNERS:
        offset = (distance_m - corner_m + TRACK_LENGTH_M / 2) % TRACK_LENGTH_M - TRACK_LENGTH_M / 2
        if best is None or abs(offset) < abs(best):
            best = offset
    return best


@dataclass
class SimCar:
    index: int
    pace: float                      # 1.0 = perfect
    track: SimTrack = field(default_factory=lambda: get_track("austria"))
    lap_number: int = 1
    lap_distance_m: float = 0.0
    total_distance_m: float = 0.0
    lap_time_ms: float = 0.0
    last_lap_ms: int = 0
    sector: int = 0
    s1_ms: int = 0
    s2_ms: int = 0
    invalid: bool = False
    lap_form: float = 1.0            # this lap's extra variation
    speed_kph: float = 0.0
    braking: bool = False
    steer: float = 0.0
    lateral_offset_m: float = 0.0    # where on the track width this car drives
    history: List[Tuple[int, int, int, int, bool]] = field(default_factory=list)

    def step(self, dt: float, rng: random.Random) -> None:
        speed, self.braking = self.track.speed_at(max(0.0, self.lap_distance_m))
        self.steer = self.track.steer_at(max(0.0, self.lap_distance_m))
        speed *= self.pace * self.lap_form
        self.speed_kph = speed * 3.6
        self.lap_distance_m += speed * dt
        self.total_distance_m += speed * dt
        self.lap_time_ms += dt * 1000
        sector_starts = self.track.sector_starts_m
        if self.sector == 0 and self.lap_distance_m >= sector_starts[0]:
            self.sector, self.s1_ms = 1, int(self.lap_time_ms)
        elif self.sector == 1 and self.lap_distance_m >= sector_starts[1]:
            self.sector, self.s2_ms = 2, int(self.lap_time_ms) - self.s1_ms
        if self.lap_distance_m >= self.track.length_m:
            overshoot = self.lap_distance_m - self.track.length_m
            lap_ms = int(self.lap_time_ms - overshoot / speed * 1000)
            self.history.append((lap_ms, self.s1_ms, self.s2_ms, lap_ms - self.s1_ms - self.s2_ms,
                                 not self.invalid))
            self.last_lap_ms = lap_ms
            self.lap_number += 1
            self.lap_distance_m = overshoot
            self.lap_time_ms = overshoot / speed * 1000
            self.sector, self.s1_ms, self.s2_ms = 0, 0, 0
            self.invalid = rng.random() < 0.15
            self.lap_form = rng.uniform(0.985, 1.005)


def _header(packet_id: int, uid: int, session_time: float, frame: int, player: int) -> bytes:
    return HEADER_STRUCT.pack(2025, 25, 1, 0, 1, packet_id, uid, session_time, frame, frame,
                              player, 255)


def _pad(data: bytes, size: int) -> bytes:
    return data + b"\x00" * (size - len(data))


class Simulation:
    def __init__(self, car_count: int = 6, player_index: int = 3, seed: int = 1,
                 handling: str = "neutral", track: str = "austria") -> None:
        self.rng = random.Random(seed)
        self.handling = HANDLING_PROFILES[handling]
        self.handling_rng = random.Random(seed + 1)   # separate, so lap times don't change
        self._was_braking = False
        self._was_exiting = False
        self._front_lock_until = self._rear_lock_until = self._spin_until = -1.0
        self.player_index = player_index
        self.track = get_track(track)
        self.uid = self.rng.getrandbits(63)
        self.cars = [SimCar(i, pace=1.0 - 0.006 * i + self.rng.uniform(-0.002, 0.002),
                            track=self.track, lateral_offset_m=self.rng.uniform(-2.5, 2.5))
                     for i in range(car_count)]
        for car in self.cars:   # staggered start, like a practice session in progress
            car.lap_distance_m = car.total_distance_m = -15.0 * car.index
        self.frame = 0
        self.session_time = 0.0
        self.history_cursor = 0

    # ---- packets -------------------------------------------------------------
    def session_packet(self) -> bytes:
        body = SESSION_START_STRUCT.pack(0, 34, 24, 10, self.track.length_m, 1, self.track.track_id)
        return self._h(PacketId.SESSION) + _pad(body, 724)

    def participants_packet(self) -> bytes:
        body = struct.pack("<B", len(self.cars))
        for i in range(CARS_IN_PACKET):
            if i < len(self.cars):
                name = DRIVER_NAMES[i % len(DRIVER_NAMES)].encode()
                entry = struct.pack("<BBBBBBB", int(i != self.player_index), i, 0,
                                    TEAMS[i % len(TEAMS)], 0, i + 1, 0) + _pad(name, 32)
            else:
                entry = b""
            body += _pad(entry, PARTICIPANT_ENTRY_SIZE)
        return self._h(PacketId.PARTICIPANTS) + body

    def lap_data_packet(self) -> bytes:
        order = sorted(self.cars, key=lambda c: -c.total_distance_m)
        positions = {car.index: p + 1 for p, car in enumerate(order)}
        leader = order[0]
        body = b""
        for i in range(CARS_IN_PACKET):
            if i >= len(self.cars):
                body += b"\x00" * LAP_DATA_STRUCT.size
                continue
            c = self.cars[i]
            # gap to the leader at a typical lap-average speed, so it grows with the distance gap
            gap_ms = int((leader.total_distance_m - c.total_distance_m) / 67.0 * 1000)
            body += LAP_DATA_STRUCT.pack(
                c.last_lap_ms, int(c.lap_time_ms),
                c.s1_ms % 60000, c.s1_ms // 60000, c.s2_ms % 60000, c.s2_ms // 60000,
                0, 0, gap_ms % 60000, gap_ms // 60000,
                c.lap_distance_m, c.total_distance_m, 0.0,
                positions[i], c.lap_number, 0, 0, c.sector, int(c.invalid), 0, 0, 0, 0, 0,
                i + 1, 4, 2, 0,
                0, 0, 0, 0.0, 0)
        return self._h(PacketId.LAP_DATA) + body + LAP_TRAILER.pack(255, 255)

    def car_telemetry_packet(self) -> bytes:
        body = b""
        for i in range(CARS_IN_PACKET):
            if i >= len(self.cars):
                body += b"\x00" * CAR_TELEMETRY_STRUCT.size
                continue
            c = self.cars[i]
            throttle, brake, steer = self.pedals(c)
            gear = max(1, min(8, int(c.speed_kph / 40) + 1))
            front_t, rear_t = self.handling.front_surface_c, self.handling.rear_surface_c
            body += CAR_TELEMETRY_STRUCT.pack(
                int(c.speed_kph), throttle, steer, brake, 0, gear, 6000 + int(c.speed_kph * 30) % 6000,
                0, 0, 0, 400, 400, 500, 500, rear_t, rear_t, front_t, front_t, 100, 100, 100, 100, 105,
                23.0, 23.0, 26.0, 26.0, 0, 0, 0, 0)
        return self._h(PacketId.CAR_TELEMETRY) + body + TELEMETRY_TRAILER.pack(0, 255, 0)

    @staticmethod
    def pedals(car: SimCar) -> Tuple[float, float, float]:
        """(throttle 0-1, brake 0-1, steer -1..1) at the car's point on the lap."""
        if car.track.name != "austria":
            steer = car.track.steer_at(max(0.0, car.lap_distance_m))
            return (0.0, 1.0, steer) if car.braking else (1.0, 0.0, steer)
        offset = corner_offset_m(car.lap_distance_m)
        in_corner = abs(offset) <= CORNER_ZONE_M
        steer = 0.35 if in_corner else 0.0
        if car.braking:
            return 0.0, 1.0, steer
        if in_corner and abs(offset) <= APEX_ZONE_M:
            return 0.3, 0.0, steer       # coasting through the apex
        return 1.0, 0.0, steer

    def motion_ex_packet(self) -> bytes:
        """Player car only, like the game: slip ratios and slip angles from the profile."""
        car = self.cars[self.player_index] if self.player_index < len(self.cars) else self.cars[0]
        profile, now = self.handling, self.session_time
        throttle, brake, steer = self.pedals(car)
        braking, exiting = brake > 0, steer > 0 and throttle >= 1.0
        if braking and not self._was_braking:          # start of a braking zone
            if self.handling_rng.random() < profile.front_lock_chance:
                self._front_lock_until = now + 0.25
            if self.handling_rng.random() < profile.rear_lock_chance:
                self._rear_lock_until = now + 0.25
        if exiting and not self._was_exiting:          # start of a corner exit
            if self.handling_rng.random() < profile.spin_chance:
                self._spin_until = now + 0.3
        self._was_braking, self._was_exiting = braking, exiting

        front_ratio = -0.6 if braking and now < self._front_lock_until else -0.03 * brake
        rear_ratio = -0.6 if braking and now < self._rear_lock_until else -0.02 * brake
        if not braking:
            rear_ratio = 0.45 if now < self._spin_until else 0.04 * throttle
        if steer:
            phase = profile.entry_balance_deg if braking else (
                profile.exit_balance_deg if throttle >= 0.5 else profile.mid_balance_deg)
            front_angle = math.radians(3.0 + phase / 2)
            rear_angle = math.radians(3.0 - phase / 2)
        else:
            front_angle = rear_angle = math.radians(0.2)
        wheel_speed = car.speed_kph / 3.6
        values = ([0.0] * 12                                      # suspension pos/vel/acc
                  + [wheel_speed] * 4                             # wheel speed
                  + [rear_ratio, rear_ratio, front_ratio, front_ratio]
                  + [rear_angle, rear_angle, front_angle, front_angle]
                  + [0.0] * 8                                     # lateral/longitudinal force
                  + [0.3, 0.0, 0.0, wheel_speed] + [0.0] * 7)     # COG, velocities, wheels angle
        return self._h(PacketId.MOTION_EX) + _pad(MOTION_EX_STRUCT.pack(*values),
                                                  MOTION_EX_SIZE - HEADER_STRUCT.size)

    def car_setups_packet(self) -> bytes:
        body = b""
        for i in range(CARS_IN_PACKET):
            body += CAR_SETUP_STRUCT.pack(*DEFAULT_SETUP) if i < len(self.cars) \
                else b"\x00" * CAR_SETUP_STRUCT.size
        return self._h(PacketId.CAR_SETUPS) + body + SETUPS_TRAILER.pack(0.0)

    def motion_packet(self) -> bytes:
        body = b""
        for i in range(CARS_IN_PACKET):
            if i >= len(self.cars):
                body += b"\x00" * CAR_MOTION_STRUCT.size
                continue
            c = self.cars[i]
            x, z = self.track.position_at(max(0.0, c.lap_distance_m), c.lateral_offset_m)
            body += CAR_MOTION_STRUCT.pack(x, 0.0, z, 0.0, 0.0, 0.0, 0, 0, 0, 0, 0, 0,
                                           0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return self._h(PacketId.MOTION) + body

    def car_status_packet(self) -> bytes:
        entry = _pad(CAR_STATUS_STRUCT.pack(0, 0, 1, 56, 0, 50.0, 110.0, 20.0, 13000, 4000, 8,
                                            0, 0, 18, 17, 3, 0), CAR_STATUS_ENTRY_SIZE)
        return self._h(PacketId.CAR_STATUS) + entry * CARS_IN_PACKET

    def car_damage_packet(self) -> bytes:
        player = self.cars[self.player_index] if self.player_index < len(self.cars) else self.cars[0]
        wear = 2.0 + player.total_distance_m / self.track.length_m * 1.6
        rear = self.handling.rear_wear_factor
        entry = _pad(CAR_DAMAGE_STRUCT.pack(wear * 0.9 * rear, wear * rear, wear * 0.8, wear * 0.85,
                                            0, 0, 0, 0),
                     CAR_DAMAGE_ENTRY_SIZE)
        return self._h(PacketId.CAR_DAMAGE) + entry * CARS_IN_PACKET

    def session_history_packet(self, car: SimCar) -> bytes:
        laps = car.history + [(0, 0, 0, 0, True)]
        body = SUMMARY_STRUCT.pack(car.index, len(laps), 1, 0, 0, 0, 0)
        for lap_ms, s1, s2, s3, valid in laps[:100]:
            body += HISTORY_LAP_STRUCT.pack(lap_ms, s1 % 60000, s1 // 60000, s2 % 60000, s2 // 60000,
                                            s3 % 60000, s3 // 60000, 0x0F if valid else 0x0E)
        return self._h(PacketId.SESSION_HISTORY) + _pad(body, 1460 - HEADER_STRUCT.size)

    def _h(self, packet_id: int) -> bytes:
        return _header(packet_id, self.uid, self.session_time, self.frame, self.player_index)

    # ---- time ----------------------------------------------------------------
    def ticks(self, max_laps: int) -> Iterator[List[bytes]]:
        """One list of datagrams per 1/60 s, until the leader finishes max_laps."""
        dt = 1.0 / TICK_HZ
        while max(c.lap_number for c in self.cars) <= max_laps:
            for car in self.cars:
                car.step(dt, self.rng)
            self.frame += 1
            self.session_time += dt
            out = [self.lap_data_packet(), self.car_telemetry_packet(), self.motion_ex_packet()]
            if self.frame % 2 == 0:   # 30 a second
                out.append(self.motion_packet())
            if self.frame % TICK_HZ == 1:
                out.append(self.session_packet())
            if self.frame % (TICK_HZ // 2) == 1:
                out.append(self.car_setups_packet())
            if self.frame % (TICK_HZ * 5) == 1:
                out.append(self.participants_packet())
            if self.frame % 30 == 0:
                out += [self.car_status_packet(), self.car_damage_packet()]
            if self.frame % 3 == 0:   # 20 a second, one car each, like the game
                out.append(self.session_history_packet(self.cars[self.history_cursor % len(self.cars)]))
                self.history_cursor += 1
            yield out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=20778)
    parser.add_argument("--cars", type=int, default=6)
    parser.add_argument("--laps", type=int, default=10)
    parser.add_argument("--speed", type=float, default=1.0, help="time multiplier (2 = twice as fast)")
    parser.add_argument("--handling", choices=list(HANDLING_PROFILES), default="neutral",
                        help="a handling problem for your car, for trying the setup assistant")
    parser.add_argument("--track", choices=TRACK_NAMES, default="austria",
                        help="melbourne shows the track map (a rough sketch, not the real layout)")
    args = parser.parse_args()

    simulation = Simulation(car_count=max(2, min(CARS_IN_PACKET, args.cars)), handling=args.handling,
                            track=args.track)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f"Sending a simulated session to {args.host}:{args.port} "
          f"({simulation.track.name}, {len(simulation.cars)} cars, {args.laps} laps, x{args.speed}). "
          f"Ctrl+C to stop.")
    start = time.perf_counter()
    try:
        for tick, datagrams in enumerate(simulation.ticks(args.laps)):
            for datagram in datagrams:
                udp.sendto(datagram, (args.host, args.port))
            wait = start + (tick + 1) / (TICK_HZ * args.speed) - time.perf_counter()
            if wait > 0:
                time.sleep(wait)
    except KeyboardInterrupt:
        pass
    print("Simulation finished.")


if __name__ == "__main__":
    main()
