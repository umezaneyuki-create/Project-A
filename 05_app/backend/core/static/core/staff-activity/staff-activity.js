(() => {
  const dialogs = [...document.querySelectorAll('.activity-dialog[id]')];
  let previousFocus = null;

  const openDialog = (dialog) => {
    if (!dialog) return;
    previousFocus = document.activeElement;
    dialog.hidden = false;
    const first = dialog.querySelector('input:not([type="hidden"]):not(:disabled),select:not(:disabled),textarea:not(:disabled),button:not(:disabled),a[href]');
    first?.focus();
  };
  const closeDialog = (dialog) => {
    if (!dialog) return;
    dialog.hidden = true;
    previousFocus?.focus?.();
  };

  document.querySelectorAll('[data-open-modal]').forEach((button) => {
    button.addEventListener('click', () => openDialog(document.getElementById(button.dataset.openModal)));
  });
  document.querySelectorAll('[data-close-modal]').forEach((button) => {
    button.addEventListener('click', () => closeDialog(button.closest('.activity-dialog')));
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    const open = dialogs.find((dialog) => !dialog.hidden);
    if (open) closeDialog(open);
  });
  dialogs.forEach((dialog) => {
    if (dialog.dataset.openOnLoad === 'true') openDialog(dialog);
  });

  const batchForm = document.getElementById('batch-create-form');
  if (batchForm) {
    const typeRadios = [...batchForm.querySelectorAll('input[name="activity_type"]')];
    const plannedField = batchForm.querySelector('[data-activity-field="planned"]');
    const unplannedField = batchForm.querySelector('[data-activity-field="unplanned"]');
    const selectedCount = document.getElementById('selected-user-count');
    const userChoices = [...batchForm.querySelectorAll('input[name="facility_users"]')];
    const selectedType = () => typeRadios.find((radio) => radio.checked)?.value || '';
    const syncType = () => {
      const value = selectedType();
      [[plannedField, value !== 'planned'], [unplannedField, value !== 'unplanned']].forEach(([field, inactive]) => {
        if (!field) return;
        field.hidden = inactive;
        field.querySelectorAll('select,input,textarea').forEach((input) => { input.disabled = inactive; });
      });
    };
    const syncCount = () => {
      if (selectedCount) selectedCount.textContent = String(userChoices.filter((choice) => choice.checked).length);
    };
    typeRadios.forEach((radio) => radio.addEventListener('change', syncType));
    userChoices.forEach((choice) => choice.addEventListener('change', syncCount));
    document.getElementById('select-all-users')?.addEventListener('click', () => {
      userChoices.forEach((choice) => { choice.checked = true; });
      syncCount();
    });
    document.getElementById('clear-users')?.addEventListener('click', () => {
      userChoices.forEach((choice) => { choice.checked = false; });
      syncCount();
    });
    syncType();
    syncCount();
  }

  document.querySelectorAll('.activity-field--voice,.activity-field__heading').forEach((field) => {
    const slot = field.querySelector('.activity-voice-slot');
    const input = field.querySelector('textarea');
    const button = input?.parentElement?.querySelector('.a1-voice-input-focus');
    if (slot && button) {
      if (!button.querySelector('img')) {
        button.replaceChildren();
        const icon = document.createElement('img');
        icon.src = '/static/core/staff-activity/icons/mic.svg';
        icon.alt = '';
        const text = document.createElement('span');
        text.textContent = '入力欄へ';
        button.append(icon, text);
      }
      slot.append(button);
    }
  });
})();
