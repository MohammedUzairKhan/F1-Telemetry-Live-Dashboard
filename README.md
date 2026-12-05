# F1 Telemetry Live Dashboard

A live telemetry monitor for **F1 25**. It listens for the game's UDP telemetry, shows it in a desktop app window (or the terminal plus a local web dashboard), and saves the whole session to a CSV file when you stop it.

Pure Python 3 standard library: nothing to install. (Building the optional `.exe` installs PyInstaller.)

## Setup in the game

In F1 25, go to **Settings → Telemetry Settings** and set:

- UDP Telemetry: **On**
- UDP IP Address: the IP of the PC running this monitor (`127.0.0.1` if it's the same machine)
- UDP Port: **20778** (or match `--port`). The default used to be 20777; it moved to 20778 because other telemetry apps often hold 20777.

## Desktop app

The dashboard can run as an app in its own window, with no terminal and no browser tabs:

- **Double-click `f1_monitor/F1 Monitor.pyw`** (needs Python on the PC), or
- **Build an `.exe`**: double-click `f1_monitor/build_app.bat`. It installs PyInstaller (and pywebview) and builds `f1_monitor/dist/F1 Monitor.exe`, a single file you can pin to the taskbar or copy anywhere. Python is not needed to run the `.exe`, only to build it.

**Close the window to stop.** The session is then saved, as with Ctrl+C in the terminal, to a `sessions` folder next to the app (next to the `.exe` when built), and a message says where. It is saved even if the window crashes.

The window is a native window if pywebview is installed (`pip install pywebview`), otherwise Microsoft Edge (or Chrome) in app mode: a plain window with no tabs or address bar, using its own profile so your normal browser isn't touched. If neither works, the dashboard opens in your default browser and a small "Press OK to stop and save" box ends the session.

```bash
python app.py                      # same as double-clicking F1 Monitor.pyw, but with a console
python app.py --window browser     # force the Edge/Chrome app window
python app.py --port 20779 --reference references/my_lap.json
```

The terminal display (`monitor.py`) works as before.

### Dashboard screens

The dashboard is split into screens, one per feature, picked in the pane on the right: **Track map**, **Lap comparison**, **Other drivers**, **Setup assistant** and **Tyres**. The pane also shows the live delta, so it's visible on every screen. The dashboard remembers the last screen you used, and each screen has its own address (for example <http://127.0.0.1:8765/#tyres>).

## Running in the terminal

```bash
cd f1_monitor
python monitor.py
```

Then open <http://127.0.0.1:8765> in a browser for the live dashboard.

Options:

```bash
python monitor.py --port 20779            # listen on a different UDP port
python monitor.py --show live setup       # panel groups: live, compare, setup, processed, raw
python monitor.py --output-dir my_data    # where the CSV is saved (default: sessions)
python monitor.py --no-dashboard          # terminal display only
python monitor.py --reference references/my_lap.json          # compare against a saved lap
python monitor.py --reference sessions/f1_session_X.csv:7     # ...or lap 7 of a recording
python monitor.py --list-laps sessions/f1_session_X.csv       # list a recording's laps
```

Press **Ctrl+C** to stop. Everything recorded is then saved to one CSV file, plus a `_laps.csv` with every driver's lap and sector times. Closing the terminal window instead loses the recording.

The terminal display uses ANSI codes, so use Windows Terminal or the Windows 10+ console. A tall window helps.

## Track map (Melbourne)

At **Melbourne (Albert Park)** the dashboard's **Track map** screen shows a live map of the track, built from the telemetry while you drive. Nothing about the circuit is hard-coded:

- **Outline**: every car's position from the Motion packet, placed by its lap distance. With other cars on track it fills in within a lap.
- **Sectors**: where your car's `sector` field in Lap Data changes from S1 to S2 and S2 to S3. The line is coloured by sector, with the start line and both sector lines marked.
- **Corners**: found on your fastest complete lap (valid if possible), as soon as you finish a full lap. A corner is where the track bends (heading change of the positions, at least 15°), or where you slow by 25 km/h or more. Corners are numbered in lap order and each gets its direction (from your steering), apex (slowest point), braking point, gear and minimum speed.
- **Live**: every car's dot (you in blue, the picked driver in orange), your sector, and the corner you're in or the next one and how far it is. The terminal shows the same under the live lap.
- **Corner table**: minimum speed through each corner on your best lap and your last lap, with the difference, so you can see which corners you're losing speed in.

The map is drawn top-down from the game's X and Z positions. If the corners you steer right into come out turning left on the map, it's flipped automatically.

Other tracks show "only built for Melbourne" for now.


Compare a lap of yours against a reference and see where the time goes:

- **Compared lap**: your live lap (default) or any lap you completed this session.
- **Reference**: your best valid lap (default), any of your laps, a **saved reference lap**, or the best lap or any lap of **another driver**.
- **Live delta**: how far ahead or behind the reference you are at this exact point on track (+ is slower), updated as you drive.
- **Sectors**: S1, S2, S3 side by side with the difference in each.
- **Speed trace over distance**: your speed and the reference's speed around the lap, plus the delta over the lap so you can see which corners cost time.

Saved reference laps are JSON files in `references/` (not tracked by git). Save one with the dashboard's **Save as reference** button or the `s` key: it saves the lap you're comparing, or your best lap when you're comparing live. Load one with the dashboard's **Load** button or `--reference`. A recorded session CSV works as a reference too (`--reference file.csv:LAP`, or just `file.csv` for its fastest valid lap), so laps from earlier sessions can be compared against.

## Other drivers

The monitor decodes the Participants packet (driver names and teams), the Lap Data and Car Telemetry entries of **every** car, and the Session History packet (every car's lap and sector times, including laps before the monitor started). The drivers table shows each driver's position, last lap, best lap and best sectors.

Pick a driver (the dropdown on the **Other drivers** or **Lap comparison** screen, click a row in the drivers table, or `[` / `]` in the terminal) and you get:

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
| `g` | change the setup assistant's goal: pace, tyre wear, driveability |

The dashboard and the terminal share the same choices.

## Setup assistant

Pick a goal and the assistant suggests setup changes from how your car is actually behaving over the last few laps:

| Goal | What it aims for |
| --- | --- |
| **Optimised pace** | A balanced car (no understeer or oversteer), tyres in their temperature window, and wing levels that suit the track (less wing where most of the lap is flat out, more where it's twisty) |
| **Optimised tyre wear** | Cooler tyres, even wear front to rear, less sliding and wheelspin. Prefers pressure, camber, toe and anti-roll bar changes |
| **Optimised driveability** | Fewer lock-ups, less wheelspin, no snap oversteer on entry or exit. Prefers brake bias/pressure, differential, rear suspension and rear wing changes |

Change the goal with the buttons on the dashboard's **Setup assistant** card or the `g` key in the terminal.

What it measures (from the **Motion Ex** packet's per-wheel slip and the **Car Telemetry** packet):

- **Lock-ups**, front and rear: a wheel's slip ratio below -0.2 under braking, counted per lap
- **Wheelspin**: a rear wheel's slip ratio above 0.2 on the throttle, counted per lap
- **Balance** on corner entry (braking), mid-corner (coasting) and exit (on the power): how much more the front tyres slide sideways than the rears (understeer) or the other way round (oversteer)
- **Tyre surface temperatures** per axle, against a window of about 85 to 105 °C
- **Tyre wear rate** front against rear (from the tyre projection)
- **Peak front brake temperatures**, and the **share of the lap spent flat out**

Each finding has a severity, and each goal weights the findings differently. The same finding can also be fixed differently per goal: hot tyres get lower pressures for pace, but lower pressures plus less camber and toe for tyre wear. Opposing findings cancel out, and track-based wing changes never undo a balance fix. Each suggestion shows the current value (from the **Car Setups** packet), the value to try, and why; values are kept inside the setup screen's ranges.

Tips:

- Drive at least half a lap (ideally three) before trusting the advice. The panel says when it's still collecting data.
- Change one or two things at a time. When the assistant sees your setup change, it starts measuring afresh.
- The rules are rules of thumb for how the F1 games' setup options behave, not a physics model, and the thresholds are constants at the top of `setup_assistant.py` if you want to tune them.
- Motion Ex is only sent for your own car, so the assistant works on your car only.

## Trying it without the game

`simulator.py` sends a made-up session (several cars lapping a track about the size of the Red Bull Ring) using the same UDP packets as the game:

```bash
python monitor.py               # in one window
python simulator.py --speed 4   # in another: 6 cars, 4x real time
python simulator.py --speed 4 --handling oversteer   # give your car a problem for the setup assistant
python simulator.py --track melbourne --speed 4   # Melbourne, for the track map
```

`--handling` can be `neutral` (default), `lockups`, `oversteer` (with wheelspin), `understeer` or `hot_tyres` (with fast rear wear).

The simulated Melbourne is a rough sketch of Albert Park's shape (5,278 m, 14 corners in about the right order and directions), not the real layout, so the map you see from it won't match the real track. In the game the map comes from the real positions.

Tests (also driven by the simulator, plus the recordings in `sessions/` if present):

```bash
python -m unittest test_comparison test_setup_assistant test_trackmap test_app -v
```

## Layout

| File | Purpose |
| --- | --- |
| `app.py`, `F1 Monitor.pyw` | Desktop app: the dashboard in its own window; saves the session when it closes |
| `build_app.bat` | Builds `dist/F1 Monitor.exe` with PyInstaller |
| `monitor.py` | Terminal entry point: socket loop and CSV export on exit |
| `ingest.py` | Decodes a datagram and updates the state |
| `state.py` | Everything remembered about the game |
| `trackers.py` | Things worked out over time (lap history, tyre wear projection, every car's laps and speed traces) |
| `comparison.py` | Lap comparison: references, live delta, sector and speed-trace comparison, you vs another driver |
| `setup_assistant.py` | Setup assistant: handling measurements (lock-ups, wheelspin, balance, temperatures) and goal-based setup suggestions |
| `trackmap.py` | Melbourne track map: outline from positions, sectors from Lap Data, corners from your telemetry |
| `recorder.py` | Stores every value and exports it to CSV |
| `panels.py` | What is drawn in the terminal |
| `dashboard.py` | Local web dashboard server |
| `formatting.py` | Text helpers |
| `simulator.py` | Sends a simulated session for testing without the game |
| `sim_tracks.py` | The simulator's tracks (the made-up default and the Melbourne sketch) |
| `test_comparison.py`, `test_setup_assistant.py`, `test_trackmap.py`, `test_app.py` | Tests |
| `packets/` | One decoder per packet type (header, motion, session, lap data, car telemetry, status, damage, time trial, participants, session history, car setups, motion ex) |

Recorded sessions go in `sessions/` and saved reference laps in `references/`; neither is tracked by git.

The session CSV keeps all its earlier columns in the same order; two new columns are added at the end: `reference_delta_ms` (live delta to the reference) and `rival_car_index` (the driver picked for comparison).
