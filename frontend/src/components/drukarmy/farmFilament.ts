import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';

import { api, type DrukArmyRequestFilters } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { canonicalFilamentType } from '../../utils/amsHelpers';
import { colorFamily, hexToHsl, type ColorFamily } from '../../utils/colors';
import { spoolColorStockRow, type ColorStockRow } from '../../utils/inventoryGrouping';
import { slotInventoryMode } from '../../utils/slotInventoryMode';
import { WEIGHT_MAX, type ChosenFilters } from './filterKeys';
import type { DRUKARMY_COLORS } from './requestText';

type Material = DrukArmyRequestFilters['materials'][number];
type DrukarmyColor = (typeof DRUKARMY_COLORS)[number];

/** What is left of one material, or of one colour of it, and the filters that ask for what it can print. */
export interface FarmFilament {
  key: string;
  /** The material's name on the farm, and the form it is compared by. */
  material: string;
  type: string;
  /** Null: every colour of the material together. */
  color: DrukarmyColor | null;
  grams: number;
  asks: Pick<ChosenFilters, 'material' | 'color' | 'batch_weight_max'>;
}

/** DrukArmy has no pink: such a spool counts in its material only. */
const COLOR_OF: Partial<Record<ColorFamily, DrukarmyColor>> = {
  Red: 'red',
  Orange: 'orange',
  Yellow: 'yellow',
  Green: 'green',
  Cyan: 'light_blue',
  Blue: 'blue',
  Purple: 'purple',
  Brown: 'brown',
  White: 'white',
  'Light Gray': 'gray',
  Gray: 'gray',
  'Dark Gray': 'gray',
  Black: 'black',
  Clear: 'transparent',
};

/**
 * The materials a name stands for, in the form they are compared by. DrukArmy's names are typed by
 * people: "PETG Carbon" is our PETG-CF, "TPU 95A" is TPU, "ABS/ASA" is either.
 */
function materialsOf(name: string): string[] {
  return name
    .toUpperCase()
    .split(/[/,]/)
    .map((part) =>
      canonicalFilamentType(
        part
          .replace(/\b\d+ ?[AD]\b/g, ' ')
          .replace(/CARBO+N/, 'CF')
          .replace(/[^A-Z0-9]+/g, '-')
          .replace(/^-|-$/g, ''),
      ),
    )
    .filter(Boolean);
}

/** The one colour DrukArmy would call a spool; null for several colours, none, or one it has no word for. */
function colorOf(row: ColorStockRow): DrukarmyColor | null {
  if (row.extra_colors?.includes(',')) return null;
  if (/khaki|olive|\barmy\b|хакі|олив/i.test(row.color_name ?? '')) return 'khaky';
  const family = colorFamily(row.rgba);
  if (!family) return null;
  const hsl = hexToHsl(row.rgba);
  if (family !== 'Clear' && hsl && hsl.h >= 40 && hsl.h <= 110 && hsl.s >= 0.15 && hsl.s <= 0.65 && hsl.l >= 0.18 && hsl.l <= 0.6) {
    return 'khaky';
  }
  return COLOR_OF[family] ?? null;
}

/** Whether a colour is plainly dark or light. A bright one is neither. */
function shadeOf(row: ColorStockRow): 'dark' | 'light' | null {
  const hsl = hexToHsl(row.rgba);
  if (!hsl || colorFamily(row.rgba) === 'Clear') return null;
  const [r, g, b] = [0, 2, 4].map((at) => parseInt((row.rgba as string).replace('#', '').slice(at, at + 2), 16) / 255);
  const brightness = 0.299 * r + 0.587 * g + 0.114 * b;
  if (hsl.l < 0.35 && brightness < 0.35) return 'dark';
  return hsl.l > 0.65 && brightness > 0.7 ? 'light' : null;
}

const total = (rows: ColorStockRow[]) => Math.floor(rows.reduce((sum, row) => sum + row.remaining_g, 0));

function groupBy<T, K>(entries: T[], keyOf: (entry: T) => K): Map<K, T[]> {
  const groups = new Map<K, T[]>();
  for (const entry of entries) {
    const key = keyOf(entry);
    groups.set(key, [...(groups.get(key) ?? []), entry]);
  }
  return groups;
}

