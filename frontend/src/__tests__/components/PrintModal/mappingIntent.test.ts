// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { handSetSeed, mappingWithManualChoices, targetHasManualMapping } from '../../../components/PrintModal/mappingIntent';
const base = { printerCount: 2, multiPlate: false, plateId: 1, manual: { 1: 0 }, byPlate: {}, storedPinned: false };
describe('manual intent belongs to one target', () => {
  it('keeps an explicitly rejected tray in the request for authoritative validation', () => {
    expect(mappingWithManualChoices([-1, -1, -1], { 3: 254 })).toEqual([-1, -1, 254]);
    expect(mappingWithManualChoices(undefined, { 3: 254 })).toEqual([-1, -1, 254]);
    expect(mappingWithManualChoices(undefined, {})).toBeUndefined();
  });
  it('does not pin another default or auto-configured printer from a global map', () => {
    expect(targetHasManualMapping(base)).toBe(false);
    expect(targetHasManualMapping({ ...base, config: { useDefault: false, autoConfigured: true, manualMappings: { 1: 2 } } })).toBe(false);
    expect(targetHasManualMapping({ ...base, config: { useDefault: false, autoConfigured: false, manualMappings: { 1: 2 } } })).toBe(true);
  });
  it('a printer whose last hand-set slot was undone is automatic again (G03 R7-L2)', () => {
    expect(targetHasManualMapping({ ...base, config: {
      useDefault: false, autoConfigured: false, manualMappings: {}, seedMapping: [3, 1] } })).toBe(false);
  });
  it('keeps a stored pin when editing without a new selection', () => {
    expect(targetHasManualMapping({ ...base, printerCount: 1, manual: {}, storedPinned: true })).toBe(true);
  });
  it('does not leak a pin between plates or emit a phantom multi-plate fan-out pin', () => {
    const plates = { ...base, printerCount: 1, multiPlate: true, byPlate: { 1: { 1: 0 } } };
    expect(targetHasManualMapping(plates)).toBe(true);
    expect(targetHasManualMapping({ ...plates, plateId: 2 })).toBe(false);
    expect(targetHasManualMapping({ ...plates, printerCount: 2 })).toBe(false);
  });
});
describe('a hand-set slot keeps the shown plan for the rest (G03 R6-M1, R7-L2)', () => {
  it('takes what the panel showed at the first slot set by hand', () => {
    const shown = [3, 1];
    const seed = handSetSeed({}, undefined, { 2: 0 }, shown);
    expect(seed).toEqual([3, 1]);
    expect(seed).not.toBe(shown);
    // What goes out: the person's slot over the plan, the rest as shown.
    expect(mappingWithManualChoices(seed, { 2: 0 })).toEqual([3, 0]);
  });
  it('keeps the first plan while a slot is still set, whatever the panel shows since', () => {
    // A pinned target's preview echoes the pinned mapping: it is no new plan.
    expect(handSetSeed({ 2: 0 }, [3, 1], { 2: 0, 1: 4 }, [3, 0])).toEqual([3, 1]);
  });
  it('is gone with the last hand-set slot, so the target is automatic again', () => {
    expect(handSetSeed({ 2: 0 }, [3, 1], {}, [3, 0])).toBeUndefined();
  });
  it('without a plan from the server there is none, and the provisional match fills the rest', () => {
    expect(handSetSeed({}, undefined, { 2: 0 }, null)).toBeUndefined();
    const provisional = [5, 5];
    const seed = handSetSeed({}, undefined, { 2: 0 }, undefined);
    expect(seed).toBeUndefined();
    expect(mappingWithManualChoices(seed ?? provisional, { 2: 0 })).toEqual([5, 0]);
  });
  it('a row opened with its pinned trays has every slot of its own already', () => {
    expect(handSetSeed({ 1: 3, 2: 1 }, undefined, { 1: 3, 2: 0 }, [3, 1])).toBeUndefined();
  });
});
