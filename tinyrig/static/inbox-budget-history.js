const panel = document.querySelector("#budget");
const chart = document.querySelector("#budget-history");
const detail = document.querySelector("#budget-history-detail");
const ctx = chart.getContext("2d");
const time = new Intl.DateTimeFormat(undefined, {hour: "numeric", minute: "2-digit"});
const dateTime = new Intl.DateTimeFormat(undefined, {dateStyle: "short", timeStyle: "short"});
const number = new Intl.NumberFormat(undefined, {maximumFractionDigits: 3});
const plot = {left: 52, right: 528, top: 24, bottom: 220};
let points = [];
let selected = null;
let loading = false;

function x(index) {
  const fraction = points.length === 1 ? 1 : index / (points.length - 1);
  return plot.left + fraction * (plot.right - plot.left);
}

function y(value, maximum) {
  return plot.bottom - value / maximum * (plot.bottom - plot.top);
}

function line(field, maximum, color, splitAtReset = false) {
  ctx.beginPath();
  ctx.strokeStyle = ctx.fillStyle = color;
  ctx.lineWidth = 3;
  let previous;
  for (const [index, point] of points.entries()) {
    const value = point[field];
    if (value == null) {
      previous = undefined;
      continue;
    }
    if (!previous || (splitAtReset && point.resets_at !== previous.resets_at)) {
      ctx.moveTo(x(index), y(value, maximum));
      ctx.fillRect(x(index) - 2, y(value, maximum) - 2, 4, 4);
    } else {
      ctx.lineTo(x(index), y(value, maximum));
    }
    previous = point;
  }
  ctx.stroke();
}

let pacing;

export function plannedUsed(elapsed, speed, target) {
  const spendable = 100 - target;
  if (speed === 0) return 0;
  if (speed === 100) return spendable;
  const position = speed / 100;
  const weight = position / (1 - position) * Math.exp(6 * (position - .5));
  return spendable * elapsed * weight / (1 - elapsed + elapsed * weight);
}

export function previewPacing(speed, target) {
  pacing = {speed, target};
  if (points.length) draw();
}

function referenceLine(color, samples, dash, remainingAt) {
  const first = points[0].time;
  const last = points.at(-1).time;
  if (first === last) return;
  const windows = new Map();
  for (const point of points) {
    if (point.duration_minutes > 0 && !windows.has(point.resets_at)) {
      windows.set(point.resets_at, {duration: point.duration_minutes * 60, observed: point.time});
    }
  }
  ctx.save();
  ctx.globalAlpha = .45;
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.setLineDash(dash);
  ctx.beginPath();
  const segments = [...windows.entries()];
  for (const [index, [reset, {duration, observed}]] of segments.entries()) {
    const start = Math.max(first, reset - duration, index > 0 ? observed : first);
    const end = Math.min(reset, last, segments[index + 1]?.[1].observed ?? last);
    if (end <= start) continue;
    const plotX = (at) => plot.left + (at - first) / (last - first) * (plot.right - plot.left);
    for (let step = 0; step <= samples; step++) {
      const at = start + (end - start) * step / samples;
      const position = (at - (reset - duration)) / duration;
      const height = y(remainingAt(position), 100);
      if (step === 0) ctx.moveTo(plotX(at), height);
      else ctx.lineTo(plotX(at), height);
    }
  }
  ctx.stroke();
  ctx.restore();
}

function draw() {
  const colors = getComputedStyle(chart);
  const turns = colors.getPropertyValue("--pace");
  const allowance = colors.getPropertyValue("--reserve");
  const maximum = Math.max(.1, Math.ceil(Math.max(0, ...points.map((point) => point.turns_per_minute)) * 10) / 10);
  ctx.clearRect(0, 0, chart.width, chart.height);
  ctx.font = "22px system-ui, sans-serif";
  ctx.lineWidth = 1;
  ctx.strokeStyle = colors.getPropertyValue("--line");
  for (const level of [0, .5, 1]) {
    ctx.beginPath();
    ctx.moveTo(plot.left, y(level, 1));
    ctx.lineTo(plot.right, y(level, 1));
    ctx.stroke();
  }
  ctx.fillStyle = turns;
  ctx.textAlign = "right";
  ctx.fillText(number.format(maximum), plot.left - 10, plot.top + 6);
  ctx.fillText("0", plot.left - 10, plot.bottom + 5);
  ctx.fillStyle = allowance;
  ctx.textAlign = "left";
  ctx.fillText("100%", plot.right + 8, plot.top + 6);
  ctx.fillText("0%", plot.right + 8, plot.bottom + 5);
  if (!points.length) return;
  ctx.fillStyle = colors.getPropertyValue("--muted");
  if (points.length > 1) ctx.fillText(time.format(points[0].time * 1000), plot.left, 255);
  ctx.textAlign = "right";
  ctx.fillText(time.format(points.at(-1).time * 1000), plot.right, 255);
  referenceLine(allowance, 1, [6, 5], (elapsed) => 100 * (1 - elapsed));
  if (pacing) {
    referenceLine(colors.getPropertyValue("--pacing-guide"), 48, [],
      (elapsed) => 100 - plannedUsed(elapsed, pacing.speed, pacing.target));
  }
  line("turns_per_minute", maximum, turns);
  line("remaining_percent", 100, allowance, true);
  if (selected !== null) {
    ctx.strokeStyle = colors.getPropertyValue("--muted");
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x(selected), plot.top);
    ctx.lineTo(x(selected), plot.bottom);
    ctx.stroke();
  }
}

function showPoint(index = null) {
  selected = index;
  const point = points[index ?? points.length - 1];
  if (point) {
    detail.textContent = `${dateTime.format(point.time * 1000)} · ${number.format(point.turns_per_minute)} turns/min`;
  } else {
    detail.textContent = "History starts collecting when TinyRig runs.";
  }
  draw();
}

async function refresh() {
  if (!panel.open || document.hidden || loading) return;
  loading = true;
  try {
    const response = await fetch("budget/history");
    if (!response.ok) throw new Error();
    points = await response.json();
    showPoint();
  } catch {
    if (!points.length) detail.textContent = "History unavailable.";
  } finally {
    loading = false;
  }
}

chart.addEventListener("pointermove", (event) => {
  if (!points.length) return;
  const bounds = chart.getBoundingClientRect();
  const offset = (event.clientX - bounds.left) * chart.width / bounds.width;
  const position = Math.max(0, Math.min(1, (offset - plot.left) / (plot.right - plot.left)));
  showPoint(Math.round(position * (points.length - 1)));
});
chart.addEventListener("pointerleave", () => showPoint());
chart.addEventListener("keydown", (event) => {
  if (!points.length || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
  event.preventDefault();
  const next = (selected ?? points.length - 1) + (event.key === "ArrowLeft" ? -1 : 1);
  showPoint(Math.max(0, Math.min(points.length - 1, next)));
});
panel.addEventListener("toggle", refresh);
new MutationObserver(draw).observe(document.documentElement, {attributeFilter: ["data-theme"]});
setInterval(refresh, 60_000);
