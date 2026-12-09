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
const speech = window.speechSynthesis;
let pendingRefresh;
let activityRequest = 0;
let lastMessageId = historyPane.lastElementChild?.dataset.messageId ?? "0";
let loadingSnapshot = false;
let reading;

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

function stopReading() {
  if (!reading) return;
  reading.button.textContent = "Read aloud";
  reading = undefined;
  speech.cancel();
}

function readAloud(button, body) {
  const alreadyReading = reading?.button === button;
  stopReading();
  if (alreadyReading) return;
  const text = body.innerText.replace(/\s+/gu, " ").trim();
  // Keep long messages in short utterances, breaking at word boundaries where possible.
  const chunks = text.match(/\S.{0,239}(?=\s|$)|\S.{0,239}/gu);
  if (!chunks) return;
  abortDictation?.();
  status.textContent = "";
  const utterances = chunks.map((chunk) => new SpeechSynthesisUtterance(chunk));
  const playback = {button, utterances};
  reading = playback;
  button.textContent = "Stop";
  utterances.at(-1).onend = () => {
    if (reading !== playback) return;
    reading = undefined;
    button.textContent = "Read aloud";
  };
  for (const utterance of utterances) {
    utterance.onerror = () => {
      if (reading !== playback) return;
      stopReading();
      status.textContent = "Could not read this message aloud.";
    };
    speech.speak(utterance);
  }
}

function prepareMessages(container) {
  for (const time of container.querySelectorAll("time")) {
    time.textContent = localTime.format(new Date(time.dateTime));
  }
  if (!speech || !window.SpeechSynthesisUtterance) return;
  for (const article of container.querySelectorAll(".message")) {
    const body = article.querySelector(":scope > .markdown");
    const sender = article.querySelector(":scope > header > strong");
    if (!body?.textContent.trim() || !sender) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "read-aloud";
    button.textContent = "Read aloud";
    button.addEventListener("click", () => readAloud(button, body));
    sender.after(button);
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
  prepareMessages(incoming.content);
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
    prepareMessages(incoming.content);
    const snapshot = incoming.content.firstElementChild;
    const previous = historyPane.querySelector("." + link.dataset.snapshot);
    if (reading && previous?.contains(reading.button)) stopReading();
    previous?.remove();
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

function setupDictation() {
  const Recognition = window.SpeechRecognition ?? window.webkitSpeechRecognition;
  if (!window.isSecureContext || !Recognition) return;

  const recognition = new Recognition();
  recognition.continuous = true;
  recognition.lang = navigator.language;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "dictate";
  sendButton.before(button);
  let listening = false;
  let discard = false;

  function showState(active) {
    listening = active;
    button.disabled = false;
    button.textContent = active ? "■" : "🎙︎";
    button.title = active ? "Stop dictation" : "Dictate message";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-pressed", String(active));
  }

  showState(false);
  button.addEventListener("click", () => {
    if (message.readOnly) return;
    if (listening) {
      button.disabled = true;
      recognition.stop();
      return;
    }
    stopReading();
    discard = false;
    status.textContent = "Listening…";
    try {
      recognition.start();
      showState(true);
    } catch {
      status.textContent = "Could not start dictation.";
    }
  });

  recognition.onresult = (event) => {
    if (discard || message.readOnly) return;
    const text = Array.from(event.results).slice(event.resultIndex)
      .filter((result) => result.isFinal).map((result) => result[0].transcript.trim()).filter(Boolean).join(" ");
    if (text) {
      const needsSpace = message.value && !/\s$/u.test(message.value);
      message.value += (needsSpace ? " " : "") + text;
    }
  };
  recognition.onerror = ({error}) => {
    showState(false);
    if (discard) return;
    status.textContent = error === "not-allowed" || error === "service-not-allowed"
      ? "Microphone access was denied."
      : error === "no-speech" ? "No speech heard." : "Dictation is unavailable.";
  };
  recognition.onend = () => {
    showState(false);
    if (status.textContent === "Listening…") status.textContent = "";
  };

  return () => {
    if (!listening || discard) return;
    discard = true;
    button.disabled = true;
    recognition.abort();
  };
}

const abortDictation = setupDictation();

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
  abortDictation?.();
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

prepareMessages(historyPane);
scrollToLatest();
refreshVisibleInbox();
document.addEventListener("visibilitychange", refreshVisibleInbox);
document.addEventListener("tinyrig:budget-saved", loadActivity);
setInterval(refreshVisibleInbox, 2000);
