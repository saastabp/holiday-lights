import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { seasonFor, seasonLabel, seasonRange } from '../js/season.js';

const settings = JSON.parse(readFileSync(new URL('../../shared/settings.json', import.meta.url), 'utf8'));
// The same cases the Python tests use.
const cases = JSON.parse(readFileSync(new URL('../../shared/season-cases.json', import.meta.url), 'utf8'));

for (const { utc, season, case: name } of cases) {
  test(`season rule: ${name}`, () => {
    assert.equal(seasonFor(new Date(utc), settings.season.timezone, settings.season.startMonth), season);
  });
}

test('season range is newest first', () => {
  assert.deepEqual(seasonRange(2026, 2028), [2028, 2027, 2026]);
  assert.deepEqual(seasonRange(2026, 2026), [2026]);
});

test('season label', () => {
  assert.equal(seasonLabel(2026), '2026–27');
  assert.equal(seasonLabel(2099), '2099–00');
});
