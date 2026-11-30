(() => {
  const openers = document.querySelectorAll("[data-open-dialog]");
  let lastTrigger = null;

  const hasUnsavedInput = (dialog) => {
    const form = dialog.querySelector("form");
    if (!form) return false;
    return Array.from(form.querySelectorAll("input:not([type=hidden]), textarea, select"))
      .some((field) => field.value !== (field.defaultValue || ""));
  };

  const closeDialog = (dialog) => {
    if (hasUnsavedInput(dialog) && !window.confirm("入力内容を破棄して閉じますか？")) return;
    dialog.close();
  };

  const formatUnits = (units, scale) => {
    const decimals = scale === 100 ? 2 : scale === 10 ? 1 : 0;
    const value = units / scale;
    return decimals ? value.toFixed(decimals) : String(Math.trunc(value));
  };

  const initDial = (dial, updateSave) => {
    const input = dial.querySelector("[data-dial-input]");
    const marker = dial.querySelector("[data-dial-selected-marker]");
    const center = dial.querySelector("[data-dial-center]");
    const previous = dial.querySelector("[data-dial-previous]");
    const next = dial.querySelector("[data-dial-next]");
    const status = dial.querySelector("[data-dial-status]");
    if (!input || !marker || !center) return;

    const scale = Number(dial.dataset.scale) || 1;
    const stepUnits = Math.max(1, Math.round(Number(dial.dataset.step) * scale));
    const initialUnits = Math.round(Number(dial.dataset.initial) * scale);
    let currentUnits = initialUnits;
    let selected = !marker.disabled && input.value !== "";

    const paint = () => {
      previous.textContent = formatUnits(currentUnits - stepUnits, scale);
      center.textContent = formatUnits(currentUnits, scale);
      next.textContent = formatUnits(currentUnits + stepUnits, scale);
      center.setAttribute("aria-valuenow", formatUnits(currentUnits, scale));
      center.setAttribute("aria-valuetext", `${formatUnits(currentUnits, scale)} ${dial.dataset.unit}`);
      dial.dataset.selected = String(selected);
      status.textContent = selected
        ? `選択中：${formatUnits(currentUnits, scale)} ${dial.dataset.unit}`
        : "値を選択";
    };

    const chooseUnits = (units) => {
      currentUnits = units;
      selected = true;
      input.value = formatUnits(units, scale);
      marker.disabled = false;
      paint();
      updateSave();
    };

    const chooseDirectValue = () => {
      if (input.value === "") {
        selected = false;
        currentUnits = initialUnits;
        marker.disabled = true;
        paint();
        updateSave();
        return;
      }
      const numericValue = Number(input.value);
      if (!Number.isFinite(numericValue)) {
        input.setCustomValidity("数値を確認してください。");
        selected = false;
        marker.disabled = true;
        paint();
        updateSave();
        return;
      }
      const fieldName = dial.dataset.fieldName;
      const usesTenthUnits = fieldName === "weight" || fieldName === "height";
      const fraction = (input.value.split(".")[1] || "").replace(/0+$/, "");
      if (usesTenthUnits && fraction.length > 1) {
        input.setCustomValidity(fieldName === "weight"
          ? "体重は0.1kg単位で入力してください。"
          : "身長は0.1cm単位で入力してください。");
        selected = false;
        marker.disabled = true;
        paint();
        status.textContent = input.validationMessage;
        updateSave();
        return;
      }
      input.setCustomValidity("");
      currentUnits = Math.round(numericValue * scale);
      selected = true;
      marker.disabled = false;
      paint();
      updateSave();
    };

    paint();
    if (selected) {
      const numericValue = Number(input.value);
      const fieldName = dial.dataset.fieldName;
      const fraction = (input.value.split(".")[1] || "").replace(/0+$/, "");
      if ((fieldName === "weight" || fieldName === "height") && fraction.length > 1) {
        input.setCustomValidity(fieldName === "weight"
          ? "体重は0.1kg単位で入力してください。"
          : "身長は0.1cm単位で入力してください。");
        selected = false;
        marker.disabled = true;
        paint();
        status.textContent = input.validationMessage;
      } else if (Number.isFinite(numericValue)) {
        currentUnits = Math.round(numericValue * scale);
        input.setCustomValidity("");
      }
      paint();
      updateSave();
    }

    center.addEventListener("click", () => chooseUnits(currentUnits));
    dial.querySelectorAll("[data-dial-step]").forEach((button) => {
      button.addEventListener("click", () => {
        const direction = Number(button.dataset.dialStep) < 0 ? -1 : 1;
        chooseUnits(currentUnits + (stepUnits * direction));
      });
    });
    input.addEventListener("input", chooseDirectValue);
    input.addEventListener("change", chooseDirectValue);

    center.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown" && event.key !== "PageUp" && event.key !== "PageDown") return;
      event.preventDefault();
      const direction = event.key === "ArrowUp" || event.key === "PageUp" ? 1 : -1;
      const multiplier = event.key.startsWith("Page") ? 10 : 1;
      chooseUnits(currentUnits + (stepUnits * direction * multiplier));
    });

    center.addEventListener("wheel", (event) => {
      event.preventDefault();
      const direction = event.deltaY < 0 ? 1 : -1;
      chooseUnits(currentUnits + stepUnits * direction * Math.max(1, Math.round(Math.abs(event.deltaY) / 90)));
    }, { passive: false });

    let pointerStart = null;
    center.addEventListener("pointerdown", (event) => {
      if (event.pointerType === "mouse" && event.button !== 0) return;
      pointerStart = { id: event.pointerId, y: event.clientY };
      center.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    center.addEventListener("pointerup", (event) => {
      if (!pointerStart || pointerStart.id !== event.pointerId) return;
      const deltaY = pointerStart.y - event.clientY;
      pointerStart = null;
      if (Math.abs(deltaY) < 10) {
        chooseUnits(currentUnits);
        return;
      }
      const rows = Math.max(1, Math.round(Math.abs(deltaY) / 42));
      chooseUnits(currentUnits + (Math.sign(deltaY) * rows * stepUnits));
    });
    center.addEventListener("pointercancel", () => { pointerStart = null; });

    return () => {
      currentUnits = initialUnits;
      selected = false;
      input.value = "";
      input.setCustomValidity("");
      marker.disabled = true;
      paint();
      updateSave();
    };
  };

  openers.forEach((trigger) => trigger.addEventListener("click", () => {
    const dialog = document.getElementById(trigger.dataset.openDialog);
    if (!dialog) return;
    lastTrigger = trigger;
    dialog.showModal();
    const firstInput = dialog.querySelector("input:not([type=hidden])");
    if (firstInput) firstInput.focus({ preventScroll: true });
  }));

  document.querySelectorAll("dialog.hl-dialog").forEach((dialog) => {
    const form = dialog.querySelector("[data-measurement-dial-form]");
    const saveButton = dialog.querySelector("[data-save-measurement]");
    const dials = Array.from(dialog.querySelectorAll("[data-health-dial]"));
    const updateSave = () => {
      if (!saveButton) return;
      const valuesChosen = dials.length > 0 && dials.every((dial) => {
        const input = dial.querySelector("[data-dial-input]");
        const marker = dial.querySelector("[data-dial-selected-marker]");
        return input && marker && !marker.disabled && input.value !== "" && input.checkValidity();
      });
      const timeInput = form && form.querySelector('[name="measured_time"]');
      saveButton.disabled = !valuesChosen || (timeInput ? !timeInput.checkValidity() : false);
    };
    const resetDials = dials.map((dial) => initDial(dial, updateSave)).filter(Boolean);
    if (form) {
      form.addEventListener("input", updateSave);
      form.addEventListener("change", updateSave);
      form.addEventListener("submit", (event) => {
        updateSave();
        if (saveButton && saveButton.disabled) event.preventDefault();
      });
    }
    updateSave();

    dialog.querySelectorAll("[data-close-dialog]").forEach((button) => button.addEventListener("click", () => closeDialog(dialog)));
    dialog.addEventListener("cancel", (event) => {
      if (hasUnsavedInput(dialog)) {
        event.preventDefault();
        closeDialog(dialog);
      }
    });
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog && hasUnsavedInput(dialog)) {
        event.preventDefault();
        closeDialog(dialog);
      } else if (event.target === dialog) {
        dialog.close();
      }
    });
    dialog.addEventListener("close", () => {
      if (form) form.reset();
      resetDials.forEach((resetDial) => resetDial());
      if (lastTrigger && document.contains(lastTrigger)) lastTrigger.focus({ preventScroll: true });
    });
    if (dialog.hasAttribute("data-open-on-load")) {
      dialog.showModal();
      const firstInvalid = dialog.querySelector(".hl-form-error") || dialog.querySelector("input:not([type=hidden])");
      if (firstInvalid && typeof firstInvalid.focus === "function") firstInvalid.focus({ preventScroll: true });
    }
  });
})();
