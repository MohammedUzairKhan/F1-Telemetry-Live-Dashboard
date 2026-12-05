"""Everything we remember about the game: the latest packet of each type, plus
things we work out ourselves (lap history, tyre projection, connection health).

State is only *stored* here. Filling it in lives in ingest.py, drawing it in panels.py,
and the "working things out over time" classes live in trackers.py.
"""
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional, Tuple

from packets import (
    CarDamageData, CarDamagePacket, CarStatusData, CarStatusPacket,
    CarSetupData, CarSetupsPacket, CarTelemetryData, CarTelemetryPacket,
    LapData, MotionExPacket, LapDataPacket, MotionPacket, PacketHeader, ParticipantsPacket, SessionPacket,
    TimeTrialPacket,
)
from comparison import ComparisonSettings
from recorder import DataRecorder
from setup_assistant import SetupAdvice, SetupAssistant, build_advice
from trackers import FieldLapTracker, LapHistory, TyreStintTracker
from trackmap import TrackMap


# --------------------------------------------------------------------------
# Connection health
# --------------------------------------------------------------------------
@dataclass
class ConnectionStats:
    total_datagrams: int = 0
    malformed_datagrams: int = 0
    packets_by_id: Counter = field(default_factory=Counter)
    first_received_at: Optional[float] = None
    last_received_at: Optional[float] = None
    source_address: Optional[Tuple[str, int]] = None
    packets_per_second: float = 0.0
    last_error: str = ""
    _rate_window_count: int = 0
    _rate_window_start: float = field(default_factory=time.time)

    def record_datagram(self, address, now: float) -> None:
        if self.first_received_at is None:
            self.first_received_at = now
            self.source_address = address
        self.last_received_at = now
        self.total_datagrams += 1
        self._rate_window_count += 1

    def record_malformed(self, reason: str) -> None:
        self.malformed_datagrams += 1
        self.last_error = reason

    def update_rate(self, now: float) -> None:
        elapsed = now - self._rate_window_start
        if elapsed >= 1.0:
            self.packets_per_second = self._rate_window_count / elapsed
            self._rate_window_count = 0
            self._rate_window_start = now

    def status_text(self, now: float) -> str:
        if self.last_received_at is None:
            return "NO DATA YET"
        silent_for = now - self.last_received_at
        if silent_for < 2:
            return "RECEIVING"
        return f"STALLED ({silent_for:.0f}s silent)"


