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
python monitor.py --show live raw         # panel groups: live, processed, raw
python monitor.py --output-dir my_data    # where the CSV is saved (default: sessions)
python monitor.py --no-dashboard          # terminal display only
```

Press **Ctrl+C** to stop. Everything recorded is then saved to one CSV file. Closing the terminal window instead loses the recording.

The terminal display uses ANSI codes, so use Windows Terminal or the Windows 10+ console. A tall window helps.

## Layout

| File | Purpose |
| --- | --- |
| `monitor.py` | Entry point: socket loop and CSV export on exit |
| `ingest.py` | Decodes a datagram and updates the state |
| `state.py` | Everything remembered about the game |
| `trackers.py` | Things worked out over time (lap history, tyre wear projection) |
| `recorder.py` | Stores every value and exports it to CSV |
| `panels.py` | What is drawn in the terminal |
| `dashboard.py` | Local web dashboard server |
| `formatting.py` | Text helpers |
| `packets/` | One decoder per packet type (header, session, lap data, car telemetry, status, damage, time trial) |

Recorded sessions go in `sessions/`, which is not tracked by git.
