"""Tests for the setup assistant, using the simulator's handling problems instead of the game.

    python -m unittest test_setup_assistant -v
"""
import json
import unittest

from dashboard import _setup_data
from ingest import ingest_datagram
from packets import DECODERS, PacketId, decode_header
from panels import render_screen
from setup_assistant import GOALS, HandlingTracker, Symptom, _suggestions_for, build_advice
from simulator import DEFAULT_SETUP, Simulation
from state import TelemetryState


def run_simulation(handling: str, laps: int = 3) -> TelemetryState:
    simulation = Simulation(car_count=3, player_index=1, handling=handling)
    state = TelemetryState()
    for tick, datagrams in enumerate(simulation.ticks(laps)):
        for datagram in datagrams:
            ingest_datagram(state, datagram, ("127.0.0.1", 20777), 1000.0 + tick / 60)
    return state


def advice_for(state: TelemetryState, goal: str):
    state.setup_assistant.set_goal(goal)
    return state.setup_advice()


def changes(advice) -> dict:
    """{parameter key: clicks} for the suggestions that can be made."""
    return {s.parameter.key: s.clicks for s in advice.suggestions if not s.at_limit}


def symptom_keys(advice) -> set:
    return {s.key for s in advice.symptoms}


class PacketDecoding(unittest.TestCase):
    def test_car_setups_and_motion_ex_decode(self):
        simulation = Simulation(car_count=3, player_index=1)
        datagram = simulation.car_setups_packet()
        self.assertEqual(len(datagram), 1133)        # F1 25 Car Setups packet size
        packet = DECODERS[PacketId.CAR_SETUPS](decode_header(datagram), datagram)
        setup = packet.player
        self.assertEqual((setup.front_wing, setup.rear_wing), DEFAULT_SETUP[:2])
        self.assertEqual(setup.brake_bias_pct, 56)
        self.assertAlmostEqual(setup.front_camber_deg, -3.0, places=5)
        self.assertAlmostEqual(setup.tyre_pressure_psi.front_left, 26.0, places=5)
        self.assertAlmostEqual(setup.tyre_pressure_psi.rear_right, 22.5, places=5)
        self.assertTrue(packet.cars[10].is_empty)
        self.assertTrue(packet.size_matches_spec)

        datagram = simulation.motion_ex_packet()
        self.assertEqual(len(datagram), 273)         # F1 25 Motion Ex packet size
        packet = DECODERS[PacketId.MOTION_EX](decode_header(datagram), datagram)
        self.assertTrue(packet.size_matches_spec)
        self.assertIsNotNone(packet.data.wheel_slip_ratio.front_left)


class Diagnosis(unittest.TestCase):
    """Each simulated problem is found, and fixed in a way that suits the goal."""

    @classmethod
    def setUpClass(cls):
        cls.states = {name: run_simulation(name)
                      for name in ("neutral", "lockups", "oversteer", "understeer", "hot_tyres")}

    def test_neutral_car_has_no_handling_problems(self):
        for goal in GOALS:
            advice = advice_for(self.states["neutral"], goal)
            self.assertTrue(advice.ready)
            problems = symptom_keys(advice) - {"power_track", "twisty_track"}
            self.assertEqual(problems, set(), goal)
            self.assertEqual(advice.stats["front_lockups"], 0)
            self.assertEqual(advice.stats["wheelspins"], 0)
        # Only pace cares about the track: a power track asks for less wing.
        pace = changes(advice_for(self.states["neutral"], "pace"))
        self.assertLess(pace.get("front_wing", 0), 0)
        self.assertLess(pace.get("rear_wing", 0), 0)
        self.assertEqual(changes(advice_for(self.states["neutral"], "driveability")), {})

    def test_lockups_move_brake_bias_back_and_driveability_lowers_pressure(self):
        state = self.states["lockups"]
        driveability = advice_for(state, "driveability")
        self.assertIn("front_lockups", symptom_keys(driveability))
        self.assertGreater(driveability.stats["front_lockups"], 5)
        fixes = changes(driveability)
        self.assertLess(fixes["brake_bias_pct"], 0)
        self.assertLess(fixes["brake_pressure_pct"], 0)
        # The top suggestion for driveability is a braking change.
        self.assertIn(driveability.suggestions[0].parameter.key,
                      {"brake_bias_pct", "brake_pressure_pct"})
        # Pace keeps the brake pressure (stopping distance) and only moves the bias.
        pace = changes(advice_for(state, "pace"))
        self.assertLess(pace["brake_bias_pct"], 0)
        self.assertNotIn("brake_pressure_pct", pace)

    def test_oversteer_and_wheelspin(self):
        state = self.states["oversteer"]
        for goal in GOALS:
            advice = advice_for(state, goal)
            self.assertTrue({"exit_oversteer", "entry_oversteer", "wheelspin"} <= symptom_keys(advice))
            fixes = changes(advice)
            self.assertLess(fixes["diff_on_throttle_pct"], 0, goal)
            self.assertGreaterEqual(fixes.get("rear_wing", 0), 0, goal)   # never less rear wing
        self.assertGreater(changes(advice_for(state, "driveability"))["rear_wing"], 0)

    def test_understeer(self):
        advice = advice_for(self.states["understeer"], "pace")
        self.assertTrue({"entry_understeer", "mid_understeer"} <= symptom_keys(advice))
        fixes = changes(advice)
        self.assertGreater(fixes["front_wing"], 0)
        self.assertLess(fixes["front_anti_roll_bar"], 0)
        self.assertLess(fixes["diff_off_throttle_pct"], 0)

    def test_hot_tyres_and_rear_wear(self):
        state = self.states["hot_tyres"]
        wear = advice_for(state, "tyre_wear")
        self.assertTrue({"rear_tyres_hot", "front_tyres_hot", "rear_wear_faster"} <= symptom_keys(wear))
        fixes = changes(wear)
        self.assertLess(fixes["rear_tyre_pressure"], 0)
        self.assertGreater(fixes["rear_camber_deg"], 0)        # less negative camber
        self.assertLess(fixes["rear_toe_deg"], 0)
        self.assertEqual(wear.suggestions[0].parameter.key, "rear_tyre_pressure")
        # Pace cools the tyres with pressures but keeps the camber (cornering grip).
        pace = changes(advice_for(state, "pace"))
        self.assertLess(pace["rear_tyre_pressure"], 0)
        self.assertNotIn("rear_camber_deg", pace)
        # Driveability doesn't chase tyre temperatures.
        self.assertEqual(changes(advice_for(state, "driveability")), {})

    def test_suggested_values_start_from_the_current_setup(self):
        advice = advice_for(self.states["hot_tyres"], "tyre_wear")
        for suggestion in advice.suggestions:
            p = suggestion.parameter
            self.assertIsNotNone(suggestion.current)
            self.assertAlmostEqual(suggestion.suggested - suggestion.current,
                                   suggestion.clicks * p.step, places=4)
            self.assertTrue(p.minimum <= suggestion.suggested <= p.maximum)
            self.assertLessEqual(abs(suggestion.clicks), p.max_steps)