# --------------------------------------------------------------------------
# The whole picture
# --------------------------------------------------------------------------
@dataclass
class TelemetryState:
    connection: ConnectionStats = field(default_factory=ConnectionStats)

    # Trackers: things derived over time (see trackers.py)
    lap_history: LapHistory = field(default_factory=LapHistory)
    tyre_tracker: TyreStintTracker = field(default_factory=TyreStintTracker)
    all_cars: FieldLapTracker = field(default_factory=FieldLapTracker)  # every car's laps and traces
    track_map: TrackMap = field(default_factory=TrackMap)  # outline, sectors, corners (Melbourne)

    # What the lap comparison is set to (see comparison.py). Kept across sessions.
    comparison: ComparisonSettings = field(default_factory=ComparisonSettings)

    # Setup assistant: the chosen goal and the handling measurements (see setup_assistant.py).
    setup_assistant: SetupAssistant = field(default_factory=SetupAssistant)

    # Every recorded value, stored in arrays for plotting / CSV export (see recorder.py).
    # Deliberately NOT cleared when a new session starts.
    recorder: DataRecorder = field(default_factory=DataRecorder)

    # Latest packet of each type we decode. Add a field here for each new packet type.
    latest_header: Optional[PacketHeader] = None
    latest_session_packet: Optional[SessionPacket] = None
    latest_lap_data_packet: Optional[LapDataPacket] = None
    latest_time_trial_packet: Optional[TimeTrialPacket] = None
    latest_car_status_packet: Optional[CarStatusPacket] = None
    latest_car_damage_packet: Optional[CarDamagePacket] = None
    latest_car_telemetry_packet: Optional[CarTelemetryPacket] = None
    latest_participants_packet: Optional[ParticipantsPacket] = None
    latest_car_setups_packet: Optional[CarSetupsPacket] = None
    latest_motion_ex_packet: Optional[MotionExPacket] = None
    latest_motion_packet: Optional[MotionPacket] = None

    current_session_uid: Optional[int] = None
    furthest_lap_distance_m: float = 0.0  # fallback if track length is unknown

    # ---- shortcuts to "my car" in each per-car packet ----------------------
    @property
    def player_lap_data(self) -> Optional[LapData]:
        if self.latest_lap_data_packet is None:
            return None
        return self.latest_lap_data_packet.player

    @property
    def player_car_status(self) -> Optional[CarStatusData]:
        if self.latest_car_status_packet is None:
            return None
        return self.latest_car_status_packet.player

    @property
    def player_car_damage(self) -> Optional[CarDamageData]:
        if self.latest_car_damage_packet is None:
            return None
        return self.latest_car_damage_packet.player

    @property
    def player_car_telemetry(self) -> Optional[CarTelemetryData]:
        if self.latest_car_telemetry_packet is None:
            return None
        return self.latest_car_telemetry_packet.player

    @property
    def player_car_setup(self) -> Optional[CarSetupData]:
        if self.latest_car_setups_packet is None:
            return None
        return self.latest_car_setups_packet.player

    # ---- derived values ----------------------------------------------------
    @property
    def track_length_m(self) -> Optional[int]:
        """Track length from the Session packet, or None if we haven't seen one."""
        if self.latest_session_packet is None:
            return None
        return self.latest_session_packet.session.track_length_m or None

    def lap_progress(self) -> Tuple[float, Optional[float], bool]:
        """Returns (fraction 0-1 around the lap, track length in m, length_is_estimate)."""
        player = self.player_lap_data
        if player is None:
            return 0.0, None, False
        length = self.track_length_m
        is_estimate = False
        if not length:
            length = self.furthest_lap_distance_m or None
            is_estimate = True
        if not length:
            return 0.0, None, is_estimate
        fraction = max(0.0, min(1.0, player.lap_distance_m / length))
        return fraction, float(length), is_estimate

    def update_tyre_tracking(self) -> None:
        """Feed the tyre tracker. Needs wear (Car Damage), compound/age (Car Status) and distance."""
        damage = self.player_car_damage
        status = self.player_car_status
        if damage is None or status is None:
            return
        lap_data = self.player_lap_data
        track_length = self.track_length_m
        laps_driven = None
        if lap_data is not None and track_length:
            laps_driven = lap_data.total_distance_m / track_length
        self.tyre_tracker.update(
            wear_percent=damage.tyre_wear_percent,
            compound_id=status.actual_tyre_compound_id,
            tyre_age_laps=status.tyre_age_laps,
            laps_driven=laps_driven,
        )

    def setup_advice(self) -> SetupAdvice:
        """Setup suggestions for the chosen goal, from the last few laps of driving."""
        projection = self.tyre_tracker.projection
        wear_per_lap = projection.wear_per_lap_percent.display_order() if projection else None
        return build_advice(self.setup_assistant.goal, self.setup_assistant.tracker,
                            self.player_car_setup, self.track_length_m or self.furthest_lap_distance_m,
                            wear_per_lap)

    def reset_for_new_session(self) -> None:
        self.lap_history.reset()
        self.setup_assistant.reset()
        self.tyre_tracker.reset()
        self.all_cars.reset()
        self.track_map.reset()
        self.comparison.compared_lap = None
        self.comparison.rival_car_index = None
        if self.comparison.reference_kind != "saved":
            self.comparison.reference_kind = "my_best"
        self.furthest_lap_distance_m = 0.0
        self.latest_session_packet = None
        self.latest_lap_data_packet = None
        self.latest_time_trial_packet = None
        self.latest_car_status_packet = None
        self.latest_car_damage_packet = None
        self.latest_car_telemetry_packet = None
        self.latest_participants_packet = None
        self.latest_car_setups_packet = None
        self.latest_motion_ex_packet = None
        self.latest_motion_packet = None
