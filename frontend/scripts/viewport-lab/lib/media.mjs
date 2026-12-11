// Where a media condition flips, as the first whole CSS pixel on its other side.
//
// Shared by the panel (in the browser) and the tests (in Node), so it imports
// nothing. The lab never keeps its own list of breakpoints: it reads the
// conditions the running app actually uses and asks this module where each one
// switches.
//
// A boundary is the smallest whole width w at which the condition's answer for
// w differs from its answer for w − 1: `min-width: 768px` flips at 768,
// `max-width: 767px` at 768 too. Media conditions measure rem and em against
// the browser's initial font size (16px), never against the page's own.

const UNIT = { px: 1, rem: 16, em: 16 };
const FLIP = { '<': '>', '>': '<', '<=': '>=', '>=': '<=', '=': '=' };

function toPx(token) {
  const match = /^(-?\d*\.?\d+)(px|rem|em)$/i.exec(token.trim());
  if (!match) return null;
  // Rounded first so 39.99rem is 639.84, not 639.8399999…
  return Math.round(Number(match[1]) * UNIT[match[2].toLowerCase()] * 1e4) / 1e4;
}

/** Boundaries of `width OP value`. */
function boundaries(op, value) {
  switch (op) {
    case '>=':
    case '<':
      return [Math.ceil(value)];
    case '>':
    case '<=':
      return [Math.floor(value) + 1];
    case '=':
      return [Math.ceil(value), Math.floor(value) + 1];
    default:
      return [];
  }
}

function featureBoundaries(feature) {
  const plain = /^\s*(min|max)-(width|height)\s*:\s*(\S+)\s*$/i.exec(feature);
  if (plain) {
    const value = toPx(plain[3]);
    if (value === null) return [];
    const op = plain[1].toLowerCase() === 'min' ? '>=' : '<=';
    return boundaries(op, value).map((px) => ({ axis: plain[2].toLowerCase(), px }));
  }
  // Range syntax: `width >= 40rem`, `40rem <= width`, `400px <= width <= 700px`.
  const parts = feature.split(/(<=|>=|<|>|=)/).map((part) => part.trim());
  if (parts.length < 3) return [];
  const found = [];
  for (let i = 0; i < parts.length; i += 2) {
    const axis = parts[i].toLowerCase();
    if (axis !== 'width' && axis !== 'height') continue;
    const left = i >= 2 ? { op: FLIP[parts[i - 1]], value: toPx(parts[i - 2]) } : null;
    const right = i + 2 < parts.length ? { op: parts[i + 1], value: toPx(parts[i + 2]) } : null;
    for (const side of [left, right]) {
      if (!side || side.value === null) continue;
      for (const px of boundaries(side.op, side.value)) found.push({ axis, px });
    }
  }
  return found;
}

/**
 * Every width and height boundary of a media condition or media query list.
 * @param {string} text e.g. `screen and (min-width: 48em)` or `(width < 40rem)`
 * @returns {Array<{ axis: 'width' | 'height', px: number }>} in order of appearance, without repeats
 */
export function thresholdsFromCondition(text) {
  const seen = new Set();
  const result = [];
  for (const match of String(text ?? '').matchAll(/\(([^()]+)\)/g)) {
    for (const boundary of featureBoundaries(match[1])) {
      const key = `${boundary.axis}:${boundary.px}`;
      if (seen.has(key)) continue;
      seen.add(key);
      result.push(boundary);
    }
  }
  return result;
}
