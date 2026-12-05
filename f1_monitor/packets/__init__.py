"""Everything that turns raw UDP bytes into readable Python objects.

One file per packet type. Importing the modules below is what registers their decoders.
"""
from .header import HEADER_SIZE, PacketHeader, PacketId, decode_header, packet_name
from .registry import DECODERS, register_decoder

# Importing a packet module registers its decoder. Add new packet modules here.
from . import (  # noqa: F401
    session, lap_data, time_trial, car_status, car_damage, car_telemetry,
    participants, session_history, car_setups, motion_ex, motion,
)

from .common import WheelValues
from .lap_data import LapData, LapDataPacket, RawLapData
from .session import SessionData, SessionPacket, RawSessionStart
from .time_trial import TimeTrialEntry, TimeTrialPacket, RawTimeTrialDataSet
from .car_status import CarStatusData, CarStatusPacket, RawCarStatus
from .car_damage import CarDamageData, CarDamagePacket, RawCarDamage
from .car_telemetry import CarTelemetryData, CarTelemetryPacket, RawCarTelemetry
from .participants import ParticipantData, ParticipantsPacket
from .session_history import HistoryLap, SessionHistoryPacket
from .car_setups import CarSetupData, CarSetupsPacket, RawCarSetup
from .motion_ex import MotionExData, MotionExPacket
from .motion import CarMotionData, MotionPacket
