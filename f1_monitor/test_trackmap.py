"""Tests for the Melbourne track map, driven by the simulator's Melbourne-like track.

    python -m unittest test_trackmap -v
"""
import math
import unittest

import sim_tracks
from dashboard import _trackmap_data
from ingest import ingest_datagram
from packets import DECODERS, PacketId, decode_header
from simulator import Simulation
from state import TelemetryState


def run(track: str = "melbourne", laps: int = 3, max_ticks=None):
    simulation = Simulation(track=track)
    state = TelemetryState()
    for tick, datagrams in enumerate(simulation.ticks(laps)):
        if max_ticks is not None and tick >= max_ticks:
            break
        for datagram in datagrams:
            ingest_datagram(state, datagram, ("127.0.0.1", 20777), 1000.0 + tick / 60)
    return simulation, state


def expected_turns():
    """(start m, end m, 'L'/'R') of every bend in the simulated Melbourne layout."""
    segments = sim_tracks.MELBOURNE_SEGMENTS
    raw = sum(s[1] if s[0] == "S" else s[1] * math.radians(s[2]) for s in segments)
    scale = sim_tracks.MELBOURNE_LENGTH_M / raw
    turns, distance = [], 0.0
    for segment in segments:
        length = (segment[1] if segment[0] == "S" else segment[1] * math.radians(segment[2])) * scale
        if segment[0] != "S":
            turns.append((distance, distance + length, segment[0]))
        distance += length
    return turns


class MotionPacket(unittest.TestCase):
    def test_decodes_positions(self):
        simulation = Simulation(track="melbourne")
        for _ in zip(range(200), simulation.ticks(1)):
            pass
        datagram = simulation.motion_packet()
        self.assertEqual(len(datagram), 1349)  # F1 25 Motion packet size
        packet = DECODERS[PacketId.MOTION](decode_header(datagram), datagram)
        self.assertTrue(packet.size_matches_spec)
        car = simulation.cars[2]
        x, z = simulation.track.position_at(car.lap_distance_m, car.lateral_offset_m)
        self.assertAlmostEqual(packet.cars[2].world_position_x, x, places=2)
        self.assertAlmostEqual(packet.cars[2].world_position_z, z, places=2)


class MelbourneMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.simulation, cls.state = run()

    def test_outline_covers_the_lap(self):
        track_map = self.state.track_map
        self.assertTrue(track_map.supported)
        self.assertEqual(track_map.bins, math.ceil(5278 / 5))
        self.assertEqual(track_map.outline_coverage(), 1.0)

    def test_sectors_come_from_the_lap_data_field(self):
        s2, s3 = self.state.all_cars.sector_start_distances_m
        self.assertAlmostEqual(s2, sim_tracks.MELBOURNE_SECTOR_STARTS_M[0], delta=10)
        self.assertAlmostEqual(s3, sim_tracks.MELBOURNE_SECTOR_STARTS_M[1], delta=10)

    def test_every_bend_found_once_with_its_direction(self):
        corners = self.state.track_map.corners
        turns = expected_turns()
        self.assertEqual(len(corners), len(turns))
        for number, (corner, (start, end, direction)) in enumerate(zip(corners, turns), start=1):
            self.assertEqual(corner.number, number)
            self.assertEqual(corner.direction, direction, f"turn {number}")
            self.assertTrue(start - 30 <= corner.apex_m <= end + 30,
                            f"turn {number}: apex {corner.apex_m} not in {start:.0f}-{end:.0f}")
        self.assertFalse(self.state.track_map.mirrored)

    def test_corner_details(self):
        corners = {c.number: c for c in self.state.track_map.corners}
        slowest = min(corners.values(), key=lambda c: c.min_speed_kph)
        self.assertEqual(slowest.number, 3)          # the 25 m radius hairpin-ish right
        self.assertLess(slowest.min_speed_kph, 130)
        self.assertIsNotNone(slowest.brake_point_m)
        self.assertLess(slowest.brake_point_m, slowest.apex_m)
        self.assertGreater(slowest.apex_m - slowest.brake_point_m, 40)
        self.assertIsNone(corners[10].brake_point_m)  # flat-out left
        s2, s3 = self.state.all_cars.sector_start_distances_m
        for corner in corners.values():
            expected = "S1" if corner.apex_m < s2 else "S2" if corner.apex_m < s3 else "S3"
            self.assertEqual(corner.sector, expected)

    def test_next_corner(self):
        track_map = self.state.track_map
        corner, metres = track_map.next_corner(0.0)
        self.assertEqual(corner.number, 1)
        self.assertAlmostEqual(metres, corner.apex_m)
        last = track_map.corners[-1]
        corner, metres = track_map.next_corner(last.apex_m + 1)
        self.assertEqual(corner.number, 1)       # wraps round to the next lap

    def test_dashboard_data(self):
        data = _trackmap_data(self.state)
        self.assertTrue(data["supported"])
        self.assertEqual(data["message"], "")
        self.assertEqual(len(data["outline"]), math.ceil(5278 / 10))
        self.assertEqual(len(data["corners"]), 14)
        self.assertEqual(len(data["cars"]), len(self.simulation.cars))
        self.assertEqual(sum(car["me"] for car in data["cars"]), 1)
        self.assertIsNotNone(data["player"]["next_corner"])
        for corner in data["corners"]:
            self.assertIsNotNone(corner["best_min_kph"])
            self.assertIsNotNone(corner["last_min_kph"])


class Orientation(unittest.TestCase):
    def test_mirrored_world_is_flipped_back(self):
        track = sim_tracks.get_track("melbourne")
        original = track._xs
        track._xs = [-x for x in original]
        try:
            _, state = run(laps=2)
        finally:
            track._xs = original
        self.assertTrue(state.track_map.mirrored)
        self.assertEqual([c.direction for c in state.track_map.corners],
                         [t[2] for t in expected_turns()])


class OtherTracksAndEarlyData(unittest.TestCase):
    def test_only_melbourne(self):
        _, state = run(track="austria", laps=1, max_ticks=600)
        self.assertFalse(state.track_map.supported)
        data = _trackmap_data(state)
        self.assertIn("only built for Melbourne", data["message"])
        self.assertEqual(data["outline"], [])

    def test_before_a_full_lap(self):
        _, state = run(laps=1, max_ticks=60 * 30)
        data = _trackmap_data(state)
        self.assertTrue(data["outline"])           # the other cars already drew most of it
        self.assertEqual(data["corners"], [])
        self.assertIn("full lap", data["message"])

    def test_new_session_clears_the_map(self):
        _, state = run(laps=1, max_ticks=600)
        state.reset_for_new_session()
        self.assertIsNone(state.track_map.track_id)
        self.assertEqual(state.track_map.corners, [])


if __name__ == "__main__":
    unittest.main()
