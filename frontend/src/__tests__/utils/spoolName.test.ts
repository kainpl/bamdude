// @vitest-environment node
import { describe, it, expect } from 'vitest';

import { __resetColorCatalogForTests, setColorCatalog } from '../../utils/colors';
import en from '../../i18n/locales/en';
import uk from '../../i18n/locales/uk';

import type { InventorySpool } from '../../api/client';
import {
  DEFAULT_SPOOL_DISPLAY_TEMPLATE,
  formatSpoolDisplayName,
  spoolDisplayNameMatches,
  SPOOL_PLACEHOLDERS,
  templateShowsSpoolId,
} from '../../utils/spoolName';

function makeSpool(overrides: Partial<InventorySpool> = {}): InventorySpool {
  return {
    id: 1,
    material: 'PETG',
    purchase_date: null,
    filament_diameter: '1.75',
    lot: null,
    extra_colors: null,
    effect_type: null,
    category: null,
    low_stock_threshold_pct: null,
    subtype: null,
    color_name: 'Black',
    rgba: '000000FF',
    brand: 'SUNLU',
    label_weight: 1000,
    core_weight: 250,
    core_weight_catalog_id: null,
    weight_used: 250,
    slicer_filament: null,
    slicer_filament_name: null,
    nozzle_temp_min: null,
    nozzle_temp_max: null,
    note: null,
    added_full: null,
    last_used: null,
    encode_time: null,
    tag_uid: null,
    tray_uuid: null,
    data_origin: null,
    tag_type: null,
    archived_at: null,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    cost_per_kg: 25,
    last_scale_weight: null,
    last_weighed_at: null,
    ...overrides,
  };
}

describe('formatSpoolDisplayName', () => {
  it('renders the default template for a fully-populated spool', () => {
    expect(formatSpoolDisplayName(makeSpool(), DEFAULT_SPOOL_DISPLAY_TEMPLATE)).toBe('SUNLU PETG Black');
  });

  it('names the subtype by default – PLA and PLA Matte are different filaments (audit D3)', () => {
    expect(DEFAULT_SPOOL_DISPLAY_TEMPLATE).toBe('{brand} {material} {subtype} {color_name}');
    expect(formatSpoolDisplayName(makeSpool({ subtype: 'Matte' }), null)).toBe('SUNLU PETG Matte Black');
  });

  it('falls back to the default template when the caller passes empty', () => {
    expect(formatSpoolDisplayName(makeSpool(), '')).toBe('SUNLU PETG Black');
    expect(formatSpoolDisplayName(makeSpool(), '   ')).toBe('SUNLU PETG Black');
    expect(formatSpoolDisplayName(makeSpool(), null)).toBe('SUNLU PETG Black');
  });

  it('collapses whitespace left by missing placeholders', () => {
    // subtype is null → "{brand} {subtype} {material}" should not leave "SUNLU  PETG"
    expect(formatSpoolDisplayName(makeSpool(), '{brand} {subtype} {material}')).toBe('SUNLU PETG');
  });

  it('leaves unknown placeholders visible so typos surface in preview', () => {
    expect(formatSpoolDisplayName(makeSpool(), '{brand} {typo} {material}')).toBe('SUNLU {typo} PETG');
  });

  it('computes remaining_g / remaining_kg / remaining_pct from label − used', () => {
    const spool = makeSpool({ label_weight: 1000, weight_used: 250 });
    expect(formatSpoolDisplayName(spool, '{remaining_g}')).toBe('750');
    expect(formatSpoolDisplayName(spool, '{remaining_kg}')).toBe('0.75');
    expect(formatSpoolDisplayName(spool, '{remaining_pct}')).toBe('75%');
  });

  it('clamps negative remaining to zero when usage exceeds label', () => {
    const spool = makeSpool({ label_weight: 1000, weight_used: 1200 });
    expect(formatSpoolDisplayName(spool, '{remaining_g}')).toBe('0');
    expect(formatSpoolDisplayName(spool, '{remaining_pct}')).toBe('0%');
  });

  it('formats label_weight_kg as integer when round, 2-decimal otherwise', () => {
    expect(formatSpoolDisplayName(makeSpool({ label_weight: 1000 }), '{label_weight_kg}')).toBe('1');
    expect(formatSpoolDisplayName(makeSpool({ label_weight: 750 }), '{label_weight_kg}')).toBe('0.75');
    expect(formatSpoolDisplayName(makeSpool({ label_weight: 250 }), '{label_weight_kg}')).toBe('0.25');
  });

  it('derives color_hex from the first 6 chars of rgba, uppercase, with #', () => {
    expect(formatSpoolDisplayName(makeSpool({ rgba: 'ff3300ff' }), '{color_hex}')).toBe('#FF3300');
    expect(formatSpoolDisplayName(makeSpool({ rgba: null }), '{color_hex}')).toBe('');
  });

  it('skips missing optional fields rather than printing "null"', () => {
    expect(
      formatSpoolDisplayName(
        makeSpool({ brand: null, subtype: null }),
        '{brand} {material} {subtype} {color_name}',
      ),
    ).toBe('PETG Black');
  });
});

