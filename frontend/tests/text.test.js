import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { charCount, charsLeft, normalizeText } from '../js/text.js';

const readJson = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const { limits } = readJson('../../shared/settings.json');
// The same cases the Python tests use, so the browser and the server clean text the same way.
const { cases } = readJson('../../shared/text-cases.json');

/** Expand the {U+XXXX} notation of shared/text-cases.json. */
const codePoints = (text) =>
  text.replace(/\{U\+([0-9A-F]{4,6})\}/g, (_, hex) => String.fromCodePoint(parseInt(hex, 16)));

for (const { case: name, input, expected } of cases) {
  test(`normalise: ${name}`, () => {
    assert.equal(normalizeText(codePoints(input)), codePoints(expected));
  });
}

test('characters are counted as code points of the cleaned text', () => {
  assert.equal(charCount('  a  b  '), 3);
  assert.equal(charCount(codePoints('{U+1F384}{U+1F384}')), 2);
});

test('note limit from the shared settings', () => {
  assert.equal(charsLeft('x'.repeat(limits.noteMaxChars), limits.noteMaxChars), 0);
  assert.equal(charsLeft('x'.repeat(limits.noteMaxChars + 1), limits.noteMaxChars), -1);
  assert.equal(charsLeft(`  ${'x'.repeat(limits.noteMaxChars)}  `, limits.noteMaxChars), 0);
});
