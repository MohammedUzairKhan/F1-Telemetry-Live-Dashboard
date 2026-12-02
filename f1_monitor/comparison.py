"""Lap comparison: pick a lap of yours and something to compare it against, then work out
the live delta, the sector differences and the speed traces over distance.

What can be compared:
  * the "compared lap" is your live lap (default) or any lap you completed this session
  * the "reference" is your best valid lap (default), one of your laps, a saved reference
    lap (a JSON file in references/, or a lap read from a recorded session CSV), or the
    best lap / any lap of another driver you picked

The choice lives in ComparisonSettings on the state, so the terminal keys and the web
dashboard change the same thing. build_comparison() and build_rival_view() do the
working out; panels.py and dashboard.py only draw the result.
"""
import csv
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from trackers import CarLaps, LapRecord, LapTrace, LiveLapSamples, TRACE_STEP_M, resample_trace

if TYPE_CHECKING:
    from state import TelemetryState

REFERENCE_DIR = "references"

# Reference kinds, in the order the terminal 'r' key cycles through them.
REF_MY_BEST = "my_best"
REF_MY_LAP = "my_lap"
REF_SAVED = "saved"
REF_RIVAL_BEST = "rival_best"
REF_RIVAL_LAP = "rival_lap"
REFERENCE_CYCLE = (REF_MY_BEST, REF_SAVED, REF_RIVAL_BEST)


# --------------------------------------------------------------------------
# Saved reference laps
# --------------------------------------------------------------------------
@dataclass
class SavedReference:
    """A lap kept outside the session: times plus a trace, and where it came from."""
    label: str
    record: LapRecord
    track_id: Optional[int] = None
    source: str = ""

    def to_dict(self) -> Dict[str, object]:
        r = self.record
        return {
            "format": "f1_monitor_reference_v1",
            "label": self.label,
            "track_id": self.track_id,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "lap_number": r.lap_number,
            "lap_time_ms": r.lap_time_ms,
            "sector_times_ms": list(r.sector_times_ms),
            "is_valid": r.is_valid,
            "trace": r.trace.to_dict() if r.trace else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object], source: str) -> "SavedReference":
        sectors = list(data.get("sector_times_ms") or [0, 0, 0])
        trace = LapTrace.from_dict(data["trace"]) if data.get("trace") else None
        record = LapRecord(lap_number=int(data.get("lap_number") or 0),
                           lap_time_ms=int(data["lap_time_ms"]),
                           sector1_time_ms=int(sectors[0]), sector2_time_ms=int(sectors[1]),
                           sector3_time_ms=int(sectors[2]), is_valid=bool(data.get("is_valid", True)),
                           trace=trace)
        return cls(label=str(data.get("label") or os.path.basename(source)), record=record,
                   track_id=data.get("track_id"), source=source)


def save_reference(reference: SavedReference, folder: str = REFERENCE_DIR) -> str:
    os.makedirs(folder, exist_ok=True)
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", reference.label).strip("_") or "lap"
    path = os.path.join(folder, f"{time.strftime('%Y%m%d_%H%M%S')}_{safe_label}.json")
    with open(path, "w", encoding="utf-8") as file:
        json.dump(reference.to_dict(), file)
    reference.source = path
    return path


def list_saved_references(folder: str = REFERENCE_DIR) -> List[str]:
    if not os.path.isdir(folder):
        return []
    return sorted((os.path.join(folder, name) for name in os.listdir(folder)
                   if name.endswith(".json")), reverse=True)


def load_reference(spec: str) -> SavedReference:
    """Load a reference from 'file.json', 'session.csv' (fastest valid full lap),
    'session.csv:LAP' or 'session.csv:SESSION_INDEX:LAP'."""
    path, session_index, lap_number = _split_csv_spec(spec)
    if path.lower().endswith(".json"):
        with open(path, encoding="utf-8") as file:
            return SavedReference.from_dict(json.load(file), path)
    laps = read_csv_laps(path)
    if not laps:
        raise ValueError(f"no complete laps found in {path}")
    if lap_number is None:
        candidates = [lap for lap in laps if lap.record.is_valid] or laps
        chosen = min(candidates, key=lambda lap: lap.record.lap_time_ms)
    else:
        matches = [lap for lap in laps if lap.record.lap_number == lap_number
                   and (session_index is None or lap.session_index == session_index)]
        if not matches:
            raise ValueError(f"lap {lap_number} is not a complete lap in {path} "
                             f"(use --list-laps to see the laps it has)")
        chosen = matches[-1]
    return SavedReference(
        label=f"{os.path.basename(path)} lap {chosen.record.lap_number}",
        record=chosen.record, source=spec)


