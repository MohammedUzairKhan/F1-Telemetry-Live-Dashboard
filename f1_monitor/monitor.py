"""F1 25 UDP telemetry monitor. Run this file.

    python monitor.py              # listen on 0.0.0.0:20777
    python monitor.py --port 20778
    python monitor.py --show live setup   # panel groups: live, compare, setup, processed, raw
    python monitor.py --reference references/lap.json   # or a session CSV, e.g. file.csv:7
    python monitor.py --list-laps sessions/file.csv
    python monitor.py --output-dir my_data   # folder the CSV is saved in (default: sessions)

For the dashboard in its own window without a terminal, run app.py (or F1 Monitor.pyw).

Keys (Windows): [ ] pick a driver, r change reference, , . pick the compared lap,
0 back to the live lap, s save a reference lap, g change the setup assistant's goal.

Press Ctrl+C to stop. Everything recorded is then saved to one CSV file. (Closing the
terminal window instead of pressing Ctrl+C loses the recording.)

Layout:
    monitor.py    socket loop and CSV export on exit (this file)
    app.py        the same in a desktop window, no terminal
    ingest.py     decode a datagram and update the state
    state.py      everything remembered about the game
    trackers.py   things worked out over time (lap history, tyre projection, every car's laps)
    comparison.py lap comparison: references, live delta, speed traces, you vs another driver
    setup_assistant.py  setup suggestions for a goal (pace, tyre wear, driveability)
    recorder.py   stores every value in arrays and exports them to CSV
    panels.py     what is drawn on screen
    formatting.py text helpers
    packets/      one file per packet type (bytes -> readable objects)

The live dashboard is served locally at http://127.0.0.1:8765 by default; open that
address in a browser. It does not open or focus a browser window. Use --no-dashboard
to run with the terminal display only. The terminal needs to understand ANSI codes
(Windows Terminal or the Windows 10+ console). A tall window helps.
"""
import argparse
import os
import socket
import threading
import time
from typing import Callable, List, Optional

import comparison
from dashboard import start_dashboard
from formatting import format_ms
from ingest import ingest_datagram
from panels import PANEL_GROUPS, render_screen, render_summary
from recorder import export_laps_csv
from state import TelemetryState

try:  # single key presses without Enter; Windows only
    import msvcrt
except ImportError:
    msvcrt = None

SCREEN_REFRESH_INTERVAL_S = 0.1
SOCKET_TIMEOUT_S = 0.05
CLEAR_SCREEN = "\x1b[2J"
CURSOR_HOME = "\x1b[H"
CLEAR_TO_END_OF_LINE = "\x1b[K"
CLEAR_TO_END_OF_SCREEN = "\x1b[J"


def draw(lines) -> None:
    text = CURSOR_HOME
    text += "\n".join(line + CLEAR_TO_END_OF_LINE for line in lines)
    text += "\n" + CLEAR_TO_END_OF_SCREEN
    print(text, end="", flush=True)


def export_recording(state: TelemetryState, output_path: str) -> List[str]:
    """Save the recording and print (and return) what was saved where."""
    messages = []
    recorder = state.recorder
    if recorder.row_count == 0:
        messages.append("Nothing recorded (no Car Telemetry packets arrived), so no CSV was written.")
    else:
        rows = recorder.export_csv(output_path)
        messages.append(f"Saved {rows} rows x {len(recorder.column_names)} columns to "
                        f"{os.path.abspath(output_path)}")
        laps_path = output_path[:-4] + "_laps.csv"
        lap_rows = export_laps_csv(state, laps_path)
        if lap_rows:
            messages.append(f"Saved {lap_rows} laps (every driver, with sector times) to "
                            f"{os.path.abspath(laps_path)}")
    for message in messages:
        print(message)
    return messages


# Terminal keys for the comparison and setup panels. The dashboard changes the same settings.
KEY_ACTIONS = {
    "g": lambda state: state.setup_assistant.cycle_goal(),
    "]": lambda state: comparison.cycle_rival(state, +1),
    "[": lambda state: comparison.cycle_rival(state, -1),
    "r": comparison.cycle_reference,
    ",": lambda state: comparison.cycle_compared_lap(state, -1),
    ".": lambda state: comparison.cycle_compared_lap(state, +1),
    "0": lambda state: comparison.set_compared_lap(state, None),
    "s": comparison.save_compared_lap,
}


def handle_keys(state: TelemetryState) -> None:
    if msvcrt is None:
        return
    while msvcrt.kbhit():
        key = msvcrt.getwch()
        if key in ("\x00", "\xe0"):   # arrow/function keys come as two characters
            msvcrt.getwch()
            continue
        action = KEY_ACTIONS.get(key.lower())
        if action is not None:
            action(state)


