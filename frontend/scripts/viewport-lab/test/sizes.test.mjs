import assert from 'node:assert/strict';
import { test } from 'node:test';

import { COMMON, SCALES, commonEntryFor, savedScale } from '../lib/sizes.mjs';

test('the frame at a common size names that entry', () => {
  assert.equal(commonEntryFor(375, 667)?.label, 'iPhone SE');
  assert.equal(commonEntryFor(1536, 864)?.label, 'Full HD at 125 %');
});

test('a rotated common size still names its entry', () => {
  assert.equal(commonEntryFor(667, 375)?.label, 'iPhone SE');
});

test('a size of its own names no entry', () => {
  assert.equal(commonEntryFor(1000, 700), null);
  assert.equal(commonEntryFor(376, 667), null);
});

test('an exact match wins over a rotated one', () => {
  // A size whose turned form is also on the list must name itself, not its turn.
  for (const size of COMMON) {
    assert.equal(commonEntryFor(size.width, size.height), size);
  }
});

test('no two entries share a size, so the list can show which one is on', () => {
  const seen = new Set();
  for (const { width, height } of COMMON) {
    const key = `${width}x${height}`;
    assert.ok(!seen.has(key), `${key} is listed twice`);
    seen.add(key);
  }
});

test('a saved scale is Fit or one of the listed ones', () => {
  assert.equal(savedScale({ scale: 'fit' }), 'fit');
  assert.equal(savedScale({ scale: 0.5 }), 0.5);
  // 67 % survives the trip through localStorage's JSON.
  assert.equal(savedScale(JSON.parse(JSON.stringify({ scale: 2 / 3 }))), 2 / 3);
  assert.equal(savedScale({ scale: 0.4 }), 'fit');
  assert.equal(savedScale({}), 'fit');
});

test("an older save's Fit switch becomes its scale", () => {
  assert.equal(savedScale({ fit: true }), 'fit');
  assert.equal(savedScale({ fit: false }), 1);
});

test('the scales run from 100 % down', () => {
  assert.equal(SCALES[0], 1);
  for (let i = 1; i < SCALES.length; i += 1) assert.ok(SCALES[i] < SCALES[i - 1]);
});
