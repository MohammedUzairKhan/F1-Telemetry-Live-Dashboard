"""Motion Ex packet (ID 13): extra physics for the player's car only.

This is the packet with per-wheel slip: the slip ratio says whether a wheel is locking
(negative, under braking) or spinning (positive, under power), and the slip angle says
how much a tyre is sliding sideways. The setup assistant uses it to spot lock-ups,
wheelspin, understeer and oversteer.

Only the fields up to the front wheels angle are decoded; they sit at the same place in
F1 23, 24 and 25. F1 25 adds more after them (packet size 273 bytes).
"""
import struct
from dataclasses import dataclass

from .common import WheelValues
from .header import HEADER_SIZE, PacketHeader, PacketId
from .registry import register_decoder

# 8 per-wheel float arrays (RL, RR, FL, FR): suspension position, velocity, acceleration,
# wheel speed, slip ratio, slip angle, lateral force, longitudinal force; then height of
# the centre of gravity, local velocity x/y/z, angular velocity x/y/z, angular
# acceleration x/y/z and the front wheels angle.
LEADING_STRUCT = struct.Struct("<" + "ffff" * 8 + "f" + "fff" * 3 + "f")
EXPECTED_PACKET_SIZE = 273   # F1 25


@dataclass
class MotionExData:
    """Readable version of the fields the monitor uses."""
    suspension_position: WheelValues
    wheel_speed_mps: WheelValues
    wheel_slip_ratio: WheelValues      # <0 locking, >0 spinning
    wheel_slip_angle_rad: WheelValues
    wheel_lateral_force: WheelValues
    wheel_longitudinal_force: WheelValues
    local_velocity_x: float            # sideways, m/s
    local_velocity_z: float            # forwards, m/s
    yaw_rate_rad_s: float              # angular velocity around the vertical axis
    front_wheels_angle_rad: float


@dataclass
class MotionExPacket:
    header: PacketHeader
    data: MotionExData
    raw_bytes: bytes
    size_matches_spec: bool

    @property
    def player(self) -> MotionExData:
        return self.data


def _wheels(values, first: int) -> WheelValues:
    return WheelValues.from_game_order(*values[first:first + 4])


@register_decoder(PacketId.MOTION_EX)
def decode_motion_ex_packet(header: PacketHeader, datagram: bytes) -> MotionExPacket:
    needed = HEADER_SIZE + LEADING_STRUCT.size
    if len(datagram) < needed:
        raise ValueError(f"Motion Ex packet is {len(datagram)} bytes, need at least {needed}.")
    v = LEADING_STRUCT.unpack_from(datagram, HEADER_SIZE)
    # 0 suspension pos, 4 velocity, 8 acceleration, 12 wheel speed, 16 slip ratio,
    # 20 slip angle, 24 lateral force, 28 longitudinal force, 32 COG height,
    # 33-35 local velocity, 36-38 angular velocity, 39-41 angular acceleration, 42 wheels angle
    data = MotionExData(
        suspension_position=_wheels(v, 0),
        wheel_speed_mps=_wheels(v, 12),
        wheel_slip_ratio=_wheels(v, 16),
        wheel_slip_angle_rad=_wheels(v, 20),
        wheel_lateral_force=_wheels(v, 24),
        wheel_longitudinal_force=_wheels(v, 28),
        local_velocity_x=v[33],
        local_velocity_z=v[35],
        yaw_rate_rad_s=v[37],
        front_wheels_angle_rad=v[42],
    )
    return MotionExPacket(header=header, data=data, raw_bytes=datagram,
                          size_matches_spec=(len(datagram) == EXPECTED_PACKET_SIZE))
