import { test } from 'node:test';
import assert from 'node:assert/strict';

import { thresholdsFromCondition } from '../lib/media.mjs';

const widths = (text) => thresholdsFromCondition(text).filter((t) => t.axis === 'width').map((t) => t.px);

test('a lower bound switches at its own value, rounded up', () => {
  assert.deepEqual(widths('(min-width: 768px)'), [768]);
  assert.deepEqual(widths('(width >= 40rem)'), [640]);
  assert.deepEqual(widths('(min-width: 120.0625rem)'), [1921]);
  assert.deepEqual(widths('screen and (min-width: 48em)'), [768]);
});

test('an upper bound switches one pixel past it', () => {
  assert.deepEqual(widths('(max-width: 767px)'), [768]);
  assert.deepEqual(widths('(max-width: 39.99rem)'), [640]);
  assert.deepEqual(widths('(width <= 600px)'), [601]);
});

test('strict ranges switch where the comparison flips', () => {
  assert.deepEqual(widths('(width < 40rem)'), [640]);
  assert.deepEqual(widths('(width > 600px)'), [601]);
});

test('a double range has both ends, reversed operands included', () => {
  assert.deepEqual(widths('(400px <= width <= 700px)'), [400, 701]);
  assert.deepEqual(widths('(40rem <= width)'), [640]);
  assert.deepEqual(widths('(600px > width)'), [600]);
});

test('heights are reported on their own axis', () => {
  assert.deepEqual(thresholdsFromCondition('(min-height: 500px)'), [{ axis: 'height', px: 500 }]);
});

test('a list reports every member once', () => {
  assert.deepEqual(widths('(max-width: 500px), (min-width: 900px)'), [501, 900]);
  assert.deepEqual(widths('(min-width: 768px), (width >= 48rem)'), [768]);
  assert.deepEqual(widths('not all and (min-width: 768px)'), [768]);
});

test('conditions without a size, and sizes in other units, give nothing', () => {
  assert.deepEqual(thresholdsFromCondition('(hover: hover) and (pointer: fine)'), []);
  assert.deepEqual(thresholdsFromCondition('print'), []);
  assert.deepEqual(thresholdsFromCondition('(min-width: 50vw)'), []);
  assert.deepEqual(thresholdsFromCondition(''), []);
});
