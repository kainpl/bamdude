import { describe, expect, it } from 'vitest';
import { sidecarAtLeast } from '../../utils/sidecarVersion';

describe('sidecarAtLeast', () => {
  it.each([
    ['1.8.0', '1.8.0', true],
    ['1.10.0', '1.8.0', true], // by numbers, not by letters
    ['1.8.1', '1.8.0', true],
    ['2.0.0', '1.8.3', true],
    ['1.7.9', '1.8.0', false],
    ['1.8.0', '1.8.1', false],
    ['1.99.99', '2.0.0', false],
    [null, '1.1.0', false],
    [undefined, '1.1.0', false],
  ])('%s against %s', (version, needed, answer) => {
    expect(sidecarAtLeast(version, needed)).toBe(answer);
  });

  it('does not fail on the whole number of a server not restarted since its update', () => {
    expect(sidecarAtLeast(9 as unknown as string, '1.3.0')).toBe(true);
  });
});
