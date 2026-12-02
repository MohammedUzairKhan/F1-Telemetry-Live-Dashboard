"""Stores every recorded value in arrays (one list per column) and exports them to CSV.

How it works
  * One new row is recorded every time a Car Telemetry packet arrives (the fastest packet,
    normally 60 per second).
  * Each row is a snapshot: the new telemetry values, plus the latest known values from
    the slower packets (lap data, tyre wear...). Slower values simply repeat until they update.
  * Anything not received yet is stored as None (an empty cell in the CSV).

Getting at the arrays (for plotting, now or live later):
    state.recorder.column("tyre_surface_temp_fl_c")          # list, None where missing
    state.recorder.column_as_floats("tyre_surface_temp_fl_c") # list, NaN where missing

To record something new:
  1. write a function (state) -> {column name: value}
  2. add a ColumnGroup for it to COLUMN_GROUPS (list its column names too)
"""
import csv
import math
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, List, Optional

from comparison import driver_name, live_delta_ms
from packets.common import WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER, WHEEL_LABELS, WheelValues

if TYPE_CHECKING:  # avoids a circular import: state.py imports this module
    from state import TelemetryState

Cell = Optional[float]
RowReader = Callable[["TelemetryState"], Dict[str, Cell]]


@dataclass
class ColumnGroup:
    name: str
    columns: List[str]
    read: RowReader


# --------------------------------------------------------------------------
# Helpers for per-wheel columns: tyre_surface_temp_fl_c, ..._fr_c, ..._rl_c, ..._rr_c
# --------------------------------------------------------------------------
def _wheel_column_names(prefix: str, suffix: str) -> List[str]:
    return [f"{prefix}_{WHEEL_LABELS[a].lower()}_{suffix}" for a in WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER]


def _wheel_cells(prefix: str, suffix: str, values: WheelValues) -> Dict[str, Cell]:
    return {
        f"{prefix}_{WHEEL_LABELS[a].lower()}_{suffix}": getattr(values, a)
        for a in WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER
    }


# --------------------------------------------------------------------------
# Column groups. Each reader returns {} when its data hasn't arrived yet.
# --------------------------------------------------------------------------
LAP_COLUMNS = [
    "lap_number", "car_position", "sector", "lap_distance_m", "lap_progress_pct",
    "total_distance_m", "current_lap_time_ms", "last_lap_time_ms", "lap_invalid",
]


def _read_lap(state: "TelemetryState") -> Dict[str, Cell]:
    lap = state.player_lap_data
    if lap is None:
        return {}
    progress_fraction, _, _ = state.lap_progress()
    return {
        "lap_number": lap.current_lap_number,
        "car_position": lap.car_position,
        "sector": lap.raw.sector + 1,                 # 1, 2 or 3
        "lap_distance_m": lap.lap_distance_m,
        "lap_progress_pct": progress_fraction * 100.0,
        "total_distance_m": lap.total_distance_m,
        "current_lap_time_ms": lap.current_lap_time_ms,
        "last_lap_time_ms": lap.last_lap_time_ms,
        "lap_invalid": int(lap.current_lap_invalid),
    }


CAR_TELEMETRY_COLUMNS = (
    ["speed_kph", "throttle_pct", "brake_pct", "steer", "gear", "engine_rpm",
     "drs_active", "engine_temp_c"]
    + _wheel_column_names("tyre_surface_temp", "c")
    + _wheel_column_names("tyre_inner_temp", "c")
    + _wheel_column_names("brake_temp", "c")
    + _wheel_column_names("tyre_pressure", "psi")
)


def _read_car_telemetry(state: "TelemetryState") -> Dict[str, Cell]:
    telemetry = state.player_car_telemetry
    if telemetry is None:
        return {}
    row = {
        "speed_kph": telemetry.speed_kph,
        "throttle_pct": telemetry.throttle_pct,
        "brake_pct": telemetry.brake_pct,
        "steer": telemetry.steer,
        "gear": telemetry.gear,
        "engine_rpm": telemetry.engine_rpm,
        "drs_active": int(telemetry.drs_active),
        "engine_temp_c": telemetry.engine_temperature_c,
    }
    row.update(_wheel_cells("tyre_surface_temp", "c", telemetry.tyre_surface_temperature_c))
    row.update(_wheel_cells("tyre_inner_temp", "c", telemetry.tyre_inner_temperature_c))
    row.update(_wheel_cells("brake_temp", "c", telemetry.brake_temperature_c))
    row.update(_wheel_cells("tyre_pressure", "psi", telemetry.tyre_pressure_psi))
    return row


TYRE_COLUMNS = (
    ["tyre_compound_id", "tyre_age_laps"]
    + _wheel_column_names("tyre_wear", "pct")
    + _wheel_column_names("tyre_wear_rate", "pct_per_lap")
    + ["tyre_projected_total_life_laps", "tyre_worst_laps_remaining"]
)


