// @vitest-environment node
import { describe, it, expect } from 'vitest';
import {
  buildCompatibilityIndex,
  presetCompatibility,
  printerPresetIdentity,
  matchesPrinterModelSuffix,
  EMPTY_COMPATIBILITY_INDEX,
  isMachinePreset,
  isProvenPrinterPreset,
} from '../../utils/slicerPrinterMatch';

const X1C = 'Bambu Lab X1 Carbon 0.4 nozzle';
const P2S = 'Bambu Lab P2S 0.4 nozzle';

// Mirror of backend/app/utils/printer_models.py PRINTER_MODEL_MAP, fetched
// from /slicer/printer-models at runtime (#1325 follow-up). Listed in tests
// to exercise the @BBL name fallback against the same registry the real
// app sees.
const PRINTER_MODELS: Record<string, string> = {
  'Bambu Lab X1 Carbon': 'X1C',
  'Bambu Lab X1': 'X1',
  'Bambu Lab X1E': 'X1E',
  'Bambu Lab P1S': 'P1S',
  'Bambu Lab P1P': 'P1P',
  'Bambu Lab P2S': 'P2S',
  'Bambu Lab A1': 'A1',
  'Bambu Lab A1 Mini': 'A1 Mini',
  'Bambu Lab A1 mini': 'A1 Mini',
  'Bambu Lab H2D': 'H2D',
  'Bambu Lab H2D Pro': 'H2D Pro',
  'Bambu Lab H2C': 'H2C',
  'Bambu Lab H2S': 'H2S',
  'Bambu Lab X2D': 'X2D',
};

describe('buildCompatibilityIndex', () => {
  it('inverts the printer-model registry into short-code → display fragment', () => {
    const index = buildCompatibilityIndex(PRINTER_MODELS);
    expect(index.bambuModelByShortCode.X1C).toBe('X1 Carbon');
    expect(index.bambuModelByShortCode.P2S).toBe('P2S');
    expect(index.bambuModelByShortCode['A1 Mini']).toBe('A1 Mini');
    expect(index.bambuModelByShortCode['H2D Pro']).toBe('H2D Pro');
  });

  it('tolerates an empty printer-model registry (model fetch hasn\'t resolved yet)', () => {
    const index = buildCompatibilityIndex();
    expect(index.bambuModelByShortCode).toEqual({});
  });
});

describe('presetCompatibility', () => {
  const index = buildCompatibilityIndex(PRINTER_MODELS);

  it('uses compatible_printers exactly when present (imported / local tier)', () => {
    const preset = { name: 'My Process', compatible_printers: [X1C] };
    expect(presetCompatibility(preset, 'process', X1C, EMPTY_COMPATIBILITY_INDEX)).toBe('match');
    expect(presetCompatibility(preset, 'process', P2S, EMPTY_COMPATIBILITY_INDEX)).toBe('mismatch');
  });

  it('is unknown when compatible_printers is set but no printer is selected', () => {
    expect(
      presetCompatibility({ name: 'P', compatible_printers: [X1C] }, 'process', null, index),
    ).toBe('unknown');
  });

  it('resolves cloud / standard presets via the @BBL name suffix', () => {
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', X1C, index),
    ).toBe('match');
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL P2S' }, 'process', X1C, index),
    ).toBe('mismatch');
  });

  it('is unknown when no printer is selected', () => {
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', null, index),
    ).toBe('unknown');
  });

  it('compatible_printers wins over @BBL even when the name suggests a different printer', () => {
    // Authoritative slicer declaration: this @BBL P2S preset has been
    // manually reassigned to X1C. The compatible_printers list must win.
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL P2S', compatible_printers: [X1C] },
        'process',
        X1C,
        index,
      ),
    ).toBe('match');
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL P2S', compatible_printers: [X1C] },
        'process',
        P2S,
        index,
      ),
    ).toBe('mismatch');
  });
});

// ─── #1325 follow-up: @BBL name fallback ──────────────────────────────────

