"""Tests for lap comparison and other drivers, using the simulator instead of the game.

    python -m unittest test_comparison -v
"""
import csv
import glob
import json
import os
import tempfile
import unittest

import comparison
from dashboard import _apply_compare_action, _compare_data, _dashboard_data
from ingest import ingest_datagram
from packets import DECODERS, PacketId, decode_header
from panels import render_screen, render_summary
from recorder import export_laps_csv
from simulator import Simulation, TRACK_LENGTH_M
from state import TelemetryState
from trackers import LiveLapSamples

SESSIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sessions")
ORIGINAL_CSV_COLUMNS = (
    "session_index,session_time_s,frame_id,lap_number,car_position,sector,lap_distance_m,"
    "lap_progress_pct,total_distance_m,current_lap_time_ms,last_lap_time_ms,lap_invalid,speed_kph,"
    "throttle_pct,brake_pct,steer,gear,engine_rpm,drs_active,engine_temp_c,tyre_surface_temp_fl_c,"
    "tyre_surface_temp_fr_c,tyre_surface_temp_rl_c,tyre_surface_temp_rr_c,tyre_inner_temp_fl_c,"
    "tyre_inner_temp_fr_c,tyre_inner_temp_rl_c,tyre_inner_temp_rr_c,brake_temp_fl_c,brake_temp_fr_c,"
    "brake_temp_rl_c,brake_temp_rr_c,tyre_pressure_fl_psi,tyre_pressure_fr_psi,tyre_pressure_rl_psi,"
    "tyre_pressure_rr_psi,tyre_compound_id,tyre_age_laps,tyre_wear_fl_pct,tyre_wear_fr_pct,"
    "tyre_wear_rl_pct,tyre_wear_rr_pct,tyre_wear_rate_fl_pct_per_lap,tyre_wear_rate_fr_pct_per_lap,"
    "tyre_wear_rate_rl_pct_per_lap,tyre_wear_rate_rr_pct_per_lap,tyre_projected_total_life_laps,"
    "tyre_worst_laps_remaining").split(",")


def run_simulation(laps: int, skip_ticks: int = 0, cars: int = 6, without_history: bool = False):
    """Feed a simulated session straight into the ingest code (no sockets)."""
    simulation = Simulation(car_count=cars)
    state = TelemetryState()
    for tick, datagrams in enumerate(simulation.ticks(laps)):
        if tick < skip_ticks:
            continue
        for datagram in datagrams:
            if without_history and decode_header(datagram).packet_id == PacketId.SESSION_HISTORY:
                continue
            ingest_datagram(state, datagram, ("127.0.0.1", 20777), 1000.0 + tick / 60)
    return simulation, state


class PacketDecoding(unittest.TestCase):
    def test_participants_and_history_decode(self):
        simulation = Simulation(car_count=4)
        for _ in zip(range(4000), simulation.ticks(3)):
            pass
        datagram = simulation.participants_packet()
        self.assertEqual(len(datagram), 1284)  # F1 25 Participants packet size
        packet = DECODERS[PacketId.PARTICIPANTS](decode_header(datagram), datagram)
        self.assertEqual(packet.num_active_cars, 4)
        self.assertEqual(packet.cars[0].name, "VERSTAPPEN")
        self.assertEqual(packet.cars[3].name, "PLAYER")
        self.assertEqual(packet.cars[1].team_name, "McLaren")

        car = simulation.cars[0]
        datagram = simulation.session_history_packet(car)
        self.assertEqual(len(datagram), 1460)  # F1 25 Session History packet size
        history = DECODERS[PacketId.SESSION_HISTORY](decode_header(datagram), datagram)
        self.assertEqual(len(history.laps), len(car.history))
        first = history.laps[0]
        self.assertEqual((first.lap_time_ms, first.sector1_time_ms, first.sector2_time_ms,
                          first.sector3_time_ms), car.history[0][:4])


