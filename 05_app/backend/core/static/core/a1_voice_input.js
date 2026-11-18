(() => {
  const fieldsByPage = {
    health: [
      ['textarea[name="special_note"]', '健康記録の特記事項'],
      ['textarea[name="confirmation_comment"]', '健康記録の確認コメント'],
    ],
    bath: [
      ['textarea[name="special_note"]', '入浴記録の特記事項'],
      ['textarea[name="not_performed_reason"]', '入浴記録の未実施理由'],
      ['textarea[name="confirmation_comment"]', '入浴記録の確認コメント'],
    ],
    meal: [
      ['textarea[name="special_note"]', '食事記録の特記事項'],
      ['textarea[name="confirmation_comment"], input[name="confirmation_comment"]', '食事記録の確認コメント'],
    ],
    activity: [
      ['textarea[name="supplement"]', '活動記録の活動内容補足'],
    ],
    observation: [
      ['textarea[name="content"]', '活動観察記録の記録内容'],
    ],
    insight: [
      ['textarea[name="content"]', '気づき記録の記録内容'],
    ],
    water: [
      ['textarea[name="special_note"]', '水分記録の特記事項'],
    ],
  };

  const main = document.querySelector('main[data-a1-voice-page]');
  const fields = main && fieldsByPage[main.dataset.a1VoicePage];
  if (!fields) return;

  fields.forEach(([selector, label]) => {
    document.querySelectorAll(selector).forEach((input) => {
      if (input.disabled || input.readOnly) return;

      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'a1-voice-input-focus';
      button.textContent = '🎤 入力欄へ';
      button.setAttribute(
        'aria-label',
        `${label}にフォーカスします。音声入力は端末のキーボードのマイクから開始してください。`,
      );
      button.addEventListener('click', () => input.focus());

      const insertionPoint = input.closest('label') || input;
      insertionPoint.insertAdjacentElement('afterend', button);
    });
  });
})();
