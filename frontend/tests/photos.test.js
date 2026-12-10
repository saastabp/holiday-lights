import assert from 'node:assert/strict';
import { test } from 'node:test';

import { photosLabel } from '../js/format.js';
import { fitWithin } from '../js/image-size.js';
import { mediaUrl } from '../js/links.js';
import { addPicks } from '../js/photo-picks.js';
import { isOverdue, shouldPoll } from '../js/polling.js';

const MAX_EDGE = 2048;

test('a large photo shrinks to the long edge, keeping its shape', () => {
  assert.deepEqual(fitWithin(4032, 3024, MAX_EDGE), { width: 2048, height: 1536 });
  assert.deepEqual(fitWithin(3024, 4032, MAX_EDGE), { width: 1536, height: 2048 });
  assert.deepEqual(fitWithin(5000, 5000, MAX_EDGE), { width: 2048, height: 2048 });
});

test('a small photo is never enlarged', () => {
  assert.deepEqual(fitWithin(800, 600, MAX_EDGE), { width: 800, height: 600 });
  assert.deepEqual(fitWithin(2048, 10, MAX_EDGE), { width: 2048, height: 10 });
});

test('the result stays inside the limit and at least one pixel', () => {
  for (const [width, height] of [
    [4033, 3025],
    [9999, 7],
    [2049, 2049],
    [12345, 6789],
  ]) {
    const size = fitWithin(width, height, MAX_EDGE);
    assert.ok(size.width <= MAX_EDGE && size.height <= MAX_EDGE, `${width}x${height}`);
    assert.ok(size.width >= 1 && size.height >= 1, `${width}x${height}`);
  }
});

test('photo paths resolve against the API origin and name no other host', () => {
  const thumb = '/photos/2026/ChIJx/abc-thumb.jpg';
  assert.equal(
    mediaUrl(thumb, '/api', 'https://kauaiholidaylights.com/?d=ChIJx'),
    'https://kauaiholidaylights.com/photos/2026/ChIJx/abc-thumb.jpg',
  );
  assert.equal(
    mediaUrl(thumb, 'https://d123.cloudfront.net/api', 'http://localhost:8000/'),
    'https://d123.cloudfront.net/photos/2026/ChIJx/abc-thumb.jpg',
  );
  assert.equal(mediaUrl('//evil.example/x.jpg', '/api', 'https://kauaiholidaylights.com/'), null);
  assert.equal(mediaUrl('https://evil.example/x.jpg', '/api', 'https://kauaiholidaylights.com/'), null);
});

test('the panel polls only for recent uploads that are being checked', () => {
  const now = 1_000_000;
  const windowMs = 60000;
  const checking = (sentAgoMs) => ({ status: 'checking', sentAt: now - sentAgoMs });
  assert.equal(shouldPoll([], now, windowMs), false);
  assert.equal(shouldPoll([checking(5000)], now, windowMs), true);
  // Not yet sent, failed, or still uploading: nothing to look for.
  assert.equal(shouldPoll([{ status: 'uploading', sentAt: null }], now, windowMs), false);
  assert.equal(shouldPoll([{ status: 'failed', sentAt: now - 1000 }], now, windowMs), false);
  // The window ends a minute after the upload: an owner's review can take hours.
  assert.equal(shouldPoll([checking(windowMs - 1)], now, windowMs), true);
  assert.equal(shouldPoll([checking(windowMs)], now, windowMs), false);
  // The newest upload being checked keeps it going.
  assert.equal(shouldPoll([checking(windowMs * 2), checking(1000)], now, windowMs), true);
});

test('a check outlasting the polling window is overdue, and only then', () => {
  const now = 1_000_000;
  const windowMs = 60000;
  const sent = (status, agoMs) => ({ status, sentAt: now - agoMs });
  assert.equal(isOverdue(sent('checking', windowMs - 1), now, windowMs), false);
  assert.equal(isOverdue(sent('checking', windowMs), now, windowMs), true);
  // Exactly when polling stops: one or the other, never both or neither.
  for (const agoMs of [0, windowMs - 1, windowMs, windowMs * 3]) {
    const upload = sent('checking', agoMs);
    assert.notEqual(isOverdue(upload, now, windowMs), shouldPoll([upload], now, windowMs), `${agoMs}`);
  }
  // Only uploads being checked can be overdue.
  assert.equal(isOverdue(sent('failed', windowMs * 2), now, windowMs), false);
  assert.equal(isOverdue({ status: 'uploading', sentAt: null }, now, windowMs), false);
});

/**
 * A chosen file as the pick rule sees it. A phone's camera names every shot the same, so only the size
 * and time tell them apart.
 * @param {number} size
 * @param {number} lastModified
 * @returns {{name: string, size: number, lastModified: number}}
 */
function shot(size, lastModified) {
  return { name: 'image.jpg', size, lastModified };
}

test('each choice adds to the photo list, in order, up to the limit', () => {
  const [first, second, third, fourth] = [shot(100, 1), shot(200, 2), shot(300, 3), shot(400, 4)];
  // One at a time, as with a phone's camera: nothing chosen earlier is lost.
  const once = addPicks([], [first], 3);
  const twice = addPicks(once.picks, [second], 3);
  assert.deepEqual(twice, { picks: [first, second], overLimit: 0 });
  // Past the limit, the first that fit are kept and the rest counted.
  const full = addPicks(twice.picks, [third, fourth], 3);
  assert.deepEqual(full, { picks: [first, second, third], overLimit: 1 });
  // A full list takes nothing more.
  assert.deepEqual(addPicks(full.picks, [shot(500, 5)], 3), { picks: full.picks, overLimit: 1 });
});

test('a photo already in the list is not added again', () => {
  const first = shot(100, 1);
  const again = { ...first };
  assert.deepEqual(addPicks([first], [again], 3), { picks: [first], overLimit: 0 });
  // A repeat is skipped, not counted against the limit, even when the list is full.
  const full = [first, shot(200, 2), shot(300, 3)];
  assert.deepEqual(addPicks(full, [again], 3), { picks: full, overLimit: 0 });
  // The same name alone isn't a repeat.
  assert.equal(addPicks([first], [shot(100, 2)], 3).picks.length, 2);
});

test('photo count label is empty for none', () => {
  assert.equal(photosLabel(0), '');
  assert.equal(photosLabel(1), '1 photo');
  assert.equal(photosLabel(3), '3 photos');
});
