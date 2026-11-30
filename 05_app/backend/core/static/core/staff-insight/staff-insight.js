(() => {
  'use strict';

  const page = document.querySelector('[data-insight-page]');
  if (!page) return;

  const normalize = (value) => String(value || '').toLocaleLowerCase('ja').replace(/\s+/g, '');
  const search = page.querySelector('[data-insight-search]');
  const rows = [...page.querySelectorAll('[data-insight-user-row]')];
  const emptySearch = page.querySelector('[data-insight-search-empty]');
  const visibleCount = page.querySelector('[data-insight-visible-count]');
  const title = page.querySelector('[data-insight-list-title]');
  const dateField = page.querySelector('#insight-target-date');

  const updateSearch = () => {
    const query = normalize(search?.value);
    let count = 0;
    rows.forEach((row) => {
      const matched = normalize(row.dataset.search).includes(query);
      row.hidden = !matched;
      const dialogs = [...page.querySelectorAll('.insight-dialog')]
        .filter((dialog) => dialog.dataset.userId === row.dataset.userId);
      if (!matched) dialogs.forEach((dialog) => {
        if (dialog.open) dialog.close();
      });
      if (matched) count += 1;
    });
    if (visibleCount) visibleCount.textContent = `${count}名`;
    if (emptySearch) emptySearch.hidden = count !== 0;
  };

  if (search) search.addEventListener('input', updateSearch);

  if (dateField && title) {
    const [year, month, day] = dateField.value.split('-').map(Number);
    if (year && month && day) title.textContent = `${year}年${month}月${day}日の利用者一覧`;
  }

  const updateCreateForm = (dialog, clearNonMeal = false) => {
    const selected = dialog.querySelector('input[name="record_category"]:checked');
    const isMeal = selected?.value === '食事';
    const mealField = dialog.querySelector('[data-meal-field]');
    const mealSelect = mealField?.querySelector('select[name="meal_menu"]');
    if (mealField) mealField.hidden = !isMeal;
    if (mealSelect) {
      mealSelect.disabled = !isMeal;
      mealSelect.required = isMeal;
      if (!isMeal && clearNonMeal) mealSelect.value = '';
    }
    const noMeals = isMeal && mealSelect && mealSelect.options.length <= 1;
    const submit = dialog.querySelector('button[type="submit"]');
    if (submit) submit.disabled = Boolean(noMeals);
  };

  page.querySelectorAll('.insight-dialog').forEach((dialog) => {
    dialog.querySelectorAll('input[name="record_category"]').forEach((input) => {
      input.addEventListener('change', () => updateCreateForm(dialog, true));
    });
    const mealSelect = dialog.querySelector('select[name="meal_menu"]');
    if (mealSelect) mealSelect.addEventListener('change', () => updateCreateForm(dialog));
    if (dialog.querySelector('input[name="record_category"]')) updateCreateForm(dialog, true);
  });

  const micIcon = page.dataset.micIcon;
  page.querySelectorAll('textarea[name="content"]').forEach((field) => {
    const slot = page.querySelector(`[data-mic-for="${CSS.escape(field.id)}"]`);
    const helper = field.nextElementSibling;
    if (!slot || !helper?.classList.contains('a1-voice-input-focus')) return;
    helper.classList.add('insight-mic-button');
    helper.replaceChildren();
    if (micIcon) {
      const icon = document.createElement('img');
      icon.src = micIcon;
      icon.alt = '';
      helper.append(icon);
    }
    const label = document.createElement('span');
    label.textContent = '入力欄へ';
    helper.append(label);
    slot.append(helper);
  });

  const lastFocus = new WeakMap();
  document.addEventListener('click', (event) => {
    const close = event.target.closest('[data-dialog-close]');
    if (close) {
      close.closest('dialog')?.close();
      return;
    }
    const opener = event.target.closest('[data-dialog-open]');
    if (!opener) return;
    const dialog = document.getElementById(opener.dataset.dialogOpen);
    if (!dialog || dialog.open) return;
    lastFocus.set(dialog, opener);
    dialog.showModal();
    dialog.querySelector('.insight-close')?.focus();
  });

  document.querySelectorAll('.insight-dialog').forEach((dialog) => {
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) dialog.close();
    });
    dialog.addEventListener('close', () => {
      const opener = lastFocus.get(dialog);
      if (opener?.isConnected && !opener.closest('[hidden]')) opener.focus();
    });
    if (dialog.dataset.openOnLoad === 'true') {
      dialog.showModal();
      dialog.querySelector('.insight-close')?.focus();
    }
  });

  page.querySelectorAll('form[data-insight-submit]').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!form.reportValidity()) {
        event.preventDefault();
        return;
      }
      if (form.dataset.submitting === 'true') {
        event.preventDefault();
        return;
      }
      form.dataset.submitting = 'true';
      form.querySelectorAll('button[type="submit"]').forEach((button) => {
        button.disabled = true;
      });
    });
  });

  updateSearch();
})();
