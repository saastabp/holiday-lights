import assert from 'node:assert/strict';
import { test } from 'node:test';

import { distanceLabel, notesLabel } from '../js/format.js';

test('notes label counts in words', () => {
  assert.equal(notesLabel(0), 'No notes yet');
  assert.equal(notesLabel(1), '1 note');
  assert.equal(notesLabel(12), '12 notes');
});

test('distance label rounds to whole metres', () => {
  assert.equal(distanceLabel(11.4), '11 m away');
  assert.equal(distanceLabel(29.6), '30 m away');
  assert.equal(distanceLabel(0.3), 'here');
});
