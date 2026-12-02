"""The on-screen display. Each panel is one small function that returns lines of text.

To add a panel: write a function with the signature (state, now) -> list of strings,
then add it to a group in PANEL_GROUPS at the bottom. To hide a panel: comment it out.
"""
from typing import Callable, Dict, List, Optional, Sequence

from formatting import (
    dataclass_field_lines, format_ms, hex_rows, make_progress_bar,
)
from packets import HEADER_SIZE, WheelValues, packet_name
from packets.car_telemetry import EXPECTED_PACKET_SIZE as CAR_TELEMETRY_EXPECTED_SIZE
from packets.lap_data import EXPECTED_PACKET_SIZE
from state import TelemetryState
from trackers import MIN_LAPS_OF_DATA_FOR_PROJECTION, TYRE_WEAR_LIMIT_PERCENT

Panel = Callable[[TelemetryState, float], List[str]]


# --------------------------------------------------------------------------
# Connection
# --------------------------------------------------------------------------
def connection_panel(state: TelemetryState, now: float) -> List[str]:
    connection = state.connection
    header = state.latest_header
    top_packet_types = ", ".join(
        f"{packet_name(packet_id)}:{count}"
        for packet_id, count in connection.packets_by_id.most_common(5)
    )
    source_ip = connection.source_address[0] if connection.source_address else "-"
    lines = [
        f"== F1 UDP monitor == [{connection.status_text(now)}]  "
        f"{connection.packets_per_second:6.1f} pkt/s  total {connection.total_datagrams}  "
        f"malformed {connection.malformed_datagrams}",
        f"format {header.packet_format if header else '-'} "
        f"(year {header.game_year if header else '-'})  src {source_ip}  {top_packet_types}",
    ]
    if connection.last_error:
        lines.append(f"last error: {connection.last_error}")
    return lines


# --------------------------------------------------------------------------
# Processed (readable) data
# --------------------------------------------------------------------------
def live_lap_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- LIVE LAP --"]
    player = state.player_lap_data
    if player is None:
        lines.append("  waiting for Lap Data packets (get on track)...")
        return lines

    progress_fraction, track_length_m, length_is_estimate = state.lap_progress()
    validity = "INVALID" if player.current_lap_invalid else "valid"
    length_text = f"{track_length_m:.0f}" if track_length_m else "?"
    estimate_note = " (estimate, waiting for Session packet)" if length_is_estimate else ""

    lines.append(f"  Lap {player.current_lap_number}   Pos {player.car_position}   "
                 f"Sector {player.sector_name}   {validity}")
    lines.append(f"  Current  {format_ms(player.current_lap_time_ms)}     "
                 f"Last  {format_ms(player.last_lap_time_ms)}")
    lines.append(f"  S1 {format_ms(player.sector1_time_ms)}   S2 {format_ms(player.sector2_time_ms)}")
    lines.append(f"  {make_progress_bar(progress_fraction)} {progress_fraction * 100:5.1f}%   "
                 f"{player.lap_distance_m:7.1f} m / {length_text} m{estimate_note}")
    return lines


def lap_history_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- LAP HISTORY (this run) --"]
    completed_laps = state.lap_history.completed_laps
    if not completed_laps:
        lines.append("  no completed laps yet")
        return lines
    for lap in completed_laps[-5:]:
        note = "" if lap.was_valid else "(invalid)"
        lines.append(f"  Lap {lap.lap_number:>2}  {format_ms(lap.lap_time_ms)}  {note}")
    best_ms = state.lap_history.best_valid_lap_time_ms()
    if best_ms:
        lines.append(f"  Best valid: {format_ms(best_ms)}")
    return lines


def time_trial_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- TIME TRIAL PACKET --"]
    packet = state.latest_time_trial_packet
    if packet is None:
        lines.append("  none received yet (sent less often; may take a few seconds)")
        return lines
    rows = [
        ("Session best", packet.session_best),
        ("Personal best", packet.personal_best),
        ("Rival", packet.rival),
    ]
    for label, entry in rows:
        validity = "valid" if entry.is_valid else "invalid"
        lines.append(
            f"  {label:<13} {format_ms(entry.lap_time_ms)}  "
            f"S1 {format_ms(entry.sector1_time_ms)}  S2 {format_ms(entry.sector2_time_ms)}  "
            f"S3 {format_ms(entry.sector3_time_ms)}  {validity}")
    return lines


def _format_number(value: Optional[float], decimals: int = 1) -> str:
    return "--" if value is None else f"{value:.{decimals}f}"


def _wheel_row(label: str, values: WheelValues, decimals: int = 1) -> str:
    """One table row with a column per wheel, in the order FL FR RL RR."""
    columns = "".join(f"{_format_number(v, decimals):>8}" for v in values.display_order())
    return f"  {label:<14}{columns}"


