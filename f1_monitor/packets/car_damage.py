"""Car Damage packet (ID 10): one entry per car, 22 cars per packet.

Only the leading fields of each entry are decoded (tyre wear and tyre damage). They sit at
the start of the entry in every recent game version, so the per-car entry size is worked
out from the packet length instead of being hard-coded. To decode more (wings, floor,
gearbox, engine...), add fields to RawCarDamage and the struct, in spec order.
"""
import struct
from dataclasses import dataclass
from typing import List, Optional

from .common import WheelValues
from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# tyres wear: 4 floats (RL, RR, FL, FR), tyres damage: 4 u8 (RL, RR, FL, FR)
LEADING_STRUCT = struct.Struct("<ffffBBBB")
CARS_IN_PACKET = 22


@dataclass
class RawCarDamage:
    """One car's leading fields exactly as the game sends them. raw_bytes is the whole entry."""
    tyres_wear_rear_left: float
    tyres_wear_rear_right: float
    tyres_wear_front_left: float
    tyres_wear_front_right: float
    tyres_damage_rear_left: int
    tyres_damage_rear_right: int
    tyres_damage_front_left: int
    tyres_damage_front_right: int
    raw_bytes: bytes = b""


@dataclass
class CarDamageData:
    """Readable version of one car's damage data."""
    raw: RawCarDamage
    tyre_wear_percent: WheelValues
    tyre_damage_percent: WheelValues
    worst_tyre_wear_percent: float

    @classmethod
    def from_raw(cls, raw: RawCarDamage) -> "CarDamageData":
        wear = WheelValues.from_game_order(
            raw.tyres_wear_rear_left, raw.tyres_wear_rear_right,
            raw.tyres_wear_front_left, raw.tyres_wear_front_right)
        damage = WheelValues.from_game_order(
            raw.tyres_damage_rear_left, raw.tyres_damage_rear_right,
            raw.tyres_damage_front_left, raw.tyres_damage_front_right)
        return cls(
            raw=raw,
            tyre_wear_percent=wear,
            tyre_damage_percent=damage,
            worst_tyre_wear_percent=wear.highest()[1],
        )


@dataclass
class CarDamagePacket:
    header: PacketHeader
    cars: List[CarDamageData]
    entry_size_bytes: int
    raw_bytes: bytes

    @property
    def player(self) -> Optional[CarDamageData]:
        index = self.header.player_car_index
        return self.cars[index] if 0 <= index < len(self.cars) else None


@register_decoder(PacketId.CAR_DAMAGE)
def decode_car_damage_packet(header: PacketHeader, datagram: bytes) -> CarDamagePacket:
    body_size = len(datagram) - HEADER_SIZE
    entry_size, leftover = divmod(body_size, CARS_IN_PACKET)
    if leftover != 0 or entry_size < LEADING_STRUCT.size:
        raise ValueError(
            f"Car Damage packet is {len(datagram)} bytes, which doesn't split into "
            f"{CARS_IN_PACKET} cars. Is the in-game UDP Format set to 2025?")
    cars = []
    for car_index in range(CARS_IN_PACKET):
        start = HEADER_SIZE + car_index * entry_size
        raw_slice = datagram[start:start + entry_size]
        raw = RawCarDamage(*LEADING_STRUCT.unpack_from(raw_slice), raw_bytes=raw_slice)
        cars.append(CarDamageData.from_raw(raw))
    return CarDamagePacket(header=header, cars=cars, entry_size_bytes=entry_size,
                           raw_bytes=datagram)
