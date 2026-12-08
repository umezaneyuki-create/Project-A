(() => {
  "use strict";

  const page = document.querySelector(".bath-record-setting[data-a43-page]");
  if (!page) return;

  let returnFocus = null;
  const dialogs = [...page.querySelectorAll("dialog.ars-dialog")];
  const numericFields = new Set([
    "milliliters", "temperature_lower", "temperature_upper", "systolic_lower",
    "systolic_upper", "diastolic_lower", "diastolic_upper", "pulse_lower",
    "pulse_upper", "oxygen_saturation_lower", "standard_minutes",
  ]);

  const controlsFor = (form, name) => [...form.elements].filter((control) => control.name === name);

  const baselineFor = (form) => new Map(
    [...form.querySelectorAll("[data-a43-baseline-field]")].map((marker) => [
      marker.dataset.a43BaselineField,
      marker.dataset.a43BaselineValue ?? "",
    ]),
  );

  const normalizeValue = (field, raw) => {
    if (field === "break_enabled") return raw === true || String(raw).toLowerCase() === "true";
    const text = String(raw ?? "").trim();
    if (text === "") return null;
    if (numericFields.has(field)) {
      const number = Number(text);
      return Number.isFinite(number) ? number : `invalid:${text}`;
    }
    if (field === "overall_start" || field === "overall_end" || field === "break_start" || field === "break_end") {
      return text.slice(0, 5);
    }
    return text;
  };

  const hasChanged = (form) => {
    const baselines = baselineFor(form);
    const breakControl = controlsFor(form, "break_enabled")[0];
    const breakEnabled = breakControl ? breakControl.checked : false;
    for (const [field, baseline] of baselines) {
      if (!breakEnabled && (field === "break_start" || field === "break_end")) continue;
      const control = controlsFor(form, field)[0];
      if (!control) continue;
      const current = field === "break_enabled" ? control.checked : control.value;
      if (normalizeValue(field, current) !== normalizeValue(field, baseline)) return true;
    }
    return false;
  };

  const refreshEditor = (form) => {
    const submit = form.querySelector("[data-a43-change-submit]");
    if (submit) submit.disabled = !hasChanged(form);
  };

  const refreshConfirmation = (form) => {
    const submit = form.querySelector("[data-a43-confirm-submit]");
    const check = form.querySelector('input[name="confirm_change"][type="checkbox"]');
    if (submit) submit.disabled = !(hasChanged(form) && check?.checked);
  };

  const updateBreakFields = (form, clearWhenDisabled) => {
    const toggle = controlsFor(form, "break_enabled")[0];
    if (!toggle) return;
    for (const wrapper of form.querySelectorAll("[data-break-field]")) {
      wrapper.classList.toggle("ars-field--hidden", !toggle.checked);
      const input = wrapper.querySelector("input");
      if (input) {
        input.disabled = !toggle.checked;
        if (!toggle.checked && clearWhenDisabled) input.value = "";
      }
    }
  };

  const resetEditorToSavedValues = (dialog) => {
    const form = dialog?.querySelector("form[data-a43-edit-form]");
    if (!form) return;
    const baselines = baselineFor(form);
    for (const [field, savedValue] of baselines) {
      const control = controlsFor(form, field)[0];
      if (!control) continue;
      if (field === "break_enabled") control.checked = String(savedValue).toLowerCase() === "true";
      else control.value = savedValue;
    }
    updateBreakFields(form, false);
    refreshEditor(form);
  };

  const showDialog = (dialog, trigger = null) => {
    if (!dialog || dialog.open) return;
    for (const other of dialogs) {
      if (other !== dialog && other.open) other.close();
    }
    returnFocus = trigger || document.activeElement;
    page.classList.add("ars-modal-open");
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    const firstControl = dialog.querySelector("input:not([type=hidden]):not([disabled]), button:not([disabled]), select");
    if (firstControl) firstControl.focus({ preventScroll: true });
  };

  const closeDialog = (dialog) => {
    if (!dialog) return;
    if (dialog.hasAttribute("data-editor-dialog")) resetEditorToSavedValues(dialog);
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
    page.classList.toggle("ars-modal-open", dialogs.some((item) => item.open));
    if (!dialogs.some((item) => item.open) && returnFocus instanceof HTMLElement && returnFocus.isConnected) {
      returnFocus.focus({ preventScroll: true });
    }
  };

  const submitCancellation = (dialog) => {
    const form = dialog?.querySelector("form");
    if (!form) return;
    const cancelButton = form.querySelector('button[name="setting_action"][value="edit"], button[name="action"][value="cancel"]');
    if (cancelButton) form.requestSubmit(cancelButton);
  };

  page.querySelectorAll("[data-open-dialog]").forEach((button) => {
    button.addEventListener("click", () => showDialog(document.getElementById(button.dataset.openDialog), button));
  });

  page.querySelectorAll("[data-close-dialog]").forEach((button) => {
    button.addEventListener("click", () => closeDialog(button.closest("dialog")));
  });

  page.querySelectorAll("[data-server-cancel]").forEach((button) => {
    button.addEventListener("click", () => submitCancellation(button.closest("dialog")));
  });

  for (const form of page.querySelectorAll("form[data-a43-edit-form]")) {
    const refresh = () => refreshEditor(form);
    form.addEventListener("input", refresh);
    form.addEventListener("change", (event) => {
      if (event.target.name === "break_enabled") updateBreakFields(form, true);
      refreshEditor(form);
    });
    updateBreakFields(form, false);
    refreshEditor(form);
  }

  for (const form of page.querySelectorAll("form[data-a43-confirm-form]")) {
    const check = form.querySelector('input[name="confirm_change"][type="checkbox"]');
    check?.addEventListener("change", () => refreshConfirmation(form));
    refreshConfirmation(form);
  }

  dialogs.forEach((dialog) => {
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      if (dialog.hasAttribute("data-confirmation-dialog")) submitCancellation(dialog);
      else closeDialog(dialog);
    });
    dialog.addEventListener("close", () => {
      page.classList.toggle("ars-modal-open", dialogs.some((item) => item.open));
      if (!dialogs.some((item) => item.open) && returnFocus instanceof HTMLElement && returnFocus.isConnected) {
        returnFocus.focus({ preventScroll: true });
      }
    });
    if (dialog.hasAttribute("data-open-on-load")) showDialog(dialog);
  });

  const changeCount = page.querySelector("[data-change-count]");
  if (changeCount) changeCount.textContent = String(page.querySelectorAll("[data-change-row]").length);
})();