describe('presetCompatibility – @BBL name fallback', () => {
  const idx = buildCompatibilityIndex(PRINTER_MODELS);

  // Bambu's short codes vs the long forms in printer-preset names: the
  // entire reason the fallback needs a registry to consult.
  it.each<[string, string, 'match' | 'mismatch']>([
    // @BBL X1C → "X1 Carbon" (the case the old hardcoded list got right)
    ['0.20mm Standard @BBL X1C', X1C, 'match'],
    ['0.20mm Standard @BBL X1C', 'Bambu Lab P1S 0.4 nozzle', 'mismatch'],
    // @BBL X1 must NOT match X1 Carbon (X1 and X1C are physically different printers)
    ['0.20mm Standard @BBL X1', 'Bambu Lab X1 0.4 nozzle', 'match'],
    ['0.20mm Standard @BBL X1', X1C, 'mismatch'],
    // @BBL A1 must NOT match A1 mini (case the original hardcoded list got wrong)
    ['0.20mm Standard @BBL A1', 'Bambu Lab A1 0.4 nozzle', 'match'],
    ['0.20mm Standard @BBL A1', 'Bambu Lab A1 mini 0.4 nozzle', 'mismatch'],
    // @BBL "A1 Mini" — multi-word token
    ['0.20mm Standard @BBL A1 Mini', 'Bambu Lab A1 mini 0.4 nozzle', 'match'],
    // @BBL H2D vs H2D Pro disambiguation
    ['0.20mm Standard @BBL H2D', 'Bambu Lab H2D 0.4 nozzle', 'match'],
    ['0.20mm Standard @BBL H2D', 'Bambu Lab H2D Pro 0.4 nozzle', 'mismatch'],
    ['0.20mm Standard @BBL H2D Pro', 'Bambu Lab H2D Pro 0.4 nozzle', 'match'],
    // Models missing from the original hardcoded list (the #1325 bug),
    // now resolved via the backend registry.
    ['Bambu PLA Basic @BBL P2S', P2S, 'match'],
    ['Bambu PLA Basic @BBL P2S', X1C, 'mismatch'],
    ['0.20mm Standard @BBL X2D', 'Bambu Lab X2D 0.4 nozzle', 'match'],
    ['0.20mm Standard @BBL H2C', 'Bambu Lab H2C 0.4 nozzle', 'match'],
    ['0.20mm Standard @BBL H2S', 'Bambu Lab H2S 0.4 nozzle', 'match'],
  ])('classifies %s against %s as %s', (presetName, printerName, expected) => {
    expect(presetCompatibility({ name: presetName }, 'process', printerName, idx)).toBe(expected);
  });

  it('handles a trailing nozzle-size suffix on the @BBL tag', () => {
    // An explicit "0.4 nozzle" suffix matches the 0.4 printer (Bambu's
    // convention is to omit it for 0.4, but some cloud presets write it).
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL X1C 0.4 nozzle' },
        'process',
        X1C,
        idx,
      ),
    ).toBe('match');
    // #1325 follow-up #2 (IndividualGhost1905, 2026-05-23): a different
    // nozzle size IS a mismatch — a 0.6-nozzle process is unusable on a
    // 0.4-nozzle printer. The dedicated "nozzle filtering" describe
    // block below covers the full matrix; this case stays here as the
    // counterpart to the matching-suffix case above.
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL X1C 0.6 nozzle' },
        'process',
        X1C,
        idx,
      ),
    ).toBe('mismatch');
  });

  it('is unknown when the preset has no @BBL tag at all (custom name, no other signal)', () => {
    expect(presetCompatibility({ name: 'My Custom Process' }, 'process', X1C, idx)).toBe('unknown');
  });

  it('is unknown for a Bambu preset against a non-Bambu printer (can\'t parse the printer name)', () => {
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', 'CustomBuild 0.4', idx),
    ).toBe('unknown');
  });

  it('falls back to raw-token comparison for a model not yet in the registry', () => {
    // A future "Q1" printer with cloud presets named "@BBL Q1" should
    // match without any code change to the registry — both names resolve
    // to "Q1" directly.
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL Q1' },
        'process',
        'Bambu Lab Q1 0.4 nozzle',
        idx,
      ),
    ).toBe('match');
    // And mismatch against a different printer.
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL Q1' },
        'process',
        X1C,
        idx,
      ),
    ).toBe('mismatch');
  });

  it('still resolves @BBL when the registry has not loaded yet (raw-token only)', () => {
    // EMPTY_COMPATIBILITY_INDEX = no models — first paint of the SliceModal
    // before the /slicer/printer-models fetch resolves. Short codes that
    // match their printer-name fragment directly (P2S, H2D, etc.) still
    // work; codes that differ in form (X1C vs "X1 Carbon") gracefully fall
    // through to 'unknown'.
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL P2S' },
        'process',
        P2S,
        EMPTY_COMPATIBILITY_INDEX,
      ),
    ).toBe('match');
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL X1C' },
        'process',
        X1C,
        EMPTY_COMPATIBILITY_INDEX,
      ),
    ).toBe('mismatch'); // X1C ≠ "X1 Carbon" without the registry
  });
});

