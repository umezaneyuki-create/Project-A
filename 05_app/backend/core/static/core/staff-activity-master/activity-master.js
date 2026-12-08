(() => {
  "use strict";
  document.body.classList.add("am-js");

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const openDialog = (dialog) => {
    if (!dialog) return;
    if (dialog.open && typeof dialog.showModal === "function") dialog.close();
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
  };
  const closeDialog = (dialog, value = "") => {
    if (!dialog) return;
    if (typeof dialog.close === "function" && dialog.open) dialog.close(value);
    else dialog.removeAttribute("open");
  };

  const createDialog = $("#activity-create-dialog");
  const editDialog = $("#activity-edit-dialog");
  const statusDialog = $("#activity-status-dialog");
  const discardDialog = $("#activity-discard-dialog");
  let pendingStatusForm = null;
  let pendingDiscard = null;
  let pendingDiscardSource = null;
  let lastStatusTrigger = null;

  if (createDialog?.open) closeDialog(createDialog);
  if (createDialog?.dataset.autoOpen === "true") openDialog(createDialog);
  if (editDialog) openDialog(editDialog);

  $$('[data-open-dialog="activity-create-dialog"]').forEach((button) => {
    button.addEventListener("click", () => openDialog(createDialog));
  });

  const statusCopy = $("#status-dialog-copy");
  const statusTitle = $("#status-dialog-title");
  const statusConfirm = $("#status-confirm-button");
  $$(".am-status-form").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!statusDialog) return;
      event.preventDefault();
      pendingStatusForm = form;
      lastStatusTrigger = $("button[type='submit']", form);
      const nextStatus = form.dataset.nextStatus;
      const disabling = nextStatus !== "有効";
      statusTitle.textContent = disabling ? "活動を無効化しますか？" : "活動を再有効化しますか？";
      statusCopy.textContent = `「${form.dataset.activityName}」を${nextStatus}に変更します。`;
      statusConfirm.textContent = disabling ? "無効化する" : "再有効化する";
      statusConfirm.classList.toggle("am-button--danger", disabling);
      statusConfirm.classList.toggle("am-button--enable", !disabling);
      openDialog(statusDialog);
    });
  });
  statusDialog?.addEventListener("close", () => {
    if (statusDialog.returnValue === "confirm" && pendingStatusForm) {
      const form = pendingStatusForm;
      pendingStatusForm = null;
      HTMLFormElement.prototype.submit.call(form);
      return;
    }
    lastStatusTrigger?.focus();
    pendingStatusForm = null;
  });

  const createForm = $("#activity-create-form");
  const editForm = $("#activity-edit-form");
  const orderForm = $("#activity-order-form");
  const dirtyForms = [createForm, editForm].filter(Boolean);
  dirtyForms.forEach((form) => {
    let dirty = form.dataset.dirty === "true";
    const update = () => { dirty = true; form.dataset.dirty = "true"; };
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    form.addEventListener("submit", () => { dirty = false; form.dataset.dirty = "false"; });
    form.addEventListener("reset", () => { dirty = false; form.dataset.dirty = "false"; });
    form.__amIsDirty = () => dirty;
  });

  function requestDiscard(action, sourceDialog = null) {
    pendingDiscard = action;
    pendingDiscardSource = sourceDialog;
    if (sourceDialog?.open) closeDialog(sourceDialog);
    openDialog(discardDialog);
  }
  function cancelDataDialog(dialog, form, action) {
    if (!dialog) return;
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      if (form?.__amIsDirty?.()) requestDiscard(action, dialog);
      else closeDialog(dialog);
    });
    $$('[data-cancel-dialog]', dialog).forEach((button) => {
      button.addEventListener("click", () => {
        if (form?.__amIsDirty?.()) {
          requestDiscard(action, dialog);
        } else {
          closeDialog(dialog);
        }
      });
    });
  }
  cancelDataDialog(createDialog, createForm, () => closeDialog(createDialog));
  cancelDataDialog(editDialog, editForm, () => { window.location.href = $(".am-header__back")?.href || "/staff/activity-masters/"; });

  $$('[data-edit-back]').forEach((link) => {
    link.addEventListener("click", (event) => {
      if (!editForm?.__amIsDirty?.()) return;
      event.preventDefault();
      requestDiscard(() => { window.location.href = link.href; });
    });
  });

  discardDialog?.addEventListener("close", () => {
    const action = pendingDiscard;
    const source = pendingDiscardSource;
    pendingDiscard = null;
    pendingDiscardSource = null;
    if (discardDialog.returnValue === "discard") action?.();
    else if (source) {
      openDialog(source);
      const form = source === editDialog ? editForm : createForm;
      $("input:not([type='hidden']), select, textarea", form)?.focus();
    }
  });

  if (orderForm) {
    const list = $("#activity-order", orderForm);
    const save = $("#order-save", orderForm);
    const dirtyMessage = $("#order-dirty-message");
    let original = $$(".am-order-row", list).map((row) => row.dataset.id).join(",");
    let dragged = null;
    const rows = () => $$(".am-order-row", list);
    const sync = (markChange = true) => {
      const currentRows = rows();
      currentRows.forEach((row, index) => {
        $("input[name='ordered_ids']", row).value = row.dataset.id;
        $(".am-order-position", row).textContent = `${index + 1}`;
        $(".am-move-up", row).disabled = index === 0;
        $(".am-move-down", row).disabled = index === currentRows.length - 1;
        $(".am-order-name", row).setAttribute("aria-label", `${row.querySelector(".am-order-name").textContent}、${index + 1}番目`);
      });
      const changed = currentRows.map((row) => row.dataset.id).join(",") !== original;
      orderForm.dataset.dirty = changed ? "true" : "false";
      if (save) save.disabled = !changed;
      if (dirtyMessage) dirtyMessage.hidden = !changed;
      if (!markChange && !changed) original = currentRows.map((row) => row.dataset.id).join(",");
    };
    sync();
    list?.addEventListener("click", (event) => {
      const row = event.target.closest(".am-order-row");
      if (event.target.closest(".am-move-up") && row?.previousElementSibling?.matches(".am-order-row")) {
        list.insertBefore(row, row.previousElementSibling); sync(); return;
      }
      if (event.target.closest(".am-move-down") && row?.nextElementSibling?.matches(".am-order-row")) {
        list.insertBefore(row.nextElementSibling, row); sync(); return;
      }
      if (event.target.closest(".am-order-name")) {
        const wasSelected = row.classList.contains("is-selected");
        rows().forEach((item) => { item.classList.remove("is-selected"); $(".am-order-name", item).setAttribute("aria-expanded", "false"); });
        if (!wasSelected) { row.classList.add("is-selected"); $(".am-order-name", row).setAttribute("aria-expanded", "true"); }
        return;
      }
      if (!event.target.closest(".am-order-moves")) {
        rows().forEach((item) => { item.classList.remove("is-selected"); $(".am-order-name", item).setAttribute("aria-expanded", "false"); });
      }
    });
    list?.addEventListener("dragstart", (event) => {
      const row = event.target.closest(".am-order-row");
      if (!row || window.matchMedia("(max-width: 760px)").matches) { event.preventDefault(); return; }
      dragged = row; row.classList.add("is-dragging"); event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", row.dataset.id);
    });
    list?.addEventListener("dragover", (event) => {
      const target = event.target.closest(".am-order-row");
      if (!dragged || !target || target === dragged) return;
      event.preventDefault();
      rows().forEach((row) => row.classList.remove("is-drop-target")); target.classList.add("is-drop-target");
      const bounds = target.getBoundingClientRect();
      list.insertBefore(dragged, event.clientY < bounds.top + bounds.height / 2 ? target : target.nextElementSibling);
    });
    list?.addEventListener("dragend", () => { dragged?.classList.remove("is-dragging"); rows().forEach((row) => row.classList.remove("is-drop-target")); dragged = null; sync(); });
    orderForm.addEventListener("submit", () => { orderForm.dataset.dirty = "false"; });
    const cancelLink = $("[data-order-cancel]");
    cancelLink?.addEventListener("click", (event) => {
      if (orderForm.dataset.dirty !== "true") return;
      event.preventDefault(); requestDiscard(() => { window.location.href = cancelLink.href; });
    });
    orderForm.__amIsDirty = () => orderForm.dataset.dirty === "true";
    orderForm.addEventListener("keydown", (event) => {
      if (!event.target.closest(".am-order-row") || !event.target.closest(".am-drag-handle")) return;
      const row = event.target.closest(".am-order-row");
      if (event.key === "ArrowUp" && row.previousElementSibling?.matches(".am-order-row")) { event.preventDefault(); list.insertBefore(row, row.previousElementSibling); sync(); $(".am-drag-handle", row).focus(); }
      if (event.key === "ArrowDown" && row.nextElementSibling?.matches(".am-order-row")) { event.preventDefault(); list.insertBefore(row.nextElementSibling, row); sync(); $(".am-drag-handle", row).focus(); }
    });
    document.addEventListener("click", (event) => {
      if (event.target.closest("#activity-order")) return;
      rows().forEach((row) => { row.classList.remove("is-selected"); $(".am-order-name", row).setAttribute("aria-expanded", "false"); });
    });
  }

  window.addEventListener("beforeunload", (event) => {
    if (dirtyForms.some((form) => form.__amIsDirty?.()) || orderForm?.__amIsDirty?.()) {
      event.preventDefault(); event.returnValue = "";
    }
  });
})();
