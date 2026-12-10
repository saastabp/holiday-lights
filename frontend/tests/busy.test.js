import assert from 'node:assert/strict';
import { mock, test } from 'node:test';

import { showBusy } from '../js/busy.js';

const TEXT = { label: 'Checking…', slowHint: 'Still checking your note — this can take a few seconds.' };

// Stand-ins for a submit button in a form, and the hint under it: enough to see what showBusy changes.
function fakeButton() {
  const classes = new Set();
  const formAttributes = new Map();
  return {
    textContent: 'Add note',
    disabled: true,
    classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name) },
    classes,
    form: {
      setAttribute: (name, value) => formAttributes.set(name, value),
      removeAttribute: (name) => formAttributes.delete(name),
    },
    formAttributes,
  };
}

test('a busy button turns its wreath, says what is happening, and marks its form busy', () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    const button = fakeButton();
    const hint = { textContent: '' };
    const idle = showBusy(button, hint, TEXT);
    assert.equal(button.textContent, 'Checking…');
    assert.ok(button.classes.has('button--busy'));
    assert.equal(button.formAttributes.get('aria-busy'), 'true');
    // The hint waits, so a quick answer never shows it.
    mock.timers.tick(2999);
    assert.equal(hint.textContent, '');
    mock.timers.tick(1);
    assert.equal(hint.textContent, TEXT.slowHint);
    idle();
    assert.equal(button.textContent, 'Add note');
    assert.ok(!button.classes.has('button--busy'));
    assert.ok(!button.formAttributes.has('aria-busy'));
    assert.equal(hint.textContent, '');
    // Whether it can be pressed stays the caller's.
    assert.equal(button.disabled, true);
  } finally {
    mock.timers.reset();
  }
});

test('an answer before the hint is due means no hint appears later', () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    const hint = { textContent: '' };
    const idle = showBusy(fakeButton(), hint, TEXT);
    mock.timers.tick(500);
    idle();
    mock.timers.tick(10000);
    assert.equal(hint.textContent, '');
  } finally {
    mock.timers.reset();
  }
});
