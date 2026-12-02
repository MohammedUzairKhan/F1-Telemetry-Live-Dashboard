"""Participants packet (ID 4): who is driving each car. Sent about every 5 seconds.

One entry per car, 22 cars per packet, after a one-byte count of active cars. The entry
size is worked out from the packet length, so both F1 25 (57-byte entries, 32-byte names)
and F1 24 (60-byte entries, 48-byte names) decode.
"""
import struct
from dataclasses import dataclass
from typing import List, Optional

from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

CARS_IN_PACKET = 22
COUNT_STRUCT = struct.Struct("<B")
# ai controlled, driver id, network id, team id, my team, race number, nationality
LEADING_STRUCT = struct.Struct("<BBBBBBB")
# Name length by entry size. Anything else falls back to the F1 25 length.
NAME_LENGTH_BY_ENTRY_SIZE = {57: 32, 60: 48}
DEFAULT_NAME_LENGTH = 32

# Team IDs for the current F1 grid in F1 25. Others (classic, F2, my team) show as "team N".
TEAM_NAMES = {
    0: "Mercedes", 1: "Ferrari", 2: "Red Bull", 3: "Williams", 4: "Aston Martin",
    5: "Alpine", 6: "RB", 7: "Haas", 8: "McLaren", 9: "Sauber",
}


@dataclass
class RawParticipant:
    """One car's leading fields exactly as the game sends them. raw_bytes is the whole entry."""
    ai_controlled: int
    driver_id: int
    network_id: int
    team_id: int
    my_team: int
    race_number: int
    nationality: int
    name_bytes: bytes
    raw_bytes: bytes = b""


@dataclass
class ParticipantData:
    """Readable version of one participant."""
    raw: RawParticipant
    name: str
    team_name: str
    race_number: int
    is_ai: bool

    @classmethod
    def from_raw(cls, raw: RawParticipant, car_index: int) -> "ParticipantData":
        name = raw.name_bytes.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
        return cls(
            raw=raw,
            name=name or f"Car {car_index}",
            team_name=TEAM_NAMES.get(raw.team_id, f"team {raw.team_id}"),
            race_number=raw.race_number,
            is_ai=bool(raw.ai_controlled),
        )


@dataclass
class ParticipantsPacket:
    header: PacketHeader
    num_active_cars: int
    cars: List[ParticipantData]
    entry_size_bytes: int
    raw_bytes: bytes

    @property
    def player(self) -> Optional[ParticipantData]:
        index = self.header.player_car_index
        return self.cars[index] if 0 <= index < len(self.cars) else None


@register_decoder(PacketId.PARTICIPANTS)
def decode_participants_packet(header: PacketHeader, datagram: bytes) -> ParticipantsPacket:
    body_size = len(datagram) - HEADER_SIZE - COUNT_STRUCT.size
    entry_size, leftover = divmod(body_size, CARS_IN_PACKET)
    name_length = NAME_LENGTH_BY_ENTRY_SIZE.get(entry_size, DEFAULT_NAME_LENGTH)
    if leftover != 0 or entry_size < LEADING_STRUCT.size + name_length:
        raise ValueError(
            f"Participants packet is {len(datagram)} bytes, which doesn't split into "
            f"{CARS_IN_PACKET} cars. Is the in-game UDP Format set to 2025?")
    (num_active_cars,) = COUNT_STRUCT.unpack_from(datagram, HEADER_SIZE)
    cars = []
    for car_index in range(CARS_IN_PACKET):
        start = HEADER_SIZE + COUNT_STRUCT.size + car_index * entry_size
        raw_slice = datagram[start:start + entry_size]
        leading = LEADING_STRUCT.unpack_from(raw_slice)
        name_start = LEADING_STRUCT.size
        name_bytes = raw_slice[name_start:name_start + name_length]
        raw = RawParticipant(*leading, name_bytes=name_bytes, raw_bytes=raw_slice)
        cars.append(ParticipantData.from_raw(raw, car_index))
    return ParticipantsPacket(header=header, num_active_cars=num_active_cars, cars=cars,
                              entry_size_bytes=entry_size, raw_bytes=datagram)
