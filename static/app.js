"use strict";

const el = (id) => document.getElementById(id);
const decimal = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 3, minimumFractionDigits: 1 });
const integer = new Intl.NumberFormat("en-GB");
const timeFormat = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const dateFormat = new Intl.DateTimeFormat("en-GB", {
  year: "numeric", month: "short", day: "2-digit",
});
const clock = (seconds) => timeFormat.format(new Date(seconds * 1000));
const modes = Array.from(document.querySelectorAll('input[name="mode"]'));
let current = null;
let online = false;
let busy = false;
let refreshTask = null;
let lastAlarmKey = null;
let noticeTimer;

function formatTemp(value, threshold) {
  const formatted = decimal.format(value);
  if (Number(formatted) === threshold && value !== threshold) {
    return (value > threshold ? "> " : "< ") + formatted;
  }
  return formatted;
}

function enableControls() {
  const disable = busy || !online;
  el("mode-picker").disabled = disable;
  el("run-toggle").disabled = disable;
  el("send-reading").disabled = disable;
  el("manual-temp").disabled = disable;
}

function setConnection(connected) {
  online = connected;
  el("connection").dataset.status = connected ? "online" : "offline";
  el("connection").lastElementChild.textContent = connected ? "Receiver online" : "Receiver offline";
  el("network-error").hidden = connected;
  if (!connected) {
    el("network-error").textContent = current
      ? "Connection lost. The last readings remain visible while the dashboard reconnects."
      : "Cannot reach the receiver. Check that the server is running. The dashboard will retry.";
  }
  enableControls();
}

function toast(message) {
  window.clearTimeout(noticeTimer);
  const status = el("action-status");
  status.textContent = message;
  status.hidden = false;
  noticeTimer = window.setTimeout(() => { status.hidden = true; }, 4500);
}

function showAlarms(state) {
  const rows = state.alarms.slice(-10).reverse();
  const received = new Set(state.samples.map((sample) => sample.seq));
  const discarded = new Set(state.discarded_seqs || []);
  function udpStatus(event) {
    if (event.session !== state.session) return "Earlier session";
    if (discarded.has(event.seq)) return "Discarded by experiment";
    if (received.has(event.seq)) return "Received";
    return "Unconfirmed";
  }
  const statuses = rows.map(udpStatus);
  const key = JSON.stringify([rows, statuses]);
  if (key === lastAlarmKey) return;
  lastAlarmKey = key;
  const body = el("alarm-rows");
  body.replaceChildren();
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = 6;
    cell.className = "empty-row";
    cell.textContent = "No alarms recorded. Select Temperature excursion or send a reading above the threshold.";
    return;
  }
  for (const [index, event] of rows.entries()) {
    const row = body.insertRow();
    row.insertCell().textContent = dateFormat.format(new Date(event.at * 1000)) + " " + clock(event.at);
    row.insertCell().textContent = "#" + integer.format(event.seq);
    const temperature = row.insertCell();
    temperature.className = "hot-temp";
    temperature.textContent = formatTemp(event.temp, state.threshold) + " °C";
    temperature.title = String(event.temp) + " °C";
    const comparison = row.insertCell();
    comparison.className = "udp-evidence";
    comparison.textContent = statuses[index];
    if (statuses[index] === "Discarded by experiment") comparison.classList.add("discarded");
    if (statuses[index] === "Received") comparison.classList.add("received");
    row.insertCell().textContent = event.source === "manual" ? "Manual" : "Automatic";
    const id = row.insertCell();
    id.className = "event-id";
    id.textContent = event.event_id;
  }
}

function recentSamples(state) {
  const last = state.samples.at(-1);
  return last ? state.samples.filter((point) => point.at >= last.at - 60 && point.at <= last.at) : [];
}

function renderState(state) {
  current = state;
  setConnection(true);
  el("threshold-summary").textContent = "above " + state.threshold + " °C";
  el("sync-time").textContent = clock(state.now);
  el("udp-port").textContent = "UDP port " + state.ports.udp;
  el("tcp-port").textContent = "TCP port " + state.ports.tcp;
  el("run-state").textContent = state.running ? "Sampling" : "Paused";
  el("run-state").dataset.running = String(state.running);
  const toggle = el("run-toggle");
  toggle.dataset.running = String(state.running);
  toggle.lastElementChild.textContent = state.running ? "Pause sampling" : "Start sampling";
  modes.forEach((radio) => { radio.checked = radio.value === state.mode; });
  el("sent-count").textContent = integer.format(state.counts.sent);
  el("received-count").textContent = integer.format(state.counts.received);
  el("discarded-count").textContent = integer.format(state.counts.discarded);
  el("alarm-total").textContent = "Stored alarms " + integer.format(state.counts.alarms) + " · Showing " + Math.min(state.counts.alarms, 10);
  el("ack-summary").textContent = state.last_ack
    ? "Latest storage ACK " + clock(state.last_ack.at)
    : "Awaiting a storage ACK this session";
  el("ack-summary").title = state.last_ack ? state.last_ack.event_id : "";
  const pending = state.pending ? "Awaiting storage confirmation for " + integer.format(state.pending) + (state.pending === 1 ? " alarm." : " alarms.") : "";
  const delayed = [state.last_error, pending].filter(Boolean).join(" ");
  el("transport-status").hidden = !delayed;
  if (el("transport-status").textContent !== delayed) el("transport-status").textContent = delayed;
  const recent = recentSamples(state);
  const latest = recent.at(-1);
  el("current-temp").textContent = latest ? formatTemp(latest.temp, state.threshold) : "—";
  el("current-temp").title = latest ? String(latest.temp) + " °C" : "";
  el("peak-temp").textContent = latest ? formatTemp(Math.max(...recent.map((p) => p.temp)), state.threshold) + " °C" : "—";
  el("chart-range").textContent = latest
    ? "Last 60 s · Latest #" + integer.format(latest.seq)
    : "60 seconds ending at the latest reading";
  const thermal = el("thermal-state");
  const hot = latest && latest.temp > state.threshold;
  thermal.dataset.kind = latest ? (hot ? "warm" : "normal") : "";
  thermal.textContent = latest ? (hot ? "High" : "Within limit") : "Awaiting data";
  el("chart-empty").hidden = !!latest;
  drawChart();
  showAlarms(state);
}

