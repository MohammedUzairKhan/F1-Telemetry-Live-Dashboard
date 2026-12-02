# F1 Telemetry Live Dashboard

A live telemetry monitor for **F1 25**. It listens for the game's UDP telemetry, shows it in the terminal and in a local web dashboard, and saves the whole session to a CSV file when you stop it.

Pure Python 3 standard library: nothing to install.

## Setup in the game

In F1 25, go to **Settings → Telemetry Settings** and set:

- UDP Telemetry: **On**
- UDP IP Address: the IP of the PC running this monitor (`127.0.0.1` if it's the same machine)
- UDP Port: **20777** (or match `--port`)

## Running

```bash
cd f1_monitor
python monitor.py
```

Then open <http://127.0.0.1:8765> in a browser for the live dashboard.

Options:

```bash
python monitor.py --port 20778            # listen on a different UDP port
python monitor.py --show live compare     # panel groups: live, compare, processed, raw
python monitor.py --output-dir my_data    # where the CSV is saved (default: sessions)
python monitor.py --no-dashboard          # terminal display only
python monitor.py --reference references/my_lap.json          # compare against a saved lap
python monitor.py --reference sessions/f1_session_X.csv:7     # ...or lap 7 of a recording
python monitor.py --list-laps sessions/f1_session_X.csv       # list a recording's laps
```

Press **Ctrl+C** to stop. Everything recorded is then saved to one CSV file, plus a `_laps.csv` with every driver's lap and sector times. Closing the terminal window instead loses the recording.

The terminal display uses ANSI codes, so use Windows Terminal or the Windows 10+ console. A tall window helps.

## Lap comparison

Compare a lap of yours against a reference and see where the time goes:

- **Compared lap**: your live lap (default) or any lap you completed this session.
- **Reference**: your best valid lap (default), any of your laps, a **saved reference lap**, or the best lap or any lap of **another driver**.
- **Live delta**: how far ahead or behind the reference you are at this exact point on track (+ is slower), updated as you drive.
- **Sectors**: S1, S2, S3 side by side with the difference in each.
- **Speed trace over distance**: your speed and the reference's speed around the lap, plus the delta over the lap so you can see which corners cost time.

Saved reference laps are JSON files in `references/` (not tracked by git). Save one with the dashboard's **Save as reference** button or the `s` key: it saves the lap you're comparing, or your best lap when you're comparing live. Load one with the dashboard's **Load** button or `--reference`. A recorded session CSV works as a reference too (`--reference file.csv:LAP`, or just `file.csv` for its fastest valid lap), so laps from earlier sessions can be compared against.

## Other drivers

The monitor decodes the Participants packet (driver names and teams), the Lap Data and Car Telemetry entries of **every** car, and the Session History packet (every car's lap and sector times, including laps before the monitor started). The drivers table shows each driver's position, last lap, best lap and best sectors.

Pick a driver (dashboard dropdown, click a row in the drivers table, or `[` / `]` in the terminal) and you get:

- your best lap and best sectors against theirs, with the difference
- a lap-by-lap table of your times against theirs, with sector differences
- your best lap's speed trace against their best lap's, and the delta between them over the lap
- the reference switches to their best lap, so the live delta shows you against them

Speed traces need a lap that was driven from start to finish while the monitor was running; lap and sector times don't.

### Terminal keys (Windows)

| Key | What it does |
| --- | --- |
| `[` `]` | pick the previous / next driver |
| `r` | change the reference: my best, saved, picked driver's best |
| `,` `.` | step the compared lap back / forward through your laps |
| `0` | back to comparing your live lap |
| `s` | save the compared lap (or your best) as a reference |

The dashboard and the terminal share the same choices.

## Trying it without the game

`simulator.py` sends a made-up session (several cars lapping a track about the size of the Red Bull Ring) using the same UDP packets as the game:

```bash
python monitor.py               # in one window
python simulator.py --speed 4   # in another: 6 cars, 4x real time
```

Tests (also driven by the simulator, plus the recordings in `sessions/` if present):

```bash
python -m unittest test_comparison -v
```

## Layout

| File | Purpose |
| --- | --- |
| `monitor.py` | Entry point: socket loop and CSV export on exit |
| `ingest.py` | Decodes a datagram and updates the state |
| `state.py` | Everything remembered about the game |
| `trackers.py` | Things worked out over time (lap history, tyre wear projection, every car's laps and speed traces) |
| `comparison.py` | Lap comparison: references, live delta, sector and speed-trace comparison, you vs another driver |
| `recorder.py` | Stores every value and exports it to CSV |
| `panels.py` | What is drawn in the terminal |
| `dashboard.py` | Local web dashboard server |
| `formatting.py` | Text helpers |
| `simulator.py` | Sends a simulated session for testing without the game |
| `test_comparison.py` | Tests |
| `packets/` | One decoder per packet type (header, session, lap data, car telemetry, status, damage, time trial, participants, session history) |

Recorded sessions go in `sessions/` and saved reference laps in `references/`; neither is tracked by git.

The session CSV keeps all its earlier columns in the same order; two new columns are added at the end: `reference_delta_ms` (live delta to the reference) and `rival_car_index` (the driver picked for comparison).