// #1325 follow-up #2 (IndividualGhost1905, 2026-05-23): the @BBL name
// fallback must also filter by nozzle diameter. Bambu ships per-nozzle
// variants of process / filament presets — 0.2 / 0.4 / 0.6 / 0.8 —
// and a 0.6-nozzle process is unusable on a 0.4-nozzle printer. Bambu's
// naming convention: 0.4 is the default and DROPS the suffix; 0.2 / 0.6
// / 0.8 carry an explicit "<size> nozzle" segment. So an empty suffix
// means 0.4, not "any nozzle".
describe('presetCompatibility – nozzle filtering on @BBL name fallback', () => {
  const X1C_04 = 'Bambu Lab X1 Carbon 0.4 nozzle';
  const X1C_06 = 'Bambu Lab X1 Carbon 0.6 nozzle';
  const X1C_08 = 'Bambu Lab X1 Carbon 0.8 nozzle';
  const index = buildCompatibilityIndex(PRINTER_MODELS);

  it('treats a no-suffix process as 0.4 (Bambu default) and matches a 0.4 printer', () => {
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', X1C_04, index),
    ).toBe('match');
  });

  it('flags a 0.6-nozzle process as mismatch against a 0.4 printer', () => {
    expect(
      presetCompatibility({ name: '0.30mm @BBL X1C 0.6 nozzle' }, 'process', X1C_04, index),
    ).toBe('mismatch');
  });

  it('flags an 0.8-nozzle process as mismatch against a 0.4 printer', () => {
    expect(
      presetCompatibility({ name: '0.40mm Strength @BBL X1C 0.8 nozzle' }, 'process', X1C_04, index),
    ).toBe('mismatch');
  });

  it('matches a 0.6-nozzle process against a 0.6 printer', () => {
    expect(
      presetCompatibility({ name: '0.30mm @BBL X1C 0.6 nozzle' }, 'process', X1C_06, index),
    ).toBe('match');
  });

  it('flags a no-suffix process (=0.4) as mismatch against a 0.6 printer', () => {
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', X1C_06, index),
    ).toBe('mismatch');
  });

  it('applies the same rule to filament presets', () => {
    // Bambu's bundled filament presets follow the same per-nozzle naming.
    expect(
      presetCompatibility(
        { name: 'Bambu PLA Basic @BBL X1C 0.6 nozzle' },
        'filament',
        X1C_04,
        index,
      ),
    ).toBe('mismatch');
    expect(
      presetCompatibility({ name: 'Bambu PLA Basic @BBL X1C' }, 'filament', X1C_04, index),
    ).toBe('match');
  });

  it('keeps a 0.4 process matching a 0.4 printer when the preset DOES carry an explicit "0.4 nozzle" suffix', () => {
    // Some cloud presets write the 0.4 suffix explicitly even though
    // Bambu's bundled convention omits it. Both forms must compare equal.
    expect(
      presetCompatibility(
        { name: '0.20mm Standard @BBL X1C 0.4 nozzle' },
        'process',
        X1C_04,
        index,
      ),
    ).toBe('match');
  });

  it('still flags a wrong-MODEL process even when the nozzle matches', () => {
    // The model filter must continue to dominate over the nozzle filter:
    // a 0.4 A1 process isn't usable on an X1C 0.4 just because both are 0.4.
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL A1' }, 'process', X1C_04, index),
    ).toBe('mismatch');
  });

  it('falls back to model-only when the selected printer name has no parseable nozzle', () => {
    // Defensive degrade for non-Bambu / hand-typed names that happen to
    // match the model. Real Bambu printer presets always carry a nozzle,
    // so this path is rare; the assertion pins the intentional behaviour.
    const noNozzle = 'Bambu Lab X1 Carbon'; // no "0.4 nozzle" suffix
    expect(
      presetCompatibility({ name: '0.30mm @BBL X1C 0.6 nozzle' }, 'process', noNozzle, index),
    ).toBe('match');
  });

  it('flags 0.4 process on 0.8 printer (sanity check across the third common size)', () => {
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', X1C_08, index),
    ).toBe('mismatch');
  });
});