function drawChart() {
  const canvas = el("chart");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 3);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.scale(ratio, ratio);
  const points = current ? recentSamples(current) : [];
  const threshold = current?.threshold ?? 8;
  const values = points.map((p) => p.temp);
  const min = Math.min(2, threshold, ...values);
  const max = Math.max(10, threshold, ...values);
  const step = [2, 5, 10, 20, 50].find((s) => (max - min) / s <= 5) || 50;
  const low = Math.floor(min / step) * step;
  const high = Math.ceil(max / step) * step;
  const left = 29;
  const right = width - 9;
  const top = 10;
  const bottom = height - 23;
  const end = points.at(-1)?.at ?? current?.now ?? Date.now() / 1000;
  const x = (at) => left + (at - end + 60) / 60 * (right - left);
  const y = (temp) => bottom - (temp - low) / (high - low) * (bottom - top);

  ctx.font = '11px Consolas, monospace';
  ctx.fillStyle = "#526970";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.lineWidth = 1;
  ctx.strokeStyle = "#dee8e6";
  for (let t = low; t <= high; t += step) {
    const level = Math.round(y(t)) + .5;
    ctx.fillText(String(t) + "°", left - 6, level);
    ctx.beginPath();
    ctx.moveTo(left, level);
    ctx.lineTo(right, level);
    ctx.stroke();
  }
  ctx.textBaseline = "bottom";
  const ticks = width < 350 ? [60, 30, 0] : [60, 45, 30, 15, 0];
  for (const lag of ticks) {
    ctx.textAlign = lag === 60 ? "left" : lag === 0 ? "right" : "center";
    ctx.fillText(clock(end - lag).slice(-5), x(end - lag), height);
  }

  ctx.strokeStyle = "#bd6a37";
  ctx.setLineDash([5, 5]);
  ctx.beginPath();
  ctx.moveTo(left, y(threshold));
  ctx.lineTo(right, y(threshold));
  ctx.stroke();
  ctx.setLineDash([]);

  // Never connect samples over a missing sequence or a long pause.
  const runs = [];
  for (const point of points) {
    const previous = runs.at(-1)?.at(-1);
    if (!previous || previous.seq + 1 !== point.seq || point.at - previous.at > 4) {
      runs.push([]);
    }
    runs.at(-1).push(point);
  }
  const fill = ctx.createLinearGradient(0, top, 0, bottom);
  fill.addColorStop(0, "rgba(21, 150, 129, .20)");
  fill.addColorStop(1, "rgba(21, 150, 129, .015)");
  for (const run of runs) {
    ctx.beginPath();
    for (let i = 0; i < run.length; i++) {
      const point = run[i];
      if (i === 0) ctx.moveTo(x(point.at), y(point.temp));
      else ctx.lineTo(x(point.at), y(point.temp));
    }
    ctx.strokeStyle = "#087e72";
    ctx.lineWidth = 2.5;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.stroke();
    ctx.lineTo(x(run.at(-1).at), bottom);
    ctx.lineTo(x(run[0].at), bottom);
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();
    if (run.length === 1) {
      ctx.beginPath();
      ctx.arc(x(run[0].at), y(run[0].temp), 2.4, 0, Math.PI * 2);
      ctx.fillStyle = "#087e72";
      ctx.fill();
    }
  }
  const last = points.at(-1);
  if (last) {
    ctx.beginPath();
    ctx.arc(x(last.at), y(last.temp), 4, 0, Math.PI * 2);
    ctx.fillStyle = "#087e72";
    ctx.fill();
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }
}

async function fetchLocal(path, options = {}) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 6500);
  try {
    const response = await fetch(path, { ...options, signal: controller.signal, cache: "no-store" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return await response.json();
  } finally {
    window.clearTimeout(timer);
  }
}

function refresh() {
  if (refreshTask) return refreshTask;
  refreshTask = fetchLocal("/api/state")
    .then(renderState)
    .catch(() => setConnection(false))
    .finally(() => { refreshTask = null; });
  return refreshTask;
}

async function command(path, body, onSuccess) {
  if (busy || !online) return;
  busy = true;
  enableControls();
  try {
    await fetchLocal(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (onSuccess) onSuccess();
  } catch {
    toast("The request did not complete. Check the current readings and try again.");
  } finally {
    // Wait for any poll that started before the mutation, then fetch its result.
    if (refreshTask) await refreshTask;
    await refresh();
    busy = false;
    enableControls();
  }
}

modes.forEach((radio) => radio.addEventListener("change", () => {
  if (radio.checked) command("/api/control", { action: "mode", mode: radio.value });
}));
el("run-toggle").addEventListener("click", () => {
  if (current) command("/api/control", { action: current.running ? "stop" : "start" });
});
el("manual-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = el("manual-temp");
  const value = input.valueAsNumber;
  if (!Number.isFinite(value) || value < -30 || value > 50) {
    input.reportValidity();
    return;
  }
  command("/api/reading", { temp: value }, () => {
    el("manual-status").textContent = "Sent a reading of " + formatTemp(value, current.threshold) + " °C.";
  });
});

new ResizeObserver(drawChart).observe(el("chart").parentElement);
refresh();
window.setInterval(refresh, 1000);
