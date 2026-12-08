import {refreshBudget} from "./inbox-dials.js";

const historyPane = document.querySelector("#history");
const activityDots = document.querySelector("#activity-dots");
const activityList = document.querySelector("#activity-list");
const activityPanel = document.querySelector("#activity");
const budgetPanel = document.querySelector("#budget");
const form = document.querySelector("#compose");
const message = document.querySelector("#message");
const authorize = document.querySelector("#authorize");
const refreshButton = document.querySelector("#refresh");
const sendButton = form.querySelector("button");
const status = document.querySelector("#status");
const localTime = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "short"});
let pendingRefresh;
let activityRequest = 0;
let lastMessageId = historyPane.lastElementChild?.dataset.messageId ?? "0";
let loadingSnapshot = false;

for (const [panel, other] of [[activityPanel, budgetPanel], [budgetPanel, activityPanel]]) {
  panel.querySelector("summary").addEventListener("click", () => {
    if (!panel.open) {
      other.open = false;
    }
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && panel.open) {
      panel.open = false;
      panel.querySelector("summary").focus();
    }
  });
}

function localizeTimes(container) {
  for (const time of container.querySelectorAll("time")) {
    time.textContent = localTime.format(new Date(time.dateTime));
  }
}

function scrollToLatest() {
  historyPane.scrollTop = historyPane.scrollHeight;
}

async function loadNewMessages() {
  const response = await fetch(`messages?after=${lastMessageId}`);
  if (!response.ok) {
    throw new Error("Could not refresh messages.");
  }
  const markup = await response.text();
  if (!markup) {
    return;
  }
  const atBottom = historyPane.scrollHeight - historyPane.scrollTop - historyPane.clientHeight <= 16;
  const incoming = document.createElement("template");
  incoming.innerHTML = markup;
  localizeTimes(incoming.content);
  lastMessageId = incoming.content.lastElementChild.dataset.messageId;
  historyPane.querySelector(".empty")?.remove();
  historyPane.append(incoming.content);
  if (atBottom) {
    scrollToLatest();
  }
}

async function loadActivity() {
  const version = ++activityRequest;
  let activity;
  try {
    const response = await fetch("activity");
    if (!response.ok) {
      throw new Error("Could not load seat activity.");
    }
    activity = await response.json();
  } catch {
    activity = {dots: "", details: "<li>Seat activity unavailable.</li>"};
  }
  if (version !== activityRequest) return;
  if (activity.dots !== activityDots.innerHTML) {
    activityDots.innerHTML = activity.dots;
  }
  if (activity.details !== activityList.innerHTML) {
    activityList.innerHTML = activity.details;
  }
}

async function showSnapshot(event) {
  event.preventDefault();
  if (loadingSnapshot) return;
  const link = event.currentTarget;
  loadingSnapshot = true;
  status.textContent = "";
  try {
    const response = await fetch(link.href);
    if (!response.ok) {
      throw new Error("Could not load this overview.");
    }
    const incoming = document.createElement("template");
    incoming.innerHTML = await response.text();
    const snapshot = incoming.content.firstElementChild;
    localizeTimes(snapshot);
    historyPane.querySelector("." + link.dataset.snapshot)?.remove();
    historyPane.querySelector(".empty")?.remove();
    historyPane.append(snapshot);
    activityPanel.open = false;
    snapshot.focus({preventScroll: true});
    snapshot.scrollIntoView({block: "start"});
  } catch {
    status.textContent = "Could not load this overview.";
  } finally {
    loadingSnapshot = false;
  }
}

for (const link of activityPanel.querySelectorAll("[data-snapshot]")) {
  link.addEventListener("click", showSnapshot);
}

function refresh() {
  pendingRefresh ??= Promise.allSettled([loadNewMessages(), loadActivity(), refreshBudget()]).then(([messages]) => {
    if (messages.status === "rejected") {
      throw messages.reason;
    }
  }).finally(() => {
    pendingRefresh = undefined;
  });
  return pendingRefresh;
}

function refreshVisibleInbox() {
  if (!document.hidden) {
    refresh().catch(() => {
      // The next poll can recover. Manual refresh reports failures to the operator.
    });
  }
}

function setBusy(busy) {
  refreshButton.disabled = busy;
  sendButton.disabled = busy;
}

refreshButton.addEventListener("click", async () => {
  setBusy(true);
  status.textContent = "";
  try {
    await refresh();
  } catch {
    status.textContent = "Could not refresh messages.";
  } finally {
    setBusy(false);
  }
});

message.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.isComposing) {
    return;
  }
  event.preventDefault();
  if (!event.repeat && !sendButton.disabled) {
    form.requestSubmit(sendButton);
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (sendButton.disabled) {
    return;
  }
  if (!message.value.trim()) {
    status.textContent = "Write a message to send.";
    message.focus();
    return;
  }
  setBusy(true);
  message.readOnly = true;
  authorize.disabled = true;
  status.textContent = "";
  let sent = false;
  try {
    const response = await fetch("messages", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({body: message.value, authorize: authorize.checked}),
    });
    if (!response.ok) {
      throw new Error(response.status === 400 ? await response.text() : "Could not send your message.");
    }
    sent = true;
    form.reset();
    // An earlier poll may have fetched before this message was recorded.
    await pendingRefresh?.catch(() => {});
    await refresh();
    scrollToLatest();
    status.textContent = "Message sent.";
  } catch (error) {
    status.textContent = sent ? "Message sent. Refresh to see the latest messages." : error.message;
  } finally {
    message.readOnly = false;
    authorize.disabled = false;
    setBusy(false);
  }
});

localizeTimes(historyPane);
scrollToLatest();
refreshVisibleInbox();
document.addEventListener("visibilitychange", refreshVisibleInbox);
document.addEventListener("tinyrig:budget-saved", loadActivity);
setInterval(refreshVisibleInbox, 2000);
