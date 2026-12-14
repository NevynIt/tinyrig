import {plannedUsed, previewPacing} from "./inbox-budget-history.js";

const panel = document.querySelector("#budget");
const get = (id) => panel.querySelector("#" + id);
const face = panel.querySelector(".dial-face");
const speed = get("dial-speed");
const linear = get("dial-linear");
const target = get("dial-target");
const startAngle = 140;
const sweep = 260;
const endAngle = startAngle + sweep;
const center = {x: 135, y: 120};
const number = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1});
const resetTime = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "short"});
let snapshot;
let dragged;
let dragBounds;
let dragStart;
let saveTimer;
const pending = new Set();
let saving = false;
let readVersion = 0;
let error = "";

function point(angle, radius) {
  const radians = angle * Math.PI / 180;
  return {x: center.x + radius * Math.cos(radians), y: center.y + radius * Math.sin(radians)};
}

function arc(start, end, radius) {
  if (start === end) return "";
  const a = point(start, radius);
  const b = point(end, radius);
  return `M ${a.x} ${a.y} A ${radius} ${radius} 0 ${end - start > 180 ? 1 : 0} 1 ${b.x} ${b.y}`;
}

function mark(id, angle, radius) {
  const position = point(angle, radius);
  get(id).setAttribute("cx", position.x);
  get(id).setAttribute("cy", position.y);
}

function percent(value) {
  return value == null ? "–" : number.format(value) + "%";
}

for (let index = 0; index <= 20; index++) {
  const angle = startAngle + sweep * index / 20;
  const tick = document.createElementNS("http://www.w3.org/2000/svg", "path");
  tick.setAttribute("class", "dial-tick");
  tick.setAttribute("d", arc(angle - 3.9, angle + 3.9, 101));
  tick.setAttribute("stroke-opacity", .26 + .74 * index / 20);
  get("dial-ticks").append(tick);
}
get("usage-track").setAttribute("d", arc(startAngle, endAngle, 78));
get("keep-track").setAttribute("d", arc(startAngle, endAngle, 59));

function previewPlan() {
  const elapsed = snapshot?.pacing_elapsed_fraction;
  if (elapsed == null) return null;
  return plannedUsed(elapsed, Number(speed.value), Number(target.value));
}

function renderPlan(plan) {
  const visiblePlan = plan == null ? null : Math.round(plan * 10) / 10;
  get("budget-plan").textContent = percent(visiblePlan);
  const angle = startAngle + sweep * (visiblePlan ?? 0) / 100;
  const from = point(angle, 71);
  const to = point(angle, 86);
  const marker = get("plan-marker");
  marker.classList.toggle("hidden-marker", plan == null);
  marker.setAttribute("x1", from.x);
  marker.setAttribute("y1", from.y);
  marker.setAttribute("x2", to.x);
  marker.setAttribute("y2", to.y);
}

function renderControls(preview = false) {
  const keepAngle = endAngle - sweep * Number(target.value) / 100;
  mark("speed-handle", startAngle + sweep * Number(speed.value) / 100, 101);
  mark("keep-handle", keepAngle, 59);
  get("keep-arc").setAttribute("d", arc(keepAngle, endAngle, 59));
  get("budget-target").textContent = percent(Number(target.value));
  speed.setAttribute("aria-valuetext", speed.value === "0" ? "Stop" : speed.value === "100" ? "Use now" : percent(Number(speed.value)));
  target.setAttribute("aria-valuetext", percent(Number(target.value)) + " left at reset");
  linear.setAttribute("aria-pressed", Number(speed.value) === 50);
  renderPlan(preview ? previewPlan() : snapshot?.ideal_used_percent);
  if (snapshot) previewPacing(Number(speed.value), Number(target.value));
}