def tyre_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- TYRES --"]
    status = state.player_car_status
    damage = state.player_car_damage
    if status is None or damage is None:
        lines.append("  waiting for Car Status and Car Damage packets...")
        return lines

    tracker = state.tyre_tracker
    lines.append(f"  Compound {status.visual_tyre_compound_name} ({status.actual_tyre_compound_name})"
                 f"   Age {status.tyre_age_laps} laps")
    lines.append(f"  {'':<14}{'FL':>8}{'FR':>8}{'RL':>8}{'RR':>8}")
    lines.append(_wheel_row("Wear %", damage.tyre_wear_percent))

    projection = tracker.projection
    if projection is None:
        lines.append(f"  Projection: collecting data "
                     f"({tracker.laps_of_data:.1f} / {MIN_LAPS_OF_DATA_FOR_PROJECTION:.1f} laps driven)")
        return lines

    lines.append(_wheel_row("Wear % / lap", projection.wear_per_lap_percent, decimals=2))
    lines.append(_wheel_row(f"Laps to {TYRE_WEAR_LIMIT_PERCENT:.0f}%", projection.laps_remaining))
    if projection.worst_laps_remaining is None:
        lines.append("  Projection: no measurable wear yet")
    else:
        lines.append(f"  Projected life: ~{projection.projected_total_life_laps:.1f} laps total "
                     f"({projection.worst_laps_remaining:.1f} left on {projection.worst_tyre_label}, "
                     f"the worst tyre)")
    return lines


def tyre_temperature_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- TYRE TEMPERATURES (live) --"]
    telemetry = state.player_car_telemetry
    if telemetry is None:
        lines.append("  waiting for Car Telemetry packets...")
        return lines
    lines.append(f"  {'':<14}{'FL':>8}{'FR':>8}{'RL':>8}{'RR':>8}")
    lines.append(_wheel_row("Surface C", telemetry.tyre_surface_temperature_c, decimals=0))
    lines.append(_wheel_row("Inner C", telemetry.tyre_inner_temperature_c, decimals=0))
    return lines


def recording_panel(state: TelemetryState, now: float) -> List[str]:
    recorder = state.recorder
    return [
        "-- RECORDING --",
        f"  {recorder.row_count} rows x {len(recorder.column_names)} columns in memory "
        f"(saved to CSV when you press Ctrl+C)",
    ]


def processed_session_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- PROCESSED: session --"]
    packet = state.latest_session_packet
    if packet is None:
        lines.append("  none received yet")
        return lines
    lines += dataclass_field_lines(packet.session, fields_per_line=3)
    return lines


def processed_lap_data_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- PROCESSED: your car's lap data --"]
    player = state.player_lap_data
    if player is None:
        lines.append("  none received yet")
        return lines
    lines += dataclass_field_lines(player, fields_per_line=3)
    return lines


def processed_car_status_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- PROCESSED: your car's status --"]
    status = state.player_car_status
    if status is None:
        lines.append("  none received yet")
        return lines
    lines += dataclass_field_lines(status, fields_per_line=2)
    return lines


def processed_car_telemetry_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- PROCESSED: your car's telemetry --"]
    telemetry = state.player_car_telemetry
    if telemetry is None:
        lines.append("  none received yet")
        return lines
    lines += dataclass_field_lines(telemetry, fields_per_line=2)
    return lines


def processed_car_damage_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- PROCESSED: your car's damage --"]
    damage = state.player_car_damage
    if damage is None:
        lines.append("  none received yet")
        return lines
    lines += dataclass_field_lines(damage, fields_per_line=1)
    return lines


# --------------------------------------------------------------------------
# Raw data (exactly what the game sent)
# --------------------------------------------------------------------------
def raw_header_panel(state: TelemetryState, now: float) -> List[str]:
    header = state.latest_header
    lines = [f"-- RAW: last packet header ({HEADER_SIZE} bytes) --"]
    if header is None:
        lines.append("  none received yet")
        return lines
    lines += hex_rows(header.raw_bytes, bytes_per_row=HEADER_SIZE)
    lines += dataclass_field_lines(header, fields_per_line=3)
    return lines


def raw_lap_data_panel(state: TelemetryState, now: float) -> List[str]:
    packet = state.latest_lap_data_packet
    player = state.player_lap_data
    if packet is None or player is None:
        return ["-- RAW: your car's lap data --", "  none received yet"]
    lines = [
        f"-- RAW: your car's lap data slice ({len(player.raw.raw_bytes)} bytes; "
        f"full packet {len(packet.raw_bytes)} bytes, expected {EXPECTED_PACKET_SIZE}) --"
    ]
    lines += hex_rows(player.raw.raw_bytes, bytes_per_row=19)
    lines += dataclass_field_lines(player.raw, fields_per_line=2)
    if not packet.size_matches_spec:
        lines.append("  !! packet size differs from the expected F1 24/25 size - "
                     "check the in-game UDP Format is 2025")
    return lines