describe('templateShowsSpoolId (sort ties follow the name only then)', () => {
  it('is true only for a template with the {id} placeholder', () => {
    expect(templateShowsSpoolId('{material} #{id}')).toBe(true);
    expect(templateShowsSpoolId('{id}')).toBe(true);
    expect(templateShowsSpoolId('{material} {lot}')).toBe(false);
    expect(templateShowsSpoolId('{material} id')).toBe(false);
  });

  it('reads the default for an empty template, and the default has no number', () => {
    expect(templateShowsSpoolId('')).toBe(templateShowsSpoolId(DEFAULT_SPOOL_DISPLAY_TEMPLATE));
    expect(templateShowsSpoolId(null)).toBe(false);
  });
});

describe('spoolDisplayNameMatches', () => {
  it('matches when every whitespace-separated token is a case-insensitive substring', () => {
    // The motivating case: "SUN Bl" should find "SUNLU PETG Black".
    expect(spoolDisplayNameMatches('SUNLU PETG Black', 'SUN Bl')).toBe(true);
    expect(spoolDisplayNameMatches('SUNLU PETG Black', 'petg black')).toBe(true);
  });

  it('fails when any one token is absent', () => {
    expect(spoolDisplayNameMatches('SUNLU PETG Black', 'SUN abs')).toBe(false);
    expect(spoolDisplayNameMatches('SUNLU PETG Black', 'overture')).toBe(false);
  });

  it('treats an empty / whitespace query as "show everything"', () => {
    expect(spoolDisplayNameMatches('anything', '')).toBe(true);
    expect(spoolDisplayNameMatches('anything', '   ')).toBe(true);
  });
});

describe('SPOOL_PLACEHOLDERS registry', () => {
  it('has unique keys', () => {
    const keys = SPOOL_PLACEHOLDERS.map((p) => p.key);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it('every formatter returns a string (never null/undefined) on a fully-populated spool', () => {
    const spool = makeSpool({
      subtype: 'Matte',
      slicer_filament_name: 'Generic PLA @BBL X1C',
      note: 'Kitchen shelf',
    });
    for (const ph of SPOOL_PLACEHOLDERS) {
      const value = ph.format(spool);
      expect(typeof value).toBe('string');
    }
  });

  it('names every placeholder in both languages, in the label editor’s words', () => {
    // Settings › Filament shows a placeholder through a key built at run time,
    // which the key test cannot see: the locales must hold each one.
    const lookup = (tree: unknown, key: string) =>
      key.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], tree);
    const missing = SPOOL_PLACEHOLDERS.flatMap((ph) =>
      [en, uk].flatMap((locale, i) =>
        ['label', 'description']
          .map((field) => `${i ? 'uk' : 'en'}:labelEditor.placeholders.${ph.key}.${field}`)
          .filter((path) => typeof lookup(locale, path.slice(3)) !== 'string'),
      ),
    );
    expect(missing).toEqual([]);
  });
});

describe('separators with nothing to separate', () => {
  // ⚠️ The same rule runs server-side in label_template.py::resolve. These two
  // lists are one vocabulary written twice, and a spool has to read the same
  // way in the table and on the label printed from it.
  const spool = (overrides: Partial<InventorySpool> = {}) =>
    ({ id: 42, material: 'PLA', brand: 'Polymaker', color_name: 'Ivory', ...overrides }) as InventorySpool;

  it('drops a separator left by a missing first field', () => {
    expect(formatSpoolDisplayName(spool({ brand: null }), '{brand} · {material}')).toBe('PLA');
  });

  it('drops one left by a missing last field', () => {
    expect(formatSpoolDisplayName(spool({ material: '' }), '{brand} · {material}')).toBe('Polymaker');
  });

  it('leaves nothing at all when both are missing', () => {
    expect(formatSpoolDisplayName(spool({ brand: null, material: '' }), '{brand} · {material}')).toBe('');
  });

  it('does not double a separator when the middle field goes', () => {
    expect(
      formatSpoolDisplayName(spool({ material: '' }), '{brand} · {material} · {color_name}'),
    ).toBe('Polymaker · Ivory');
  });

  it('keeps a hyphen that is part of a value', () => {
    // "PLA-CF" is a material, not two fields with punctuation between them.
    expect(formatSpoolDisplayName(spool({ material: 'PLA-CF' }), '{material}')).toBe('PLA-CF');
  });
});

describe('{color_name} for a Spoolman spool whose name is its subtype (upstream e4a9ef45, #3090)', () => {
  // Spoolman has no colour-name field; the spool arrives with its subtype in
  // color_name and color_name_is_synthesized set. Printed as the colour, the
  // default template read "Bambu Lab PLA Silk+ Silk+".
  const spoolman = (rgba: string) =>
    makeSpool({ brand: 'Bambu Lab', material: 'PLA', subtype: 'Silk+', color_name: 'Silk+', rgba, color_name_is_synthesized: true });

  it('is not the subtype a second time', () => {
    __resetColorCatalogForTests();
    expect(formatSpoolDisplayName(spoolman('123456FF'), DEFAULT_SPOOL_DISPLAY_TEMPLATE)).toBe('Bambu Lab PLA Silk+');
  });

  it("is the swatch's catalogue name when it has one", () => {
    __resetColorCatalogForTests();
    setColorCatalog({ '5f6367': 'Titan Gray' });
    expect(formatSpoolDisplayName(spoolman('5F6367FF'), DEFAULT_SPOOL_DISPLAY_TEMPLATE)).toBe(
      'Bambu Lab PLA Silk+ Titan Gray',
    );
  });

  it('leaves a stored name exactly as it was', () => {
    expect(formatSpoolDisplayName(makeSpool({ color_name: 'Jade White' }), '{color_name}')).toBe('Jade White');
  });
});
