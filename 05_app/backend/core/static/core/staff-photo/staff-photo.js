(() => {
  const body = document.body;
  const dialogs = [...document.querySelectorAll("dialog.ph-dialog")];
  const dialogTriggers = new WeakMap();

  const openDialog = (dialog, trigger = null) => {
    if (!dialog) return;
    dialogTriggers.set(dialog, trigger || document.activeElement);
    if (!dialog.open) dialog.showModal();
    const focusTarget = dialog.querySelector("button:not([disabled]), input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex='0']");
    focusTarget?.focus({ preventScroll: true });
  };
  const closeDialog = (dialog) => {
    if (!dialog?.open) return;
    const opener = dialogTriggers.get(dialog);
    dialog.close();
    opener?.focus?.({ preventScroll: true });
  };

  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-open-dialog]");
    if (opener) {
      event.preventDefault();
      openDialog(document.getElementById(opener.dataset.openDialog), opener);
      return;
    }
    const closer = event.target.closest("[data-close-dialog]");
    if (closer) closeDialog(closer.closest("dialog"));
  });

  dialogs.forEach((dialog) => {
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) closeDialog(dialog);
    });
    dialog.addEventListener("close", () => {
      const opener = dialogTriggers.get(dialog);
      if (opener?.isConnected) opener.focus({ preventScroll: true });
      dialogTriggers.delete(dialog);
    });
  });

  const removalDialog = document.getElementById("tag-removal-dialog");
  const removalForm = removalDialog?.querySelector("[data-tag-remove-form]");
  document.addEventListener("click", (event) => {
    const start = event.target.closest("[data-start-tag-removal]");
    if (start && !start.hasAttribute("data-cancel-tag-removal")) {
      const section = start.closest("[data-photo-tag-section]");
      section?.classList.add("is-removal-mode");
      section?.querySelectorAll("[data-tag-select]").forEach((tag) => { tag.disabled = false; });
      start.textContent = "選択を中止";
      start.dataset.cancelTagRemoval = "true";
      return;
    }
    const cancel = event.target.closest("[data-cancel-tag-removal]");
    if (cancel) {
      const section = cancel.closest("[data-photo-tag-section]");
      section?.classList.remove("is-removal-mode");
      section?.querySelectorAll("[data-tag-select]").forEach((tag) => {
        tag.disabled = true;
        tag.setAttribute("aria-pressed", "false");
      });
      cancel.textContent = "タグ解除";
      delete cancel.dataset.cancelTagRemoval;
      return;
    }
    const tag = event.target.closest("[data-tag-select]");
    if (!tag || tag.disabled || !removalDialog || !removalForm) return;
    const detailDialog = tag.closest("dialog");
    const commentField = detailDialog?.querySelector("[data-comment-form] textarea");
    const tagSection = tag.closest("[data-photo-tag-section]");
    const warning = tagSection?.querySelector("[data-unsaved-comment-warning]");
    if (commentField && commentField.value !== commentField.defaultValue) {
      if (warning) warning.hidden = false;
      tag.setAttribute("aria-pressed", "false");
      return;
    }
    if (warning) warning.hidden = true;
    tag.setAttribute("aria-pressed", "true");
    removalForm.querySelector('[name="photo_id"]').value = tag.dataset.photoId;
    removalForm.querySelector('[name="tag_id"]').value = tag.dataset.tagId;
    removalForm.querySelector('[name="operation_token"]').value = tag.dataset.tagToken;
    removalDialog.querySelector("[data-removal-name]").textContent = tag.dataset.tagName;
    openDialog(removalDialog, tag);
  });

  removalDialog?.addEventListener("close", () => {
    const section = document.querySelector("[data-photo-tag-section].is-removal-mode");
    section?.classList.remove("is-removal-mode");
    section?.querySelectorAll("[data-tag-select]").forEach((tag) => {
      tag.disabled = true;
      tag.setAttribute("aria-pressed", "false");
    });
    const cancel = section?.querySelector("[data-cancel-tag-removal]");
    if (cancel) {
      cancel.textContent = "タグ解除";
      delete cancel.dataset.cancelTagRemoval;
    }
    section?.querySelector("[data-start-tag-removal]")?.focus({ preventScroll: true });
  });

  document.querySelectorAll("img[data-fallback-src]").forEach((image) => {
    image.addEventListener("error", () => {
      if (image.dataset.fallbackApplied) return;
      image.dataset.fallbackApplied = "true";
      image.src = image.dataset.fallbackSrc;
      image.classList.add("ph-image-fallback");
    });
  });

  const selectedPhoto = new URL(window.location.href).searchParams.get("photo");
  if (selectedPhoto) openDialog(document.getElementById(`photo-detail-${selectedPhoto}`));

  const createForm = document.querySelector("[data-photo-create-form]");
  if (!createForm) return;
  const cameraPicker = createForm.querySelector('[data-photo-picker="camera"]');
  const filePicker = createForm.querySelector('[data-photo-picker="file"]');
  const uploadValue = createForm.querySelector("#id_photo_file");
  const preview = createForm.querySelector("[data-photo-preview]");
  const previewImage = createForm.querySelector("[data-preview-image]");
  const previewEmpty = createForm.querySelector("[data-preview-empty]");
  const clearPreview = createForm.querySelector("[data-clear-preview]");
  const candidateBox = createForm.querySelector("[data-user-candidates]");
  const candidateStatus = createForm.querySelector("[data-candidate-status]");
  let previewUrl = null;

  createForm.querySelector("[data-pick-camera]")?.addEventListener("click", () => cameraPicker?.click());
  createForm.querySelector("[data-pick-file]")?.addEventListener("click", () => filePicker?.click());

  const setUpload = (file) => {
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    uploadValue.files = transfer.files;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(file);
    previewImage.src = previewUrl;
    preview.hidden = false;
    previewEmpty.hidden = true;
    clearPreview.hidden = false;
  };
  [cameraPicker, filePicker].forEach((picker) => picker?.addEventListener("change", () => {
    if (picker.files?.[0]) setUpload(picker.files[0]);
    picker.value = "";
  }));
  createForm.querySelector("[data-clear-preview]")?.addEventListener("click", () => {
    uploadValue.value = "";
    preview.hidden = true;
    previewEmpty.hidden = false;
    clearPreview.hidden = true;
    previewImage.removeAttribute("src");
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  });

  const replaceCandidates = (rows, selectedIds = new Set()) => {
    if (!candidateBox) return;
    const list = document.createElement("ul");
    rows.forEach((row) => {
      const item = document.createElement("li");
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.name = "facility_users";
      input.value = String(row.id);
      input.checked = selectedIds.has(String(row.id));
      const text = document.createElement("span");
      text.textContent = row.name;
      label.append(input, text);
      item.append(label);
      list.append(item);
    });
    candidateBox.replaceChildren(list);
    if (candidateStatus) candidateStatus.textContent = rows.length ? `${rows.length}名の来所予定者を選択できます。` : "この対象日にタグ付けできる来所予定者はいません。写真はタグなしで保存できます。";
  };

  const captureField = createForm.querySelector('[name="captured_at"]');
  const updateCandidates = async () => {
    if (!candidateBox || !captureField) return;
    const current = new Set([...candidateBox.querySelectorAll('input[name="facility_users"]:checked')].map((input) => input.value));
    const targetDate = captureField.value ? captureField.value.slice(0, 10) : createForm.dataset.candidateDate;
    if (!targetDate) return;
    const endpoint = new URL(createForm.dataset.candidateUrl, window.location.origin);
    endpoint.searchParams.set("action", "tag-candidates");
    endpoint.searchParams.set("target_date", targetDate);
    if (candidateStatus) candidateStatus.textContent = "対象日の来所予定者を確認しています…";
    try {
      const response = await fetch(endpoint, { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error("candidate lookup failed");
      const payload = await response.json();
      const nextIds = new Set(payload.results.map((row) => String(row.id)));
      const kept = new Set([...current].filter((id) => nextIds.has(id)));
      replaceCandidates(payload.results, kept);
      const removed = current.size - kept.size;
      if (removed && candidateStatus) candidateStatus.textContent += ` 対象日が変わったため、旧候補${removed}名の選択を解除しました。`;
    } catch {
      if (candidateStatus) candidateStatus.textContent = "候補を更新できませんでした。ページを再読み込みしてください。";
    }
  };
  captureField?.addEventListener("change", updateCandidates);

  const category = createForm.querySelector('[name="photo_category"]');
  const bathSelect = createForm.querySelector("[data-bath-select]");
  const currentCategory = createForm.querySelector("[data-current-category]");
  const updateBathSelect = () => {
    if (currentCategory && category) currentCategory.textContent = category.value;
    if (!bathSelect || !category) return;
    const isBath = category.value === "入浴・皮膚状態写真";
    bathSelect.hidden = !isBath;
    const input = bathSelect.querySelector("select");
    if (input) {
      input.disabled = !isBath;
      if (!isBath) input.value = "";
    }
  };
  category?.addEventListener("change", updateBathSelect);
  updateBathSelect();

  createForm.addEventListener("submit", (event) => {
    if (!uploadValue.files?.length) {
      event.preventDefault();
      if (candidateStatus) candidateStatus.textContent = "保存前に写真を撮影するか選択してください。";
      (createForm.querySelector("[data-pick-camera]") || createForm.querySelector("[data-pick-file]"))?.focus();
      return;
    }
    const submit = createForm.querySelector('button[type="submit"]');
    if (submit) {
      submit.disabled = true;
      submit.setAttribute("aria-busy", "true");
    }
  });

  const failedCreateDialog = document.getElementById("photo-create-dialog");
  if (failedCreateDialog?.hasAttribute("open")) {
    failedCreateDialog.removeAttribute("open");
    openDialog(failedCreateDialog);
  }
})();
