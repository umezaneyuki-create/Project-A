(() => {
  document.querySelectorAll('.bath-theme .a1-voice-input-focus').forEach((button) => {
    const icon = document.createElement('img');
    icon.src = '/static/core/staff-bath/icons/microphone.svg';
    icon.alt = '';
    button.replaceChildren(icon, document.createTextNode('入力欄へ'));
  });

  const moveVoiceButton = (form, fieldName, slotName) => {
    const slot = form.querySelector(`[data-bath-voice-slot="${slotName}"]`);
    const voiceLabels = {
      not_performed_reason: '入浴記録の未実施理由',
      special_note: '入浴記録の特記事項',
    };
    const label = voiceLabels[fieldName];
    if (!label || !slot) return;
    const button = Array.from(form.querySelectorAll('.a1-voice-input-focus')).find((candidate) => (
      candidate.getAttribute('aria-label')?.startsWith(`${label}にフォーカスします。`)
    ));
    if (button && button.parentElement !== slot) slot.append(button);
  };

  const forms = document.querySelectorAll('[data-bath-form]');
  forms.forEach((form) => {
    const statusInputs = form.querySelectorAll('input[name="implementation_status"]');
    const performedGroup = form.querySelector('[data-bath-performed-group]');
    const notPerformedGroup = form.querySelector('[data-bath-not-performed-group]');
    const skinInputs = form.querySelectorAll('input[name="skin_status"]');
    const specialNote = form.querySelector('[name="special_note"]');
    const requirementLabel = form.querySelector('[data-bath-note-requirement]');

    moveVoiceButton(form, 'not_performed_reason', 'not-performed');
    moveVoiceButton(form, 'special_note', 'special-note');
    moveVoiceButton(form, 'not_performed_reason', 'not-performed-edit');
    moveVoiceButton(form, 'special_note', 'special-note-edit');

    const setGroup = (group, show) => {
      if (!group) return;
      const keepForErrors = group.dataset.hasErrors === 'true';
      const visible = show || keepForErrors;
      group.hidden = !visible;
      group.querySelectorAll('input, select, textarea').forEach((control) => {
        control.disabled = !visible;
      });
      group.querySelectorAll('.a1-voice-input-focus').forEach((button) => {
        button.hidden = !visible;
      });
    };

    const update = () => {
      const selected = form.querySelector('input[name="implementation_status"]:checked');
      const value = selected ? selected.value : '';
      setGroup(performedGroup, value === '実施');
      setGroup(notPerformedGroup, value === '未実施');
      if (form.hasAttribute('data-bath-new-entry') && specialNote) {
        const skin = form.querySelector('input[name="skin_status"]:checked');
        const required = Boolean(skin && skin.value === '異常あり');
        if (requirementLabel) {
          requirementLabel.textContent = required ? '必須' : '任意';
          requirementLabel.classList.toggle('is-required', required);
        }
        specialNote.required = required;
        specialNote.setAttribute('aria-required', String(required));
        specialNote.placeholder = required ? '皮膚の状態などを入力してください' : '必要な場合に入力してください';
      }
    };

    statusInputs.forEach((input) => input.addEventListener('change', update));
    skinInputs.forEach((input) => input.addEventListener('change', update));
    update();
  });
})();
