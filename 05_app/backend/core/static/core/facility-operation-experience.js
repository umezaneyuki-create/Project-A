(() => {
  "use strict";
  const returnFocusTargets = new WeakMap();

  const openDialog = (dialog, trigger) => {
    if (!(dialog instanceof HTMLDialogElement) || dialog.open) return;
    if (trigger) returnFocusTargets.set(dialog, trigger);
    dialog.showModal();
    requestAnimationFrame(() => {
      const target = dialog.querySelector("input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled])");
      target?.focus({ preventScroll: true });
    });
  };

  const resetToSavedValues = (dialog) => {
    const form = dialog.querySelector("form");
    if (!form) return;
    form.querySelectorAll("[data-reset-value]").forEach((field) => {
      field.value = field.dataset.resetValue || "";
    });
    form.querySelectorAll("[data-reset-checked]").forEach((field) => {
      field.checked = field.dataset.resetChecked === "true";
    });
    form.querySelectorAll("select").forEach((select) => {
      const resetOption = [...select.options].find((option) => option.dataset.resetSelected === "true");
      if (resetOption) select.value = resetOption.value;
    });
  };

  const clearPendingPreview = () => {
    const form = document.getElementById("operation-preview-cancel-form");
    if (form && !form.dataset.submitting) {
      form.dataset.submitting = "true";
      form.requestSubmit();
    }
  };

  const returnToEditDialog = (previewDialog, button) => {
    const target = document.getElementById(button.dataset.returnDialog);
    if (!(target instanceof HTMLDialogElement)) return;
    const trigger = document.querySelector(`[data-open-dialog="${target.id}"]`);
    previewDialog.close("return");
    openDialog(target, trigger);
  };

  document.querySelectorAll("[data-open-dialog]").forEach((trigger) => {
    trigger.addEventListener("click", () => {
      const dialog = document.getElementById(trigger.dataset.openDialog);
      openDialog(dialog, trigger);
    });
  });

  document.querySelectorAll("dialog.fo-dialog").forEach((dialog) => {
    dialog.querySelectorAll("[data-close-dialog]").forEach((button) => {
      button.addEventListener("click", () => dialog.close("cancel"));
    });
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      dialog.close("cancel");
    });
    dialog.addEventListener("close", () => {
      returnFocusTargets.get(dialog)?.focus({ preventScroll: true });
      returnFocusTargets.delete(dialog);
      if (dialog.returnValue === "return") return;
      if (dialog.dataset.discardOnClose === "true") {
        resetToSavedValues(dialog);
        clearPendingPreview();
      } else if (dialog.dataset.cancelPreview === "true") {
        clearPendingPreview();
      }
    });
    if (dialog.dataset.autoOpen === "true") openDialog(dialog, null);
  });

  document.querySelectorAll("[data-return-dialog]").forEach((button) => {
    button.addEventListener("click", () => {
      const dialog = button.closest("dialog.fo-dialog");
      if (dialog) returnToEditDialog(dialog, button);
    });
  });

  document.querySelectorAll("[data-confirm-enable]").forEach((checkbox) => {
    const button = checkbox.form?.querySelector("[data-confirm-button]");
    if (!button) return;
    const allowed = button.dataset.confirmAllowed !== "false";
    button.disabled = !allowed || !checkbox.checked;
    checkbox.addEventListener("change", () => { button.disabled = !allowed || !checkbox.checked; });
  });
})();
