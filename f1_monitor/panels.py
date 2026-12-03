"""The on-screen display. Each panel is one small function that returns lines of text.

To add a panel: write a function with the signature (state, now) -> list of strings,
then add it to a group in PANEL_GROUPS at the bottom. To hide a panel: comment it out.
"""
from typing import Callable, Dict, List, Optional, Sequence

from comparison import (
    ComparisonView, build_comparison, build_rival_view, driver_name, other_drivers, player_index,
)
from formatting import (
    dataclass_field_lines, format_delta_ms, format_ms, hex_rows, make_progress_bar, sparkline,
)
from packets import HEADER_SIZE, WheelValues, packet_name
from packets.car_telemetry import EXPECTED_PACKET_SIZE as CAR_TELEMETRY_EXPECTED_SIZE
from packets.lap_data import EXPECTED_PACKET_SIZE
from setup_assistant import GOAL_DESCRIPTIONS, GOALS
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
    track_map = state.track_map
    if track_map.corners:
        inside = track_map.corner_at(player.lap_distance_m)
        upcoming = track_map.next_corner(player.lap_distance_m)
        where = f"in turn {inside.number} ({inside.direction})" if inside is not None else "straight"
        if upcoming is not None:
            corner, metres = upcoming
            where += f"   next turn {corner.number} ({corner.direction}) in {metres:.0f} m"
        lines.append(f"  Track map  {where}")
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
# Lap comparison and other drivers
# --------------------------------------------------------------------------
TRACE_WIDTH = 60
GAIN_THRESHOLD_MS = 10   # per column of the gain/lose row