/**
 * The stock in DrukArmy's words: each material it asks for with all its spools together, then its
 * colours, the heaviest first. DrukArmy compares colours exactly, so a black spool also asks for
 * "any" and "dark": those requests take black too. A material the section does not ask for is left out.
 */
export function farmFilament(rows: ColorStockRow[], materials: Material[]): FarmFilament[] {
  // Filament for supports prints no part, whatever plastic it is made of.
  const parts = rows.filter((row) => row.remaining_g > 0 && !/support/i.test(`${row.material} ${row.subtype ?? ''}`));
  return [...groupBy(parts, (row) => materialsOf(row.material)[0] ?? '')]
    .map(([key, spools]) => ({
      key,
      spools,
      name: spools.reduce((most, row) => (row.remaining_g > most.remaining_g ? row : most)).material.trim(),
      ids: materials.filter(({ name }) => materialsOf(name).includes(key)).map(({ id }) => String(id)),
    }))
    .filter(({ key, spools, ids }) => key && ids.length > 0 && total(spools) > 0)
    .sort((a, b) => total(b.spools) - total(a.spools))
    .flatMap(({ key, spools, name, ids }) => {
      const entry = (group: ColorStockRow[], color: DrukarmyColor | null, colors: string[]): FarmFilament => ({
        key: `${key} ${color ?? ''}`,
        material: name,
        type: key,
        color,
        grams: total(group),
        asks: { material: ids, color: colors, batch_weight_max: [String(Math.min(total(group), WEIGHT_MAX))] },
      });
      const byColor = [...groupBy(spools, colorOf)]
        .flatMap(([color, group]) => {
          if (!color || total(group) === 0) return [];
          const [shade, ...others] = new Set(group.map(shadeOf));
          return [entry(group, color, [color, ...(shade && others.length === 0 ? [shade] : []), 'any'])];
        })
        .sort((a, b) => b.grams - a.grams);
      return [entry(spools, null, []), ...byColor];
    });
}

/** The materials something may be printed in, by what the farm has: the most first, the rest as they came.
 *  `type` is our word for it; for a name of several it is the one there is more of. */
export function byFarmStock(names: string[], stock: FarmFilament[]): { name: string; type: string | null; grams: number }[] {
  const gramsOf = (type: string) => stock.find((entry) => entry.type === type && entry.color === null)?.grams ?? 0;
  return names
    .map((name) => {
      const [most] = materialsOf(name)
        .map((type) => ({ type, grams: gramsOf(type) }))
        .sort((a, b) => b.grams - a.grams);
      return { name, type: most?.type ?? null, grams: most?.grams ?? 0 };
    })
    .sort((a, b) => b.grams - a.grams);
}

/** What is left in the inventory in use, ours or Spoolman; empty for who may not see it. */
export function useFarmFilament(materials: Material[] | undefined): FarmFilament[] {
  const { hasPermission } = useAuth();
  const wanted = hasPermission('inventory:read') && !!materials?.length;
  // The keys of the Inventory page: whatever refreshes it refreshes this.
  const status = useQuery({ queryKey: ['spoolman-status'], queryFn: api.getSpoolmanStatus, staleTime: 60_000, enabled: wanted });
  const mode = slotInventoryMode(status.data);
  const own = useQuery({
    queryKey: ['inventory-spools', 'stock-by-color'],
    queryFn: api.getStockByColor,
    enabled: wanted && mode === 'builtin',
  });
  const spoolman = useQuery({
    queryKey: ['spoolman-inventory-spools'],
    queryFn: () => api.getSpoolmanInventorySpools(false),
    staleTime: 30_000,
    enabled: wanted && mode === 'spoolman',
  });
  return useMemo(() => {
    // The Inventory page keeps archived spools under the same key.
    const rows =
      mode === 'builtin' ? own.data
      : mode === 'spoolman' ? spoolman.data?.filter((spool) => !spool.archived_at).map(spoolColorStockRow)
      : undefined;
    return rows && materials ? farmFilament(rows, materials) : [];
  }, [mode, own.data, spoolman.data, materials]);
}
