"""F1 Monitor as a desktop app: the live dashboard in its own window, no terminal needed.

    python app.py                 # or double-click "F1 Monitor.pyw", or the built .exe
    python app.py --window browser   # use an Edge/Chrome app window even if pywebview is installed
    python app.py --port 20778

It listens for the game's telemetry exactly like monitor.py and shows the same dashboard,
but in a window of its own. Close the window to stop: the session is then saved to
sessions/ (next to this file, or next to the .exe) and a message says where.

The window is, in order of preference:
    native   pywebview, if it is installed (pip install pywebview)
    browser  Microsoft Edge or Google Chrome in app mode: a plain window with no tabs or
             address bar, using its own profile so it doesn't touch your normal browser
    tab      your default browser; a small "Stop and save" box then ends the session

monitor.py (the terminal display) still works as before.
"""
import argparse
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from typing import Callable, List, Optional

APP_NAME = "F1 Monitor"
DEFAULT_DASHBOARD_PORT = 8765
WINDOW_SIZE = (1500, 950)
# A browser that exits sooner than this didn't open a window of its own (it handed the
# page to a copy that was already running), so closing the window can't be detected.
BROWSER_HANDOFF_S = 3.0


def app_folder() -> str:
    """Where sessions/ and references/ live: next to the .exe, or next to this file."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


# Imports that need the app folder on sys.path when started from somewhere else.
sys.path.insert(0, app_folder())
import comparison  # noqa: E402
from dashboard import start_dashboard  # noqa: E402
from monitor import default_session_path, export_recording, open_udp_socket, receive_loop  # noqa: E402
from state import TelemetryState  # noqa: E402


# ---------------------------------------------------------------- messages

def show_message(text: str, error: bool = False) -> None:
    """A message box on Windows (there may be no console), printed text elsewhere."""
    if sys.platform == "win32":
        import ctypes
        icon = 0x10 if error else 0x40          # MB_ICONERROR / MB_ICONINFORMATION
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, icon | 0x10000)  # MB_SETFOREGROUND
    elif error:
        print(text, file=sys.stderr)


def wait_for_stop_box(url: str) -> None:
    """Used when the dashboard is in a normal browser tab: wait until the user says stop."""
    text = (f"The dashboard is open in your browser at {url}\n\n"
            "Leave this box open while you drive. Press OK to stop and save the session.")
    if sys.platform == "win32":
        show_message(text)
        return
    print(text.replace("Press OK", "Press Enter (or Ctrl+C)"))
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


# ---------------------------------------------------------------- windows

def open_native_window(url: str) -> bool:
    """pywebview window; blocks until it is closed. False if pywebview isn't usable."""
    try:
        import webview
    except ImportError:
        return False
    try:
        webview.create_window(APP_NAME, url, width=WINDOW_SIZE[0], height=WINDOW_SIZE[1],
                              min_size=(900, 600))
        webview.start()
    except Exception:  # pywebview's backends raise all sorts; fall back to a browser window
        traceback.print_exc()
        return False
    return True


def find_app_browser() -> Optional[str]:
    """Edge or Chrome, which can show a page as a plain app window (--app)."""
    candidates: List[str] = []
    if sys.platform == "win32":
        for base_var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            base = os.environ.get(base_var)
            if base:
                candidates.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
                candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    elif sys.platform == "darwin":
        candidates += ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                       "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    for path in candidates:
        if os.path.isfile(path):
            return path
    for name in ("msedge", "microsoft-edge", "google-chrome", "chrome", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


def window_profile_folder() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "F1Monitor", "window-profile")


def open_browser_window(url: str, browser: Optional[str] = None) -> bool:
    """Edge/Chrome app window; blocks until it is closed. False if it couldn't be used."""
    browser = browser or find_app_browser()
    if browser is None:
        return False
    command = [
        browser,
        f"--app={url}",
        f"--user-data-dir={window_profile_folder()}",   # its own browser, so we see it close
        f"--window-size={WINDOW_SIZE[0]},{WINDOW_SIZE[1]}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
    ]
    started = time.monotonic()
    try:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    process.wait()
    return time.monotonic() - started >= BROWSER_HANDOFF_S


