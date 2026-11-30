(() => {
  'use strict';

  const dialogs = new Map(
    Array.from(document.querySelectorAll('.water-dialog[id]')).map((dialog) => [dialog.id, dialog]),
  );
  let opener = null;

  const openDialog = (dialog, button) => {
    if (!dialog || typeof dialog.showModal !== 'function') return;
    opener = button || document.activeElement;
    if (!dialog.open) dialog.showModal();
    const firstControl = dialog.querySelector('input:not(:disabled), textarea:not(:disabled), button:not(:disabled)');
    firstControl?.focus({ preventScroll: true });
  };

  document.querySelectorAll('[data-open-water-dialog]').forEach((button) => {
    button.addEventListener('click', () => openDialog(dialogs.get(button.dataset.openWaterDialog), button));
  });

  document.querySelectorAll('[data-close-water-dialog]').forEach((button) => {
    button.addEventListener('click', () => button.closest('dialog')?.close());
  });

  dialogs.forEach((dialog) => {
    dialog.addEventListener('close', () => {
      if (opener && document.contains(opener) && !opener.disabled) opener.focus({ preventScroll: true });
      opener = null;
    });
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) dialog.close();
    });
    if (dialog.dataset.openOnLoad === 'true') openDialog(dialog, null);
  });

  const entryForm = document.querySelector('[data-water-entry-form]');
  if (entryForm) {
    const modeInputs = Array.from(entryForm.querySelectorAll('input[name="entry_type"]'));
    const noteOnly = modeInputs.find((input) => input.value === 'note_only');
    const cupsAndNote = modeInputs.find((input) => input.value === 'cups_and_note');
    const cupFields = entryForm.querySelector('[data-water-cup-fields]');
    const countInput = entryForm.querySelector('input[name="cup_count"]');
    const estimate = entryForm.querySelector('[data-water-estimate]');
    const cupMl = Number.parseInt(entryForm.dataset.cupMl || '', 10);
    const cupEnabled = entryForm.dataset.cupEnabled === 'true' && Number.isInteger(cupMl) && cupMl > 0;

    if (!cupEnabled && cupsAndNote) {
      cupsAndNote.disabled = true;
      cupsAndNote.checked = false;
      if (noteOnly) noteOnly.checked = true;
    }

    const updateEstimate = () => {
      const count = countInput?.valueAsNumber;
      const valid = cupEnabled && Number.isInteger(count) && count >= 1;
      if (estimate) estimate.textContent = valid ? `${count * cupMl} mL` : '—';
      const minus = entryForm.querySelector('[data-water-step="down"]');
      if (minus) minus.disabled = !valid || count <= 1;
    };

    const updateEntryMode = ({ initialize = false } = {}) => {
      const cupsSelected = Boolean(cupEnabled && cupsAndNote?.checked);
      if (cupFields) cupFields.hidden = !cupsSelected;
      if (countInput) {
        countInput.disabled = !cupsSelected;
        countInput.required = cupsSelected;
        if (cupsSelected && !initialize && (!Number.isInteger(countInput.valueAsNumber) || countInput.valueAsNumber < 1)) {
          countInput.value = '1';
        }
      }
      updateEstimate();
    };

    modeInputs.forEach((input) => input.addEventListener('change', () => updateEntryMode()));
    countInput?.addEventListener('input', updateEstimate);
    entryForm.querySelectorAll('[data-water-step]').forEach((button) => {
      button.addEventListener('click', () => {
        if (!countInput || countInput.disabled) return;
        const current = countInput.valueAsNumber;
        if (button.dataset.waterStep === 'down') {
          if (Number.isInteger(current) && current > 1) countInput.value = String(current - 1);
        } else if (!Number.isInteger(current) || current < 1) {
          countInput.value = '1';
        } else {
          countInput.value = String(current + 1);
        }
        countInput.dispatchEvent(new Event('input', { bubbles: true }));
      });
    });
    updateEntryMode({ initialize: true });

    const noteField = entryForm.querySelector('textarea[name="special_note"]');
    const micButton = entryForm.querySelector('.a1-voice-input-focus');
    const micSlot = entryForm.querySelector('[data-water-mic-slot]');
    if (micButton && micSlot && noteField) {
      const icon = document.createElement('img');
      icon.src = '/static/core/staff-water/assets/icons/mic.svg';
      icon.alt = '';
      micButton.replaceChildren(icon, document.createTextNode('入力欄へ'));
      micButton.setAttribute('aria-label', '特記事項の入力欄へフォーカスします。音声認識や保存は行いません。');
      micButton.addEventListener('click', () => noteField.focus());
      micSlot.append(micButton);
    }

    entryForm.addEventListener('submit', (event) => {
      const selected = entryForm.querySelector('input[name="entry_type"]:checked');
      if (selected?.value === 'note_only' && countInput) countInput.disabled = true;
      if (!cupEnabled && selected?.value === 'cups_and_note') {
        event.preventDefault();
        if (noteOnly) noteOnly.checked = true;
        updateEntryMode();
      }
    });
  }

  const detailDialog = dialogs.get('water-detail-dialog');
  document.querySelectorAll('[data-open-water-detail]').forEach((button) => {
    button.addEventListener('click', () => {
      if (!detailDialog) return;
      const setText = (selector, value, fallback = '—') => {
        const node = detailDialog.querySelector(selector);
        if (node) node.textContent = value || fallback;
      };
      const cups = button.dataset.cups;
      const cupMlValue = button.dataset.cupMl;
      setText('[data-detail-time]', button.dataset.time);
      setText('[data-detail-cups]', cups ? `${cups}杯` : '', '特記事項のみ');
      setText('[data-detail-amount]', cups && cupMlValue ? `${Number(cups) * Number(cupMlValue)}mL` : '', cups ? '—' : '集計対象外');
      setText('[data-detail-cup-ml]', cupMlValue ? `${cupMlValue}mL/杯` : '');
      setText('[data-detail-drink]', button.dataset.drink);
      setText('[data-detail-note]', button.dataset.note, 'なし');
      setText('[data-detail-recorder]', button.dataset.recorder);
      setText('[data-detail-confirmation]', button.dataset.confirmation);
      setText('[data-detail-publish]', button.dataset.publish);
      setText('[data-detail-confirmed-at]', button.dataset.confirmedAt);
      detailDialog.querySelector('[data-detail-status-row]').hidden = !button.dataset.confirmation;
      detailDialog.querySelector('[data-detail-publish-row]').hidden = !button.dataset.publish;
      detailDialog.querySelector('[data-detail-confirmed-row]').hidden = !button.dataset.confirmedAt;
      openDialog(detailDialog, button);
    });
  });

  const cancelDialog = dialogs.get('water-cancel-dialog');
  document.querySelectorAll('[data-open-water-cancel]').forEach((button) => {
    button.addEventListener('click', () => {
      if (!cancelDialog) return;
      const form = cancelDialog.querySelector('[data-water-cancel-form]');
      if (form) form.action = button.dataset.cancelUrl || '#';
      const amount = button.dataset.cups && button.dataset.cupMl
        ? `${button.dataset.cups}杯（${Number(button.dataset.cups) * Number(button.dataset.cupMl)}mL）`
        : '特記事項のみ';
      cancelDialog.querySelector('[data-cancel-summary]').textContent = `${button.dataset.time || ''}　${amount}`;
      openDialog(cancelDialog, button);
    });
  });

  document.querySelectorAll('[data-water-quick-form]').forEach((form) => {
    form.addEventListener('submit', () => {
      const button = form.querySelector('button[type="submit"]');
      if (button) {
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
      }
    });
  });
})();
