"""Takes one UDP datagram, decodes it, and updates the TelemetryState.

Each packet type gets its own small handler. To use a new packet type:
  1. write its decoder in packets/ (see packets/lap_data.py)
  2. add a 'latest_..._packet' field to TelemetryState (state.py)
  3. write a handler here with @register_handler(PacketId.X)
"""
import struct
from typing import Callable, Dict

from packets import (
    DECODERS, CarDamagePacket, CarSetupsPacket, CarStatusPacket, CarTelemetryPacket, LapDataPacket,
    MotionExPacket, MotionPacket, PacketId, ParticipantsPacket, SessionHistoryPacket, SessionPacket,
    TimeTrialPacket,
    decode_header,
)
from state import TelemetryState

HandlerFunction = Callable[[TelemetryState, object], None]
HANDLERS: Dict[PacketId, HandlerFunction] = {}


def register_handler(packet_id: PacketId):
    def attach(handler_function: HandlerFunction) -> HandlerFunction:
        HANDLERS[packet_id] = handler_function
        return handler_function
    return attach


# --------------------------------------------------------------------------
# One handler per packet type
# --------------------------------------------------------------------------
@register_handler(PacketId.SESSION)
def handle_session_packet(state: TelemetryState, packet: SessionPacket) -> None:
    state.latest_session_packet = packet
    state.track_map.set_track(packet.session.track_id, packet.session.track_length_m)


@register_handler(PacketId.MOTION)
def handle_motion_packet(state: TelemetryState, packet: MotionPacket) -> None:
    state.latest_motion_packet = packet
    state.track_map.add_positions(packet, state.latest_lap_data_packet)


@register_handler(PacketId.LAP_DATA)
def handle_lap_data_packet(state: TelemetryState, packet: LapDataPacket) -> None:
    state.latest_lap_data_packet = packet
    player = packet.player
    if player is None:
        return
    state.furthest_lap_distance_m = max(state.furthest_lap_distance_m, player.lap_distance_m)
    state.lap_history.update(player)
    # Every car, not just yours: lap and sector times plus speed traces for comparisons.
    state.all_cars.update(packet, state.latest_car_telemetry_packet, state.track_length_m)
    state.track_map.update_lap(player, state.all_cars.sector_start_distances_m)


@register_handler(PacketId.PARTICIPANTS)
def handle_participants_packet(state: TelemetryState, packet: ParticipantsPacket) -> None:
    state.latest_participants_packet = packet


@register_handler(PacketId.SESSION_HISTORY)
def handle_session_history_packet(state: TelemetryState, packet: SessionHistoryPacket) -> None:
    state.all_cars.apply_history(packet)


@register_handler(PacketId.TIME_TRIAL)
def handle_time_trial_packet(state: TelemetryState, packet: TimeTrialPacket) -> None:
    state.latest_time_trial_packet = packet


@register_handler(PacketId.CAR_STATUS)
def handle_car_status_packet(state: TelemetryState, packet: CarStatusPacket) -> None:
    state.latest_car_status_packet = packet


@register_handler(PacketId.CAR_DAMAGE)
def handle_car_damage_packet(state: TelemetryState, packet: CarDamagePacket) -> None:
    state.latest_car_damage_packet = packet
    state.update_tyre_tracking()  # new wear reading: feed the projection


@register_handler(PacketId.CAR_TELEMETRY)
def handle_car_telemetry_packet(state: TelemetryState, packet: CarTelemetryPacket) -> None:
    state.latest_car_telemetry_packet = packet
    state.track_map.add_telemetry(state.player_lap_data, packet.player)
    # Car Telemetry is the fastest packet, so it sets the recording rate: one row each time.
    state.recorder.record_row(state)


@register_handler(PacketId.CAR_SETUPS)
def handle_car_setups_packet(state: TelemetryState, packet: CarSetupsPacket) -> None:
    state.latest_car_setups_packet = packet
    # A changed setup means earlier handling data no longer applies: measure afresh.
    state.setup_assistant.tracker.note_setup(packet.player)


@register_handler(PacketId.MOTION_EX)
def handle_motion_ex_packet(state: TelemetryState, packet: MotionExPacket) -> None:
    state.latest_motion_ex_packet = packet
    state.setup_assistant.tracker.update(
        packet.header.session_time_s, packet.data,
        state.player_car_telemetry, state.player_lap_data)


# --------------------------------------------------------------------------
# Entry point used by the socket loop
# --------------------------------------------------------------------------
def ingest_datagram(state: TelemetryState, datagram: bytes, address, now: float) -> None:
    state.connection.record_datagram(address, now)

    header = decode_header(datagram)
    if header is None:
        state.connection.record_malformed(f"datagram too short for a header ({len(datagram)} bytes)")
        return

    state.latest_header = header
    state.connection.packets_by_id[header.packet_id] += 1

    if state.current_session_uid is not None and header.session_uid != state.current_session_uid:
        state.reset_for_new_session()
    state.current_session_uid = header.session_uid

    try:
        packet_id = PacketId(header.packet_id)
    except ValueError:
        return  # a packet ID we don't know about; counted above, nothing more to do

    decoder = DECODERS.get(packet_id)
    if decoder is None:
        return  # known packet type we haven't written a decoder for yet

    try:
        packet = decoder(header, datagram)
    except (struct.error, ValueError) as error:
        state.connection.record_malformed(f"{header.packet_name}: {error}")
        return

    handler = HANDLERS.get(packet_id)
    if handler is not None:
        handler(state, packet)