describe('matchesPrinterModelSuffix (#1649)', () => {
  it('matches the canonical short code against itself', () => {
    expect(matchesPrinterModelSuffix('X1C', 'X1C')).toBe(true);
  });

  it('is case-insensitive on both sides', () => {
    expect(matchesPrinterModelSuffix('x1c', 'X1C')).toBe(true);
    expect(matchesPrinterModelSuffix('a1 mini', 'A1 Mini')).toBe(true);
  });

  it('matches Bambu cloud rename A1M against the long form A1 Mini', () => {
    expect(matchesPrinterModelSuffix('A1M', 'A1 Mini')).toBe(true);
  });

  it('matches the long form A1 Mini against the short Bambu cloud code A1M', () => {
    expect(matchesPrinterModelSuffix('A1 Mini', 'A1M')).toBe(true);
  });

  it('does NOT match A1M against A1 (different printer, must not collapse)', () => {
    expect(matchesPrinterModelSuffix('A1M', 'A1')).toBe(false);
  });

  it('does NOT match A1 against A1 Mini', () => {
    expect(matchesPrinterModelSuffix('A1', 'A1 Mini')).toBe(false);
  });

  it('does NOT match unrelated models', () => {
    expect(matchesPrinterModelSuffix('X1C', 'P1S')).toBe(false);
  });
});

describe('presetCompatibility with Bambu cloud A1M rename (#1649)', () => {
  const A1_MINI = 'Bambu Lab A1 mini 0.4 nozzle';
  const A1 = 'Bambu Lab A1 0.4 nozzle';
  const idx = buildCompatibilityIndex(PRINTER_MODELS);

  it('matches a cloud preset using the new @BBL A1M suffix against an A1 Mini printer', () => {
    // The slicer-mirrored case: technopaw's report — A1 Mini cloud presets
    // newly ship as "Bambu PLA Basic @BBL A1M ..." and used to be filtered
    // out by the model check that compared "A1M" vs "A1 mini" verbatim.
    expect(
      presetCompatibility({ name: 'Bambu PLA Basic @BBL A1M' }, 'filament', A1_MINI, idx),
    ).toBe('match');
  });

  it('matches a 0.4-nozzle process with @BBL A1M against an A1 Mini printer', () => {
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL A1M' }, 'process', A1_MINI, idx),
    ).toBe('match');
  });

  it('does NOT match @BBL A1M against an A1 (non-mini) printer', () => {
    // The alias must not collapse two physically different printers — A1
    // and A1 Mini ship distinct profile sets.
    expect(
      presetCompatibility({ name: '0.20mm Standard @BBL A1M' }, 'process', A1, idx),
    ).toBe('mismatch');
  });
});

describe('H2D Pro spelled H2DP in preset names (upstream e9daa212, #2982)', () => {
  const H2D_PRO = 'Bambu Lab H2D Pro 0.4 nozzle';
  const H2D = 'Bambu Lab H2D 0.4 nozzle';
  const idx = buildCompatibilityIndex(PRINTER_MODELS);

  it('matches the preset-name spelling against the printer-name spelling', () => {
    // The bundle names every H2D Pro process and filament "@BBL H2DP"; the
    // printer preset, and PRINTER_MODEL_MAP with it, says "H2D Pro".
    expect(matchesPrinterModelSuffix('H2DP', 'H2D Pro')).toBe(true);
    expect(matchesPrinterModelSuffix('H2D Pro', 'H2DP')).toBe(true);
  });

  it('does NOT collapse H2DP into the plain H2D', () => {
    expect(matchesPrinterModelSuffix('H2DP', 'H2D')).toBe(false);
    expect(matchesPrinterModelSuffix('H2D', 'H2D Pro')).toBe(false);
  });

  it('classifies an @BBL H2DP process as compatible with an H2D Pro', () => {
    expect(presetCompatibility({ name: '0.20mm Balanced Strength @BBL H2DP' }, 'process', H2D_PRO, idx)).toBe(
      'match',
    );
  });

  it('still classifies an @BBL H2DP process as a mismatch for a plain H2D', () => {
    expect(presetCompatibility({ name: '0.20mm Balanced Strength @BBL H2DP' }, 'process', H2D, idx)).toBe(
      'mismatch',
    );
  });
});

