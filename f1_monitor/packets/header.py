"""The 29-byte header that starts every F1 UDP packet, plus the packet ID list."""
import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Optional


class PacketId(IntEnum):
    """What the 'packet_id' byte in the header means."""
    MOTION = 0
    SESSION = 1
    LAP_DATA = 2
    EVENT = 3
    PARTICIPANTS = 4
    CAR_SETUPS = 5
    CAR_TELEMETRY = 6
    CAR_STATUS = 7
    FINAL_CLASSIFICATION = 8
    LOBBY_INFO = 9
    CAR_DAMAGE = 10
    SESSION_HISTORY = 11
    TYRE_SETS = 12
    MOTION_EX = 13
    TIME_TRIAL = 14
    LAP_POSITIONS = 15


def packet_name(packet_id: int) -> str:
    """Readable name for a packet ID, even if the ID is one we don't know."""
    try:
        return PacketId(packet_id).name
    except ValueError:
        return f"UNKNOWN_{packet_id}"


# Little-endian, no padding.
HEADER_STRUCT = struct.Struct("<HBBBBBQfIIBB")
HEADER_SIZE = HEADER_STRUCT.size  # 29 bytes


@dataclass
class PacketHeader:
    """Header fields exactly as the game sends them, plus the raw bytes."""
    packet_format: int               # e.g. 2025
    game_year: int                   # e.g. 25
    game_major_version: int
    game_minor_version: int
    packet_version: int
    packet_id: int                   # see PacketId
    session_uid: int                 # unique ID of the current session
    session_time_s: float            # seconds since the session started
    frame_identifier: int
    overall_frame_identifier: int
    player_car_index: int            # index of your car in the per-car arrays
    secondary_player_car_index: int  # split-screen second player (255 = none)
    raw_bytes: bytes = b""

    @property
    def packet_name(self) -> str:
        return packet_name(self.packet_id)


def decode_header(datagram: bytes) -> Optional[PacketHeader]:
    """Decode the header, or return None if the datagram is too short to have one."""
    if len(datagram) < HEADER_SIZE:
        return None
    values = HEADER_STRUCT.unpack_from(datagram)
    return PacketHeader(*values, raw_bytes=datagram[:HEADER_SIZE])
