(() => {
  const popover = document.querySelector('[data-sa-popover]');
  if (popover) {
    const trigger = popover.querySelector('button[aria-controls]');
    const panel = document.getElementById(trigger?.getAttribute('aria-controls') || '');
    const count = popover.querySelector('[data-sa-selected-count]');
    const checks = [...popover.querySelectorAll('input[type="checkbox"]')];
    const updateCount = () => {
      const selected = checks.filter((item) => item.checked).length;
      if (count) count.textContent = selected ? `(${selected})` : '';
    };
    const close = () => {
      if (!panel || panel.hidden) return;
      panel.hidden = true;
      trigger?.setAttribute('aria-expanded', 'false');
    };
    const open = () => {
      if (!panel) return;
      panel.hidden = false;
      trigger?.setAttribute('aria-expanded', 'true');
      const rect = trigger.getBoundingClientRect();
      const width = Math.min(310, window.innerWidth - 24);
      panel.style.position = 'fixed';
      panel.style.width = `${width}px`;
      panel.style.left = `${Math.max(12, Math.min(rect.left, window.innerWidth - width - 12))}px`;
      panel.style.top = `${Math.max(12, Math.min(rect.bottom + 6, window.innerHeight - Math.min(panel.offsetHeight, window.innerHeight - 24) - 12))}px`;
    };
    trigger?.addEventListener('click', () => panel?.hidden ? open() : close());
    panel?.querySelector('[data-sa-close]')?.addEventListener('click', close);
    checks.forEach((item) => item.addEventListener('change', updateCount));
    document.addEventListener('pointerdown', (event) => {
      if (!popover.contains(event.target)) close();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') close();
    });
    window.addEventListener('resize', close);
    window.addEventListener('scroll', close, true);
    updateCount();
  }

  const roleSelect = document.querySelector('#id_permission_role');
  const roleCards = [...document.querySelectorAll('[data-role-summary]')];
  const roleSummaryEmpty = document.querySelector('[data-sa-role-summary-empty]');
  const updateRoleSummary = () => {
    const value = roleSelect?.value || '';
    let found = false;
    roleCards.forEach((card) => {
      const selected = card.dataset.roleSummary === value;
      card.hidden = !selected;
      found = found || selected;
    });
    if (roleSummaryEmpty) roleSummaryEmpty.hidden = found;
  };
  roleSelect?.addEventListener('change', updateRoleSummary);
  updateRoleSummary();

  const credentialForm = document.querySelector('[data-staff-credential-form]');
  if (credentialForm) {
    const actionSelect = credentialForm.querySelector('[name="credential_action"]');
    const deliveryOnly = [...credentialForm.querySelectorAll('[data-credential-delivery-only]')];
    const revokeNote = credentialForm.querySelector('[data-credential-revoke-note]');
    const confirmationText = credentialForm.querySelector('.sa-confirm > span');
    const updateCredentialFields = () => {
      const revoking = actionSelect?.value === 'revoke';
      deliveryOnly.forEach((field) => {
        field.hidden = revoking;
        if (revoking) {
          const control = field.querySelector('select, input, textarea');
          if (control) control.value = '';
        }
      });
      if (revokeNote) revokeNote.hidden = !revoking;
      if (confirmationText) {
        confirmationText.firstChild.textContent = revoking
          ? '対象職員・失効理由・認証情報の利用不能化を確認しました'
          : '対象者・本人確認・受取権限・操作内容を確認しました';
      }
    };
    actionSelect?.addEventListener('change', updateCredentialFields);
    updateCredentialFields();
  }

  const dialog = document.querySelector('[data-sa-duplicate-dialog]');
  if (dialog) {
    const closeDialog = () => {
      if (dialog.open && typeof dialog.close === 'function') dialog.close();
      else dialog.removeAttribute('open');
    };
    dialog.querySelectorAll('[data-sa-dialog-close]').forEach((button) => button.addEventListener('click', closeDialog));
    if (dialog.hasAttribute('open') && typeof dialog.showModal === 'function') {
      dialog.removeAttribute('open');
      dialog.showModal();
    }
  }
})();