class FieldTracking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.simulation, cls.state = run_simulation(laps=4)

    def test_every_car_has_laps_and_sectors_matching_the_game(self):
        for sim_car in self.simulation.cars:
            tracked = self.state.all_cars.cars[sim_car.index]
            self.assertGreaterEqual(len(tracked.laps), 3, f"car {sim_car.index}")
            for number, record in tracked.laps.items():
                lap_ms, s1, s2, s3, valid = sim_car.history[number - 1]
                self.assertEqual(record.lap_time_ms, lap_ms)
                self.assertEqual(record.sector_times_ms, (s1, s2, s3))
                self.assertEqual(record.is_valid, valid)
                self.assertEqual(sum(record.sector_times_ms), record.lap_time_ms)

    def test_traces_cover_the_lap_and_end_at_the_lap_time(self):
        for car in self.state.all_cars.cars[:len(self.simulation.cars)]:
            for record in car.laps.values():
                trace = record.trace
                self.assertIsNotNone(trace, f"car {car.car_index} lap {record.lap_number}")
                self.assertTrue(TRACK_LENGTH_M <= trace.length_m < TRACK_LENGTH_M + trace.step_m)
                self.assertLess(abs(trace.time_at(trace.length_m) - record.lap_time_ms), 1)
                times = list(trace.time_ms)
                self.assertTrue(all(b >= a for a, b in zip(times, times[1:])))
                self.assertGreater(max(trace.speed_kph), 250)
                self.assertLess(min(trace.speed_kph), 120)

    def test_sector_boundaries_found(self):
        s2, s3 = self.state.all_cars.sector_start_distances_m
        self.assertAlmostEqual(s2, 1380, delta=10)
        self.assertAlmostEqual(s3, 2890, delta=10)

    def test_live_delta_against_own_best(self):
        state = self.state
        mine = comparison.player_laps(state)
        best = mine.best_lap(needs_trace=True)
        self.assertIsNotNone(best)
        delta = comparison.live_delta_ms(state)
        self.assertIsNotNone(delta)
        distance = mine.live.distance_m[-1]
        expected = mine.live.time_ms[-1] - best.trace.time_at(distance)
        self.assertAlmostEqual(delta, expected, places=3)

    def test_lap_against_itself_is_zero_everywhere(self):
        state = self.state
        mine = comparison.player_laps(state)
        lap_number = sorted(mine.laps)[1]
        comparison.set_compared_lap(state, lap_number)
        comparison.set_reference(state, comparison.REF_MY_LAP, lap_number)
        view = comparison.build_comparison(state)
        self.assertTrue(view.delta_ms)
        self.assertTrue(all(abs(v) < 1e-6 for v in view.delta_ms if v is not None))
        self.assertTrue(all(row.delta_ms == 0 for row in view.sectors))
        comparison.set_compared_lap(state, None)
        comparison.set_reference(state, comparison.REF_MY_BEST)

    def test_rival_comparison(self):
        state = self.state
        comparison.set_rival(state, 0)
        self.assertEqual(state.comparison.reference_kind, comparison.REF_RIVAL_BEST)
        view = comparison.build_rival_view(state)
        self.assertEqual(view.name, "VERSTAPPEN")
        self.assertEqual(view.team, "Red Bull")
        their_best = min(lap[0] for lap in self.simulation.cars[0].history if lap[4])
        self.assertEqual(view.their_best.lap_time_ms, their_best)
        self.assertTrue(view.trace_distance_m)
        # The simulated leader is quicker, so you lose time overall against them.
        final = [v for v in view.best_delta_ms if v is not None][-1]
        self.assertAlmostEqual(final, view.my_best.lap_time_ms - view.their_best.lap_time_ms, delta=60)
        reference_label, reference = comparison.resolve_reference(state)
        self.assertEqual(reference_label, "VERSTAPPEN best")
        self.assertIsNotNone(comparison.live_delta_ms(state))
        comparison.cycle_rival(state, +1)
        self.assertNotEqual(state.comparison.rival_car_index, 0)
        self.assertNotEqual(state.comparison.rival_car_index, comparison.player_index(state))
        comparison.set_rival(state, None)
        self.assertEqual(state.comparison.reference_kind, comparison.REF_MY_BEST)

    def test_terminal_and_dashboard_render(self):
        state = self.state
        comparison.set_rival(state, 1)
        lines = render_screen(state, 1000.0)
        text = "\n".join(lines)
        self.assertIn("LAP COMPARISON", text)
        self.assertIn("YOU vs NORRIS", text)
        self.assertIn("Live delta", text)
        self.assertIn("gain/lose", text)
        text.encode("ascii")   # the terminal panels stay plain ASCII
        render_summary(state)
        payload = json.dumps(_compare_data(state), allow_nan=False)
        self.assertIn("NORRIS", payload)
        json.dumps(_dashboard_data(state), allow_nan=False)
        comparison.set_rival(state, None)

    def test_dashboard_actions(self):
        state = self.state
        _apply_compare_action(state, {"action": "set_rival", "car_index": 2})
        self.assertEqual(state.comparison.rival_car_index, 2)
        _apply_compare_action(state, {"action": "set_reference", "kind": "rival_lap", "lap": 2})
        self.assertEqual(comparison.resolve_reference(state)[0], "LECLERC lap 2")
        _apply_compare_action(state, {"action": "set_compared_lap", "lap": 2})
        view = comparison.build_comparison(state)
        self.assertEqual(view.compared_label, "my lap 2")
        self.assertTrue(any(v is not None for v in view.delta_ms))
        for bad in ({"action": "nope"}, {"action": "set_rival", "car_index": 99},
                    {"action": "load", "path": "C:/Windows/win.ini"},
                    {"action": "set_reference", "kind": "x"}):
            with self.assertRaises(ValueError):
                _apply_compare_action(state, bad)
        _apply_compare_action(state, {"action": "set_compared_lap", "lap": None})
        _apply_compare_action(state, {"action": "set_rival", "car_index": None})

    def test_save_and_load_reference(self):
        state = self.state
        with tempfile.TemporaryDirectory() as folder:
            cwd = os.getcwd()
            os.chdir(folder)
            try:
                path = comparison.save_compared_lap(state)
                self.assertTrue(path and os.path.exists(path))
                self.assertEqual(comparison.list_saved_references(), [path])
                fresh = TelemetryState()
                comparison.use_saved_reference(fresh, path)
                label, record = comparison.resolve_reference(fresh)
                best = comparison.player_laps(state).best_lap(needs_trace=True)
                self.assertTrue(label.startswith("saved:"))
                self.assertEqual(record.lap_time_ms, best.lap_time_ms)
                self.assertEqual(len(record.trace), len(best.trace))
                _apply_compare_action(state, {"action": "load", "path": path})
                self.assertEqual(state.comparison.reference_kind, comparison.REF_SAVED)
            finally:
                os.chdir(cwd)
                state.comparison.saved_reference = None
                comparison.set_reference(state, comparison.REF_MY_BEST)

    def test_csv_keeps_existing_columns_and_laps_export(self):
        recorder = self.state.recorder
        self.assertEqual(recorder.column_names[:len(ORIGINAL_CSV_COLUMNS)], ORIGINAL_CSV_COLUMNS)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "s.csv")
            recorder.export_csv(path)
            laps_written = export_laps_csv(self.state, os.path.join(folder, "s_laps.csv"))
            self.assertGreater(laps_written, 15)
            # A recording can be used as a reference straight away.
            laps = comparison.read_csv_laps(path)
            mine = comparison.player_laps(self.state)
            for lap in laps:
                self.assertEqual(lap.record.lap_time_ms, mine.laps[lap.record.lap_number].lap_time_ms)
            reference = comparison.load_reference(f"{path}:2")
            self.assertEqual(reference.record.lap_number, 2)
            self.assertEqual(reference.record.sector_times_ms, mine.laps[2].sector_times_ms)
            self.assertLess(abs(reference.record.trace.time_at(2000) - mine.laps[2].trace.time_at(2000)), 20)