class Behaviour(unittest.TestCase):
    def test_not_ready_without_data(self):
        state = TelemetryState()
        advice = state.setup_advice()
        self.assertFalse(advice.ready)
        self.assertIn("Motion Ex", advice.message)

    def test_suggestions_clamped_at_the_limit(self):
        state = run_simulation("lockups", laps=1)
        setup = state.player_car_setup
        setup.brake_bias_pct = 50          # already fully rearward
        advice = build_advice("driveability", state.setup_assistant.tracker, setup,
                              state.track_length_m, None)
        bias = [s for s in advice.suggestions if s.parameter.key == "brake_bias_pct"]
        self.assertTrue(bias and bias[0].at_limit)
        self.assertNotIn("brake_bias_pct", changes(advice))

    def test_opposing_symptoms_cancel(self):
        symptoms = [Symptom("mid_understeer", 1.0, "a"), Symptom("mid_oversteer", 1.0, "b")]
        keys = {s.parameter.key for s in _suggestions_for("pace", symptoms, None)}
        self.assertNotIn("front_anti_roll_bar", keys)   # -1 and +1 cancel

    def test_setup_change_starts_a_fresh_measurement(self):
        simulation = Simulation(car_count=3, player_index=1, handling="lockups")
        state = TelemetryState()
        ticks = simulation.ticks(3)
        for tick, datagrams in zip(range(3000), ticks):
            for datagram in datagrams:
                ingest_datagram(state, datagram, ("127.0.0.1", 20777), 1000.0 + tick / 60)
        self.assertTrue(state.setup_assistant.tracker.laps)
        changed = bytearray(simulation.car_setups_packet())
        changed[29 + 50 * 1] = 30              # player's front wing: 25 -> 30
        ingest_datagram(state, bytes(changed), ("127.0.0.1", 20777), 1100.0)
        self.assertEqual(state.setup_assistant.tracker.laps, [])
        self.assertEqual(state.setup_assistant.tracker.setup_changes_seen, 1)
        self.assertEqual(state.player_car_setup.front_wing, 30)

    def test_new_session_resets_but_keeps_goal(self):
        state = run_simulation("lockups", laps=1)
        state.setup_assistant.set_goal("tyre_wear")
        state.reset_for_new_session()
        self.assertEqual(state.setup_assistant.tracker.laps, [])
        self.assertEqual(state.setup_assistant.goal, "tyre_wear")

    def test_goal_cycling_and_validation(self):
        state = TelemetryState()
        seen = []
        for _ in GOALS:
            seen.append(state.setup_assistant.goal)
            state.setup_assistant.cycle_goal()
        self.assertEqual(seen, list(GOALS))
        with self.assertRaises(ValueError):
            state.setup_assistant.set_goal("fastest")

    def test_terminal_and_dashboard_render(self):
        state = run_simulation("oversteer", laps=2)
        text = "\n".join(render_screen(state, 1000.0, ["setup"]))
        self.assertIn("SETUP ASSISTANT", text)
        self.assertIn("Differential on throttle", text)
        data = json.loads(json.dumps(_setup_data(state)))
        self.assertEqual(data["goal"], "pace")
        self.assertTrue(data["ready"])
        self.assertTrue(data["suggestions"])
        self.assertEqual({g["key"] for g in data["goals"]}, set(GOALS))


if __name__ == "__main__":
    unittest.main()
