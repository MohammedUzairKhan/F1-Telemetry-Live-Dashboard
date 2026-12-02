"""F1 25 UDP telemetry monitor. Run this file.

    python monitor.py              # listen on 0.0.0.0:20777
    python monitor.py --port 20778
    python monitor.py --show live raw     # panel groups: live, processed, raw
    python monitor.py --output-dir my_data   # folder the CSV is saved in (default: sessions)

Press Ctrl+C to stop. Everything recorded is then saved to one CSV file. (Closing the
terminal window instead of pressing Ctrl+C loses the recording.)

Layout:
    monitor.py    socket loop and CSV export on exit (this file)
    ingest.py     decode a datagram and update the state
    state.py      everything remembered about the game
    trackers.py   things worked out over time (lap history, tyre projection)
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

from dashboard import start_dashboard
from ingest import ingest_datagram
from panels import PANEL_GROUPS, render_screen, render_summary
from state import TelemetryState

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


def export_recording(state: TelemetryState, output_path: str) -> None:
    recorder = state.recorder
    if recorder.row_count == 0:
        print("Nothing recorded (no Car Telemetry packets arrived), so no CSV was written.")
        return
    rows = recorder.export_csv(output_path)
    print(f"Saved {rows} rows x {len(recorder.column_names)} columns to {os.path.abspath(output_path)}")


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
    args = parser.parse_args()

    output_path = os.path.join(
        args.output_dir, time.strftime("f1_session_%Y%m%d_%H%M%S.csv"))

    os.system("")  # switches on ANSI escape codes in the Windows console

    udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp_socket.bind((args.bind, args.port))
    udp_socket.settimeout(SOCKET_TIMEOUT_S)

    state = TelemetryState()
    data_lock = threading.Lock()
    dashboard = None
    dashboard_url = None
    if not args.no_dashboard:
        dashboard, dashboard_url = start_dashboard(
            state, data_lock, args.dashboard_host, args.dashboard_port)
    print(CLEAR_SCREEN, end="")
    last_draw_time = 0.0

    try:
        while True:
            now = time.time()
            try:
                datagram, address = udp_socket.recvfrom(4096)
                with data_lock:
                    ingest_datagram(state, datagram, address, now)
            except socket.timeout:
                pass

            with data_lock:
                state.connection.update_rate(now)

            if now - last_draw_time >= SCREEN_REFRESH_INTERVAL_S:
                last_draw_time = now
                lines = render_screen(state, now, args.show)
                if dashboard_url is not None:
                    lines.append(f"Live dashboard: {dashboard_url}")
                draw(lines)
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