def _split_csv_spec(spec: str) -> Tuple[str, Optional[int], Optional[int]]:
    parts = spec.rsplit(":", 2)
    numbers: List[int] = []
    while len(parts) > 1 and parts[-1].isdigit() and len(numbers) < 2:
        numbers.insert(0, int(parts.pop()))
    path = ":".join(parts)
    if len(numbers) == 2:
        return path, numbers[0], numbers[1]
    if len(numbers) == 1:
        return path, None, numbers[0]
    return path, None, None


@dataclass
class CsvLap:
    session_index: int
    record: LapRecord
    track_length_m: Optional[float]


def read_csv_laps(path: str) -> List[CsvLap]:
    """Rebuild your complete laps (times, sectors, speed trace) from a recorded session CSV."""
    laps: List[CsvLap] = []
    current: Optional[Dict[str, object]] = None

    def finish(lap_time_ms: Optional[float]) -> None:
        if current is None or not lap_time_ms or not current["started_at_line"]:
            return
        length = current["track_length_m"]
        trace = resample_trace(current["d"], current["t"], current["v"], current["thr"],
                               current["brk"], int(lap_time_ms), length)
        if trace is None:
            return
        s1, s2 = current["s1"] or 0, current["s2"] or 0
        s3 = int(lap_time_ms) - s1 - s2 if s1 and s2 else 0
        laps.append(CsvLap(current["session"], LapRecord(
            lap_number=current["lap"], lap_time_ms=int(lap_time_ms),
            sector1_time_ms=s1, sector2_time_ms=s2, sector3_time_ms=s3,
            is_valid=not current["invalid"], trace=trace), length))

    with open(path, newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            try:
                session = int(float(row["session_index"]))
                lap = int(float(row["lap_number"]))
                distance = float(row["lap_distance_m"])
                lap_time = float(row["current_lap_time_ms"])
            except (KeyError, ValueError):
                continue  # row from before Lap Data arrived
            if current is not None and (session != current["session"] or lap != current["lap"]):
                same_session_next_lap = session == current["session"] and lap == current["lap"] + 1
                finish(_float(row.get("last_lap_time_ms")) if same_session_next_lap else None)
                current = None
            if current is None:
                current = {"session": session, "lap": lap, "d": [], "t": [], "v": [], "thr": [],
                           "brk": [], "s1": None, "s2": None, "invalid": False, "sector": 1,
                           "started_at_line": None, "track_length_m": None}
            if distance < 0:
                continue
            if current["started_at_line"] is None:
                current["started_at_line"] = distance <= 60.0
            sector = int(float(row.get("sector") or 1))
            if sector == 2 and current["sector"] == 1:
                current["s1"] = int(lap_time)
            if sector == 3 and current["sector"] == 2:
                current["s2"] = int(lap_time) - (current["s1"] or 0)
            current["sector"] = sector
            if row.get("lap_invalid") == "1":
                current["invalid"] = True
            progress = _float(row.get("lap_progress_pct"))
            if progress and progress > 5:
                current["track_length_m"] = distance / (progress / 100.0)
            if current["d"] and distance <= current["d"][-1]:
                if distance > current["d"][-1] - 5:
                    continue
                keep = next(i for i, d in enumerate(current["d"]) if d >= distance)
                for key in ("d", "t", "v", "thr", "brk"):
                    del current[key][keep:]
            current["d"].append(distance)
            current["t"].append(lap_time)
            current["v"].append(_float(row.get("speed_kph")) or 0.0)
            current["thr"].append(_float(row.get("throttle_pct")) or 0.0)
            current["brk"].append(_float(row.get("brake_pct")) or 0.0)
    return laps


def _float(text: Optional[str]) -> Optional[float]:
    try:
        return float(text) if text not in (None, "") else None
    except ValueError:
        return None


# --------------------------------------------------------------------------
# What is being compared (shared by the terminal and the dashboard)
# --------------------------------------------------------------------------
@dataclass
class ComparisonSettings:
    compared_lap: Optional[int] = None         # None = the live lap
    reference_kind: str = REF_MY_BEST
    reference_lap: Optional[int] = None        # for REF_MY_LAP / REF_RIVAL_LAP
    rival_car_index: Optional[int] = None
    saved_reference: Optional[SavedReference] = None
    message: str = ""                          # last thing that happened, shown to the user

    def to_dict(self) -> Dict[str, object]:
        return {
            "compared_lap": self.compared_lap,
            "reference_kind": self.reference_kind,
            "reference_lap": self.reference_lap,
            "rival_car_index": self.rival_car_index,
            "saved_reference": self.saved_reference.label if self.saved_reference else None,
            "message": self.message,
        }


def driver_name(state: "TelemetryState", car_index: Optional[int]) -> str:
    if car_index is None:
        return "-"
    packet = state.latest_participants_packet
    if packet is not None and 0 <= car_index < len(packet.cars):
        return packet.cars[car_index].name
    return f"Car {car_index}"


def player_index(state: "TelemetryState") -> Optional[int]:
    header = state.latest_header
    return header.player_car_index if header is not None else None


def player_laps(state: "TelemetryState") -> Optional[CarLaps]:
    index = player_index(state)
    if index is None or not 0 <= index < len(state.all_cars.cars):
        return None
    return state.all_cars.cars[index]


def rival_laps(state: "TelemetryState") -> Optional[CarLaps]:
    index = state.comparison.rival_car_index
    if index is None or not 0 <= index < len(state.all_cars.cars):
        return None
    return state.all_cars.cars[index]


def other_drivers(state: "TelemetryState") -> List[int]:
    """Car indices of everyone in the session except you, in race order."""
    me = player_index(state)
    indices = [i for i in state.all_cars.active_car_indices() if i != me]
    return sorted(indices, key=lambda i: (state.all_cars.cars[i].latest.car_position or 99))


def resolve_reference(state: "TelemetryState") -> Tuple[str, Optional[LapRecord]]:
    """(label, lap) for the current reference choice. lap is None when it isn't available yet."""
    settings = state.comparison
    kind = settings.reference_kind
    mine = player_laps(state)
    if kind == REF_SAVED:
        saved = settings.saved_reference
        return (f"saved: {saved.label}", saved.record) if saved else ("saved: none loaded", None)
    if kind in (REF_RIVAL_BEST, REF_RIVAL_LAP):
        rival = rival_laps(state)
        name = driver_name(state, settings.rival_car_index)
        if rival is None:
            return "rival: none picked", None
        if kind == REF_RIVAL_BEST:
            lap = rival.best_lap(needs_trace=True) or rival.best_lap()
            return f"{name} best", lap
        return f"{name} lap {settings.reference_lap}", rival.laps.get(settings.reference_lap)
    if kind == REF_MY_LAP:
        lap = mine.laps.get(settings.reference_lap) if mine else None
        return f"my lap {settings.reference_lap}", lap
    lap = (mine.best_lap(needs_trace=True) or mine.best_lap()) if mine else None
    return "my best", lap


def live_delta_ms(state: "TelemetryState") -> Optional[float]:
    """Your live lap vs the reference at the same point on track (+ = slower)."""
    mine = player_laps(state)
    if mine is None or not len(mine.live) or not mine.live_started_at_line:
        return None
    _, reference = resolve_reference(state)
    if reference is None or reference.trace is None:
        return None
    distance = mine.live.distance_m[-1]
    reference_time = reference.trace.time_at(distance)
    if reference_time is None:
        return None
    return mine.live.time_ms[-1] - reference_time


# --------------------------------------------------------------------------
# The worked-out comparison
# --------------------------------------------------------------------------
@dataclass
class SectorRow:
    name: str
    compared_ms: Optional[int]
    reference_ms: Optional[int]

    @property
    def delta_ms(self) -> Optional[int]:
        if not self.compared_ms or not self.reference_ms:
            return None
        return self.compared_ms - self.reference_ms


@dataclass
class ComparisonView:
    compared_label: str
    reference_label: str
    compared_lap_time_ms: Optional[int]
    reference_lap_time_ms: Optional[int]
    live_delta_ms: Optional[float]
    sectors: List[SectorRow]
    distance_m: List[float] = field(default_factory=list)     # shared x axis for the traces
    compared_speed: List[Optional[float]] = field(default_factory=list)
    reference_speed: List[Optional[float]] = field(default_factory=list)
    delta_ms: List[Optional[float]] = field(default_factory=list)
    sector_start_distances_m: List[Optional[float]] = field(default_factory=list)
    note: str = ""


def _lap_sectors_live(mine: CarLaps) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    lap = mine.latest
    if lap is None:
        return None, None, None
    return lap.sector1_time_ms or None, lap.sector2_time_ms or None, None


def build_comparison(state: "TelemetryState") -> ComparisonView:
    settings = state.comparison
    mine = player_laps(state)
    reference_label, reference = resolve_reference(state)
    sector_names = ("S1", "S2", "S3")

    if mine is None:
        return ComparisonView("live lap", reference_label, None, None, None,
                              [SectorRow(n, None, None) for n in sector_names],
                              note="waiting for Lap Data")

    compared: Optional[LapRecord] = None
    if settings.compared_lap is not None:
        compared = mine.laps.get(settings.compared_lap)
        compared_label = f"my lap {settings.compared_lap}"
        compared_sectors = compared.sector_times_ms if compared else (None, None, None)
    else:
        compared_label = f"live lap {mine.latest.current_lap_number}" if mine.latest else "live lap"
        compared_sectors = _lap_sectors_live(mine)

    reference_sectors = reference.sector_times_ms if reference else (None, None, None)
    view = ComparisonView(
        compared_label=compared_label,
        reference_label=reference_label,
        compared_lap_time_ms=compared.lap_time_ms if compared else (
            mine.latest.current_lap_time_ms if mine.latest and settings.compared_lap is None else None),
        reference_lap_time_ms=reference.lap_time_ms if reference else None,
        live_delta_ms=live_delta_ms(state) if settings.compared_lap is None else None,
        sectors=[SectorRow(n, c or None, r or None)
                 for n, c, r in zip(sector_names, compared_sectors, reference_sectors)],
        sector_start_distances_m=list(state.all_cars.sector_start_distances_m),
    )

    reference_trace = reference.trace if reference else None
    if reference is None:
        view.note = "reference not available yet (no valid completed lap)"
    elif reference_trace is None:
        view.note = "reference has times but no speed trace (lap started before the monitor)"

    if settings.compared_lap is not None:
        if compared is None:
            view.note = f"lap {settings.compared_lap} not found"
        elif compared.trace is None:
            view.note = f"lap {settings.compared_lap} has no speed trace (joined mid-lap)"
        else:
            _fill_from_traces(view, compared.trace, reference_trace)
    else:
        _fill_from_live(view, mine.live if mine.live_started_at_line else None, reference_trace)
    if view.compared_lap_time_ms is not None and view.compared_lap_time_ms <= 0:
        view.compared_lap_time_ms = None
    return view


def _fill_from_traces(view: ComparisonView, compared: LapTrace,
                      reference: Optional[LapTrace]) -> None:
    view.distance_m = compared.distances()
    view.compared_speed = list(compared.speed_kph)
    if reference is None:
        return
    view.reference_speed = [_speed_at(reference, d) for d in view.distance_m]
    view.delta_ms = []
    for d, t in zip(view.distance_m, compared.time_ms):
        reference_time = reference.time_at(d)
        view.delta_ms.append(None if reference_time is None else t - reference_time)


def _fill_from_live(view: ComparisonView, live: Optional[LiveLapSamples],
                    reference: Optional[LapTrace]) -> None:
    # x axis: the reference lap's grid if there is one, else the live samples' own grid
    if reference is not None:
        view.distance_m = reference.distances()
        view.reference_speed = list(reference.speed_kph)
    if live is None or len(live) < 2:
        if reference is not None:
            view.compared_speed = [None] * len(view.distance_m)
            view.delta_ms = [None] * len(view.distance_m)
        return
    if reference is None:
        last = live.distance_m[-1]
        view.distance_m = [i * TRACE_STEP_M for i in range(int(last // TRACE_STEP_M) + 1)]
    view.compared_speed, view.delta_ms = [], []
    source = 0
    for d in view.distance_m:
        if d < live.distance_m[0] or d > live.distance_m[-1]:
            view.compared_speed.append(None)
            view.delta_ms.append(None)
            continue
        while source < len(live.distance_m) - 2 and live.distance_m[source + 1] < d:
            source += 1
        d0, d1 = live.distance_m[source], live.distance_m[source + 1]
        f = 0.0 if d1 <= d0 else max(0.0, min(1.0, (d - d0) / (d1 - d0)))
        speed = live.speed_kph[source] + (live.speed_kph[source + 1] - live.speed_kph[source]) * f
        lap_time = live.time_ms[source] + (live.time_ms[source + 1] - live.time_ms[source]) * f
        view.compared_speed.append(speed)
        reference_time = reference.time_at(d) if reference is not None else None
        view.delta_ms.append(None if reference_time is None else lap_time - reference_time)


def _speed_at(trace: LapTrace, distance_m: float) -> Optional[float]:
    if distance_m < 0 or distance_m > trace.length_m or len(trace) < 2:
        return None
    position = distance_m / trace.step_m
    index = min(int(position), len(trace) - 2)
    f = position - index
    return trace.speed_kph[index] + (trace.speed_kph[index + 1] - trace.speed_kph[index]) * f


# --------------------------------------------------------------------------
# You vs another driver
# --------------------------------------------------------------------------
@dataclass
class LapPair:
    lap_number: int
    mine: Optional[LapRecord]
    theirs: Optional[LapRecord]


@dataclass
class RivalView:
    car_index: Optional[int]
    name: str
    team: str
    position: Optional[int]
    my_position: Optional[int]
    gap_ms: Optional[int]                   # + = they are ahead, from the game's leader deltas
    my_best: Optional[LapRecord]
    their_best: Optional[LapRecord]
    my_best_sectors: Tuple[Optional[int], Optional[int], Optional[int]]
    their_best_sectors: Tuple[Optional[int], Optional[int], Optional[int]]
    laps: List[LapPair]
    their_last_lap_ms: Optional[int]
    trace_distance_m: List[float] = field(default_factory=list)   # your best vs their best
    my_best_speed: List[Optional[float]] = field(default_factory=list)
    their_best_speed: List[Optional[float]] = field(default_factory=list)
    best_delta_ms: List[Optional[float]] = field(default_factory=list)


def build_rival_view(state: "TelemetryState", max_laps: int = 50) -> RivalView:
    index = state.comparison.rival_car_index
    rival = rival_laps(state)
    mine = player_laps(state)
    participants = state.latest_participants_packet
    team = ""
    if participants is not None and index is not None and 0 <= index < len(participants.cars):
        team = participants.cars[index].team_name
    if rival is None or mine is None:
        return RivalView(index, driver_name(state, index), team, None, None, None, None, None,
                         (None, None, None), (None, None, None), [], None)

    their_latest, my_latest = rival.latest, mine.latest
    gap = None
    if their_latest is not None and my_latest is not None and their_latest.car_position and my_latest.car_position:
        # The leader's own delta is 0, so this also works when either of you leads.
        gap = my_latest.delta_to_race_leader_ms - their_latest.delta_to_race_leader_ms
    lap_numbers = sorted(set(mine.laps) | set(rival.laps))[-max_laps:]
    view = RivalView(
        car_index=index,
        name=driver_name(state, index),
        team=team,
        position=their_latest.car_position if their_latest else None,
        my_position=my_latest.car_position if my_latest else None,
        gap_ms=gap,
        my_best=mine.best_lap(),
        their_best=rival.best_lap(),
        my_best_sectors=mine.best_sectors_ms(),
        their_best_sectors=rival.best_sectors_ms(),
        laps=[LapPair(n, mine.laps.get(n), rival.laps.get(n)) for n in lap_numbers],
        their_last_lap_ms=their_latest.last_lap_time_ms if their_latest else None,
    )
    my_trace_lap = mine.best_lap(needs_trace=True)
    their_trace_lap = rival.best_lap(needs_trace=True)
    if my_trace_lap is not None and their_trace_lap is not None:
        mine_trace, theirs_trace = my_trace_lap.trace, their_trace_lap.trace
        view.trace_distance_m = mine_trace.distances()
        view.my_best_speed = list(mine_trace.speed_kph)
        view.their_best_speed = [_speed_at(theirs_trace, d) for d in view.trace_distance_m]
        view.best_delta_ms = []
        for d, t in zip(view.trace_distance_m, mine_trace.time_ms):
            other = theirs_trace.time_at(d)
            view.best_delta_ms.append(None if other is None else t - other)
    return view


# --------------------------------------------------------------------------
# Changing the choice (terminal keys and dashboard buttons both end up here)
# --------------------------------------------------------------------------
def set_rival(state: "TelemetryState", car_index: Optional[int]) -> None:
    settings = state.comparison
    settings.rival_car_index = car_index
    if car_index is None:
        if settings.reference_kind in (REF_RIVAL_BEST, REF_RIVAL_LAP):
            settings.reference_kind = REF_MY_BEST
        settings.message = "no driver picked"
        return
    # Picking a driver compares against them straight away.
    settings.reference_kind = REF_RIVAL_BEST
    settings.reference_lap = None
    settings.message = f"comparing against {driver_name(state, car_index)}"


def cycle_rival(state: "TelemetryState", step: int) -> None:
    drivers = other_drivers(state)
    if not drivers:
        state.comparison.message = "no other drivers in the session yet"
        return
    current = state.comparison.rival_car_index
    position = drivers.index(current) if current in drivers else (-1 if step > 0 else 0)
    set_rival(state, drivers[(position + step) % len(drivers)])


def set_reference(state: "TelemetryState", kind: str, lap: Optional[int] = None) -> None:
    settings = state.comparison
    if kind not in (REF_MY_BEST, REF_MY_LAP, REF_SAVED, REF_RIVAL_BEST, REF_RIVAL_LAP):
        raise ValueError(f"unknown reference kind {kind!r}")
    settings.reference_kind = kind
    settings.reference_lap = lap
    settings.message = f"reference: {resolve_reference(state)[0]}"


def cycle_reference(state: "TelemetryState") -> None:
    kind = state.comparison.reference_kind
    position = REFERENCE_CYCLE.index(kind) if kind in REFERENCE_CYCLE else -1
    set_reference(state, REFERENCE_CYCLE[(position + 1) % len(REFERENCE_CYCLE)])


def cycle_compared_lap(state: "TelemetryState", step: int) -> None:
    """Steps through live -> newest lap -> older laps (step -1) or the other way (step +1)."""
    mine = player_laps(state)
    options: List[Optional[int]] = [None] + sorted((mine.laps if mine else {}), reverse=True)
    current = state.comparison.compared_lap
    position = options.index(current) if current in options else 0
    set_compared_lap(state, options[(position - step) % len(options)])


def set_compared_lap(state: "TelemetryState", lap: Optional[int]) -> None:
    state.comparison.compared_lap = lap
    state.comparison.message = "comparing your live lap" if lap is None else f"comparing your lap {lap}"


def save_compared_lap(state: "TelemetryState") -> Optional[str]:
    """Save the compared lap (or your best lap, when comparing live) as a reference file."""
    mine = player_laps(state)
    settings = state.comparison
    lap = None
    if mine is not None:
        lap = (mine.laps.get(settings.compared_lap) if settings.compared_lap is not None
               else mine.best_lap(needs_trace=True))
    if lap is None or lap.trace is None:
        settings.message = "nothing to save yet: need a completed lap with a speed trace"
        return None
    track_id = state.latest_session_packet.session.track_id if state.latest_session_packet else None
    name = driver_name(state, player_index(state))
    reference = SavedReference(label=f"{name}_track{track_id}_lap{lap.lap_number}", record=lap,
                               track_id=track_id)
    path = save_reference(reference)
    settings.saved_reference = reference
    settings.message = f"saved lap {lap.lap_number} to {path}"
    return path


def use_saved_reference(state: "TelemetryState", spec: str) -> None:
    reference = load_reference(spec)
    state.comparison.saved_reference = reference
    state.comparison.reference_kind = REF_SAVED
    track_id = state.latest_session_packet.session.track_id if state.latest_session_packet else None
    warning = ""
    if reference.track_id is not None and track_id is not None and reference.track_id != track_id:
        warning = f" (warning: saved on track {reference.track_id}, this is track {track_id})"
    state.comparison.message = f"loaded reference {reference.label}{warning}"
