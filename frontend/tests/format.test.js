import assert from 'node:assert/strict';
import { test } from 'node:test';

import { addedMessage, busyText, distanceLabel, notesLabel, picksHint } from '../js/format.js';

test('notes label counts in words', () => {
  assert.equal(notesLabel(0), 'No notes yet');
  assert.equal(notesLabel(1), '1 note');
  assert.equal(notesLabel(12), '12 notes');
});

test('the added message says when a note waits for a check', () => {
  assert.equal(addedMessage({ created: true, noteHeld: false }), 'Added! Your tree is on the map. Mahalo!');
  assert.equal(
    addedMessage({ created: true, noteHeld: true }),
    'Added! Your tree is on the map. Your note will appear after a quick check.',
  );
  assert.equal(
    addedMessage({ created: false, noteAdded: true, noteHeld: true }),
    'Already on the map — your note will appear after a quick check.',
  );
  assert.equal(
    addedMessage({ created: false, noteAdded: true, noteHeld: false }),
    'Already on the map — your note was added.',
  );
  assert.equal(addedMessage({ created: false, noteAdded: false, noteHeld: false }), 'Already on the map.');
});

test('a busy button says a note is being checked, and a plain add is being added', () => {
  assert.deepEqual(busyText(true), {
    label: 'Checking…',
    slowHint: 'Still checking your note — this can take a few seconds.',
  });
  assert.deepEqual(busyText(false), { label: 'Adding…', slowHint: 'Still adding — this can take a few seconds.' });
});

test('the photo hint counts the chosen photos, and says when the limit left some out', () => {
  assert.deepEqual(picksHint(0, 3, false), { text: 'Up to 3. They appear after a quick check.', isError: false });
  assert.deepEqual(picksHint(2, 3, false), {
    text: '2 of 3 chosen. They appear after a quick check.',
    isError: false,
  });
  assert.deepEqual(picksHint(3, 3, true), {
    text: "Up to 3 photos at a time, so the rest weren't added.",
    isError: true,
  });
});

test('distance label rounds to whole metres', () => {
  assert.equal(distanceLabel(11.4), '11 m away');
  assert.equal(distanceLabel(29.6), '30 m away');
  assert.equal(distanceLabel(0.3), 'here');
});
