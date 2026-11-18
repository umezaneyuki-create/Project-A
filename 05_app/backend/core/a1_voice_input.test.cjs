const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static', 'core', 'a1_voice_input.js'), 'utf8');

function mount(page, fields) {
  const main = { dataset: { a1VoicePage: page } };
  const form = { submitCount: 0 };
  const targets = fields.map(({ name, value = '', disabled = false, readOnly = false }) => ({
    name,
    value,
    disabled,
    readOnly,
    form,
    focusCount: 0,
    focus() { this.focusCount += 1; },
    closest() { return null; },
    insertAdjacentElement(_position, element) { this.button = element; element.form = form; },
  }));
  const document = {
    querySelector(selector) {
      return selector === 'main[data-a1-voice-page]' ? main : null;
    },
    querySelectorAll(selector) {
      const names = [...selector.matchAll(/name="([^"]+)"/g)].map((match) => match[1]);
      return targets.filter((target) => names.includes(target.name));
    },
    createElement(tagName) {
      assert.equal(tagName, 'button');
      return {
        type: '',
        listeners: {},
        setAttribute(name, value) { this[name] = value; },
        addEventListener(name, handler) { this.listeners[name] = handler; },
        click() {
          this.listeners.click({});
          if (this.type !== 'button') this.form.submitCount += 1;
        },
      };
    },
  };
  vm.runInNewContext(source, { document });
  return { targets, form };
}

test('voice buttons focus only the matching field and preserve existing text', () => {
  for (const [page, name] of [
    ['bath', 'special_note'], ['meal', 'special_note'], ['activity', 'supplement'],
    ['observation', 'content'], ['insight', 'content'], ['health', 'special_note'],
    ['health', 'confirmation_comment'], ['water', 'special_note'],
  ]) {
    const { targets, form } = mount(page, [{ name, value: '入力済みの文章' }]);
    const target = targets[0];
    assert.equal(target.button.type, 'button');
    target.button.click();
    assert.equal(target.focusCount, 1);
    assert.equal(target.value, '入力済みの文章');
    assert.equal(form.submitCount, 0);
  }
});

test('bath and meal confirmation comments receive the same focus-only control', () => {
  for (const [page, name] of [['bath', 'confirmation_comment'], ['meal', 'confirmation_comment']]) {
    const { targets } = mount(page, [{ name, value: '確認コメント' }]);
    targets[0].button.click();
    assert.equal(targets[0].focusCount, 1);
    assert.equal(targets[0].value, '確認コメント');
  }
});

test('disabled and read-only inputs are not given voice controls', () => {
  const { targets } = mount('bath', [
    { name: 'special_note', disabled: true },
    { name: 'not_performed_reason', readOnly: true },
  ]);
  assert.equal(targets.every((target) => target.button === undefined), true);
});

test('unsupported pages and fields are left untouched', () => {
  const { targets } = mount('meal', [{ name: 'meal_amount', value: '既存値' }]);
  assert.equal(targets[0].button, undefined);
  assert.equal(targets[0].value, '既存値');
});