function renderBudget() {
  speed.disabled = target.disabled = !snapshot;
  linear.disabled = !snapshot || saving;
  const reset = get("budget-reset");
  if (Number.isFinite(snapshot?.resets_at)) {
    const date = new Date(snapshot.resets_at * 1000);
    reset.dateTime = date.toISOString();
    reset.textContent = resetTime.format(date);
  } else {
    reset.removeAttribute("datetime");
    reset.textContent = "–";
  }
  if (snapshot) {
    const remaining = snapshot.remaining_percent;
    const used = snapshot.used_percent;
    get("allowance").setAttribute("aria-label", remaining == null ? "Allowance unavailable" : `Allowance, ${percent(remaining)} left`);
    get("allowance-arc").setAttribute("stroke-dasharray", `${remaining ?? 0} 100`);
    get("remaining").textContent = percent(remaining);
    get("budget-used").textContent = percent(used);
    get("used-arc").setAttribute("d", arc(startAngle, startAngle + sweep * (used ?? 0) / 100, 78));
    if (!saving && dragged !== speed && !pending.has(speed)) speed.value = snapshot.speed_position;
    if (!saving && dragged !== target && !pending.has(target)) target.value = snapshot.target_remaining_percent;
  }
  const reason = snapshot?.reason;
  const state = {
    "stopped by operator": "Stopped",
    "ahead of pacing or at reserve": "0% ready",
    "reset target reached": "Held for reset",
    "provider account limit": "Account limit",
    "near a shorter account limit": "Short-window limit",
    "paused by operator": "Paused",
  }[reason];
  get("dial-state").textContent = error || (saving ? "Saving…" : dragged ? "Preview" : pending.size ? "Preview · saves after 10s" :
    state || (snapshot?.available_now_percent > 0 ? percent(snapshot.available_now_percent) + " ready" :
      snapshot?.remaining_percent == null ? "Allowance unavailable" : ""));
  get("dial-state").title = error || reason || "";
  renderControls(Boolean(dragged || pending.size || saving));
}

export async function refreshBudget() {
  const version = readVersion;
  try {
    const response = await fetch("budget");
    if (!response.ok) throw new Error();
    const budget = await response.json();
    if (version === readVersion && !saving) {
      snapshot = budget;
      renderBudget();
    }
  } catch {
    if (!snapshot) renderBudget();
  }
}

function scheduleSave() {
  error = "";
  clearTimeout(saveTimer);
  if (pending.size) saveTimer = setTimeout(save, 10_000);
  renderBudget();
}

async function save() {
  if (saving || dragged || !snapshot || !pending.size) return;
  const changes = {};
  if (pending.has(speed)) changes.speed = Number(speed.value);
  if (pending.has(target)) changes.target = Number(target.value);
  pending.clear();
  saving = true;
  readVersion++;
  error = "";
  renderBudget();
  try {
    const response = await fetch("budget", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(changes),
    });
    if (!response.ok) throw new Error(await response.text());
    snapshot = await response.json();
    document.dispatchEvent(new Event("tinyrig:budget-saved"));
  } catch (failure) {
    error = failure.message || "Budget update failed";
  } finally {
    saving = false;
    readVersion++;
    renderBudget();
  }
}

function coordinates(event, box) {
  const x = (event.clientX - box.left) * 270 / box.width - center.x;
  const y = (event.clientY - box.top) * 211 / box.height - center.y;
  let angle = (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
  if (angle < 90) angle += 360;
  const position = Math.max(0, Math.min(1, (angle - startAngle) / sweep));
  return {position, radius: Math.hypot(x, y)};
}

function turn(position) {
  dragged.value = Math.round((dragged === target ? 1 - position : position) * 100);
  renderControls(true);
}

for (const input of [speed, target]) {
  input.addEventListener("keydown", (event) => {
    if (saving && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"].includes(event.key)) {
      event.preventDefault();
    }
  });
  input.addEventListener("input", () => {
    pending.add(input);
    scheduleSave();
  });
}
linear.addEventListener("click", () => {
  speed.value = "50";
  pending.add(speed);
  scheduleSave();
});
face.addEventListener("pointerdown", (event) => {
  if (event.target === linear || !snapshot || saving || event.button !== 0 || !event.isPrimary) return;
  const bounds = get("dial-graphic").getBoundingClientRect();
  const {position, radius} = coordinates(event, bounds);
  if (radius < 39 || radius > 127) return;
  event.preventDefault();
  dragBounds = bounds;
  dragged = radius < 82 ? target : speed;
  dragStart = dragged.value;
  clearTimeout(saveTimer);
  dragged.focus({preventScroll: true});
  face.setPointerCapture(event.pointerId);
  get("dial-state").textContent = "Preview";
  turn(position);
});
face.addEventListener("pointermove", (event) => {
  if (dragged && face.hasPointerCapture(event.pointerId)) turn(coordinates(event, dragBounds).position);
});
face.addEventListener("pointerup", (event) => {
  if (dragged && face.hasPointerCapture(event.pointerId)) {
    turn(coordinates(event, dragBounds).position);
    pending.add(dragged);
    dragged = undefined;
    scheduleSave();
  }
});
face.addEventListener("lostpointercapture", () => {
  if (dragged) {
    dragged.value = dragStart;
    dragged = undefined;
    scheduleSave();
  }
});
renderBudget();
