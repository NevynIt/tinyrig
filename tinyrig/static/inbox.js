const historyPane = document.querySelector("#history");
const form = document.querySelector("#compose");
const message = document.querySelector("#message");
const authorize = document.querySelector("#authorize");
const refreshButton = document.querySelector("#refresh");
const sendButton = form.querySelector("button");
const status = document.querySelector("#status");
const localTime = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "short"});

function showLatest() {
  for (const time of historyPane.querySelectorAll("time")) {
    time.textContent = localTime.format(new Date(time.dateTime));
  }
  historyPane.scrollTop = historyPane.scrollHeight;
}

async function refresh() {
  const response = await fetch("/messages");
  if (!response.ok) {
    throw new Error("Could not refresh messages.");
  }
  historyPane.innerHTML = await response.text();
  showLatest();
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
    const response = await fetch("/messages", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({body: message.value, authorize: authorize.checked}),
    });
    if (!response.ok) {
      throw new Error(response.status === 400 ? await response.text() : "Could not send your message.");
    }
    sent = true;
    form.reset();
    await refresh();
    status.textContent = "Message sent.";
  } catch (error) {
    status.textContent = sent ? "Message sent. Refresh to see the latest messages." : error.message;
  } finally {
    message.readOnly = false;
    authorize.disabled = false;
    setBusy(false);
  }
});

showLatest();