def open_udp_socket(bind: str, port: int) -> socket.socket:
    udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp_socket.bind((bind, port))
    udp_socket.settimeout(SOCKET_TIMEOUT_S)
    return udp_socket


def receive_loop(
    state: TelemetryState,
    udp_socket: socket.socket,
    data_lock: threading.Lock,
    stop_event: Optional[threading.Event] = None,
    on_tick: Optional[Callable[[float], None]] = None,
) -> None:
    """Read telemetry until stop_event is set (or forever). on_tick runs after every read."""
    while stop_event is None or not stop_event.is_set():
        now = time.time()
        try:
            datagram, address = udp_socket.recvfrom(4096)
            with data_lock:
                ingest_datagram(state, datagram, address, now)
        except socket.timeout:
            pass
        with data_lock:
            state.connection.update_rate(now)
        if on_tick is not None:
            on_tick(now)


def default_session_path(output_dir: str) -> str:
    return os.path.join(output_dir, time.strftime("f1_session_%Y%m%d_%H%M%S.csv"))


def list_laps(path: str) -> None:
    laps = comparison.read_csv_laps(path)
    if not laps:
        print(f"No complete laps in {path}")
        return
    print(f"Complete laps in {path} (use one with --reference {path}:LAP or :SESSION:LAP):")
    for lap in laps:
        r = lap.record
        print(f"  session {lap.session_index}  lap {r.lap_number:>3}  {format_ms(r.lap_time_ms)}  "
              f"S1 {format_ms(r.sector1_time_ms)}  S2 {format_ms(r.sector2_time_ms)}  "
              f"S3 {format_ms(r.sector3_time_ms)}  {'valid' if r.is_valid else 'invalid'}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=20777)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument(
        "--show", nargs="+", choices=list(PANEL_GROUPS), default=list(PANEL_GROUPS),
        help="which panel groups to display (default: all). e.g. --show live raw")
    parser.add_argument(
        "--output-dir", default="sessions",
        help="folder the CSV is saved into when you press Ctrl+C (default: sessions)")
    parser.add_argument(
        "--no-dashboard", action="store_true",
        help="disable the live web dashboard")
    parser.add_argument(
        "--dashboard-host", default="127.0.0.1",
        help="host interface for the web dashboard (default: 127.0.0.1)")
    parser.add_argument(
        "--dashboard-port", type=int, default=8765,
        help="port for the web dashboard (default: 8765)")
    parser.add_argument(
        "--reference", metavar="FILE[:LAP]",
        help="saved reference lap to compare against: a .json from references/, or a recorded "
             "session CSV (its fastest valid lap, or FILE.csv:LAP, or FILE.csv:SESSION:LAP)")
    parser.add_argument(
        "--list-laps", metavar="CSV",
        help="list the complete laps in a recorded session CSV, then exit")
    args = parser.parse_args()

    if args.list_laps:
        list_laps(args.list_laps)
        return

    output_path = default_session_path(args.output_dir)

    os.system("")  # switches on ANSI escape codes in the Windows console

    udp_socket = open_udp_socket(args.bind, args.port)

    state = TelemetryState()
    if args.reference:
        try:
            comparison.use_saved_reference(state, args.reference)
        except (OSError, ValueError, KeyError) as error:
            parser.error(f"could not load --reference {args.reference}: {error}")
    data_lock = threading.Lock()
    dashboard = None
    dashboard_url = None
    if not args.no_dashboard:
        dashboard, dashboard_url = start_dashboard(
            state, data_lock, args.dashboard_host, args.dashboard_port)
    print(CLEAR_SCREEN, end="")
    last_draw_time = 0.0

    def terminal_tick(now: float) -> None:
        nonlocal last_draw_time
        with data_lock:
            handle_keys(state)
        if now - last_draw_time >= SCREEN_REFRESH_INTERVAL_S:
            last_draw_time = now
            with data_lock:  # the dashboard can change the comparison settings
                lines = render_screen(state, now, args.show)
            if dashboard_url is not None:
                lines.append(f"Live dashboard: {dashboard_url}")
            draw(lines)

    try:
        receive_loop(state, udp_socket, data_lock, on_tick=terminal_tick)
    except KeyboardInterrupt:
        pass
    finally:
        # Runs on Ctrl+C and also if something crashes, so a recording isn't lost.
        if dashboard is not None:
            dashboard.shutdown()
            dashboard.server_close()
        udp_socket.close()
        print()
        print("\n".join(render_summary(state)))
        export_recording(state, output_path)


if __name__ == "__main__":
    main()
