/**
 * A file prepared for another printer keeps its process quality (upstream #4085).
 *
 * The 3MF names "0.16mm High Quality @BBL X1C", which does not fit an H3C; the dialog then took
 * the preset nearest 0.20 mm, "0.20mm Standard @BBL H3C", although the H3C's own 0.16mm High
 * Quality was in the list.
 */
import { describe, expect, it } from 'vitest';

import type { UnifiedPreset, UnifiedPresetsBySlot, UnifiedPresetsResponse } from '../../api/client';
import { pickProcessDefault, pickProcessForField } from '../../utils/slicePresetPicker';
import { buildCompatibilityIndex } from '../../utils/slicerPrinterMatch';

const index = buildCompatibilityIndex({
  'Bambu Lab X1 Carbon': 'X1C',
  'Bambu Lab H3C': 'H3C',
});

const X1C = 'Bambu Lab X1 Carbon 0.4 nozzle';
const H3C = 'Bambu Lab H3C 0.4 nozzle';

const empty = (): UnifiedPresetsBySlot => ({ printer: [], process: [], filament: [] });

function processes(entries: Array<[string, string]>, tier: 'standard' | 'local' = 'standard'): UnifiedPresetsResponse {
  const list = entries.map(([name, printer]) => ({
    id: name,
    name,
    source: tier,
    compatible_printers: [printer],
  })) as UnifiedPreset[];
  return {
    orca_cloud: empty(),
    cloud: empty(),
    local: empty(),
    standard: empty(),
    cloud_status: 'ok',
    orca_cloud_status: 'ok',
    [tier]: { ...empty(), process: list },
  };
}

const BUNDLE: Array<[string, string]> = [
  ['0.08mm Extra Fine @BBL H3C', H3C],
  ['0.12mm Fine @BBL H3C', H3C],
  ['0.16mm High Quality @BBL H3C', H3C],
  ['0.16mm Optimal @BBL H3C', H3C],
  ['0.20mm Standard @BBL H3C', H3C],
  ['0.24mm Draft @BBL H3C', H3C],
  ['0.16mm High Quality @BBL X1C', X1C],
  ['0.20mm Standard @BBL X1C', X1C],
];

const std = (id: string) => ({ source: 'standard', id });

describe('pickProcessDefault for a file prepared for another printer (#4085)', () => {
  it('takes the same process for the selected printer', () => {
    const pick = pickProcessDefault(processes(BUNDLE), H3C, index, '0.16mm High Quality @BBL X1C');
    expect(pick).toEqual(std('0.16mm High Quality @BBL H3C'));
  });

  it('tells presets of one layer height apart by the name', () => {
    const pick = pickProcessDefault(processes(BUNDLE), H3C, index, '0.16mm Optimal @BBL X1C');
    expect(pick).toEqual(std('0.16mm Optimal @BBL H3C'));
  });

  it('a name that says a nozzle size is the same process', () => {
    const presets = processes([
      ['0.20mm Standard @BBL H3C', H3C],
      ['0.20mm Strength @BBL H3C', H3C],
    ]);
    const pick = pickProcessDefault(presets, H3C, index, '0.20mm Strength @BBL X1C 0.6 nozzle');
    expect(pick).toEqual(std('0.20mm Strength @BBL H3C'));
  });

  it("without the same name, the preset nearest the file's layer height", () => {
    const presets = processes([
      ['0.12mm Fine @BBL H3C', H3C],
      ['0.16mm Optimal @BBL H3C', H3C],
      ['0.20mm Standard @BBL H3C', H3C],
    ]);
    const pick = pickProcessDefault(presets, H3C, index, '0.16mm High Quality @BBL X1C');
    expect(pick).toEqual(std('0.16mm Optimal @BBL H3C'));
  });

  it("a source's own preset of another height does not stand in the way of a nearer one", () => {
    const presets = processes([
      ['0.16mm Optimal @BBL H3C', H3C],
      ['0.20mm Standard @BBL H3C', H3C],
    ]);
    const mine = (name: string) =>
      ({ id: name, name, source: 'local', compatible_printers: [H3C] }) as UnifiedPreset;
    presets.local.process = [mine('0.08mm Mine')];
    const from = (name: string | null) => pickProcessDefault(presets, H3C, index, name);
    expect(from('0.16mm High Quality @BBL X1C')).toEqual(std('0.16mm Optimal @BBL H3C'));
    // One as near is the source's own, and a file that says no height keeps to the sources' order.
    expect(from(null)).toEqual({ source: 'local', id: '0.08mm Mine' });
    presets.local.process = [mine('0.16mm Mine')];
    expect(from('0.16mm High Quality @BBL X1C')).toEqual({ source: 'local', id: '0.16mm Mine' });
  });

  it('a file process that fits the printer is kept', () => {
    const pick = pickProcessDefault(processes(BUNDLE), X1C, index, '0.16mm High Quality @BBL X1C');
    expect(pick).toEqual(std('0.16mm High Quality @BBL X1C'));
  });

  it('a file without a process still gets the preset nearest 0.20 mm', () => {
    expect(pickProcessDefault(processes(BUNDLE), H3C, index, null)).toEqual(std('0.20mm Standard @BBL H3C'));
  });

  it('a process nobody lists is matched by its name too', () => {
    const presets = processes(BUNDLE.filter(([name]) => !name.endsWith('X1C')));
    const pick = pickProcessDefault(presets, H3C, index, '0.16mm High Quality @BBL X1C');
    expect(pick).toEqual(std('0.16mm High Quality @BBL H3C'));
  });

  it('a preset known to fit is never traded for a namesake of unknown fit', () => {
    const presets = processes(BUNDLE);
    presets.local.process = [{ id: 'mine', name: '0.16mm High Quality @Mine', source: 'local' } as UnifiedPreset];
    const pick = pickProcessDefault(presets, H3C, index, '0.16mm High Quality @BBL X1C');
    expect(pick).toEqual(std('0.16mm High Quality @BBL H3C'));
  });
});

