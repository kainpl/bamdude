import assert from 'node:assert/strict';
import { test } from 'node:test';

import { COMMON, commonEntryFor } from '../lib/sizes.mjs';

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
