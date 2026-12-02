"""Local web dashboard for live tyre telemetry."""
import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from state import TelemetryState

MAX_PLOT_POINTS = 5000
WHEELS = ("fl", "fr", "rl", "rr")

PAGE = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>F1 Tyre Telemetry</title>
  <style>
    :root { color-scheme: dark; font-family: "Segoe UI", sans-serif; background: #101318; color: #e8edf2; }
    * { box-sizing: border-box; }
    body { margin: 0; padding: 18px; }
    header { display: flex; align-items: baseline; gap: 18px; flex-wrap: wrap; margin: 0 auto 12px; max-width: 1200px; }
    h1 { font-size: 20px; margin: 0; }
    #status { color: #91a0ad; font-size: 13px; }
    main { max-width: 1200px; margin: auto; }
    .chart { background: #181d24; border: 1px solid #29313b; border-radius: 8px; margin: 12px 0; padding: 10px 12px 4px; }
    canvas { display: block; width: 100%; height: 245px; }
    @media (max-width: 700px) { body { padding: 8px; } canvas { height: 210px; } }
  </style>
</head>
<body>
  <header>
    <h1>F1 Tyre Telemetry</h1>
    <span id="status">Waiting for telemetry…</span>
    <span>Horizontal axis: race distance (km)</span>
  </header>
  <main>
    <section class="chart"><canvas id="surface"></canvas></section>
    <section class="chart"><canvas id="wear"></canvas></section>
    <section class="chart"><canvas id="rate"></canvas></section>
  </main>
<script>
const wheels = [
  ["fl", "FL", "#54a8ff"], ["fr", "FR", "#ffae57"],
  ["rl", "RL", "#62d69b"], ["rr", "RR", "#ff6d79"]
];
const charts = [
  { id: "surface", key: "surface", title: "Surface tyre temperatures", unit: "°C" },
  { id: "wear", key: "wear", title: "Tyre wear", unit: "%" },
  { id: "rate", key: "wear_rate", title: "Estimated tyre wear rate", unit: "% / lap" }
];
function drawChart(canvas, chart, data) {
  const rect = canvas.getBoundingClientRect();
  const scale = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.round(rect.width * scale));
  const height = Math.max(1, Math.round(rect.height * scale));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width; canvas.height = height;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  const w = rect.width, h = rect.height;
  const left = 58, right = 18, top = 31, bottom = 31;
  const plotW = w - left - right, plotH = h - top - bottom;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#e8edf2"; ctx.font = "600 14px Segoe UI";
  ctx.fillText(chart.title, left, 19);
  const values = wheels.flatMap(([key]) => data.series[chart.key][key])
    .filter(value => Number.isFinite(value));
  if (!data.distance_km.length || !values.length) {
    ctx.fillStyle = "#91a0ad"; ctx.font = "13px Segoe UI";
    ctx.fillText("Waiting for telemetry…", left, top + 20);
    return;
  }
  const xValues = data.distance_km.filter(Number.isFinite);
  if (!xValues.length) {
    ctx.fillStyle = "#91a0ad"; ctx.font = "13px Segoe UI";
    ctx.fillText("Waiting for race-distance data…", left, top + 20);
    return;
  }
  let xMin = xValues[0], xMax = xValues[xValues.length - 1];
  if (xMax <= xMin) xMax = xMin + 0.1;
  let yMin = Math.min(...values), yMax = Math.max(...values);
  if (yMax <= yMin) { yMin -= 1; yMax += 1; }
  const yPad = (yMax - yMin) * 0.08; yMin -= yPad; yMax += yPad;
  const x = value => left + (value - xMin) / (xMax - xMin) * plotW;
  const y = value => top + (yMax - value) / (yMax - yMin) * plotH;
  ctx.font = "11px Segoe UI"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const py = top + plotH * i / 4;
    const label = yMax - (yMax - yMin) * i / 4;
    ctx.strokeStyle = "#303944"; ctx.beginPath(); ctx.moveTo(left, py); ctx.lineTo(w - right, py); ctx.stroke();
    ctx.fillStyle = "#9ba8b5"; ctx.textAlign = "right";
    ctx.fillText(label.toFixed(chart.key === "rate" ? 2 : 0), left - 8, py + 4);
  }
  ctx.textAlign = "center"; ctx.fillStyle = "#9ba8b5";
  for (let i = 0; i <= 4; i++) {
    const px = left + plotW * i / 4;
    ctx.fillText((xMin + (xMax - xMin) * i / 4).toFixed(1), px, h - 9);
  }
  ctx.save(); ctx.beginPath(); ctx.rect(left, top, plotW, plotH); ctx.clip();
  for (const distance of data.sector_lines) {
    const px = x(distance);
    ctx.strokeStyle = "#737d88"; ctx.setLineDash([2, 4]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + plotH); ctx.stroke();
  }
  for (const distance of data.lap_lines) {
    const px = x(distance);
    ctx.strokeStyle = "#e1e6eb"; ctx.setLineDash([]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + plotH); ctx.stroke();
  }
  for (const [key, label, color] of wheels) {
    const series = data.series[chart.key][key];
    ctx.strokeStyle = color; ctx.lineWidth = 1.7; ctx.setLineDash([]);
    ctx.beginPath(); let drawing = false;
    for (let i = 0; i < series.length; i++) {
      const value = series[i], distance = data.distance_km[i];
      if (!Number.isFinite(value) || !Number.isFinite(distance)) { drawing = false; continue; }
      if (!drawing) { ctx.moveTo(x(distance), y(value)); drawing = true; }
      else ctx.lineTo(x(distance), y(value));
    }
    ctx.stroke();
  }
  ctx.restore();
  ctx.textAlign = "left"; ctx.font = "11px Segoe UI";
  let legendX = left;
  for (const [, label, color] of wheels) {
    ctx.fillStyle = color; ctx.fillRect(legendX, h - 25, 13, 2);
    ctx.fillStyle = "#c5cdd5"; ctx.fillText(label, legendX + 18, h - 21);
    legendX += 48;
  }
  ctx.fillStyle = "#9ba8b5"; ctx.fillText(chart.unit, 8, top + 4);
}
async function refresh() {
  const status = document.getElementById("status");
  try {
    const response = await fetch("/api/data", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    for (const chart of charts) drawChart(document.getElementById(chart.id), chart, data);
    const latestDistance = data.distance_km[data.distance_km.length - 1];
    status.textContent = data.distance_km.length
      ? `Live · Lap ${data.current_lap ?? "—"} · ${
          Number.isFinite(latestDistance) ? latestDistance.toFixed(2) + " km" : "distance unavailable"}`
      : "Waiting for telemetry…";
  } catch (error) {
    status.textContent = `Dashboard connection error: ${error.message}`;
  }
}
window.addEventListener("resize", refresh);
refresh();
setInterval(refresh, 1000);
</script>
</body>
</html>
"""

def _dashboard_data(state: TelemetryState) -> Dict[str, object]:
    recorder = state.recorder
    if recorder.row_count == 0:
        return {
            "current_lap": None, "distance_km": [], "lap_lines": [],
            "sector_lines": [],
            "series": {key: {wheel: [] for wheel in WHEELS}
                       for key in ("surface", "wear", "wear_rate")},
        }

    session_indices = recorder.column("session_index")
    last = recorder.row_count - 1
    current_session = session_indices[last]
    first = last
    while first > 0 and session_indices[first - 1] == current_session:
        first -= 1

    distances = recorder.column("total_distance_m")
    laps = recorder.column("lap_number")
    sectors = recorder.column("sector")
    sample_count = last - first + 1
    stride = max(1, math.ceil(sample_count / MAX_PLOT_POINTS))
    indices = list(range(first, last + 1, stride))
    if indices[-1] != last:
        indices.append(last)

    lap_lines: List[float] = []
    sector_lines: List[float] = []
    for index in range(first + 1, last + 1):
        distance = distances[index]
        if distance is None:
            continue
        if laps[index] is not None and laps[index - 1] is not None and laps[index] != laps[index - 1]:
            lap_lines.append(float(distance) / 1000.0)
        elif (sectors[index] is not None and sectors[index - 1] is not None
              and sectors[index] != sectors[index - 1] and sectors[index] != 1):
            sector_lines.append(float(distance) / 1000.0)

    column_groups = (
        ("surface", "tyre_surface_temp", "c"),
        ("wear", "tyre_wear", "pct"),
        ("wear_rate", "tyre_wear_rate", "pct_per_lap"),
    )
    series: Dict[str, Dict[str, List[Optional[float]]]] = {}
    for key, prefix, suffix in column_groups:
        series[key] = {}
        for wheel in WHEELS:
            column = recorder.column(f"{prefix}_{wheel}_{suffix}")
            series[key][wheel] = [
                None if column[index] is None else float(column[index])
                for index in indices
            ]

    return {
        "current_lap": laps[last],
        "distance_km": [
            None if distances[index] is None else float(distances[index]) / 1000.0
            for index in indices
        ],
        "lap_lines": lap_lines,
        "sector_lines": sector_lines,
        "series": series,
    }


def start_dashboard(
    state: TelemetryState,
    data_lock: threading.Lock,
    host: str,
    port: int,
) -> Tuple[ThreadingHTTPServer, str]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/":
                body = PAGE.encode("utf-8")
                content_type = "text/html; charset=utf-8"
            elif path == "/api/data":
                with data_lock:
                    body = json.dumps(_dashboard_data(state)).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            else:
                self.send_error(404, "Not found")
                return

            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            _ = _format, _args
            return

    server = ThreadingHTTPServer((host, port), DashboardHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address, actual_port = server.server_address[:2]
    dashboard_host = "127.0.0.1" if address in ("0.0.0.0", "::") else address
    return server, f"http://{dashboard_host}:{actual_port}"
