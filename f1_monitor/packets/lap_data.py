"""Lap Data packet (ID 2): one 57-byte entry per car, 22 cars per packet."""
import struct
from dataclasses import dataclass
from typing import List, Optional

from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# One car's entry. 15 single bytes sit between the three floats and the last group.
LAP_DATA_STRUCT = struct.Struct("<IIHBHBHBHBfff" + "B" * 15 + "HHBfB")
CARS_IN_PACKET = 22
# After the 22 cars: two bytes (time-trial PB car index, time-trial rival car index).
TRAILER_STRUCT = struct.Struct("<BB")
EXPECTED_PACKET_SIZE = HEADER_SIZE + CARS_IN_PACKET * LAP_DATA_STRUCT.size + TRAILER_STRUCT.size

SECTOR_NAMES = {0: "S1", 1: "S2", 2: "S3"}


@dataclass
class RawLapData:
    """One car's entry exactly as the game sends it (field order = struct order)."""
    last_lap_time_in_ms: int
    current_lap_time_in_ms: int
    sector1_time_ms_part: int
    sector1_time_minutes_part: int
    sector2_time_ms_part: int
    sector2_time_minutes_part: int
    delta_to_car_in_front_ms_part: int
    delta_to_car_in_front_minutes_part: int
    delta_to_race_leader_ms_part: int
    delta_to_race_leader_minutes_part: int
    lap_distance: float
    total_distance: float
    safety_car_delta: float
    car_position: int
    current_lap_num: int
    pit_status: int
    num_pit_stops: int
    sector: int
    current_lap_invalid: int
    penalties: int
    total_warnings: int
    corner_cutting_warnings: int
    num_unserved_drive_through_pens: int
    num_unserved_stop_go_pens: int
    grid_position: int
    driver_status: int
    result_status: int
    pit_lane_timer_active: int
    pit_lane_time_in_lane_in_ms: int
    pit_stop_timer_in_ms: int
    pit_stop_should_serve_pen: int
    speed_trap_fastest_speed: float
    speed_trap_fastest_lap: int
    raw_bytes: bytes = b""


@dataclass
class LapData:
    """Readable version of one car's lap data (times in ms, flags as bools)."""
    raw: RawLapData
    last_lap_time_ms: int
    current_lap_time_ms: int
    sector1_time_ms: int
    sector2_time_ms: int
    delta_to_car_in_front_ms: int
    delta_to_race_leader_ms: int
    lap_distance_m: float       # metres around the current lap (negative before the line)
    total_distance_m: float
    car_position: int
    current_lap_number: int
    sector_name: str            # "S1", "S2" or "S3"
    current_lap_invalid: bool
    num_pit_stops: int
    penalties_s: int

    @classmethod
    def from_raw(cls, raw: RawLapData) -> "LapData":
        return cls(
            raw=raw,
            last_lap_time_ms=raw.last_lap_time_in_ms,
            current_lap_time_ms=raw.current_lap_time_in_ms,
            sector1_time_ms=_minutes_and_ms_to_ms(raw.sector1_time_minutes_part, raw.sector1_time_ms_part),
            sector2_time_ms=_minutes_and_ms_to_ms(raw.sector2_time_minutes_part, raw.sector2_time_ms_part),
            delta_to_car_in_front_ms=_minutes_and_ms_to_ms(
                raw.delta_to_car_in_front_minutes_part, raw.delta_to_car_in_front_ms_part),
            delta_to_race_leader_ms=_minutes_and_ms_to_ms(
                raw.delta_to_race_leader_minutes_part, raw.delta_to_race_leader_ms_part),
            lap_distance_m=raw.lap_distance,
            total_distance_m=raw.total_distance,
            car_position=raw.car_position,
            current_lap_number=raw.current_lap_num,
            sector_name=SECTOR_NAMES.get(raw.sector, f"S?({raw.sector})"),
            current_lap_invalid=bool(raw.current_lap_invalid),
            num_pit_stops=raw.num_pit_stops,
            penalties_s=raw.penalties,
        )


def _minutes_and_ms_to_ms(minutes_part: int, ms_part: int) -> int:
    """The game splits some times into a minutes byte and a milliseconds part."""
    return minutes_part * 60_000 + ms_part


@dataclass
class LapDataPacket:
    header: PacketHeader
    cars: List[LapData]
    time_trial_pb_car_index: int
    time_trial_rival_car_index: int
    raw_bytes: bytes
    size_matches_spec: bool

    @property
    def player(self) -> Optional[LapData]:
        index = self.header.player_car_index
        return self.cars[index] if 0 <= index < len(self.cars) else None


def _decode_one_car(datagram: bytes, car_index: int) -> LapData:
    start = HEADER_SIZE + car_index * LAP_DATA_STRUCT.size
    raw_slice = datagram[start:start + LAP_DATA_STRUCT.size]
    raw = RawLapData(*LAP_DATA_STRUCT.unpack(raw_slice), raw_bytes=raw_slice)
    return LapData.from_raw(raw)


@register_decoder(PacketId.LAP_DATA)
def decode_lap_data_packet(header: PacketHeader, datagram: bytes) -> LapDataPacket:
    cars_end = HEADER_SIZE + CARS_IN_PACKET * LAP_DATA_STRUCT.size
    if len(datagram) < cars_end:
        raise ValueError(
            f"Lap Data packet is {len(datagram)} bytes, need at least {cars_end}. "
            f"Is the in-game UDP Format set to 2025?")
    cars = [_decode_one_car(datagram, i) for i in range(CARS_IN_PACKET)]
    if len(datagram) >= cars_end + TRAILER_STRUCT.size:
        pb_car_index, rival_car_index = TRAILER_STRUCT.unpack_from(datagram, cars_end)
    else:
        pb_car_index, rival_car_index = 255, 255
    return LapDataPacket(
        header=header,
        cars=cars,
        time_trial_pb_car_index=pb_car_index,
        time_trial_rival_car_index=rival_car_index,
        raw_bytes=datagram,
        size_matches_spec=(len(datagram) == EXPECTED_PACKET_SIZE),
    )
