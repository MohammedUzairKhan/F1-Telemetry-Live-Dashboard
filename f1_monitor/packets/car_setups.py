"""Car Setups packet (ID 5): one 50-byte entry per car, 22 cars per packet.

In online sessions the game only sends your own setup; other cars come through as zeros.
The setup assistant (setup_assistant.py) reads the player's entry to know the starting
point for its suggestions.
"""
import struct
from dataclasses import dataclass
from typing import List, Optional

from .common import WheelValues
from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# front wing u8, rear wing u8, on-throttle diff u8, off-throttle diff u8,
# front camber f, rear camber f, front toe f, rear toe f,
# front suspension u8, rear suspension u8, front anti-roll bar u8, rear anti-roll bar u8,
# front ride height u8, rear ride height u8, brake pressure u8, brake bias u8,
# engine braking u8, tyre pressures 4xf (RL, RR, FL, FR), ballast u8, fuel load f
CAR_SETUP_STRUCT = struct.Struct("<BBBBffffBBBBBBBBBffffBf")
CARS_IN_PACKET = 22
TRAILER_STRUCT = struct.Struct("<f")   # next front wing value (after a wing change in the pits)
EXPECTED_PACKET_SIZE = HEADER_SIZE + CARS_IN_PACKET * CAR_SETUP_STRUCT.size + TRAILER_STRUCT.size


@dataclass
class RawCarSetup:
    """One car's entry exactly as the game sends it (field order = struct order)."""
    front_wing: int
    rear_wing: int
    on_throttle: int
    off_throttle: int
    front_camber: float
    rear_camber: float
    front_toe: float
    rear_toe: float
    front_suspension: int
    rear_suspension: int
    front_anti_roll_bar: int
    rear_anti_roll_bar: int
    front_suspension_height: int
    rear_suspension_height: int
    brake_pressure: int
    brake_bias: int
    engine_braking: int
    rear_left_tyre_pressure: float
    rear_right_tyre_pressure: float
    front_left_tyre_pressure: float
    front_right_tyre_pressure: float
    ballast: int
    fuel_load: float
    raw_bytes: bytes = b""


@dataclass
class CarSetupData:
    """Readable version of one car's setup. Names match the in-game setup screen."""
    raw: RawCarSetup
    front_wing: int
    rear_wing: int
    diff_on_throttle_pct: int
    diff_off_throttle_pct: int
    front_camber_deg: float
    rear_camber_deg: float
    front_toe_deg: float
    rear_toe_deg: float
    front_suspension: int
    rear_suspension: int
    front_anti_roll_bar: int
    rear_anti_roll_bar: int
    front_ride_height: int
    rear_ride_height: int
    brake_pressure_pct: int
    brake_bias_pct: int           # % of braking on the front axle
    engine_braking_pct: int
    tyre_pressure_psi: WheelValues
    ballast: int
    fuel_load_kg: float

    @classmethod
    def from_raw(cls, raw: RawCarSetup) -> "CarSetupData":
        return cls(
            raw=raw,
            front_wing=raw.front_wing,
            rear_wing=raw.rear_wing,
            diff_on_throttle_pct=raw.on_throttle,
            diff_off_throttle_pct=raw.off_throttle,
            front_camber_deg=raw.front_camber,
            rear_camber_deg=raw.rear_camber,
            front_toe_deg=raw.front_toe,
            rear_toe_deg=raw.rear_toe,
            front_suspension=raw.front_suspension,
            rear_suspension=raw.rear_suspension,
            front_anti_roll_bar=raw.front_anti_roll_bar,
            rear_anti_roll_bar=raw.rear_anti_roll_bar,
            front_ride_height=raw.front_suspension_height,
            rear_ride_height=raw.rear_suspension_height,
            brake_pressure_pct=raw.brake_pressure,
            brake_bias_pct=raw.brake_bias,
            engine_braking_pct=raw.engine_braking,
            tyre_pressure_psi=WheelValues.from_game_order(
                raw.rear_left_tyre_pressure, raw.rear_right_tyre_pressure,
                raw.front_left_tyre_pressure, raw.front_right_tyre_pressure),
            ballast=raw.ballast,
            fuel_load_kg=raw.fuel_load,
        )

    @property
    def is_empty(self) -> bool:
        """True for the all-zero entries the game sends for cars whose setup is hidden."""
        return self.front_wing == 0 and self.rear_wing == 0 and self.brake_bias_pct == 0


@dataclass
class CarSetupsPacket:
    header: PacketHeader
    cars: List[CarSetupData]
    next_front_wing_value: float
    raw_bytes: bytes
    size_matches_spec: bool

    @property
    def player(self) -> Optional[CarSetupData]:
        index = self.header.player_car_index
        return self.cars[index] if 0 <= index < len(self.cars) else None


@register_decoder(PacketId.CAR_SETUPS)
def decode_car_setups_packet(header: PacketHeader, datagram: bytes) -> CarSetupsPacket:
    cars_end = HEADER_SIZE + CARS_IN_PACKET * CAR_SETUP_STRUCT.size
    if len(datagram) < cars_end:
        raise ValueError(
            f"Car Setups packet is {len(datagram)} bytes, need at least {cars_end}. "
            f"Is the in-game UDP Format set to 2025?")
    cars = []
    for car_index in range(CARS_IN_PACKET):
        start = HEADER_SIZE + car_index * CAR_SETUP_STRUCT.size
        raw_slice = datagram[start:start + CAR_SETUP_STRUCT.size]
        raw = RawCarSetup(*CAR_SETUP_STRUCT.unpack(raw_slice), raw_bytes=raw_slice)
        cars.append(CarSetupData.from_raw(raw))
    next_front_wing = 0.0
    if len(datagram) >= cars_end + TRAILER_STRUCT.size:
        (next_front_wing,) = TRAILER_STRUCT.unpack_from(datagram, cars_end)
    return CarSetupsPacket(header=header, cars=cars, next_front_wing_value=next_front_wing,
                           raw_bytes=datagram,
                           size_matches_spec=(len(datagram) == EXPECTED_PACKET_SIZE))
