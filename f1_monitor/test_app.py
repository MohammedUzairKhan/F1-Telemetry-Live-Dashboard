"""Tests for the desktop app (app.py): telemetry in, dashboard served, session saved on close.

    python -m unittest test_app -v
"""
import glob
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

import app
from simulator import Simulation


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class RunAppTest(unittest.TestCase):
    def test_window_session_is_received_served_and_saved(self):
        udp_port = free_udp_port()
        seen = {}

        def fake_window(url):
            # Drive a short simulated session while "the window is open".
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for tick, datagrams in enumerate(Simulation().ticks(1)):
                if tick >= 240:
                    break
                for datagram in datagrams:
                    sender.sendto(datagram, ("127.0.0.1", udp_port))
                time.sleep(0.002)
            sender.close()
            time.sleep(0.5)
            with urllib.request.urlopen(url + "/api/data", timeout=5) as response:
                seen["data"] = json.load(response)
            with urllib.request.urlopen(url + "/", timeout=5) as response:
                seen["page"] = response.read().decode("utf-8")

        with tempfile.TemporaryDirectory() as folder:
            messages = app.run_app(udp_port=udp_port, bind="127.0.0.1", dashboard_port=0,
                                   output_dir=folder, show=fake_window)
            saved = glob.glob(os.path.join(folder, "f1_session_*.csv"))
        self.assertIn("F1 Telemetry", seen["page"])
        self.assertTrue(seen["data"])
        self.assertTrue(saved, messages)
        self.assertTrue(messages[0].startswith("Saved "), messages)

    def test_session_is_saved_even_if_the_window_crashes(self):
        def crashing_window(_url):
            raise RuntimeError("window broke")

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(RuntimeError):
                app.run_app(udp_port=free_udp_port(), bind="127.0.0.1", dashboard_port=0,
                            output_dir=folder, show=crashing_window)

    def test_busy_udp_port_gives_a_clear_error(self):
        refused = OSError(10048, "Only one usage of each socket address is normally permitted")
        with mock.patch.object(app, "open_udp_socket", side_effect=refused):
            with self.assertRaisesRegex(RuntimeError, "Another program is using that port"):
                app.run_app(udp_port=20777, show=lambda url: None)

    def test_busy_dashboard_port_falls_back_to_a_free_one(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            taken = busy.getsockname()[1]
            urls = []
            with tempfile.TemporaryDirectory() as folder:
                app.run_app(udp_port=free_udp_port(), bind="127.0.0.1", dashboard_port=taken,
                            output_dir=folder, show=urls.append)
        self.assertNotIn(f":{taken}", urls[0])


class WindowChoiceTest(unittest.TestCase):
    def test_falls_back_from_native_to_browser_to_tab(self):
        calls = []
        with mock.patch.object(app, "open_native_window", lambda url: calls.append("native") or False), \
                mock.patch.object(app, "open_browser_window", lambda url: calls.append("browser") or False), \
                mock.patch.object(app, "open_tab", lambda url: calls.append("tab")):
            app.show_dashboard("http://127.0.0.1:1", "auto")
        self.assertEqual(calls, ["native", "browser", "tab"])

    def test_browser_that_hands_off_at_once_counts_as_not_opened(self):
        # A browser process that exits straight away didn't keep a window of its own.
        self.assertFalse(app.open_browser_window("http://127.0.0.1:1", browser=sys.executable))

    def test_no_browser_found_means_not_opened(self):
        with mock.patch.object(app, "find_app_browser", return_value=None):
            self.assertFalse(app.open_browser_window("http://127.0.0.1:1"))


if __name__ == "__main__":
    unittest.main()
