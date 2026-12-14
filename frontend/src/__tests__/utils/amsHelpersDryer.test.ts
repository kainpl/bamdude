/** Which slots an AMS dryer heats, and a rack slot's bypass input (upstream #3892). */
import { describe, it, expect } from 'vitest';
import { isDryerSlot, rackExternalForSlot } from '../../utils/amsHelpers';

describe('isDryerSlot', () => {
  it('is every slot of an AMS 2 Pro or AMS HT', () => {
    expect(isDryerSlot({ module_type: 'n3f' }, 2)).toBe(true);
    expect(isDryerSlot({ module_type: 'n3s' }, 0)).toBe(true);
  });

  it('is no slot of an AMS without a dryer', () => {
    expect(isDryerSlot({ module_type: 'ams' }, 0)).toBe(false);
  });

  it("is a rack AMS's dryer slots only, and none before the unit reports them", () => {
    expect(isDryerSlot({ is_rack_ams: true, dryer_slots: [5, 7] }, 5)).toBe(true);
    expect(isDryerSlot({ is_rack_ams: true, dryer_slots: [5, 7] }, 4)).toBe(false);
    expect(isDryerSlot({ is_rack_ams: true, dryer_slots: null }, 5)).toBe(false);
  });
});

describe('rackExternalForSlot', () => {
  // Slot k feeds PrintTool k + 1, whose external input is 256 - (k + 1).
  const vt = [{ id: 251, tray_type: 'TPU' }, { id: 250, tray_type: '' }];

  it("finds the filament on the slot's hotend input", () => {
    expect(rackExternalForSlot(vt, 4)).toEqual({ id: 251, tray_type: 'TPU' });
  });

  it('finds nothing on an empty input or another hotend', () => {
    expect(rackExternalForSlot(vt, 5)).toBeUndefined();
    expect(rackExternalForSlot(vt, 0)).toBeUndefined();
    expect(rackExternalForSlot(null, 4)).toBeUndefined();
  });
});
