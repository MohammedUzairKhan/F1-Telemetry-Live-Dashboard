"""Session History packet (ID 11): lap and sector times for one car.

The game sends one of these per car in turn (about 20 a second spread over the field), so
over a second or so every car's history arrives. It includes laps driven before the
monitor was started, which is why it is the best source of other drivers' lap times.
"""
import struct
from dataclasses import dataclass
from typing import List

from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# car index, num laps, num tyre stints, best lap num, best S1/S2/S3 lap num
SUMMARY_STRUCT = struct.Struct("<BBBBBBB")
# lap time ms u32, S1 ms u16 + min u8, S2 ms u16 + min u8, S3 ms u16 + min u8, valid flags u8
LAP_STRUCT = struct.Struct("<IHBHBHBB")
MAX_LAPS = 100

# lapValidBitFlags
LAP_VALID = 0x01
SECTOR1_VALID = 0x02
SECTOR2_VALID = 0x04
SECTOR3_VALID = 0x08


@dataclass
class HistoryLap:
    lap_number: int          # 1-based
    lap_time_ms: int
    sector1_time_ms: int
    sector2_time_ms: int
    sector3_time_ms: int
    is_valid: bool


@dataclass
class SessionHistoryPacket:
    header: PacketHeader
    car_index: int
    num_laps: int             # includes the lap being driven now
    best_lap_number: int      # 0 if none yet
    laps: List[HistoryLap]    # every lap with a lap time, i.e. completed laps
    raw_bytes: bytes


def _to_ms(minutes_part: int, ms_part: int) -> int:
    return minutes_part * 60_000 + ms_part


@register_decoder(PacketId.SESSION_HISTORY)
def decode_session_history_packet(header: PacketHeader, datagram: bytes) -> SessionHistoryPacket:
    if len(datagram) < HEADER_SIZE + SUMMARY_STRUCT.size:
        raise ValueError(f"Session History packet too short: {len(datagram)} bytes")
    car_index, num_laps, _stints, best_lap, _b1, _b2, _b3 = SUMMARY_STRUCT.unpack_from(
        datagram, HEADER_SIZE)
    laps = []
    lap_start = HEADER_SIZE + SUMMARY_STRUCT.size
    for lap_index in range(min(num_laps, MAX_LAPS)):
        offset = lap_start + lap_index * LAP_STRUCT.size
        if offset + LAP_STRUCT.size > len(datagram):
            raise ValueError(f"Session History packet is {len(datagram)} bytes, too short "
                             f"for {num_laps} laps")
        lap_ms, s1_ms, s1_min, s2_ms, s2_min, s3_ms, s3_min, flags = LAP_STRUCT.unpack_from(
            datagram, offset)
        if lap_ms == 0:
            continue  # the lap in progress (or a lap that never finished)
        laps.append(HistoryLap(
            lap_number=lap_index + 1,
            lap_time_ms=lap_ms,
            sector1_time_ms=_to_ms(s1_min, s1_ms),
            sector2_time_ms=_to_ms(s2_min, s2_ms),
            sector3_time_ms=_to_ms(s3_min, s3_ms),
            is_valid=bool(flags & LAP_VALID),
        ))
    return SessionHistoryPacket(header=header, car_index=car_index, num_laps=num_laps,
                                best_lap_number=best_lap, laps=laps, raw_bytes=datagram)
