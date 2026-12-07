(() => {
  "use strict";

  const valueFor = (key) => {
    const container = document.querySelector(`[data-draft-key="${CSS.escape(key)}"]`);
    if (!container) return null;
    const checked = container.querySelector('input[type="radio"]:checked');
    if (checked) return checked.value;
    const field = container.querySelector("input:not([type=hidden])");
    return field ? field.value : null;
  };

  const syncPreservedValue = (key) => {
    const value = valueFor(key);
    if (value === null) return;
    document.querySelectorAll(`[data-preserve-key="${CSS.escape(key)}"]`).forEach((field) => {
      field.value = value;
    });
  };

  document.querySelectorAll("[data-draft-key]").forEach((container) => {
    const key = container.dataset.draftKey;
    container.addEventListener("input", () => syncPreservedValue(key));
    container.addEventListener("change", () => syncPreservedValue(key));
    syncPreservedValue(key);
  });

  const dialogs = [...document.querySelectorAll("dialog.np-dialog[data-auto-open='true']")];
  const dialogToOpen = dialogs.find((dialog) => !dialog.open);
  if (dialogToOpen instanceof HTMLDialogElement) {
    // Only one confirmation is rendered for a request; guard against malformed markup too.
    dialogs.filter((dialog) => dialog !== dialogToOpen && dialog.open).forEach((dialog) => dialog.close());
    dialogToOpen.showModal();
  }
})();
