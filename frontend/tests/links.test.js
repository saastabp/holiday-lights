import assert from 'node:assert/strict';
import { test } from 'node:test';

import { contains } from '../js/geo.js';
import { directionsUrl, pageUrlFor } from '../js/links.js';

test('directions use the Maps URLs dir action with an encoded place ID', () => {
  const url = new URL(directionsUrl(22.07, -159.32, 'ChIJ abc&x', 'driving'));
  assert.equal(url.origin + url.pathname, 'https://www.google.com/maps/dir/');
  assert.equal(url.searchParams.get('api'), '1');
  assert.equal(url.searchParams.get('destination'), '22.07,-159.32');
  assert.equal(url.searchParams.get('destination_place_id'), 'ChIJ abc&x');
  assert.equal(url.searchParams.get('travelmode'), 'driving');
});

test('page URL keeps the selection and only past seasons', () => {
  const base = 'https://kauaiholidaylights.com/?other=1';
  assert.equal(pageUrlFor(base, 'ChIJx', 2026, 2026), 'https://kauaiholidaylights.com/?other=1&d=ChIJx');
  assert.equal(pageUrlFor(base, null, 2025, 2026), 'https://kauaiholidaylights.com/?other=1&year=2025');
  assert.equal(
    pageUrlFor('https://kauaiholidaylights.com/?d=ChIJx&year=2025', null, 2026, 2026),
    'https://kauaiholidaylights.com/',
  );
});

test('bounds include edges and exclude Oʻahu', () => {
  const kauai = { south: 21.75, west: -160.3, north: 22.3, east: -159.25 };
  assert.ok(contains(kauai, 22.07, -159.32));
  assert.ok(contains(kauai, 22.3, -159.25));
  assert.ok(!contains(kauai, 21.3, -157.85));
});