describe("the process field's pick for a file prepared for another printer (#4085)", () => {
  const FILE = { file: { name: '0.16mm High Quality @BBL X1C' } };

  it('takes the same process for the selected printer', () => {
    expect(pickProcessForField(processes(BUNDLE), () => true, H3C, index, FILE)).toEqual(
      std('0.16mm High Quality @BBL H3C'),
    );
  });

  it("finds it in the whole catalogue when the field's filter leaves it out", () => {
    // "Mine" on: the filter narrows what is offered first, the file's quality is still the file's.
    const presets = processes(BUNDLE);
    const mine = { id: 'mine', name: '0.20mm Mine', source: 'local', compatible_printers: [H3C] } as UnifiedPreset;
    presets.local.process = [mine];
    expect(pickProcessForField(presets, (p) => p.source === 'local', H3C, index, FILE)).toEqual(
      std('0.16mm High Quality @BBL H3C'),
    );
    expect(pickProcessForField(presets, (p) => p.source === 'local', H3C, index)).toEqual({ source: 'local', id: 'mine' });
  });

  it("the field's own presets come first among namesakes", () => {
    const presets = processes(BUNDLE);
    presets.local.process = [
      { id: 'mine', name: '0.16mm High Quality @Mine', source: 'local', compatible_printers: [H3C] } as UnifiedPreset,
    ];
    expect(pickProcessForField(presets, (p) => p.source === 'local', H3C, index, FILE)).toEqual({
      source: 'local',
      id: 'mine',
    });
  });

  it("without the same name, the field's preset nearest the file's layer height", () => {
    const presets = processes(BUNDLE.filter(([name]) => !name.startsWith('0.16mm High Quality @BBL H3C')));
    expect(pickProcessForField(presets, () => true, H3C, index, FILE)).toEqual(std('0.16mm Optimal @BBL H3C'));
  });

  it("a record's preset that no longer fits gives its name to the search", () => {
    const presets = processes(BUNDLE);
    const file = { ref: { source: 'standard' as const, id: '0.16mm High Quality @BBL X1C' } };
    expect(pickProcessForField(presets, () => true, H3C, index, { file })).toEqual(std('0.16mm High Quality @BBL H3C'));
  });

  it('a calibration never leaves the presets that fit', () => {
    const only = processes([['0.16mm High Quality @BBL X1C', X1C]]);
    expect(pickProcessForField(only, () => true, H3C, index, { ...FILE, fittingOnly: true })).toBeNull();
  });
});