def raw_car_status_panel(state: TelemetryState, now: float) -> List[str]:
    packet = state.latest_car_status_packet
    status = state.player_car_status
    if packet is None or status is None:
        return ["-- RAW: your car's status --", "  none received yet"]
    lines = [f"-- RAW: your car's status entry ({packet.entry_size_bytes} bytes per car; "
             f"full packet {len(packet.raw_bytes)} bytes) --"]
    lines += hex_rows(status.raw.raw_bytes, bytes_per_row=19)
    lines += dataclass_field_lines(status.raw, fields_per_line=2)
    return lines


def raw_car_telemetry_panel(state: TelemetryState, now: float) -> List[str]:
    packet = state.latest_car_telemetry_packet
    telemetry = state.player_car_telemetry
    if packet is None or telemetry is None:
        return ["-- RAW: your car's telemetry --", "  none received yet"]
    lines = [
        f"-- RAW: your car's telemetry slice ({len(telemetry.raw.raw_bytes)} bytes; "
        f"full packet {len(packet.raw_bytes)} bytes, expected {CAR_TELEMETRY_EXPECTED_SIZE}) --"
    ]
    lines += hex_rows(telemetry.raw.raw_bytes, bytes_per_row=20)
    lines += dataclass_field_lines(telemetry.raw, fields_per_line=2)
    if not packet.size_matches_spec:
        lines.append("  !! packet size differs from the expected F1 24/25 size - "
                     "check the in-game UDP Format is 2025")
    return lines


def raw_car_damage_panel(state: TelemetryState, now: float) -> List[str]:
    packet = state.latest_car_damage_packet
    damage = state.player_car_damage
    if packet is None or damage is None:
        return ["-- RAW: your car's damage --", "  none received yet"]
    lines = [f"-- RAW: your car's damage entry ({packet.entry_size_bytes} bytes per car; "
             f"full packet {len(packet.raw_bytes)} bytes) --"]
    lines += hex_rows(damage.raw.raw_bytes, bytes_per_row=19)
    lines += dataclass_field_lines(damage.raw, fields_per_line=2)
    return lines


# --------------------------------------------------------------------------
# Which panels are shown, in order. Add, remove or reorder within a group.
# Choose groups on the command line:  python monitor.py --show live raw
# --------------------------------------------------------------------------
PANEL_GROUPS: Dict[str, List[Panel]] = {
    "live": [
        connection_panel,
        live_lap_panel,
        lap_history_panel,
        tyre_panel,
        tyre_temperature_panel,
        time_trial_panel,
        recording_panel,
    ],
    "processed": [
        processed_session_panel,
        processed_lap_data_panel,
        processed_car_status_panel,
        processed_car_damage_panel,
        processed_car_telemetry_panel,
    ],
    "raw": [
        raw_header_panel,
        raw_lap_data_panel,
        raw_car_status_panel,
        raw_car_damage_panel,
        raw_car_telemetry_panel,
    ],
}


def render_screen(
    state: TelemetryState,
    now: float,
    groups: Sequence[str] = ("live", "processed", "raw"),
) -> List[str]:
    lines: List[str] = []
    for group_name in PANEL_GROUPS:           # keeps the group order defined above
        if group_name not in groups:
            continue
        for panel in PANEL_GROUPS[group_name]:
            lines += panel(state, now)
            lines.append("")
    lines.append("Ctrl+C to stop and print a summary.")
    return lines


def render_summary(state: TelemetryState) -> List[str]:
    connection = state.connection
    lines = ["--- Summary ---"]
    if connection.first_received_at is None:
        lines.append("No packets received.")
        return lines
    duration_s = (connection.last_received_at - connection.first_received_at) or 1
    ip, port = connection.source_address
    lines.append(f"Source: {ip}:{port}")
    lines.append(f"Total: {connection.total_datagrams} packets in {duration_s:.0f}s "
                 f"({connection.total_datagrams / duration_s:.1f} pkt/s avg), "
                 f"malformed: {connection.malformed_datagrams}")
    for packet_id, count in sorted(connection.packets_by_id.items()):
        lines.append(f"  {packet_name(packet_id):>20}: {count}")
    if state.lap_history.completed_laps:
        lines.append("Laps:")
        for lap in state.lap_history.completed_laps:
            note = "" if lap.was_valid else "(invalid)"
            lines.append(f"  Lap {lap.lap_number:>2}  {format_ms(lap.lap_time_ms)}  {note}")
    return lines
