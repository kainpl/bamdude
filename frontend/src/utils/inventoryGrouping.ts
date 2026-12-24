import type { InventoryColorStat, InventorySpool } from '../api/client';

// Synthesize a spool-shaped object for a group's collapsed header row: the
// quantity fields (label_weight, weight_used, core_weight) are summed across
// members so the header shows group totals (#1368), while identity fields are
// carried from the lowest-id member, like the server representative. Fields
// outside the group key (lot, purchase date) must not change with member order.
// The expanded per-spool rows keep using the real per-member spools.
export function aggregateGroupSpool(spools: InventorySpool[]): InventorySpool {
  const base = spools.reduce((first, spool) => spool.id < first.id ? spool : first);
  let labelWeight = 0;
  let weightUsed = 0;
  let coreWeight = 0;
  let scaleWeight: number | null = 0;
  for (const s of spools) {
    labelWeight += s.label_weight;
    weightUsed += s.weight_used;
    coreWeight += s.core_weight;
    scaleWeight = scaleWeight == null || s.last_scale_weight == null ? null : scaleWeight + s.last_scale_weight;
  }
  return {
    ...base,
    label_weight: labelWeight,
    weight_used: weightUsed,
    core_weight: coreWeight,
    last_scale_weight: scaleWeight,
    last_weighed_at: null,
  };
}

/** What is left of one stored color: a row of `GET /inventory/stats/by-color`, or a Spoolman spool. */
export type ColorStockRow = InventoryColorStat & { color_name_is_synthesized?: boolean };

/** One material, subtype and color of the stock (upstream #3284). */
export interface ColorStock {
  key: string;
  material: string;
  subtype: string;
  colorName: string;
  /** The stored color with the most left, for the swatch. */
  sample: ColorStockRow;
  spools: number;
  remaining: number;
  brands: string[];
}

/** One live Spoolman spool as a stock row: that inventory is summed here, not by our server. */
export function spoolColorStockRow(s: InventorySpool): ColorStockRow {
  return {
    material: s.material,
    subtype: s.subtype,
    brand: s.brand,
    color_name: s.color_name,
    color_name_is_synthesized: s.color_name_is_synthesized,
    rgba: s.rgba,
    extra_colors: s.extra_colors,
    effect_type: s.effect_type,
    count: 1,
    remaining_g: Math.max(0, s.label_weight - s.weight_used),
  };
}

/** The hex codes of a color without a name: every stop of a multicolor one, whose `rgba` may be a placeholder. */
function hexesOf(row: ColorStockRow): string {
  return (row.extra_colors || row.rgba || '')
    .split(',')
    .map((hex) => hex.trim().replace('#', '').slice(0, 6).toUpperCase())
    .filter(Boolean)
    .map((hex) => `#${hex}`)
    .join(' + ');
}

/**
 * The stock of each color, from rows already summed per stored color and brand.
 *
 * The subtype is part of the key (a matte PLA is not a basic one), the brand is
 * not: black PLA Basic of two makers adds up. The color is the name the page
 * shows for the spool, without regard to case, or its hex when it has none; that
 * name needs the color catalog, so this last sum is the page's. Heaviest
 * material first, then heaviest color.
 */
export function stockByColor(rows: ColorStockRow[], colorNameOf: (row: ColorStockRow) => string | null): ColorStock[] {
  const stock = new Map<string, ColorStock>();
  const materialTotals = new Map<string, number>();
  const materialKey = (material: string) => material.trim().toLowerCase();
  for (const row of rows) {
    const material = (row.material || '').trim();
    const subtype = (row.subtype || '').trim();
    const colorName = colorNameOf(row)?.trim() || hexesOf(row);
    const key = [material, subtype, colorName].map((part) => part.toLowerCase()).join('|');
    materialTotals.set(materialKey(material), (materialTotals.get(materialKey(material)) ?? 0) + row.remaining_g);
    const known = stock.get(key);
    if (!known) {
      stock.set(key, {
        key, material, subtype, colorName, sample: row, spools: row.count, remaining: row.remaining_g,
        brands: row.brand ? [row.brand] : [],
      });
      continue;
    }
    known.spools += row.count;
    known.remaining += row.remaining_g;
    if (row.remaining_g > known.sample.remaining_g) known.sample = row;
    if (row.brand && !known.brands.includes(row.brand)) known.brands.push(row.brand);
  }
  const total = (row: ColorStock) => materialTotals.get(materialKey(row.material)) ?? 0;
  return [...stock.values()]
    .map((row) => ({ ...row, brands: [...row.brands].sort((a, b) => a.localeCompare(b)) }))
    .sort((a, b) =>
      total(b) - total(a)
      || materialKey(a.material).localeCompare(materialKey(b.material))
      || b.remaining - a.remaining
      || a.key.localeCompare(b.key));
}