def open_tab(url: str) -> None:
    webbrowser.open(url)
    wait_for_stop_box(url)


def show_dashboard(url: str, window: str) -> None:
    """Show the dashboard and return once the user has closed it."""
    if window in ("auto", "native") and open_native_window(url):
        return
    if window in ("auto", "native", "browser") and open_browser_window(url):
        return
    open_tab(url)


# ---------------------------------------------------------------- the app

def run_app(
    udp_port: int = 20777,
    bind: str = "0.0.0.0",
    dashboard_port: int = DEFAULT_DASHBOARD_PORT,
    output_dir: str = "sessions",
    reference: Optional[str] = None,
    show: Callable[[str], None] = lambda url: show_dashboard(url, "auto"),
) -> List[str]:
    """Receive telemetry and show the dashboard until show() returns, then save.

    Returns the messages saying what was saved."""
    try:
        udp_socket = open_udp_socket(bind, udp_port)
    except OSError as error:
        raise RuntimeError(
            f"Couldn't listen for telemetry on UDP port {udp_port}: {error}\n\n"
            "Another program is using that port: F1 Monitor or monitor.py, or another "
            "telemetry app. Close it, or set a different UDP port in the game and start "
            "F1 Monitor with --port (e.g. --port 20778).") from error

    state = TelemetryState()
    if reference:
        comparison.use_saved_reference(state, reference)
    data_lock = threading.Lock()
    try:
        dashboard, url = start_dashboard(state, data_lock, "127.0.0.1", dashboard_port)
    except OSError:  # port taken: any free port will do, the window is told which
        dashboard, url = start_dashboard(state, data_lock, "127.0.0.1", 0)

    stop_event = threading.Event()
    receiver = threading.Thread(
        target=receive_loop, args=(state, udp_socket, data_lock, stop_event),
        name="telemetry", daemon=True)
    receiver.start()
    try:
        show(url)
    finally:
        # Also runs if the window crashes, so a recording isn't lost.
        stop_event.set()
        receiver.join(timeout=5)
        dashboard.shutdown()
        dashboard.server_close()
        udp_socket.close()
        with data_lock:
            messages = export_recording(state, default_session_path(output_dir))
    return messages


def main() -> None:
    parser = argparse.ArgumentParser(description="F1 25 telemetry dashboard in its own window.")
    parser.add_argument("--port", type=int, default=20777, help="UDP telemetry port (default: 20777)")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--dashboard-port", type=int, default=DEFAULT_DASHBOARD_PORT,
                        help="local port for the dashboard (default: 8765, or any free one)")
    parser.add_argument("--output-dir", default="sessions",
                        help="folder the CSV is saved into, relative to the app (default: sessions)")
    parser.add_argument("--reference", metavar="FILE[:LAP]",
                        help="saved reference lap to compare against (same as monitor.py)")
    parser.add_argument("--window", choices=("auto", "native", "browser", "tab"), default="auto",
                        help="native: pywebview; browser: Edge/Chrome app window; "
                             "tab: your default browser (default: auto, the first that works)")
    args = parser.parse_args()

    os.chdir(app_folder())  # sessions/ and references/ live next to the app
    try:
        messages = run_app(args.port, args.bind, args.dashboard_port, args.output_dir,
                           args.reference, show=lambda url: show_dashboard(url, args.window))
    except Exception as error:  # with no console, a message box is the only way to say so
        log_path = os.path.join(app_folder(), "f1_monitor_error.log")
        with open(log_path, "w", encoding="utf-8") as log:
            traceback.print_exc(file=log)
        show_message(f"{APP_NAME} stopped with an error:\n\n{error}\n\nDetails: {log_path}", error=True)
        sys.exit(1)
    show_message("\n\n".join(messages))


if __name__ == "__main__":
    main()
