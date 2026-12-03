"""Local web dashboard: lap comparison, other drivers, setup assistant, and live tyre telemetry."""
import json
import math
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import comparison
from formatting import format_ms
from setup_assistant import GOAL_DESCRIPTIONS, GOALS
from state import TelemetryState
from trackers import LapRecord

MAX_PLOT_POINTS = 5000
WHEELS = ("fl", "fr", "rl", "rr")

PAGE = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>F1 Telemetry</title>
  <style>
    :root { color-scheme: dark; font-family: "Segoe UI", sans-serif; background: #101318; color: #e8edf2; }
    * { box-sizing: border-box; }
    body { margin: 0; padding: 18px; }
    header { display: flex; align-items: baseline; gap: 18px; flex-wrap: wrap; margin: 0 auto 12px; max-width: 1200px; }
    h1 { font-size: 20px; margin: 0; }
    h2 { font-size: 16px; margin: 22px 0 6px; }
    #status { color: #91a0ad; font-size: 13px; }
    main { max-width: 1200px; margin: auto; }
    .chart, .card { background: #181d24; border: 1px solid #29313b; border-radius: 8px; margin: 12px 0; padding: 10px 12px 4px; }
    .card { padding: 12px; }
    canvas { display: block; width: 100%; height: 245px; }
    .controls { display: flex; flex-wrap: wrap; gap: 10px 18px; align-items: end; }
    .controls label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #91a0ad; }
    select, button { background: #222a33; color: #e8edf2; border: 1px solid #3a4552; border-radius: 6px; padding: 6px 8px; font: inherit; font-size: 13px; }
    button { cursor: pointer; }
    button:hover, select:hover { border-color: #5b6b7c; }
    .delta-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px 28px; margin-top: 12px; }
    #live-delta { font-size: 40px; font-weight: 600; font-variant-numeric: tabular-nums; }
    .muted { color: #91a0ad; font-size: 13px; }
    .slower { color: #ff6d79; } .faster { color: #62d69b; }
    table { border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; width: 100%; }
    th, td { padding: 4px 10px; text-align: right; border-bottom: 1px solid #262e38; white-space: nowrap; }
    th:first-child, td:first-child { text-align: left; }
    th { color: #91a0ad; font-weight: 600; }
    #drivers td:nth-child(2), #drivers th:nth-child(2), #drivers td:nth-child(3), #drivers th:nth-child(3) { text-align: left; }
    tr.pick { cursor: pointer; } tr.pick:hover { background: #222a33; }
    tr.me td { color: #54a8ff; } tr.picked td { color: #ffae57; }
    .table-wrap { overflow-x: auto; }
    .goals { display: flex; flex-wrap: wrap; gap: 6px; }
    .goals button.active { background: #54a8ff; border-color: #54a8ff; color: #0b1016; font-weight: 600; }
    .stat-row { display: flex; flex-wrap: wrap; gap: 6px 22px; margin: 10px 0 4px; font-size: 13px; font-variant-numeric: tabular-nums; }
    .stat-row b { color: #e8edf2; font-weight: 600; }
    #setup-found { margin: 6px 0 8px 18px; padding: 0; font-size: 13px; color: #c5cdd5; }
    #setup-table td:nth-child(5), #setup-table th:nth-child(5) { text-align: left; white-space: normal; min-width: 260px; }
    #setup-table td.why { color: #91a0ad; }
    .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    @media (max-width: 900px) { .two-col { grid-template-columns: 1fr; } }
    @media (max-width: 700px) { body { padding: 8px; } canvas { height: 210px; } #live-delta { font-size: 30px; } }
  </style>
</head>
<body>
  <header>
    <h1>F1 Telemetry</h1>
    <span id="status">Waiting for telemetry…</span>
  </header>
  <main>
    <h2>Lap comparison</h2>
    <section class="card">
      <div class="controls">
        <label>Compare
          <select id="compared-lap"></select></label>
        <label>Against
          <select id="reference"></select></label>
        <label>Other driver
          <select id="rival"></select></label>
        <label>Saved reference laps
          <select id="saved"></select></label>
        <button id="load-saved" type="button">Load</button>
        <button id="save" type="button" title="Saves the compared lap, or your best lap when comparing live">Save as reference</button>
      </div>
      <div class="delta-row">
        <span id="live-delta">--.---</span>
        <span id="compare-labels" class="muted"></span>
        <span id="compare-message" class="muted"></span>
      </div>
      <div class="table-wrap"><table id="sector-table"></table></div>
      <div id="compare-note" class="muted"></div>
    </section>
    <section class="chart"><canvas id="cmp-speed"></canvas></section>
    <section class="chart"><canvas id="cmp-delta"></canvas></section>

    <h2 id="rival-title">You vs another driver</h2>
    <section class="card">
      <div id="rival-summary" class="muted">Pick a driver above, or click one in the table below.</div>
      <div class="two-col">
        <div class="table-wrap"><table id="rival-best"></table></div>
        <div class="table-wrap"><table id="rival-laps"></table></div>
      </div>
    </section>
    <section class="chart"><canvas id="rival-speed"></canvas></section>
    <section class="chart"><canvas id="rival-delta"></canvas></section>
    <section class="card"><div class="table-wrap"><table id="drivers"></table></div></section>

    <h2>Setup assistant</h2>
    <section class="card">
      <div class="goals" id="setup-goals"></div>
      <div id="setup-goal-text" class="muted" style="margin-top:8px"></div>
      <div id="setup-stats" class="stat-row muted"></div>
      <div id="setup-message" class="muted"></div>
      <ul id="setup-found"></ul>
      <div class="table-wrap"><table id="setup-table"></table></div>
    </section>

    <h2>Tyres <span class="muted">(horizontal axis: race distance, km)</span></h2>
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
// ---------------------------------------------------------------------------
// Lap comparison and other drivers
// ---------------------------------------------------------------------------
const YOU = "#54a8ff", THEM = "#ffae57", GAIN = "#62d69b", LOSS = "#ff6d79";
let lastCompare = null;

function drawLines(canvas, opts) {
  // opts: title, unit, x (metres), series [{label, color, values, signed}], vlines, zero, decimals
  const rect = canvas.getBoundingClientRect();
  const scale = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.round(rect.width * scale));
  const height = Math.max(1, Math.round(rect.height * scale));
  if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  const w = rect.width, h = rect.height;
  const left = 58, right = 18, top = 31, bottom = 31;
  const plotW = w - left - right, plotH = h - top - bottom;
  ctx.clearRect(0, 0, w, h);
  ctx.textAlign = "left"; ctx.fillStyle = "#e8edf2"; ctx.font = "600 14px Segoe UI";
  ctx.fillText(opts.title, left, 19);
  const xs = opts.x || [];
  const values = opts.series.flatMap(s => s.values || []).filter(Number.isFinite);
  if (!xs.length || !values.length) {
    ctx.fillStyle = "#91a0ad"; ctx.font = "13px Segoe UI";
    ctx.fillText(opts.empty || "Waiting for a lap to compare…", left, top + 20);
    return;
  }
  let xMin = 0, xMax = xs[xs.length - 1] || 1;
  let yMin = Math.min(...values), yMax = Math.max(...values);
  if (opts.zero) { yMin = Math.min(yMin, 0); yMax = Math.max(yMax, 0); }
  if (yMax <= yMin) { yMin -= 1; yMax += 1; }
  const yPad = (yMax - yMin) * 0.08; yMin -= yPad; yMax += yPad;
  const x = v => left + (v - xMin) / (xMax - xMin) * plotW;
  const y = v => top + (yMax - v) / (yMax - yMin) * plotH;
  ctx.font = "11px Segoe UI"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const py = top + plotH * i / 4, label = yMax - (yMax - yMin) * i / 4;
    ctx.strokeStyle = "#303944"; ctx.beginPath(); ctx.moveTo(left, py); ctx.lineTo(w - right, py); ctx.stroke();
    ctx.fillStyle = "#9ba8b5"; ctx.textAlign = "right";
    ctx.fillText(label.toFixed(opts.decimals ?? 0), left - 8, py + 4);
  }
  ctx.textAlign = "center";
  for (let i = 0; i <= 4; i++) {
    ctx.fillText(((xMin + (xMax - xMin) * i / 4) / 1000).toFixed(2) + " km", left + plotW * i / 4, h - 9);
  }
  ctx.save(); ctx.beginPath(); ctx.rect(left, top, plotW, plotH); ctx.clip();
  for (const d of opts.vlines || []) {
    if (!Number.isFinite(d)) continue;
    ctx.strokeStyle = "#737d88"; ctx.setLineDash([2, 4]);
    ctx.beginPath(); ctx.moveTo(x(d), top); ctx.lineTo(x(d), top + plotH); ctx.stroke();
  }
  ctx.setLineDash([]);
  if (opts.zero) {
    ctx.strokeStyle = "#e1e6eb"; ctx.beginPath(); ctx.moveTo(left, y(0)); ctx.lineTo(w - right, y(0)); ctx.stroke();
  }
  for (const s of opts.series) {
    const vals = s.values || [];
    ctx.lineWidth = 1.7;
    let prev = null;
    for (let i = 0; i < vals.length && i < xs.length; i++) {
      const v = vals[i];
      if (!Number.isFinite(v)) { prev = null; continue; }
      if (prev) {
        ctx.strokeStyle = s.signed ? (v > 0 ? LOSS : GAIN) : s.color;
        ctx.beginPath(); ctx.moveTo(x(prev[0]), y(prev[1])); ctx.lineTo(x(xs[i]), y(v)); ctx.stroke();
      }
      prev = [xs[i], v];
    }
  }
  ctx.restore();
  ctx.textAlign = "left"; ctx.font = "11px Segoe UI";
  // legend in the top right corner, clear of the title
  const widths = opts.series.map(s => ctx.measureText(s.label).width + 40);
  let legendX = Math.max(left + ctx.measureText(opts.title).width * 1.3 + 24,
                         w - right - widths.reduce((a, b) => a + b, 0));
  for (const s of opts.series) {
    ctx.fillStyle = s.signed ? LOSS : s.color; ctx.fillRect(legendX, 12, 13, 2);
    ctx.fillStyle = "#c5cdd5"; ctx.fillText(s.label, legendX + 18, 16);
    legendX += ctx.measureText(s.label).width + 40;
  }
  ctx.fillStyle = "#9ba8b5"; ctx.fillText(opts.unit, 8, top - 12);
}

function fmtMs(ms) {
  if (!ms) return "--:--.---";
  const m = Math.floor(ms / 60000), s = Math.floor(ms % 60000 / 1000), r = Math.round(ms % 1000);
  return `${m}:${String(s).padStart(2, "0")}.${String(r).padStart(3, "0")}`;
}
function fmtDelta(ms) {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "";
  return (ms >= 0 ? "+" : "−") + (Math.abs(ms) / 1000).toFixed(3);
}
function deltaCell(ms) {
  const text = fmtDelta(ms);
  return text ? `<span class="${ms > 0 ? "slower" : "faster"}">${text}</span>` : "";
}
function esc(text) {
  return String(text ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
}
function fillSelect(id, options, value) {
  const select = document.getElementById(id);
  if (document.activeElement === select) return;  // don't rebuild under the user's cursor
  const html = options.map(o => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("");
  if (select.dataset.html !== html) { select.innerHTML = html; select.dataset.html = html; }
  select.value = value;
}

async function setGoal(goal) {
  try {
    const response = await fetch("/api/setup", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({goal})
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
  } catch (error) {
    document.getElementById("setup-message").textContent = `Could not change the goal: ${error.message}`;
  }
  refreshSetup();
}

function balanceText(value) {
  if (value === null || value === undefined) return "--";
  if (Math.abs(value) < 0.3) return "neutral";
  return `${value > 0 ? "understeer" : "oversteer"} ${Math.abs(value).toFixed(1)}°`;
}

function renderSetup(data) {
  const goals = document.getElementById("setup-goals");
  const goalsHtml = data.goals.map(g =>
    `<button type="button" data-goal="${esc(g.key)}" class="${g.key === data.goal ? "active" : ""}">${esc(g.name)}</button>`).join("");
  if (goals.dataset.html !== goalsHtml) { goals.innerHTML = goalsHtml; goals.dataset.html = goalsHtml; }
  document.getElementById("setup-goal-text").textContent = data.goal_description;
  document.getElementById("setup-message").textContent = data.message;
  const st = data.stats || {};
  const flat = st.full_throttle_share;
  document.getElementById("setup-stats").innerHTML = data.stats && Object.keys(st).length ?
    `<span>Lock-ups front/rear <b>${st.front_lockups}/${st.rear_lockups}</b></span>` +
    `<span>Wheelspin <b>${st.wheelspins}</b></span>` +
    `<span>Entry <b>${balanceText(st.entry_balance_deg)}</b></span>` +
    `<span>Mid <b>${balanceText(st.mid_balance_deg)}</b></span>` +
    `<span>Exit <b>${balanceText(st.exit_balance_deg)}</b></span>` +
    `<span>Flat out <b>${flat == null ? "--" : Math.round(flat * 100) + "%"}</b></span>` +
    `<span>Laps analysed <b>${data.laps_covered.toFixed(1)}</b></span>` : "";
  document.getElementById("setup-found").innerHTML =
    data.symptoms.map(s => `<li>${esc(s.description)}</li>`).join("");
  const table = document.getElementById("setup-table");
  if (!data.suggestions.length) { table.innerHTML = ""; return; }
  table.innerHTML = `<tr><th>Setting</th><th>Now</th><th>Try</th><th>Change</th><th>Why</th></tr>` +
    data.suggestions.map(s => `<tr><td>${esc(s.label)}</td><td>${esc(s.current_text)}</td>` +
      `<td>${s.at_limit ? "at limit" : esc(s.suggested_text)}</td><td>${esc(s.delta_text)}</td>` +
      `<td class="why">${esc(s.effect)}${s.effect ? ". " : ""}Because: ${esc(s.reasons.join("; "))}</td></tr>`).join("");
}

async function refreshSetup() {
  try {
    const response = await fetch("/api/setup", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    renderSetup(await response.json());
  } catch (error) {
    document.getElementById("setup-message").textContent = `Dashboard connection error: ${error.message}`;
  }
}

async function sendCompare(body) {
  try {
    const response = await fetch("/api/compare", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
  } catch (error) {
    document.getElementById("compare-message").textContent = `Could not change the comparison: ${error.message}`;
  }
  refreshCompare();
}

function renderCompare(data) {
  const cmp = data.comparison, rival = data.rival, opts = data.options;
  fillSelect("compared-lap", opts.compared_laps, opts.compared_value);
  fillSelect("reference", opts.references, opts.reference_value);
  fillSelect("rival", opts.drivers, opts.rival_value);
  fillSelect("saved", opts.saved, opts.saved.length ? opts.saved[0].value : "");
  document.getElementById("load-saved").disabled = !opts.saved.length;

  const live = document.getElementById("live-delta");
  if (Number.isFinite(cmp.live_delta_ms)) {
    live.textContent = fmtDelta(cmp.live_delta_ms);
    live.className = cmp.live_delta_ms > 0 ? "slower" : "faster";
  } else if (cmp.compared_lap_time_ms && cmp.reference_lap_time_ms && opts.compared_value !== "live") {
    const d = cmp.compared_lap_time_ms - cmp.reference_lap_time_ms;
    live.textContent = fmtDelta(d); live.className = d > 0 ? "slower" : "faster";
  } else { live.textContent = "--.---"; live.className = ""; }
  document.getElementById("compare-labels").textContent =
    `${cmp.compared_label} (${fmtMs(cmp.compared_lap_time_ms)}) vs ${cmp.reference_label} (${fmtMs(cmp.reference_lap_time_ms)})`;
  document.getElementById("compare-message").textContent = data.settings.message || "";
  document.getElementById("compare-note").textContent = cmp.note || "";

  let rows = `<tr><th></th>${cmp.sectors.map(s => `<th>${s.name}</th>`).join("")}<th>Lap</th></tr>`;
  rows += `<tr><td>${esc(cmp.compared_label)}</td>${cmp.sectors.map(s => `<td>${fmtMs(s.compared_ms)}</td>`).join("")}<td>${fmtMs(cmp.compared_lap_time_ms)}</td></tr>`;
  rows += `<tr><td>${esc(cmp.reference_label)}</td>${cmp.sectors.map(s => `<td>${fmtMs(s.reference_ms)}</td>`).join("")}<td>${fmtMs(cmp.reference_lap_time_ms)}</td></tr>`;
  const lapDiff = opts.compared_value !== "live" && cmp.compared_lap_time_ms && cmp.reference_lap_time_ms
    ? cmp.compared_lap_time_ms - cmp.reference_lap_time_ms : null;
  rows += `<tr><td>Difference</td>${cmp.sectors.map(s => `<td>${deltaCell(s.delta_ms)}</td>`).join("")}<td>${deltaCell(lapDiff)}</td></tr>`;
  document.getElementById("sector-table").innerHTML = rows;

  const sectorLines = cmp.sector_start_distances_m || [];
  drawLines(document.getElementById("cmp-speed"), {
    title: "Speed trace over the lap", unit: "km/h", x: cmp.distance_m, vlines: sectorLines,
    series: [{label: cmp.reference_label, color: THEM, values: cmp.reference_speed},
             {label: cmp.compared_label, color: YOU, values: cmp.compared_speed}]
  });
  drawLines(document.getElementById("cmp-delta"), {
    title: "Delta to the reference (above zero: slower)", unit: "s", x: cmp.distance_m,
    vlines: sectorLines, zero: true, decimals: 2,
    series: [{label: "delta (red slower, green faster)", signed: true,
              values: (cmp.delta_ms || []).map(v => v === null ? null : v / 1000)}]
  });

  // ---- you vs the picked driver ----
  document.getElementById("rival-title").textContent =
    rival.car_index === null ? "You vs another driver" : `You vs ${rival.name}${rival.team ? " (" + rival.team + ")" : ""}`;
  if (rival.car_index === null) {
    document.getElementById("rival-summary").textContent = "Pick a driver above, or click one in the table below.";
    document.getElementById("rival-best").innerHTML = "";
    document.getElementById("rival-laps").innerHTML = "";
  } else {
    let summary = `You P${rival.my_position ?? "–"} · ${rival.name} P${rival.position ?? "–"}`;
    if (rival.gap_ms) summary += ` · race gap ${(Math.abs(rival.gap_ms) / 1000).toFixed(3)} s (${rival.gap_ms > 0 ? "they are ahead" : "you are ahead"})`;
    document.getElementById("rival-summary").textContent = summary;
    const mb = rival.my_best, tb = rival.their_best;
    const ms = rival.my_best_sectors, ts = rival.their_best_sectors;
    let best = `<tr><th>Best</th><th>Lap</th><th>S1</th><th>S2</th><th>S3</th></tr>`;
    best += `<tr class="me"><td>You</td><td>${fmtMs(mb)}</td>${ms.map(v => `<td>${fmtMs(v)}</td>`).join("")}</tr>`;
    best += `<tr class="picked"><td>${esc(rival.name)}</td><td>${fmtMs(tb)}</td>${ts.map(v => `<td>${fmtMs(v)}</td>`).join("")}</tr>`;
    best += `<tr><td>Difference</td><td>${deltaCell(mb && tb ? mb - tb : null)}</td>${ms.map((v, i) => `<td>${deltaCell(v && ts[i] ? v - ts[i] : null)}</td>`).join("")}</tr>`;
    best += `<tr><td colspan="5" class="muted">Best lap, and the best of each sector from any valid lap</td></tr>`;
    document.getElementById("rival-best").innerHTML = best;
    let laps = `<tr><th>Lap</th><th>You</th><th>${esc(rival.name)}</th><th>Diff</th><th>S1</th><th>S2</th><th>S3</th></tr>`;
    for (const lap of rival.laps.slice().reverse()) {
      const a = lap.mine, b = lap.theirs;
      const lapText = l => l ? fmtMs(l.lap_time_ms) + (l.is_valid ? "" : "*") : fmtMs(null);
      const sec = i => a && b && a.sectors[i] && b.sectors[i] ? a.sectors[i] - b.sectors[i] : null;
      laps += `<tr><td>${lap.lap_number}</td><td>${lapText(a)}</td><td>${lapText(b)}</td>` +
        `<td>${deltaCell(a && b ? a.lap_time_ms - b.lap_time_ms : null)}</td>` +
        `<td>${deltaCell(sec(0))}</td><td>${deltaCell(sec(1))}</td><td>${deltaCell(sec(2))}</td></tr>`;
    }
    document.getElementById("rival-laps").innerHTML = laps + `<tr><td colspan="7" class="muted">* invalid lap · + means you were slower</td></tr>`;
  }
  const rivalEmpty = "Needs a full valid lap from both of you while the monitor is running";
  drawLines(document.getElementById("rival-speed"), {
    title: "Speed trace: your best lap vs theirs", unit: "km/h", x: rival.trace_distance_m,
    vlines: sectorLines, empty: rival.car_index === null ? "Pick a driver" : rivalEmpty,
    series: [{label: `${rival.name} best`, color: THEM, values: rival.their_best_speed},
             {label: "your best", color: YOU, values: rival.my_best_speed}]
  });
  drawLines(document.getElementById("rival-delta"), {
    title: "Your best vs theirs: delta over the lap (above zero: you are slower)", unit: "s",
    x: rival.trace_distance_m, vlines: sectorLines, zero: true, decimals: 2,
    empty: rival.car_index === null ? "Pick a driver" : rivalEmpty,
    series: [{label: "delta", signed: true, values: (rival.best_delta_ms || []).map(v => v === null ? null : v / 1000)}]
  });

  let drivers = `<tr><th>Pos</th><th>Driver</th><th>Team</th><th>Last</th><th>Best</th><th>Best S1</th><th>Best S2</th><th>Best S3</th><th>Laps</th></tr>`;
  for (const d of data.drivers) {
    const cls = d.is_player ? "me" : (d.car_index === rival.car_index ? "picked pick" : "pick");
    drivers += `<tr class="${cls}" data-car="${d.car_index}"><td>${d.position ?? ""}</td><td>${esc(d.name)}${d.is_player ? " (you)" : ""}</td>` +
      `<td>${esc(d.team)}</td><td>${fmtMs(d.last_lap_ms)}</td><td>${fmtMs(d.best_lap_ms)}</td>` +
      d.best_sectors.map(v => `<td>${fmtMs(v)}</td>`).join("") + `<td>${d.laps}</td></tr>`;
  }
  document.getElementById("drivers").innerHTML = data.drivers.length ? drivers
    : `<tr><td class="muted">Waiting for Lap Data…</td></tr>`;
}

async function refreshCompare() {
  try {
    const response = await fetch("/api/compare", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    lastCompare = await response.json();
    renderCompare(lastCompare);
  } catch (error) {
    document.getElementById("compare-message").textContent = `Dashboard connection error: ${error.message}`;
  }
}

document.getElementById("compared-lap").addEventListener("change", e =>
  sendCompare({action: "set_compared_lap", lap: e.target.value === "live" ? null : Number(e.target.value)}));
document.getElementById("reference").addEventListener("change", e => {
  const [kind, lap] = e.target.value.split(":");
  sendCompare({action: "set_reference", kind, lap: lap === undefined ? null : Number(lap)});
});
document.getElementById("rival").addEventListener("change", e =>
  sendCompare({action: "set_rival", car_index: e.target.value === "" ? null : Number(e.target.value)}));
document.getElementById("save").addEventListener("click", () => sendCompare({action: "save"}));
document.getElementById("load-saved").addEventListener("click", () =>
  sendCompare({action: "load", path: document.getElementById("saved").value}));
document.getElementById("drivers").addEventListener("click", e => {
  const row = e.target.closest("tr.pick");
  if (row) sendCompare({action: "set_rival", car_index: Number(row.dataset.car)});
});

document.getElementById("setup-goals").addEventListener("click", e => {
  const button = e.target.closest("button[data-goal]");
  if (button) setGoal(button.dataset.goal);
});

window.addEventListener("resize", () => { refresh(); if (lastCompare) renderCompare(lastCompare); });
refresh();
refreshCompare();
refreshSetup();
setInterval(refresh, 1000);
setInterval(refreshSetup, 1000);
setInterval(refreshCompare, 500);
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


# --------------------------------------------------------------------------
# Lap comparison API: GET /api/compare for the data, POST /api/compare to change it
# --------------------------------------------------------------------------
def _rounded(values, decimals: int = 1) -> List[Optional[float]]:
    return [None if v is None else round(float(v), decimals) for v in values]


def _lap_json(lap: Optional[LapRecord]) -> Optional[Dict[str, object]]:
    if lap is None:
        return None
    return {"lap_number": lap.lap_number, "lap_time_ms": lap.lap_time_ms,
            "sectors": list(lap.sector_times_ms), "is_valid": lap.is_valid}


def _compare_options(state: TelemetryState) -> Dict[str, object]:
    settings = state.comparison
    mine = comparison.player_laps(state)
    my_laps = mine.completed_laps() if mine else []
    rival = comparison.rival_laps(state)
    rival_name = comparison.driver_name(state, settings.rival_car_index)

    def lap_label(lap: LapRecord) -> str:
        flags = ("" if lap.is_valid else " invalid") + ("" if lap.trace else " (no trace)")
        return f"lap {lap.lap_number}  {format_ms(lap.lap_time_ms)}{flags}"

    compared = [{"value": "live", "label": "My live lap"}]
    compared += [{"value": str(lap.lap_number), "label": "My " + lap_label(lap)}
                 for lap in reversed(my_laps)]
    references = [{"value": comparison.REF_MY_BEST, "label": "My best lap"}]
    if settings.saved_reference is not None:
        references.append({"value": comparison.REF_SAVED,
                           "label": f"Saved: {settings.saved_reference.label}"})
    references += [{"value": f"{comparison.REF_MY_LAP}:{lap.lap_number}", "label": "My " + lap_label(lap)}
                   for lap in reversed(my_laps)]
    if rival is not None:
        references.append({"value": comparison.REF_RIVAL_BEST, "label": f"{rival_name}: best lap"})
        references += [{"value": f"{comparison.REF_RIVAL_LAP}:{lap.lap_number}",
                        "label": f"{rival_name}: {lap_label(lap)}"}
                       for lap in reversed(rival.completed_laps())]
    reference_value = settings.reference_kind
    if settings.reference_kind in (comparison.REF_MY_LAP, comparison.REF_RIVAL_LAP):
        reference_value = f"{settings.reference_kind}:{settings.reference_lap}"

    drivers = [{"value": "", "label": "(none)"}]
    for index in comparison.other_drivers(state):
        position = state.all_cars.cars[index].latest.car_position
        drivers.append({"value": str(index),
                        "label": f"P{position} {comparison.driver_name(state, index)}"})
    saved = [{"value": path, "label": os.path.basename(path)}
             for path in comparison.list_saved_references()]
    return {
        "compared_laps": compared,
        "compared_value": "live" if settings.compared_lap is None else str(settings.compared_lap),
        "references": references,
        "reference_value": reference_value,
        "drivers": drivers,
        "rival_value": "" if settings.rival_car_index is None else str(settings.rival_car_index),
        "saved": saved,
    }


def _compare_data(state: TelemetryState) -> Dict[str, object]:
    view = comparison.build_comparison(state)
    rival = comparison.build_rival_view(state)
    participants = state.latest_participants_packet
    me = comparison.player_index(state)
    drivers = []
    for index in state.all_cars.active_car_indices():
        car = state.all_cars.cars[index]
        best = car.best_lap()
        drivers.append({
            "car_index": index,
            "name": comparison.driver_name(state, index),
            "team": participants.cars[index].team_name if participants else "",
            "is_player": index == me,
            "position": car.latest.car_position,
            "last_lap_ms": car.latest.last_lap_time_ms,
            "best_lap_ms": best.lap_time_ms if best else None,
            "best_sectors": list(car.best_sectors_ms()),
            "laps": len(car.laps),
        })
    drivers.sort(key=lambda d: d["position"] or 99)
    return {
        "settings": state.comparison.to_dict(),
        "options": _compare_options(state),
        "comparison": {
            "compared_label": view.compared_label,
            "reference_label": view.reference_label,
            "compared_lap_time_ms": view.compared_lap_time_ms,
            "reference_lap_time_ms": view.reference_lap_time_ms,
            "live_delta_ms": view.live_delta_ms,
            "sectors": [{"name": s.name, "compared_ms": s.compared_ms,
                         "reference_ms": s.reference_ms, "delta_ms": s.delta_ms}
                        for s in view.sectors],
            "distance_m": _rounded(view.distance_m, 0),
            "compared_speed": _rounded(view.compared_speed),
            "reference_speed": _rounded(view.reference_speed),
            "delta_ms": _rounded(view.delta_ms, 0),
            "sector_start_distances_m": view.sector_start_distances_m,
            "note": view.note,
        },
        "rival": {
            "car_index": rival.car_index,
            "name": rival.name,
            "team": rival.team,
            "position": rival.position,
            "my_position": rival.my_position,
            "gap_ms": rival.gap_ms,
            "my_best": rival.my_best.lap_time_ms if rival.my_best else None,
            "their_best": rival.their_best.lap_time_ms if rival.their_best else None,
            "my_best_sectors": list(rival.my_best_sectors),
            "their_best_sectors": list(rival.their_best_sectors),
            "laps": [{"lap_number": p.lap_number, "mine": _lap_json(p.mine),
                      "theirs": _lap_json(p.theirs)} for p in rival.laps],
            "trace_distance_m": _rounded(rival.trace_distance_m, 0),
            "my_best_speed": _rounded(rival.my_best_speed),
            "their_best_speed": _rounded(rival.their_best_speed),
            "best_delta_ms": _rounded(rival.best_delta_ms, 0),
        },
        "drivers": drivers,
    }


# --------------------------------------------------------------------------
# Setup assistant API: GET /api/setup for the advice, POST /api/setup {"goal": ...}
# --------------------------------------------------------------------------
def _setup_data(state: TelemetryState) -> Dict[str, object]:
    advice = state.setup_advice()
    suggestions = []
    for s in advice.suggestions:
        p = s.parameter
        suggestions.append({
            "key": p.key, "label": p.label, "clicks": s.clicks, "at_limit": s.at_limit,
            "current": s.current, "suggested": s.suggested,
            "current_text": p.format(s.current) if s.current is not None else "--",
            "suggested_text": p.format(s.suggested) if s.suggested is not None else "--",
            "delta_text": f"{s.clicks * p.step:+.{p.decimals}f}{p.unit}",
            "effect": s.effect, "reasons": s.reasons,
        })
    stats = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in advice.stats.items()}
    return {
        "goal": advice.goal,
        "goal_description": GOAL_DESCRIPTIONS[advice.goal],
        "goals": [{"key": key, "name": name} for key, name in GOALS.items()],
        "ready": advice.ready,
        "message": advice.message,
        "laps_covered": round(advice.laps_covered, 2),
        "stats": stats,
        "symptoms": [{"key": s.key, "severity": round(s.severity, 2), "description": s.description}
                     for s in advice.symptoms],
        "suggestions": suggestions,
    }


def _apply_compare_action(state: TelemetryState, request: Dict[str, object]) -> None:
    """Change the comparison settings. Raises ValueError for a request that makes no sense."""
    action = request.get("action")
    if action == "set_rival":
        index = request.get("car_index")
        if index is not None and (not isinstance(index, int) or not 0 <= index < len(state.all_cars.cars)):
            raise ValueError("car_index out of range")
        comparison.set_rival(state, index)
    elif action == "set_reference":
        lap = request.get("lap")
        comparison.set_reference(state, str(request.get("kind")), int(lap) if lap is not None else None)
    elif action == "set_compared_lap":
        lap = request.get("lap")
        comparison.set_compared_lap(state, int(lap) if lap is not None else None)
    elif action == "save":
        comparison.save_compared_lap(state)
    elif action == "load":
        path = request.get("path")
        if path not in comparison.list_saved_references():  # only files the page offered
            raise ValueError("unknown reference file")
        comparison.use_saved_reference(state, path)
    else:
        raise ValueError(f"unknown action {action!r}")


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
            elif path == "/api/compare":
                with data_lock:
                    body = json.dumps(_compare_data(state)).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            elif path == "/api/setup":
                with data_lock:
                    body = json.dumps(_setup_data(state)).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            else:
                self.send_error(404, "Not found")
                return
            self._send(body, content_type)

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            if path not in ("/api/compare", "/api/setup"):
                self.send_error(404, "Not found")
                return
            # Requiring JSON means another website can't post here from your browser
            # (cross-site JSON posts need a CORS preflight, which this server never allows).
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self.send_error(415, "Expected application/json")
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                request = json.loads(self.rfile.read(min(length, 10_000)) or b"{}")
                with data_lock:
                    if path == "/api/setup":
                        state.setup_assistant.set_goal(str(request.get("goal")))
                        settings = {"goal": state.setup_assistant.goal}
                    else:
                        _apply_compare_action(state, request)
                        settings = state.comparison.to_dict()
            except (ValueError, TypeError, OSError) as error:
                self.send_error(400, str(error))
                return
            self._send(json.dumps(settings).encode("utf-8"), "application/json; charset=utf-8")

        def _send(self, body: bytes, content_type: str) -> None:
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
