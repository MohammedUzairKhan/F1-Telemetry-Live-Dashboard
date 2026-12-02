"""Car Telemetry packet (ID 6): one 60-byte entry per car, 22 cars per packet.

This is the fast "what the car is doing right now" packet: speed, pedals, steering, gear,
and the per-wheel temperatures and pressures.
"""
import struct
from dataclasses import dataclass
from typing import List, Optional

from .common import WheelValues
from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# speed u16, throttle f, steer f, brake f, clutch u8, gear i8, rpm u16, drs u8,
# rev lights % u8, rev lights bits u16, brake temps 4xu16, tyre surface temps 4xu8,
# tyre inner temps 4xu8, engine temp u16, tyre pressures 4xf, surface types 4xu8
# (all per-wheel arrays are in the order RL, RR, FL, FR)
CAR_TELEMETRY_STRUCT = struct.Struct("<HfffBbHBBH" "HHHH" "BBBB" "BBBB" "H" "ffff" "BBBB")
CARS_IN_PACKET = 22
# After the 22 cars: mfd panel index, mfd panel index (secondary player), suggested gear.
TRAILER_STRUCT = struct.Struct("<BBb")
EXPECTED_PACKET_SIZE = HEADER_SIZE + CARS_IN_PACKET * CAR_TELEMETRY_STRUCT.size + TRAILER_STRUCT.size


@dataclass
class RawCarTelemetry:
    """One car's entry exactly as the game sends it (field order = struct order)."""
    speed: int
    throttle: float
    steer: float
    brake: float
    clutch: int
    gear: int
    engine_rpm: int
    drs: int
    rev_lights_percent: int
    rev_lights_bit_value: int
    brakes_temperature_rear_left: int
    brakes_temperature_rear_right: int
    brakes_temperature_front_left: int
    brakes_temperature_front_right: int
    tyres_surface_temperature_rear_left: int
    tyres_surface_temperature_rear_right: int
    tyres_surface_temperature_front_left: int
    tyres_surface_temperature_front_right: int
    tyres_inner_temperature_rear_left: int
    tyres_inner_temperature_rear_right: int
    tyres_inner_temperature_front_left: int
    tyres_inner_temperature_front_right: int
    engine_temperature: int
    tyres_pressure_rear_left: float
    tyres_pressure_rear_right: float
    tyres_pressure_front_left: float
    tyres_pressure_front_right: float
    surface_type_rear_left: int
    surface_type_rear_right: int
    surface_type_front_left: int
    surface_type_front_right: int
    raw_bytes: bytes = b""


@dataclass
class CarTelemetryData:
    """Readable version of one car's telemetry."""
    raw: RawCarTelemetry
    speed_kph: int
    throttle_pct: float           # 0 - 100
    brake_pct: float              # 0 - 100
    steer: float                  # -1 (full left) to +1 (full right)
    gear: int                     # -1 reverse, 0 neutral, 1-8
    engine_rpm: int
    drs_active: bool
    tyre_surface_temperature_c: WheelValues
    tyre_inner_temperature_c: WheelValues
    brake_temperature_c: WheelValues
    tyre_pressure_psi: WheelValues
    engine_temperature_c: int

    @classmethod
    def from_raw(cls, raw: RawCarTelemetry) -> "CarTelemetryData":
        return cls(
            raw=raw,
            speed_kph=raw.speed,
            throttle_pct=raw.throttle * 100.0,
            brake_pct=raw.brake * 100.0,
            steer=raw.steer,
            gear=raw.gear,
            engine_rpm=raw.engine_rpm,
            drs_active=bool(raw.drs),
            tyre_surface_temperature_c=WheelValues.from_game_order(
                raw.tyres_surface_temperature_rear_left, raw.tyres_surface_temperature_rear_right,
                raw.tyres_surface_temperature_front_left, raw.tyres_surface_temperature_front_right),
            tyre_inner_temperature_c=WheelValues.from_game_order(
                raw.tyres_inner_temperature_rear_left, raw.tyres_inner_temperature_rear_right,
                raw.tyres_inner_temperature_front_left, raw.tyres_inner_temperature_front_right),
            brake_temperature_c=WheelValues.from_game_order(
                raw.brakes_temperature_rear_left, raw.brakes_temperature_rear_right,
                raw.brakes_temperature_front_left, raw.brakes_temperature_front_right),
            tyre_pressure_psi=WheelValues.from_game_order(
                raw.tyres_pressure_rear_left, raw.tyres_pressure_rear_right,
                raw.tyres_pressure_front_left, raw.tyres_pressure_front_right),
            engine_temperature_c=raw.engine_temperature,
        )


@dataclass
class CarTelemetryPacket:
    header: PacketHeader
    cars: List[CarTelemetryData]
    suggested_gear: int
    raw_bytes: bytes
    size_matches_spec: bool

    @property
    def player(self) -> Optional[CarTelemetryData]:
        index = self.header.player_car_index
        return self.cars[index] if 0 <= index < len(self.cars) else None


def _decode_one_car(datagram: bytes, car_index: int) -> CarTelemetryData:
    start = HEADER_SIZE + car_index * CAR_TELEMETRY_STRUCT.size
    raw_slice = datagram[start:start + CAR_TELEMETRY_STRUCT.size]
    raw = RawCarTelemetry(*CAR_TELEMETRY_STRUCT.unpack(raw_slice), raw_bytes=raw_slice)
    return CarTelemetryData.from_raw(raw)


@register_decoder(PacketId.CAR_TELEMETRY)
def decode_car_telemetry_packet(header: PacketHeader, datagram: bytes) -> CarTelemetryPacket:
    cars_end = HEADER_SIZE + CARS_IN_PACKET * CAR_TELEMETRY_STRUCT.size
    if len(datagram) < cars_end:
        raise ValueError(
            f"Car Telemetry packet is {len(datagram)} bytes, need at least {cars_end}. "
            f"Is the in-game UDP Format set to 2025?")
    cars = [_decode_one_car(datagram, i) for i in range(CARS_IN_PACKET)]
    if len(datagram) >= cars_end + TRAILER_STRUCT.size:
        _, _, suggested_gear = TRAILER_STRUCT.unpack_from(datagram, cars_end)
    else:
        suggested_gear = 0
    return CarTelemetryPacket(
        header=header,
        cars=cars,
        suggested_gear=suggested_gear,
        raw_bytes=datagram,
        size_matches_spec=(len(datagram) == EXPECTED_PACKET_SIZE),
    )
