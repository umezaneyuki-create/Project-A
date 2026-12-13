(() => {
  let backgroundState = null;
  const initialRoleNode = document.querySelector('[data-role-initial]');
  let initialRole = null;
  try {
    initialRole = initialRoleNode ? JSON.parse(initialRoleNode.textContent) : null;
  } catch (_error) {
    initialRole = null;
  }

  const lockBackground = () => {
    if (backgroundState || !document.body) return;
    backgroundState = {
      x: window.scrollX,
      y: window.scrollY,
      bodyStyle: document.body.getAttribute('style'),
      rootStyle: document.documentElement.getAttribute('style'),
    };
    document.documentElement.style.overflow = 'hidden';
    document.body.style.position = 'fixed';
    document.body.style.top = `-${backgroundState.y}px`;
    document.body.style.left = `-${backgroundState.x}px`;
    document.body.style.right = '0';
    document.body.style.width = '100%';
    const scrollbarWidth = window.innerWidth - document.documentElement.clientWidth;
    if (scrollbarWidth > 0) {
      document.body.style.paddingRight = `${scrollbarWidth}px`;
    }
  };

  const restoreBackground = () => {
    if (!backgroundState) return;
    const state = backgroundState;
    backgroundState = null;
    if (state.bodyStyle === null) document.body.removeAttribute('style');
    else document.body.setAttribute('style', state.bodyStyle);
    if (state.rootStyle === null) document.documentElement.removeAttribute('style');
    else document.documentElement.setAttribute('style', state.rootStyle);
    window.scrollTo(state.x, state.y);
  };

  const permissionChoices = (editor) => [...(editor?.querySelectorAll('[data-permission-choice]') || [])];
  const permissionChanges = (editor) => permissionChoices(editor).filter((item) => item.value !== item.dataset.original);
  const basicEditHasChanges = (dialog) => {
    const form = dialog?.querySelector('[data-basic-edit-form]');
    const name = form?.querySelector('[name="role_name"]');
    const description = form?.querySelector('[name="description"]');
    return Boolean(initialRole && name && description && (
      name.value.trim() !== (initialRole.name || '') || description.value.trim() !== (initialRole.description || '')
    ));
  };

  const syncDialog = (dialog) => {
    if (!dialog) return;
    dialog.querySelectorAll('[data-confirm-submit]').forEach((button) => {
      const checkbox = dialog.querySelector('input[type="checkbox"][name="confirm_change"]');
      const form = button.closest('form');
      const stateReason = dialog.matches('[data-state-dialog]') ? dialog.querySelector('[name="reason"]') : null;
      const editor = dialog.closest('[data-permission-form]');
      const permissionReason = editor?.querySelector('[name="reason"]');
      let allowed = Boolean(checkbox?.checked) && (!form || form.checkValidity());

      if (stateReason?.required && !stateReason.value.trim()) allowed = false;
      if (dialog.querySelector('[data-basic-edit-form]') && !basicEditHasChanges(dialog)) allowed = false;
      if (editor && (!permissionChanges(editor).length || !permissionReason?.value.trim())) allowed = false;
      button.disabled = !allowed;
    });
  };

  const resetDialogConfirmation = (dialog) => {
    dialog?.querySelectorAll('input[type="checkbox"][name="confirm_change"]').forEach((checkbox) => {
      checkbox.checked = false;
    });
    syncDialog(dialog);
  };

  const closeDialog = (dialog) => {
    if (!dialog) return;
    if (dialog.open && typeof dialog.close === 'function') {
      dialog.close();
      return;
    }
    dialog.removeAttribute('open');
    resetDialogConfirmation(dialog);
    restoreBackground();
  };

  const openDialog = (dialog) => {
    if (!dialog || dialog.open) return;
    resetDialogConfirmation(dialog);
    lockBackground();
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  };

  const labelFor = (value) => value === 'ALLOW' ? '✓ 許可' : value === 'DENY' ? '× 不許可' : '— 対象外';
  const classForPermission = (value) => value === 'ALLOW' ? 'is-allow' : value === 'DENY' ? 'is-deny' : 'is-na';

  document.querySelectorAll('dialog').forEach((dialog) => {
    dialog.querySelectorAll('[data-dialog-close]').forEach((button) => {
      button.addEventListener('click', () => closeDialog(dialog));
    });
    dialog.addEventListener('close', () => {
      resetDialogConfirmation(dialog);
      restoreBackground();
    });
    dialog.querySelectorAll('input[type="checkbox"][name="confirm_change"]').forEach((checkbox) => {
      checkbox.addEventListener('change', () => syncDialog(dialog));
    });
    dialog.querySelectorAll('[name="reason"]').forEach((reason) => {
      reason.addEventListener('input', () => syncDialog(dialog));
    });
  });

  document.querySelectorAll('[data-open-dialog]').forEach((button) => {
    button.addEventListener('click', () => {
      const dialog = document.getElementById(button.dataset.openDialog);
      if (!dialog) return;
      if (button.dataset.openDialog === 'registration-dialog') {
        const form = button.closest('[data-registration-form]');
        const name = form?.querySelector('[name="role_name"]')?.value.trim();
        const description = form?.querySelector('[name="description"]')?.value.trim();
        const nameTarget = dialog.querySelector('[data-review-role-name]');
        const descriptionTarget = dialog.querySelector('[data-review-role-description]');
        if (nameTarget) nameTarget.textContent = name || '未入力';
        if (descriptionTarget) descriptionTarget.textContent = description || 'なし';
      }
      openDialog(dialog);
    });
  });

  const registrationForm = document.querySelector('[data-registration-form]');
  if (registrationForm) {
    const dialog = registrationForm.querySelector('#registration-dialog');
    ['role_name', 'description'].forEach((name) => {
      registrationForm.querySelector(`[name="${name}"]`)?.addEventListener('input', () => {
        if (dialog) resetDialogConfirmation(dialog);
      });
    });
  }

  const basicForm = document.querySelector('[data-basic-edit-form]');
  if (basicForm) {
    const dialog = basicForm.closest('dialog');
    const name = basicForm.querySelector('[name="role_name"]');
    const description = basicForm.querySelector('[name="description"]');
    const nameAfter = basicForm.querySelector('[data-basic-after-name]');
    const descriptionAfter = basicForm.querySelector('[data-basic-after-description]');
    const update = () => {
      if (nameAfter) nameAfter.textContent = name?.value.trim() || '未入力';
      if (descriptionAfter) descriptionAfter.textContent = description?.value.trim() || '説明はありません';
      syncDialog(dialog);
    };
    const invalidateReview = () => {
      const checkbox = basicForm.querySelector('input[type="checkbox"][name="confirm_change"]');
      if (checkbox) checkbox.checked = false;
      update();
    };
    name?.addEventListener('input', invalidateReview);
    description?.addEventListener('input', invalidateReview);
    update();
  }

  const stateDialogs = [...document.querySelectorAll('[data-state-dialog]')];
  stateDialogs.forEach((dialog) => {
    dialog.querySelector('[name="reason"]')?.addEventListener('input', () => {
      const checkbox = dialog.querySelector('input[type="checkbox"][name="confirm_change"]');
      if (checkbox) checkbox.checked = false;
      syncDialog(dialog);
    });
  });

  const editor = document.querySelector('[data-permission-form]');
  if (editor) {
    const toggle = document.querySelector('[data-permission-mode-toggle]');
    const selects = permissionChoices(editor);
    const reason = editor.querySelector('[name="reason"]');
    const confirm = editor.querySelector('[data-permission-review] input[name="confirm_change"]');
    const count = editor.querySelector('[data-change-count]');
    const error = editor.querySelector('[data-permission-error]');
    const dialog = editor.querySelector('[data-permission-review]');
    const reviewBody = editor.querySelector('[data-review-rows]');
    const reviewCount = editor.querySelector('[data-review-count]');
    const reviewReason = editor.querySelector('[data-review-reason]');
    const reviewButton = editor.querySelector('[data-open-permission-review]');
    const saveButton = dialog?.querySelector('[data-confirm-submit]');
    const changes = () => selects.filter((item) => item.value !== item.dataset.original);
    const update = ({ clearConfirmation = false } = {}) => {
      const changed = changes();
      selects.forEach((item) => {
        const cell = item.closest('[data-permission-cell]');
        cell?.classList.toggle('is-changed', item.value !== item.dataset.original);
        cell?.classList.toggle('is-allow', item.value === 'ALLOW');
        cell?.classList.toggle('is-deny', item.value === 'DENY');
      });
      editor.querySelectorAll('[data-function-row]').forEach((row) => {
        row.classList.toggle('is-row-changed', Boolean(row.querySelector('.is-changed')));
      });
      if (count) {
        count.textContent = `変更 ${changed.length}件`;
        count.classList.toggle('has-changes', changed.length > 0);
      }
      if (clearConfirmation && confirm) confirm.checked = false;
      if (reviewButton) reviewButton.disabled = !changed.length || !reason?.value.trim();
      syncDialog(dialog);
    };
    const showError = (message) => {
      if (!error) return;
      error.textContent = message;
      error.hidden = !message;
    };
    selects.forEach((item) => item.addEventListener('change', () => {
      showError('');
      update({ clearConfirmation: true });
    }));
    reason?.addEventListener('input', () => {
      if (confirm) confirm.checked = false;
      showError('');
      update();
    });
    confirm?.addEventListener('change', () => syncDialog(dialog));
    toggle?.addEventListener('click', () => {
      editor.hidden = !editor.hidden;
      toggle.textContent = editor.hidden ? '権限を変更' : '参照に戻る';
      if (editor.hidden) {
        selects.forEach((item) => { item.value = item.dataset.original; });
        if (reason) reason.value = '';
        if (confirm) confirm.checked = false;
        showError('');
      }
      update();
      if (!editor.hidden) editor.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    });
    editor.querySelector('[data-permission-cancel]')?.addEventListener('click', () => {
      selects.forEach((item) => { item.value = item.dataset.original; });
      if (reason) reason.value = '';
      if (confirm) confirm.checked = false;
      showError('');
      editor.hidden = true;
      if (toggle) toggle.textContent = '権限を変更';
      update();
    });
    reviewButton?.addEventListener('click', () => {
      const changed = changes();
      if (!changed.length) {
        showError('権限の変更がありません。');
        return;
      }
      if (!reason?.value.trim()) {
        showError('変更理由を入力してください。');
        reason?.focus();
        return;
      }
      if (confirm) confirm.checked = false;
      if (reviewCount) reviewCount.textContent = `変更項目：${changed.length}件`;
      if (reviewReason) reviewReason.textContent = reason.value.trim();
      if (reviewBody) {
        reviewBody.replaceChildren();
        changed.forEach((item) => {
          const row = item.closest('[data-permission-cell]');
          const tr = document.createElement('tr');
          [item.dataset.codeLabel, item.dataset.operation, labelFor(item.dataset.original), labelFor(item.value)].forEach((value, index) => {
            const cell = document.createElement('td');
            cell.textContent = value || '';
            if (index === 2) cell.classList.add(classForPermission(item.dataset.original));
            if (index === 3) cell.classList.add(classForPermission(item.value));
            tr.append(cell);
          });
          reviewBody.append(tr);
        });
      }
      showError('');
      update();
      openDialog(dialog);
    });
    update();
  }

  document.querySelectorAll('dialog[data-autoshow="true"], dialog[data-autoshow="True"]').forEach(openDialog);
})();
