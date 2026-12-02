"""Time Trial packet (ID 14): three 24-byte data sets (session best, personal best, rival)."""
import struct
from dataclasses import dataclass

from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

TIME_TRIAL_STRUCT = struct.Struct("<BBIIIIBBBBBB")
DATA_SETS_IN_PACKET = 3


@dataclass
class RawTimeTrialDataSet:
    """One data set exactly as the game sends it."""
    car_index: int
    team_id: int
    lap_time_in_ms: int
    sector1_time_in_ms: int
    sector2_time_in_ms: int
    sector3_time_in_ms: int
    traction_control: int
    gearbox_assist: int
    anti_lock_brakes: int
    equal_car_performance: int
    custom_setup: int
    valid: int
    raw_bytes: bytes = b""


@dataclass
class TimeTrialEntry:
    """Readable version of one data set."""
    raw: RawTimeTrialDataSet
    car_index: int
    lap_time_ms: int
    sector1_time_ms: int
    sector2_time_ms: int
    sector3_time_ms: int
    is_valid: bool

    @classmethod
    def from_raw(cls, raw: RawTimeTrialDataSet) -> "TimeTrialEntry":
        return cls(
            raw=raw,
            car_index=raw.car_index,
            lap_time_ms=raw.lap_time_in_ms,
            sector1_time_ms=raw.sector1_time_in_ms,
            sector2_time_ms=raw.sector2_time_in_ms,
            sector3_time_ms=raw.sector3_time_in_ms,
            is_valid=bool(raw.valid),
        )


@dataclass
class TimeTrialPacket:
    header: PacketHeader
    session_best: TimeTrialEntry
    personal_best: TimeTrialEntry
    rival: TimeTrialEntry
    raw_bytes: bytes


def _decode_data_set(datagram: bytes, set_index: int) -> TimeTrialEntry:
    start = HEADER_SIZE + set_index * TIME_TRIAL_STRUCT.size
    raw_slice = datagram[start:start + TIME_TRIAL_STRUCT.size]
    raw = RawTimeTrialDataSet(*TIME_TRIAL_STRUCT.unpack(raw_slice), raw_bytes=raw_slice)
    return TimeTrialEntry.from_raw(raw)


@register_decoder(PacketId.TIME_TRIAL)
def decode_time_trial_packet(header: PacketHeader, datagram: bytes) -> TimeTrialPacket:
    needed = HEADER_SIZE + DATA_SETS_IN_PACKET * TIME_TRIAL_STRUCT.size
    if len(datagram) < needed:
        raise ValueError(f"Time Trial packet is {len(datagram)} bytes, need at least {needed}")
    return TimeTrialPacket(
        header=header,
        session_best=_decode_data_set(datagram, 0),
        personal_best=_decode_data_set(datagram, 1),
        rival=_decode_data_set(datagram, 2),
        raw_bytes=datagram,
    )