def _read_tyres(state: "TelemetryState") -> Dict[str, Cell]:
    row: Dict[str, Cell] = {}
    status = state.player_car_status
    if status is not None:
        row["tyre_compound_id"] = status.actual_tyre_compound_id
        row["tyre_age_laps"] = status.tyre_age_laps
    damage = state.player_car_damage
    if damage is not None:
        row.update(_wheel_cells("tyre_wear", "pct", damage.tyre_wear_percent))
    projection = state.tyre_tracker.projection
    if projection is not None:
        row.update(_wheel_cells(
            "tyre_wear_rate", "pct_per_lap", projection.wear_per_lap_percent))
        row["tyre_projected_total_life_laps"] = projection.projected_total_life_laps
        row["tyre_worst_laps_remaining"] = projection.worst_laps_remaining
    return row


COMPARISON_COLUMNS = ["reference_delta_ms", "rival_car_index"]


def _read_comparison(state: "TelemetryState") -> Dict[str, Cell]:
    row: Dict[str, Cell] = {"reference_delta_ms": live_delta_ms(state)}
    if state.comparison.rival_car_index is not None:
        row["rival_car_index"] = state.comparison.rival_car_index
    return row


# Which groups get recorded, in CSV column order. Add new groups here.
# New groups go at the end so existing column positions never move.
COLUMN_GROUPS: List[ColumnGroup] = [
    ColumnGroup("lap", LAP_COLUMNS, _read_lap),
    ColumnGroup("car_telemetry", CAR_TELEMETRY_COLUMNS, _read_car_telemetry),
    ColumnGroup("tyres", TYRE_COLUMNS, _read_tyres),
    ColumnGroup("comparison", COMPARISON_COLUMNS, _read_comparison),
]

# Filled in by the recorder itself on every row.
CLOCK_COLUMNS = ["session_index", "session_time_s", "frame_id"]


# --------------------------------------------------------------------------
# The recorder
# --------------------------------------------------------------------------
class DataRecorder:
    def __init__(self, groups: Optional[List[ColumnGroup]] = None) -> None:
        self.groups = groups if groups is not None else COLUMN_GROUPS
        self.column_names: List[str] = list(CLOCK_COLUMNS)
        for group in self.groups:
            self.column_names += group.columns
        self.columns: Dict[str, List[Cell]] = {name: [] for name in self.column_names}
        self._session_index = 0
        self._last_session_uid: Optional[int] = None

    @property
    def row_count(self) -> int:
        return len(self.columns["session_time_s"])

    def record_row(self, state: "TelemetryState") -> None:
        """Snapshot the current state as one new row."""
        header = state.latest_header
        if header is None:
            return
        # A new in-game session bumps session_index, so data from different sessions
        # stays separable in one file.
        if self._last_session_uid is not None and header.session_uid != self._last_session_uid:
            self._session_index += 1
        self._last_session_uid = header.session_uid

        row: Dict[str, Cell] = {
            "session_index": self._session_index,
            "session_time_s": header.session_time_s,
            "frame_id": header.frame_identifier,
        }
        for group in self.groups:
            row.update(group.read(state))

        unknown = set(row) - set(self.columns)
        if unknown:  # catches typos while developing a new group
            raise ValueError(f"recorded values for undeclared columns: {sorted(unknown)}")
        for name in self.column_names:
            self.columns[name].append(row.get(name))

    # ---- reading the arrays back -------------------------------------------
    def column(self, name: str) -> List[Cell]:
        return self.columns[name]

    def column_as_floats(self, name: str) -> List[float]:
        return [math.nan if value is None else float(value) for value in self.columns[name]]

    # ---- export ------------------------------------------------------------
    def export_csv(self, path: str) -> int:
        """Write all rows to a CSV file. Returns the number of rows written."""
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(self.column_names)
            for values in zip(*(self.columns[name] for name in self.column_names)):
                writer.writerow("" if value is None else value for value in values)
        return self.row_count


def export_laps_csv(state: "TelemetryState", path: str) -> int:
    """Every car's completed laps with sector times, one row per lap. Returns rows written."""
    rows = []
    player = state.latest_header.player_car_index if state.latest_header else None
    for car in state.all_cars.cars:
        for lap in car.completed_laps():
            rows.append([car.car_index, driver_name(state, car.car_index),
                         int(car.car_index == player), lap.lap_number, lap.lap_time_ms,
                         lap.sector1_time_ms, lap.sector2_time_ms, lap.sector3_time_ms,
                         int(lap.is_valid), int(lap.trace is not None)])
    if not rows:
        return 0
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["car_index", "driver", "is_player", "lap_number", "lap_time_ms",
                         "sector1_ms", "sector2_ms", "sector3_ms", "lap_valid", "has_trace"])
        writer.writerows(rows)
    return len(rows)