def _trace_rows(distance: List[float], ours: List[Optional[float]], theirs: List[Optional[float]],
                delta: List[Optional[float]], our_label: str, their_label: str) -> List[str]:
    """Two speed sparklines and a row showing where time is gained (^) or lost (v)."""
    speeds = [v for v in list(ours) + list(theirs) if v is not None]
    if not distance or not speeds:
        return []
    low, high = min(speeds), max(speeds)
    lines = [f"  Speed trace {low:.0f}-{high:.0f} km/h over {distance[-1]:.0f} m",
             f"  {our_label[:10]:<10} |{sparkline(ours, TRACE_WIDTH, low, high)}|"]
    if theirs:
        lines.append(f"  {their_label[:10]:<10} |{sparkline(theirs, TRACE_WIDTH, low, high)}|")
    if delta and any(v is not None for v in delta):
        marks = []
        for column in range(TRACE_WIDTH):
            start = column * len(delta) // TRACE_WIDTH
            end = min(len(delta) - 1, max(start + 1, (column + 1) * len(delta) // TRACE_WIDTH))
            a, b = delta[start], delta[end]
            if a is None or b is None:
                marks.append(" ")
            elif b - a < -GAIN_THRESHOLD_MS:
                marks.append("^")
            elif b - a > GAIN_THRESHOLD_MS:
                marks.append("v")
            else:
                marks.append(".")
        lines.append(f"  {'gain/lose':<10} |{''.join(marks)}|  ^ you gain, v you lose")
    return lines


def _signed(milliseconds: Optional[float]) -> str:
    return format_delta_ms(milliseconds).strip() if milliseconds is not None else ""


def lap_comparison_panel(state: TelemetryState, now: float) -> List[str]:
    view: ComparisonView = build_comparison(state)
    lines = [f"-- LAP COMPARISON: {view.compared_label} vs {view.reference_label} --"]
    live = view.live_delta_ms
    if live is not None:
        direction = "slower" if live > 0 else "faster"
        lines.append(f"  Live delta {format_delta_ms(live)} s ({direction} than the reference here)")
    lap_label = "Lap so far" if state.comparison.compared_lap is None else "Lap time  "
    lap_line = (f"  {lap_label} {format_ms(view.compared_lap_time_ms)}  vs  "
                f"{format_ms(view.reference_lap_time_ms)}")
    if (state.comparison.compared_lap is not None and view.compared_lap_time_ms
            and view.reference_lap_time_ms):
        lap_line += f"   {_signed(view.compared_lap_time_ms - view.reference_lap_time_ms)}"
    lines.append(lap_line)
    lines.append("  " + "   ".join(
        f"{row.name} {format_ms(row.compared_ms)} vs {format_ms(row.reference_ms)} {_signed(row.delta_ms)}"
        for row in view.sectors))
    lines += _trace_rows(view.distance_m, view.compared_speed, view.reference_speed, view.delta_ms,
                         "compared", "reference")
    if view.note:
        lines.append(f"  ({view.note})")
    return lines


def drivers_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["-- DRIVERS (pick one with [ and ]) --"]
    me = player_index(state)
    order = other_drivers(state)
    if me is not None and state.all_cars.cars[me].latest is not None:
        order.append(me)
    if not order:
        lines.append("  waiting for Lap Data...")
        return lines
    order.sort(key=lambda i: state.all_cars.cars[i].latest.car_position or 99)
    if state.latest_participants_packet is None:
        lines.append("  (names arrive with the Participants packet, every few seconds)")
    lines.append(f"  {'':2}{'Pos':>3}  {'Driver':<18}{'Last':>10}{'Best':>10}"
                 f"{'Best S1':>10}{'Best S2':>10}{'Best S3':>10}")
    for index in order:
        car = state.all_cars.cars[index]
        best = car.best_lap()
        s1, s2, s3 = car.best_sectors_ms()
        marker = ">" if index == state.comparison.rival_car_index else ("*" if index == me else " ")
        lines.append(f"  {marker} {car.latest.car_position:>3}  {driver_name(state, index)[:17]:<18}"
                     f"{format_ms(car.latest.last_lap_time_ms):>10}"
                     f"{format_ms(best.lap_time_ms if best else None):>10}"
                     f"{format_ms(s1):>10}{format_ms(s2):>10}{format_ms(s3):>10}")
    lines.append("  * you   > picked driver")
    return lines


def _lap_text(lap) -> str:
    if lap is None:
        return format_ms(None)
    return format_ms(lap.lap_time_ms) + ("" if lap.is_valid else "*")


def rival_panel(state: TelemetryState, now: float) -> List[str]:
    view = build_rival_view(state, max_laps=5)
    if view.car_index is None:
        return ["-- YOU vs ANOTHER DRIVER --",
                "  no driver picked (press ] or pick one on the dashboard)"]
    lines = [f"-- YOU vs {view.name.upper()} ({view.team or 'team unknown'}) --"]
    position_text = f"  Positions: you P{view.my_position or '-'}, them P{view.position or '-'}"
    if view.gap_ms:
        who = "they are ahead" if view.gap_ms > 0 else "you are ahead"
        position_text += f"   race gap {_signed(abs(view.gap_ms))} s ({who})"
    lines.append(position_text)
    my_best = view.my_best.lap_time_ms if view.my_best else None
    their_best = view.their_best.lap_time_ms if view.their_best else None
    lines.append(f"  {'':<12}{'Lap':>10}{'S1':>10}{'S2':>10}{'S3':>10}")
    lines.append(f"  {'Your best':<12}{format_ms(my_best):>10}"
                 + "".join(f"{format_ms(v):>10}" for v in view.my_best_sectors))
    lines.append(f"  {'Their best':<12}{format_ms(their_best):>10}"
                 + "".join(f"{format_ms(v):>10}" for v in view.their_best_sectors))
    differences = [my_best - their_best if my_best and their_best else None]
    differences += [a - b if a and b else None
                    for a, b in zip(view.my_best_sectors, view.their_best_sectors)]
    lines.append(f"  {'Difference':<12}" + "".join(f"{format_delta_ms(v):>10}" for v in differences))
    lines.append("  (best lap, and the best of each sector from any valid lap)")
    if view.laps:
        lines.append(f"  {'Lap':<5}{'You':>11}{'Them':>11}{'Diff':>9}  "
                     f"{'S1 diff':>8}{'S2 diff':>8}{'S3 diff':>8}")
        for pair in view.laps:
            mine, theirs = pair.mine, pair.theirs
            diff = mine.lap_time_ms - theirs.lap_time_ms if mine and theirs else None
            sector_diffs = [None, None, None]
            if mine and theirs:
                sector_diffs = [a - b if a and b else None
                                for a, b in zip(mine.sector_times_ms, theirs.sector_times_ms)]
            lines.append(f"  {pair.lap_number:<5}{_lap_text(mine):>11}{_lap_text(theirs):>11}"
                         f"{format_delta_ms(diff):>9}  "
                         + "".join(f"{format_delta_ms(v):>8}" for v in sector_diffs))
        lines.append("  (* invalid lap; + means you were slower)")
    trace_lines = _trace_rows(view.trace_distance_m, view.my_best_speed, view.their_best_speed,
                              view.best_delta_ms, "your best", "their best")
    if trace_lines:
        lines += trace_lines
    else:
        lines.append("  Speed trace: needs a full valid lap from both of you while the monitor runs")
    return lines


def comparison_controls_panel(state: TelemetryState, now: float) -> List[str]:
    lines = ["  keys: [ ] pick driver   r reference (my best / saved / driver)   "
             ", . compared lap   0 live lap   s save reference"]
    if state.comparison.message:
        lines.append(f"  {state.comparison.message}")
    return lines


# --------------------------------------------------------------------------
# Setup assistant
# --------------------------------------------------------------------------
def _balance_text(value: Optional[float]) -> str:
    if value is None:
        return "--"
    if abs(value) < 0.3:
        return "neutral"
    return f"{'under' if value > 0 else 'over'}steer {abs(value):.1f}°"


def setup_assistant_panel(state: TelemetryState, now: float) -> List[str]:
    advice = state.setup_advice()
    goals = "  ".join(f"[{name}]" if key == advice.goal else name for key, name in GOALS.items())
    lines = ["-- SETUP ASSISTANT --",
             f"  Goal: {goals}   (g to change)",
             f"  {GOAL_DESCRIPTIONS[advice.goal]}",
             f"  {advice.message}"]
    stats = advice.stats
    if stats:
        flat_out = stats.get("full_throttle_share")
        lines.append(
            f"  Lock-ups F/R {stats['front_lockups']}/{stats['rear_lockups']}   "
            f"Wheelspin {stats['wheelspins']}   "
            f"Flat out {'--' if flat_out is None else f'{flat_out:.0%}'}   "
            f"over {advice.laps_covered:.1f} laps")
        lines.append(f"  Balance  entry {_balance_text(stats['entry_balance_deg'])}   "
                     f"mid {_balance_text(stats['mid_balance_deg'])}   "
                     f"exit {_balance_text(stats['exit_balance_deg'])}")
    if not advice.ready:
        return lines
    if advice.symptoms:
        lines.append("  Found: " + "; ".join(symptom.description for symptom in advice.symptoms))
    for number, suggestion in enumerate(advice.suggestions, start=1):
        if suggestion.at_limit:
            lines.append(f"     {suggestion.parameter.label}: already at its limit "
                         f"({suggestion.parameter.format(suggestion.current)})")
            continue
        lines.append(f"  {number}. {suggestion.parameter.label:<26} {suggestion.change_text:<28} "
                     f"{suggestion.effect}")
        lines.append(f"     because: {'; '.join(suggestion.reasons[:2])}")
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
    "compare": [
        lap_comparison_panel,
        rival_panel,
        drivers_panel,
        comparison_controls_panel,
    ],
    "setup": [
        setup_assistant_panel,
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
    groups: Sequence[str] = ("live", "compare", "setup", "processed", "raw"),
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
