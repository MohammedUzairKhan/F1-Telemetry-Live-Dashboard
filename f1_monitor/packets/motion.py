"""Motion packet (ID 0): one 60-byte entry per car, 22 cars per packet.

Gives each car's position in the world, which is what the track map is drawn from.
The game's world is Y-up: a top-down map uses X (across) and Z (along).
"""
import struct
from dataclasses import dataclass
from typing import List, Optional

from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# position xyz f, velocity xyz f, forward dir xyz i16, right dir xyz i16,
# g-force lateral/longitudinal/vertical f, yaw/pitch/roll f (radians)
CAR_MOTION_STRUCT = struct.Struct("<ffffff" "hhh" "hhh" "fff" "fff")
CARS_IN_PACKET = 22
EXPECTED_PACKET_SIZE = HEADER_SIZE + CARS_IN_PACKET * CAR_MOTION_STRUCT.size  # 1349
# The direction vectors are normalised and sent as int16: divide by this to get -1..1.
DIRECTION_SCALE = 32767.0


@dataclass
class CarMotionData:
    world_position_x: float
    world_position_y: float
    world_position_z: float
    world_velocity_x: float
    world_velocity_y: float
    world_velocity_z: float
    world_forward_dir_x: int
    world_forward_dir_y: int
    world_forward_dir_z: int
    world_right_dir_x: int
    world_right_dir_y: int
    world_right_dir_z: int
    g_force_lateral: float
    g_force_longitudinal: float
    g_force_vertical: float
    yaw: float
    pitch: float
    roll: float

    @property
    def map_position(self):
        """(x, z): where the car is on a top-down map, in metres."""
        return self.world_position_x, self.world_position_z


@dataclass
class MotionPacket:
    header: PacketHeader
    cars: List[CarMotionData]
    raw_bytes: bytes
    size_matches_spec: bool

    @property
    def player(self) -> Optional[CarMotionData]:
        index = self.header.player_car_index
        return self.cars[index] if 0 <= index < len(self.cars) else None


@register_decoder(PacketId.MOTION)
def decode_motion_packet(header: PacketHeader, datagram: bytes) -> MotionPacket:
    end = HEADER_SIZE + CARS_IN_PACKET * CAR_MOTION_STRUCT.size
    if len(datagram) < end:
        raise ValueError(
            f"Motion packet is {len(datagram)} bytes, need at least {end}. "
            f"Is the in-game UDP Format set to 2025?")
    cars = [CarMotionData(*CAR_MOTION_STRUCT.unpack_from(datagram, HEADER_SIZE + i * CAR_MOTION_STRUCT.size))
            for i in range(CARS_IN_PACKET)]
    return MotionPacket(header=header, cars=cars, raw_bytes=datagram,
                        size_matches_spec=(len(datagram) == EXPECTED_PACKET_SIZE))
