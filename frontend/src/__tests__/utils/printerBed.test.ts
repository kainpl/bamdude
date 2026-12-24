import { describe, expect, it } from 'vitest';
import { bedOfPrinterValues } from '../../utils/printerBed';

describe('bedOfPrinterValues', () => {
  it('reads the corners of a flattened printer profile, a list or one string', () => {
    const a1m = { x: 180, y: 180, z: 180 };
    expect(bedOfPrinterValues({ printable_area: ['0x0', '180x0', '180x180', '0x180'], printable_height: '180' })).toEqual(a1m);
    expect(bedOfPrinterValues({ printable_area: '0x0, 180x0, 180x180, 0x180', printable_height: ['180'] })).toEqual(a1m);
  });

  it('takes the size of a bed whose origin is not 0', () => {
    expect(bedOfPrinterValues({ printable_area: ['-10x-5', '340x-5', '340x315', '-10x315'], printable_height: 325 })).toEqual({
      x: 350,
      y: 320,
      z: 325,
    });
  });

  it.each([undefined, {}, { printable_area: [] }, { printable_area: ['a', 'b', 'c'] }, { printable_area: ['0x0', '0x0', '0x0'] }])(
    'says nothing of a bed the profile does not give: %j',
    (values) => {
      expect(bedOfPrinterValues(values)).toBeNull();
    },
  );
});