class EdgeCases(unittest.TestCase):
    def test_lap_and_sector_times_from_lap_data_alone(self):
        # Without Session History packets, times come from watching Lap Data.
        simulation, state = run_simulation(laps=3, without_history=True)
        for sim_car in simulation.cars:
            laps = state.all_cars.cars[sim_car.index].laps
            self.assertGreaterEqual(len(laps), 2)
            for number, record in laps.items():
                lap_ms, s1, s2, s3, valid = sim_car.history[number - 1]
                self.assertEqual(record.lap_time_ms, lap_ms)
                # Lap Data's sector times come from the frame the sector ended in (1/60 s).
                self.assertLessEqual(abs(record.sector1_time_ms - s1), 17)
                self.assertLessEqual(abs(record.sector2_time_ms - s2), 17)
                self.assertEqual(record.is_valid, valid)

    def test_joined_mid_lap(self):
        # Start listening 20 s into the session: lap 1 is only partly seen.
        _, state = run_simulation(laps=3, skip_ticks=20 * 60)
        mine = comparison.player_laps(state)
        self.assertIsNone(mine.laps[1].trace)          # no trace for a lap seen from halfway
        self.assertGreater(mine.laps[1].lap_time_ms, 0)  # but its time is known (Session History)
        self.assertIsNotNone(mine.laps[2].trace)

    def test_flashback_rewinds_live_samples(self):
        live = LiveLapSamples()
        for d in range(0, 1000, 10):
            live.add(float(d), d * 10.0, 200.0, 100.0, 0.0)
        live.add(500.0, 5000.0, 150.0, 50.0, 0.0)   # flashback to 500 m
        self.assertEqual(live.distance_m[-1], 500.0)
        self.assertEqual(len(live), 51)
        live.add(499.0, 5001.0, 150.0, 50.0, 0.0)   # tiny wobble is ignored
        self.assertEqual(len(live), 51)

    def test_new_session_resets_field_but_keeps_saved_reference(self):
        _, state = run_simulation(laps=2)
        state.comparison.reference_kind = comparison.REF_SAVED
        state.comparison.rival_car_index = 1
        state.reset_for_new_session()
        self.assertEqual(state.all_cars.active_car_indices(), [])
        self.assertIsNone(state.comparison.rival_car_index)
        self.assertEqual(state.comparison.reference_kind, comparison.REF_SAVED)


@unittest.skipUnless(glob.glob(os.path.join(SESSIONS_DIR, "*.csv")), "no recorded sessions")
class RecordedSessions(unittest.TestCase):
    def test_recorded_sessions_give_reference_laps(self):
        for path in sorted(glob.glob(os.path.join(SESSIONS_DIR, "*.csv"))):
            with open(path, newline="", encoding="utf-8") as file:
                header = next(csv.reader(file))
            # Older recordings may lack some tyre columns; the lap columns must be there.
            for column in ("session_index", "lap_number", "lap_distance_m", "current_lap_time_ms",
                           "last_lap_time_ms", "sector", "speed_kph"):
                self.assertIn(column, header, path)
            for lap in comparison.read_csv_laps(path):
                record = lap.record
                self.assertEqual(sum(record.sector_times_ms), record.lap_time_ms)
                self.assertLess(abs(record.trace.time_at(record.trace.length_m) - record.lap_time_ms), 5)


if __name__ == "__main__":
    unittest.main()
