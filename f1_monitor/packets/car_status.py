"""Car Status packet (ID 7): one entry per car, 22 cars per packet.

Only the leading fields of each entry are decoded (up to tyre compound, tyre age and FIA
flag). The per-car entry size is worked out from the packet length. To decode more (ERS,
fuel use...), add fields to RawCarStatus and the struct, in spec order.
"""
import struct
from dataclasses import dataclass
from typing import List, Optional

from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

LEADING_STRUCT = struct.Struct("<BBBBBfffHHBBHBBBb")
CARS_IN_PACKET = 22

# Only IDs we're confident about are listed. Anything else shows as "id N".
ACTUAL_COMPOUND_NAMES = {16: "C5", 17: "C4", 18: "C3", 19: "C2", 20: "C1",
                         7: "Intermediate", 8: "Wet"}
VISUAL_COMPOUND_NAMES = {16: "Soft", 17: "Medium", 18: "Hard",
                         7: "Intermediate", 8: "Wet"}


@dataclass
class RawCarStatus:
    """One car's leading fields exactly as the game sends them. raw_bytes is the whole entry."""
    traction_control: int
    anti_lock_brakes: int
    fuel_mix: int
    front_brake_bias: int
    pit_limiter_status: int
    fuel_in_tank: float
    fuel_capacity: float
    fuel_remaining_laps: float
    max_rpm: int
    idle_rpm: int
    max_gears: int
    drs_allowed: int
    drs_activation_distance: int
    actual_tyre_compound: int
    visual_tyre_compound: int
    tyres_age_laps: int
    vehicle_fia_flags: int
    raw_bytes: bytes = b""


@dataclass
class CarStatusData:
    """Readable version of one car's status (tyre fields only for now)."""
    raw: RawCarStatus
    actual_tyre_compound_id: int
    actual_tyre_compound_name: str     # e.g. "C3"
    visual_tyre_compound_name: str     # e.g. "Medium"
    tyre_age_laps: int

    @classmethod
    def from_raw(cls, raw: RawCarStatus) -> "CarStatusData":
        return cls(
            raw=raw,
            actual_tyre_compound_id=raw.actual_tyre_compound,
            actual_tyre_compound_name=ACTUAL_COMPOUND_NAMES.get(
                raw.actual_tyre_compound, f"id {raw.actual_tyre_compound}"),
            visual_tyre_compound_name=VISUAL_COMPOUND_NAMES.get(
                raw.visual_tyre_compound, f"id {raw.visual_tyre_compound}"),
            tyre_age_laps=raw.tyres_age_laps,
        )


@dataclass
class CarStatusPacket:
    header: PacketHeader
    cars: List[CarStatusData]
    entry_size_bytes: int
    raw_bytes: bytes

    @property
    def player(self) -> Optional[CarStatusData]:
        index = self.header.player_car_index
        return self.cars[index] if 0 <= index < len(self.cars) else None


@register_decoder(PacketId.CAR_STATUS)
def decode_car_status_packet(header: PacketHeader, datagram: bytes) -> CarStatusPacket:
    body_size = len(datagram) - HEADER_SIZE
    entry_size, leftover = divmod(body_size, CARS_IN_PACKET)
    if leftover != 0 or entry_size < LEADING_STRUCT.size:
        raise ValueError(
            f"Car Status packet is {len(datagram)} bytes, which doesn't split into "
            f"{CARS_IN_PACKET} cars. Is the in-game UDP Format set to 2025?")
    cars = []
    for car_index in range(CARS_IN_PACKET):
        start = HEADER_SIZE + car_index * entry_size
        raw_slice = datagram[start:start + entry_size]
        raw = RawCarStatus(*LEADING_STRUCT.unpack_from(raw_slice), raw_bytes=raw_slice)
        cars.append(CarStatusData.from_raw(raw))
    return CarStatusPacket(header=header, cars=cars, entry_size_bytes=entry_size,
                           raw_bytes=datagram)
