"""Session packet (ID 1). Only the first few fields are decoded so far.

To decode more, add fields to RawSessionStart and extend SESSION_START_STRUCT in
the same order as the F1 25 packet spec.
"""
import struct
from dataclasses import dataclass

from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# weather u8, track temp i8, air temp i8, total laps u8, track length u16,
# session type u8, track id i8
SESSION_START_STRUCT = struct.Struct("<BbbBHBb")

WEATHER_NAMES = {
    0: "clear", 1: "light cloud", 2: "overcast",
    3: "light rain", 4: "heavy rain", 5: "storm",
}


@dataclass
class RawSessionStart:
    """Fields exactly as the game sends them."""
    weather: int
    track_temperature: int
    air_temperature: int
    total_laps: int
    track_length: int
    session_type: int
    track_id: int
    raw_bytes: bytes = b""


@dataclass
class SessionData:
    """Readable version of the session fields."""
    raw: RawSessionStart
    weather_name: str
    track_temperature_c: int
    air_temperature_c: int
    total_laps: int
    track_length_m: int
    session_type_id: int
    track_id: int

    @classmethod
    def from_raw(cls, raw: RawSessionStart) -> "SessionData":
        return cls(
            raw=raw,
            weather_name=WEATHER_NAMES.get(raw.weather, f"unknown({raw.weather})"),
            track_temperature_c=raw.track_temperature,
            air_temperature_c=raw.air_temperature,
            total_laps=raw.total_laps,
            track_length_m=raw.track_length,
            session_type_id=raw.session_type,
            track_id=raw.track_id,
        )


@dataclass
class SessionPacket:
    header: PacketHeader
    session: SessionData
    raw_bytes: bytes


@register_decoder(PacketId.SESSION)
def decode_session_packet(header: PacketHeader, datagram: bytes) -> SessionPacket:
    end = HEADER_SIZE + SESSION_START_STRUCT.size
    if len(datagram) < end:
        raise ValueError(f"Session packet too short: {len(datagram)} bytes")
    raw_slice = datagram[HEADER_SIZE:end]
    raw = RawSessionStart(*SESSION_START_STRUCT.unpack(raw_slice), raw_bytes=raw_slice)
    return SessionPacket(header=header, session=SessionData.from_raw(raw), raw_bytes=datagram)
