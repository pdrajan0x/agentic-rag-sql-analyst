document.addEventListener("click", (event) => {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const trigger = event.target.closest("[data-dialog-open]");
  if (!trigger) return;
  const dialog = document.getElementById(trigger.dataset.dialogOpen);
  if (!dialog?.showModal || dialog.open) return;

  event.preventDefault();
  dialog.addEventListener("close", () => trigger.focus(), { once: true });
  dialog.showModal();
});

document.addEventListener("htmx:afterSwap", (event) => {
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
