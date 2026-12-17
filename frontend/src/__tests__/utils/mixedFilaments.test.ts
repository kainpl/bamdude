/**
 * A plate's mixed filament as the plate lists show it (G01·Н §8): its components with
 * their colours and shares, a gradient's shares from the bottom to the top, and the
 * swatch – one colour, or a gradient from the colour it starts with to the one it ends with.
 */
import { describe, expect, it } from 'vitest';

import type { MixedFilament } from '../../types/plates';
import { mixParts, mixSwatch } from '../../utils/mixedFilaments';

const FILAMENTS = [
  { slot_id: 1, color: '#00AEEF', type: 'PLA' },
  { slot_id: 2, color: '#EC008CFF', type: 'PLA' },
];

function mix(overrides: Partial<MixedFilament> = {}): MixedFilament {
  return {
    slot: 3,
    type: 'PLA',
    colour: '#7F57BD',
    components: [1, 2],
    ratios: [0.35, 0.65],
    gradient: null,
    curve: '',
    per_part: false,
    ...overrides,
  };
}

describe('mixParts', () => {
  it('gives each component its colour and its share in whole percent', () => {
    expect(mixParts(mix(), FILAMENTS)).toEqual([
      { slot: 1, colour: '#00aeef', share: 35, bottom: null, top: null },
      { slot: 2, colour: '#ec008c', share: 65, bottom: null, top: null },
    ]);
  });

  it('keeps the shares at a hundred when rounding would not', () => {
    const parts = mixParts(mix({ components: [1, 2, 1], ratios: [0.3333, 0.3333, 0.3334] }), FILAMENTS);
    expect(parts.map((part) => part.share)).toEqual([33, 33, 34]);
    expect(parts.reduce((sum, part) => sum + (part.share ?? 0), 0)).toBe(100);
  });

  it('reads a gradient as the first component’s share at the bottom and at the top', () => {
    expect(mixParts(mix({ ratios: null, gradient: [0.9, 0.1] }), FILAMENTS)).toEqual([
      { slot: 1, colour: '#00aeef', share: null, bottom: 90, top: 10 },
      { slot: 2, colour: '#ec008c', share: null, bottom: 10, top: 90 },
    ]);
  });

  it('names a component the plate does not list without a colour', () => {
    expect(mixParts(mix({ components: [1, 5], ratios: null }), FILAMENTS)).toEqual([
      { slot: 1, colour: '#00aeef', share: null, bottom: null, top: null },
      { slot: 5, colour: null, share: null, bottom: null, top: null },
    ]);
  });
});

describe('mixSwatch', () => {
  it('is the mix’s own colour when it is no gradient', () => {
    expect(mixSwatch(mix(), FILAMENTS)).toBe('#7f57bd');
  });

  it('runs a gradient from the colour it starts with at the bottom to the one it ends with', () => {
    // 100 % of the first at the bottom, 100 % of the second at the top: the components themselves.
    expect(mixSwatch(mix({ ratios: null, gradient: [1, 0] }), FILAMENTS)).toBe(
      'linear-gradient(to top, #00aeef, #ec008c)',
    );
  });

  it('blends the components by their shares at each end', () => {
    expect(mixSwatch(mix({ ratios: null, gradient: [0.5, 0.5] }), FILAMENTS)).toBe(
      'linear-gradient(to top, #7657be, #7657be)',
    );
  });

  it('falls back to the mix’s colour when a component’s colour is not known', () => {
    expect(mixSwatch(mix({ components: [1, 7], ratios: null, gradient: [0.9, 0.1] }), FILAMENTS)).toBe('#7f57bd');
  });
});