describe('presetCompatibility – the GUI clone prefix on a printer preset', () => {
  // Editing a system printer preset saves a copy the GUI names
  // "# Bambu Lab X1 Carbon 0.4 nozzle". Compared raw, it is in nobody's
  // compatible_printers and does not start with "Bambu Lab".
  const idx = buildCompatibilityIndex(PRINTER_MODELS);
  const CLONE = '# Bambu Lab X1 Carbon 0.4 nozzle';

  it('matches a compatible_printers list naming the system printer', () => {
    expect(
      presetCompatibility({ name: 'My PLA', compatible_printers: [X1C] }, 'filament', CLONE, idx),
    ).toBe('match');
  });

  it('still tells another printer apart', () => {
    expect(
      presetCompatibility({ name: 'My PLA', compatible_printers: [P2S] }, 'filament', CLONE, idx),
    ).toBe('mismatch');
  });

  it('matches a list that carries the prefix when the plain printer is selected', () => {
    expect(
      presetCompatibility({ name: 'My PLA', compatible_printers: [CLONE] }, 'filament', X1C, idx),
    ).toBe('match');
  });

  it('reads the model of a prefixed printer for the @BBL name rule', () => {
    expect(presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', CLONE, idx)).toBe('match');
    expect(presetCompatibility({ name: '0.20mm Standard @BBL P2S' }, 'process', CLONE, idx)).toBe('mismatch');
  });
});


describe('presetCompatibility – printer preset saved under a name of its own (upstream 3acc52d93)', () => {
  const RENAMED = 'Bambu Lab H2D 0.4 nozzle - Apply Skew Calibration - Only use once';
  const H2D = 'Bambu Lab H2D 0.4 nozzle';
  const index = buildCompatibilityIndex(PRINTER_MODELS, { [RENAMED]: H2D });

  it('matches a stock process by name through the parent', () => {
    expect(presetCompatibility({ name: '0.16mm Balanced Quality @BBL H2D' }, 'process', RENAMED, index)).toBe('match');
  });

  it('still rules out a process for another printer', () => {
    expect(presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', RENAMED, index)).toBe('mismatch');
  });

  it('matches a list naming the parent', () => {
    expect(
      presetCompatibility({ name: 'Mine', compatible_printers: [H2D] }, 'process', RENAMED, index),
    ).toBe('match');
  });

  it('matches a list naming the renamed preset itself', () => {
    expect(
      presetCompatibility({ name: 'Mine', compatible_printers: [RENAMED] }, 'process', RENAMED, index),
    ).toBe('match');
  });

  it('rejects a list naming neither', () => {
    expect(
      presetCompatibility({ name: 'Mine', compatible_printers: [X1C] }, 'process', RENAMED, index),
    ).toBe('mismatch');
  });

  it('follows a copy of a copy to the preset both were saved from', () => {
    const chained = buildCompatibilityIndex(PRINTER_MODELS, { 'Garage H2D': RENAMED, [RENAMED]: H2D });
    expect(
      presetCompatibility({ name: '0.16mm Balanced Quality @BBL H2D' }, 'process', 'Garage H2D', chained),
    ).toBe('match');
    expect(
      presetCompatibility({ name: 'Mine', compatible_printers: [H2D] }, 'filament', 'Garage H2D', chained),
    ).toBe('match');
  });

  it('survives presets that name each other', () => {
    const loop = buildCompatibilityIndex(PRINTER_MODELS, { A: 'B', B: 'A' });
    expect(presetCompatibility({ name: '0.20mm Standard @BBL X1C' }, 'process', 'A', loop)).toBe('unknown');
  });

  it('without a known parent the name alone decides, as before', () => {
    const noParents = buildCompatibilityIndex(PRINTER_MODELS);
    expect(
      presetCompatibility({ name: '0.16mm Balanced Quality @BBL H2D' }, 'process', RENAMED, noParents),
    ).toBe('mismatch');
  });

  it('ignores names that collide with Object.prototype', () => {
    expect(
      presetCompatibility({ name: '0.16mm Balanced Quality @BBL H2D' }, 'process', 'constructor', index),
    ).toBe('unknown');
  });
});

describe('printerPresetIdentity – the model and nozzle of a printer preset', () => {
  const RENAMED = 'Bambu Lab H2D 0.6 nozzle - Skew';
  const parents = { [RENAMED]: 'Bambu Lab H2D 0.6 nozzle', 'My mini': 'Bambu Lab A1 mini 0.4 nozzle' };

  it('reads a stock name directly', () => {
    expect(printerPresetIdentity('Bambu Lab X1 Carbon 0.4 nozzle', parents)).toEqual({
      model: 'X1 Carbon',
      nozzle: '0.4',
    });
  });

  it('reads a renamed preset through the preset it was saved from', () => {
    expect(printerPresetIdentity(RENAMED, parents)).toEqual({ model: 'H2D', nozzle: '0.6' });
    expect(printerPresetIdentity('My mini', parents)).toEqual({ model: 'A1 mini', nozzle: '0.4' });
  });

  it('reads a GUI clone under its default name', () => {
    expect(printerPresetIdentity('# Bambu Lab P2S 0.4 nozzle', {})).toEqual({ model: 'P2S', nozzle: '0.4' });
  });

  it('says nothing about a name it cannot place', () => {
    expect(printerPresetIdentity('Voron 2.4', parents)).toBeNull();
    expect(printerPresetIdentity(null, parents)).toBeNull();
  });
});

// R4 (spec slicing-setup r5): a printer preset is PROVEN for a physical printer
// only when a name in its lineage states both its model and its nozzle, the
// model is exactly the printer's and the nozzle the one chosen. There is no
// implicit 0.4, and a bare model card is never proven.
describe('isMachinePreset / isProvenPrinterPreset (R4)', () => {
  const A1 = { model: 'A1', nozzle: 0.4 };
  it('a bare model card is not a machine preset and never proven', () => {
    expect(isMachinePreset('Bambu Lab A1', null)).toBe(false);
    expect(isProvenPrinterPreset('Bambu Lab A1', null, A1, PRINTER_MODELS)).toBe(false);
  });
  it('a preset that states its nozzle is a machine preset', () =>
    expect(isMachinePreset('Bambu Lab A1 0.4 nozzle', null)).toBe(true));
  it('A1 is not A1 mini', () => {
    expect(isProvenPrinterPreset('Bambu Lab A1 mini 0.4 nozzle', null, A1, PRINTER_MODELS)).toBe(false);
    expect(isProvenPrinterPreset('Bambu Lab A1 0.4 nozzle', null, A1, PRINTER_MODELS)).toBe(true);
  });
  it('the nozzle must equal the chosen one', () =>
    expect(isProvenPrinterPreset('Bambu Lab A1 0.6 nozzle', null, A1, PRINTER_MODELS)).toBe(false));
  it('renamed through its parent; a clone through its name', () => {
    expect(isProvenPrinterPreset('My A1', { 'My A1': 'Bambu Lab A1 0.4 nozzle' }, A1, PRINTER_MODELS)).toBe(true);
    expect(isProvenPrinterPreset('# Bambu Lab A1 0.4 nozzle', null, A1, PRINTER_MODELS)).toBe(true);
  });
  it('a short physical model and a long preset model meet in the registry', () =>
    expect(
      isProvenPrinterPreset('Bambu Lab X1 Carbon 0.4 nozzle', null, { model: 'X1C', nozzle: 0.4 }, PRINTER_MODELS),
    ).toBe(true));
});

// Upstream #3731: third-party profiles write the nozzle size as "0.2mm
// nozzle", "0.2mm" or a bare "0.2". Read as part of the model, the preset
// matched no printer and was hidden.
describe('presetCompatibility – nozzle size forms (upstream #3731)', () => {
  const A1_02 = 'Bambu Lab A1 0.2 nozzle';
  const A1_04 = 'Bambu Lab A1 0.4 nozzle';
  const index = buildCompatibilityIndex(PRINTER_MODELS);

  it.each([
    'PLA Fine @BBL A1 0.2 nozzle',
    'PLA Fine @BBL A1 0.2mm nozzle',
    'PLA Fine @BBL A1 0.2mm',
    'PLA Fine @BBL A1 0.2',
    'PLA Fine @Bambu Lab A1 0.2mm nozzle',
    'PLA Fine @BBL A1 0.2mm nozzle (Custom)',
  ])('reads %s as the A1 with a 0.2 nozzle', (name) => {
    expect(presetCompatibility({ name }, 'filament', A1_02, index)).toBe('match');
    expect(presetCompatibility({ name }, 'filament', A1_04, index)).toBe('mismatch');
  });

  it('does not cut a model whose name ends in a whole number', () => {
    // No decimal point, no "mm", no "nozzle": the 2 is not a nozzle size.
    expect(presetCompatibility({ name: 'PLA @BBL A1 2' }, 'filament', A1_04, index)).not.toBe('match');
  });

  it('does not read an implausible size as a nozzle', () => {
    expect(presetCompatibility({ name: 'PLA @BBL A1 5.0mm' }, 'filament', A1_04, index)).not.toBe('match');
  });
});
