document.getElementById("schema-search")?.addEventListener("input", event => {
  const term = event.target.value.trim().toLowerCase();
  const entries = document.querySelectorAll(".schema-entry");
  let count = 0;
  for (const entry of entries) {
    entry.hidden = !entry.textContent.toLowerCase().includes(term);
    entry.open = term ? !entry.hidden : entry === entries[0];
    if (!entry.hidden) count++;
  }
  document.getElementById("schema-empty").hidden = count > 0;
});

const welcome = document.getElementById("welcome");
if (welcome?.showModal) {
  const opener = document.querySelector('[data-dialog-open="welcome"]');
  opener.hidden = false;
  const navigation = performance.getEntriesByType("navigation")[0];
  const entry = navigation?.type === "navigate" && (!document.referrer ||
    new URL(document.referrer).origin !== location.origin);
  const key = "analyst-intro-v1";
  let first = entry;
  try {
    first = !sessionStorage.getItem(key);
    sessionStorage.setItem(key, "seen");
  } catch { /* A direct visit still works with storage disabled. */ }
  if (first || entry) welcome.showModal();
  for (const link of welcome.querySelectorAll("a")) {
    if (link.pathname === location.pathname) {
      link.addEventListener("click", event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        welcome.close();
        document.querySelector("#id_query, #id_question, #schema-search")?.focus();
      });
    }
  }
}

function setEvidenceStatus(dialog, message) {
  const content = dialog.querySelector("#run-evidence-content");
  if (!content) return;
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  status.textContent = message;
  content.replaceChildren(status);
}

document.addEventListener("click", (event) => {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const trigger = event.target.closest("[data-dialog-open]");
  if (!trigger) return;
  const dialog = document.getElementById(trigger.dataset.dialogOpen);
  if (!dialog?.showModal || dialog.open) return;
  const evidence = dialog.classList.contains("evidence-dialog");
  if (evidence && !window.htmx) return;

  event.preventDefault();
  dialog.onclose = () => {
    // The native close event can arrive after the same dialog has reopened.
    if (dialog.open) return;
    dialog.onclose = null;
    if (evidence) {
      window.htmx.trigger(dialog, "htmx:abort");
      setEvidenceStatus(dialog, "Loading evidence…");
    }
    if (trigger.isConnected) trigger.focus();
  };
  dialog.showModal();
  if (evidence) {
    setEvidenceStatus(dialog, "Loading evidence…");
    dialog.dispatchEvent(new Event("run-evidence-opened"));
  }
});

document.addEventListener("htmx:beforeSwap", (event) => {
  const dialog = event.detail.target.closest(".evidence-dialog");
  if (dialog && !dialog.open) event.detail.shouldSwap = false;
});

for (const failure of ["htmx:responseError", "htmx:sendError", "htmx:timeout"]) {
  document.addEventListener(failure, (event) => {
    const dialog = event.detail.elt?.closest(".evidence-dialog");
    if (dialog?.open) setEvidenceStatus(dialog, "Evidence is unavailable. Use the full evidence page to check access.");
    if (event.detail.target?.id === "sql-query-panel") {
      const error = document.getElementById("sql-request-error");
      error.textContent = "The query request could not be completed. Check your workspace access and try again.";
      error.hidden = false;
    }
  });
}

window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.reload();
});

document.addEventListener("htmx:afterSwap", (event) => {
  if (event.detail.target.id === "sql-query-panel") {
    document.getElementById("sql-request-error").hidden = true;
    const panel = document.getElementById("sql-query-panel");
    const target = panel?.querySelector("[aria-invalid='true']") ?? panel?.querySelector("[data-sql-feedback]");
    target?.focus();
    return;
  }
  if (event.detail.target.id === "ask-panel") {
    const panel = document.getElementById("ask-panel");
    const target = panel?.querySelector("[aria-invalid='true'], #ask-context-status, #ask-finding");
    target?.focus();
    return;
  }
  if (event.detail.target.id === "policy-approval-panel") {
    const panel = document.getElementById("policy-approval-panel");
    const target = panel?.querySelector("[aria-invalid='true']") ?? panel?.querySelector("#approval-source");
    target?.focus();
    return;
  }
  if (event.detail.target.id !== "access-panel") return;
  const invalid = document.querySelector("#access-panel [aria-invalid='true']");
  if (invalid) {
    invalid.focus();
    return;
  }
  const username = document.querySelector("#access-panel #id_username");
  if (username) username.focus();
});
