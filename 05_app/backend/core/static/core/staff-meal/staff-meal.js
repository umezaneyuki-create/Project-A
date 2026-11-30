(() => {
  const page = document.querySelector('[data-meal-page]');
  if (!page) return;

  const tabs = [...page.querySelectorAll('[data-meal-tab]')];
  const panels = [...page.querySelectorAll('[data-meal-panel]')];
  const activateTab = (id, focus = false) => {
    tabs.forEach((tab) => {
      const active = tab.dataset.mealTab === id;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      if (active && focus) tab.focus();
    });
    panels.forEach((panel) => { panel.hidden = panel.dataset.mealPanel !== id; });
    const url = new URL(window.location.href);
    url.searchParams.set('menu_id', id);
    window.history.replaceState({}, '', url);
  };

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => activateTab(tab.dataset.mealTab));
    tab.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
        : (index + (event.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length;
      activateTab(tabs[next].dataset.mealTab, true);
    });
  });

  let returnFocus = null;
  const formState = (dialog) => [...dialog.querySelectorAll('input:not([type=hidden]),select,textarea')]
    .map((field) => `${field.name}:${field.value}`).join('|');
  const dialogs = [...page.querySelectorAll('dialog.meal-editor')];
  dialogs.forEach((dialog) => { dialog.dataset.initialState = formState(dialog); });

  page.addEventListener('click', (event) => {
    const openButton = event.target.closest('[data-open-editor]');
    if (openButton) {
      const dialog = document.getElementById(openButton.dataset.openEditor);
      if (!dialog || typeof dialog.showModal !== 'function') return;
      dialogs.forEach((other) => { if (other.open && other !== dialog) other.close(); });
      returnFocus = openButton;
      dialog.showModal();
      const firstControl = dialog.querySelector('select,textarea,input:not([type=hidden]),button');
      if (firstControl) firstControl.focus();
      return;
    }
    const closeButton = event.target.closest('[data-close-editor]');
    if (closeButton) {
      const dialog = closeButton.closest('dialog');
      if (!dialog) return;
      if (formState(dialog) !== dialog.dataset.initialState
          && !window.confirm('入力中の内容を破棄して閉じますか？')) return;
      dialog.close();
      if (returnFocus && returnFocus.isConnected) returnFocus.focus();
      return;
    }
    const focusButton = event.target.closest('[data-focus-target]');
    if (focusButton) {
      const input = document.getElementById(focusButton.dataset.focusTarget);
      if (input) input.focus();
    }
  });

  dialogs.forEach((dialog) => {
    dialog.addEventListener('cancel', (event) => {
      if (formState(dialog) === dialog.dataset.initialState) return;
      event.preventDefault();
      if (window.confirm('入力中の内容を破棄して閉じますか？')) dialog.close();
    });
    dialog.addEventListener('close', () => {
      if (returnFocus && returnFocus.isConnected) returnFocus.focus();
    });
    if (dialog.querySelector('[data-open-on-load="true"]') && typeof dialog.showModal === 'function') {
      dialog.showModal();
      const textarea = dialog.querySelector('textarea');
      if (textarea) textarea.focus();
    }
  });

  page.querySelectorAll('[data-meal-create-form]').forEach((form) => {
    const button = form.querySelector('[data-save-meal]');
    const requiredFields = [...form.querySelectorAll('select[required]')];
    const updateReady = () => {
      if (button) button.disabled = !requiredFields.length || requiredFields.some((field) => !field.value);
    };
    requiredFields.forEach((field) => field.addEventListener('change', updateReady));
    updateReady();
  });

  page.querySelectorAll('.meal-create-form,.meal-edit-form').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!form.reportValidity()) {
        event.preventDefault();
        return;
      }
      const submit = form.querySelector('button[type=submit]');
      if (submit) {
        submit.disabled = true;
        submit.setAttribute('aria-busy', 'true');
      }
    });
  });
})();
