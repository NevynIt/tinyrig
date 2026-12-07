{
  const key = "tinyrig-inbox-theme";
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  let choice;
  let button;

  try {
    const stored = localStorage.getItem(key);
    if (stored === "dark" || stored === "light") choice = stored;
  } catch {
    // Theme changes still work for this page when browser storage is disabled.
  }

  function applyTheme() {
    const theme = choice ?? (system.matches ? "dark" : "light");
    document.documentElement.dataset.theme = theme;
    if (button) {
      button.textContent = theme === "dark" ? "☀︎" : "☾";
      button.setAttribute("aria-label", `Switch to ${theme === "dark" ? "light" : "dark"} theme`);
    }
  }

  applyTheme();
  system.addEventListener("change", applyTheme);
  document.addEventListener("DOMContentLoaded", () => {
    button = document.querySelector("#theme");
    applyTheme();
    button.hidden = false;
    button.addEventListener("click", () => {
      choice = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      try {
        localStorage.setItem(key, choice);
      } catch {
        // The current page still uses the selected theme.
      }
      applyTheme();
    });
  });
}
