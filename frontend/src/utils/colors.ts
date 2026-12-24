import { colorDistance } from './amsHelpers';

// Runtime color-name catalog, populated once at app startup by ColorCatalogProvider
// from /api/inventory/colors/map. The backend color_catalog table is the single
// source of truth - no hardcoded hex→name tables live on the frontend anymore
// (upstream #857: suffix-based fallbacks were structurally guaranteed to produce
// wrong names for any color the hand-maintained list didn't happen to cover).
//
// Keyed by lowercase 6-char hex (no leading '#'). Lookups before the provider has
// fetched the catalog fall through to hexToColorName (HSL-based bucketing). A
// subscribe/getSnapshot pair lets React components re-render via
// useSyncExternalStore when the catalog loads, so pages that mount before the
// fetch resolves (InventoryPage, PrintersPage) update to the catalog name once it
// arrives instead of staying stuck on the HSL fallback.

let runtimeColorCatalog: Record<string, string> = {};
// Names a plain hex lookup cannot reach, keyed "<material>|<hex>". A hex is not
// one colour in Bambu's range -- #FFFFFF is Jade White in PLA Basic and Ivory
// White in PLA Matte -- so a caller that knows the material (an AMS slot knows
// it as tray_sub_brands) gets the right one instead of whichever row the
// backend's collapse happened to keep (#2875).
let runtimeMaterialCatalog: Record<string, string> = {};
// Every Bambu Lab catalogue colour, for naming a hex no exact lookup finds. A
// colour picked on the printer's screen is reported a step or two off the
// catalogue's hex -- 5A657B for Blue Grey 5B6579 -- and fell through to the hue
// bucket, which called it "Blue" (upstream #3279). Rows of the backend's
// color_catalog, never a table of our own.
export interface BambuCatalogColor {
  hex: string;
  name: string;
  material: string;
}
let runtimeBambuColors: BambuCatalogColor[] = [];
// Bambu preset id (upper case) to its product line in lower case: GFA00 -> "pla basic".
let runtimePresetMaterials: Record<string, string> = {};
// Nearest-name answers by "<line>|<hex>": each miss compares against every
// Bambu colour. Emptied whenever the catalogue is replaced.
let nearestNameCache = new Map<string, string | null>();
// CIEDE2000 delta-E within which a hex is taken to be the catalogue colour.
// Blue Grey's two hexes are 0.78 apart; the next Bambu colour from 5A657B is
// 8.3 away. Different Bambu colours can sit closer than this ACROSS product
// lines, which is why the slot's own line is searched first.
const NEAREST_NAME_MAX_DELTA_E = 3;
let catalogVersion = 0;
const catalogListeners = new Set<() => void>();

export function setColorCatalog(
  map: Record<string, string>,
  byMaterial?: Record<string, string>,
  bambu?: BambuCatalogColor[],
  presetMaterials?: Record<string, string>,
): void {
  // Normalize keys to lowercase 6-char hex (no '#'), defensively. Backend already
  // does this, but the frontend contract is explicit so callers from tests or
  // future integrations can't accidentally break lookups.
  const normalized: Record<string, string> = {};
  for (const [key, value] of Object.entries(map)) {
    if (!key || !value) continue;
    const hex = key.replace('#', '').toLowerCase().slice(0, 6);
    if (hex.length === 6) normalized[hex] = value;
  }
  const normalizedByMaterial: Record<string, string> = {};
  for (const [key, value] of Object.entries(byMaterial || {})) {
    if (!key || !value) continue;
    // Split on the LAST separator: a material is free text (users edit the
    // catalog) and may itself contain a '|'.
    const cut = key.lastIndexOf('|');
    if (cut <= 0) continue;
    const material = key.slice(0, cut).trim().toLowerCase();
    const cleanHex = key.slice(cut + 1).replace('#', '').toLowerCase().slice(0, 6);
    if (material && cleanHex.length === 6) normalizedByMaterial[`${material}|${cleanHex}`] = value;
  }
  runtimeColorCatalog = normalized;
  runtimeMaterialCatalog = normalizedByMaterial;
  runtimeBambuColors = (bambu || [])
    .map((entry) => ({
      hex: (entry?.hex || '').replace('#', '').toLowerCase().slice(0, 6),
      name: entry?.name || '',
      material: (entry?.material || '').trim().toLowerCase(),
    }))
    .filter((entry) => /^[0-9a-f]{6}$/.test(entry.hex) && entry.name);
  const normalizedPresets: Record<string, string> = {};
  for (const [preset, line] of Object.entries(presetMaterials || {})) {
    if (preset && line) normalizedPresets[preset.trim().toUpperCase()] = line.trim().toLowerCase();
  }
  runtimePresetMaterials = normalizedPresets;
  nearestNameCache = new Map();
  catalogVersion += 1;
  // Snapshot listeners to avoid mutation-during-iteration if a listener unsubscribes.
  for (const listener of Array.from(catalogListeners)) {
    listener();
  }
}

export function subscribeColorCatalog(listener: () => void): () => void {
  catalogListeners.add(listener);
  return () => {
    catalogListeners.delete(listener);
  };
}

export function getColorCatalogVersion(): number {
  return catalogVersion;
}

/** Test-only hook: reset the catalog to empty so unit tests can exercise fallbacks. */
export function __resetColorCatalogForTests(): void {
  runtimeColorCatalog = {};
  runtimeMaterialCatalog = {};
  runtimeBambuColors = [];
  runtimePresetMaterials = {};
  nearestNameCache = new Map();
  catalogVersion = 0;
  catalogListeners.clear();
}

/**
 * Convert hex color to basic color name using HSL analysis.
 * Used as fallback when hex is not in the runtime catalog.
 */
/**
 * Colour families, in the order the Inventory's Color column sorts them.
 *
 * Chromatic families run in rainbow order with Brown after them — it is a dark
 * orange by hue and would otherwise split the oranges in half — then the
 * neutrals light-to-dark, then Clear.
 */
export const COLOR_FAMILY_ORDER = [
  'Red',
  'Orange',
  'Yellow',
  'Green',
  'Cyan',
  'Blue',
  'Purple',
  'Pink',
  'Brown',
  'White',
  'Light Gray',
  'Gray',
  'Dark Gray',
  'Black',
  'Clear',
] as const;

export type ColorFamily = (typeof COLOR_FAMILY_ORDER)[number];

/** Families whose hue carries no meaning — see `colorSortKey`. */
const ACHROMATIC_FAMILIES = new Set<ColorFamily>([
  'White',
  'Light Gray',
  'Gray',
  'Dark Gray',
  'Black',
  'Clear',
]);

interface Hsl {
  h: number;
  s: number;
  l: number;
}

/** Parse 6/8-char hex (with or without '#') to HSL, or null if unparseable. */
export function hexToHsl(hex: string | null | undefined): Hsl | null {
  if (!hex || hex.length < 6) return null;
  const cleanHex = hex.replace('#', '');
  const r = parseInt(cleanHex.substring(0, 2), 16);
  const g = parseInt(cleanHex.substring(2, 4), 16);
  const b = parseInt(cleanHex.substring(4, 6), 16);
  if (Number.isNaN(r) || Number.isNaN(g) || Number.isNaN(b)) return null;

  const max = Math.max(r, g, b) / 255;
  const min = Math.min(r, g, b) / 255;
  const l = (max + min) / 2;

  let h = 0;
  let s = 0;
  if (max !== min) {
    const d = max - min;
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    const rNorm = r / 255, gNorm = g / 255, bNorm = b / 255;
    if (max === rNorm) h = ((gNorm - bNorm) / d + (gNorm < bNorm ? 6 : 0)) / 6;
    else if (max === gNorm) h = ((bNorm - rNorm) / d + 2) / 6;
    else h = ((rNorm - gNorm) / d + 4) / 6;
  }

  return { h: h * 360, s, l };
}

/**
 * Classify a hex colour into one of `COLOR_FAMILY_ORDER`, or null when the
 * value cannot be parsed.
 *
 * ⚠️ The single source of truth for BOTH the fallback colour name shown when a
 * hex is not in the catalog and the order the Color column sorts in, so the two
 * cannot drift into disagreeing about what counts as brown or grey.
 */
export function colorFamily(hex: string | null | undefined): ColorFamily | null {
  if (!hex || hex.length < 6) return null;
  const cleanHex = hex.replace('#', '');
  // Alpha=00 → fully transparent. Name it 'Clear' before falling through to
  // RGB-based naming, otherwise #00000000 (Bambu's transparent code) would
  // resolve to 'Black' via the HSL fallback (#1545).
  if (cleanHex.length === 8 && cleanHex.substring(6, 8).toLowerCase() === '00') {
    return 'Clear';
  }
  const r = parseInt(cleanHex.substring(0, 2), 16);
  const g = parseInt(cleanHex.substring(2, 4), 16);
  const b = parseInt(cleanHex.substring(4, 6), 16);

  const max = Math.max(r, g, b) / 255;
  const min = Math.min(r, g, b) / 255;
  const l = (max + min) / 2;

  let h = 0;
  let s = 0;

  if (max !== min) {
    const d = max - min;
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    const rNorm = r / 255, gNorm = g / 255, bNorm = b / 255;
    if (max === rNorm) h = ((gNorm - bNorm) / d + (gNorm < bNorm ? 6 : 0)) / 6;
    else if (max === gNorm) h = ((bNorm - rNorm) / d + 2) / 6;
    else h = ((rNorm - gNorm) / d + 4) / 6;
  }
  h = h * 360;

  if (l < 0.15) return 'Black';
  if (l > 0.85) return 'White';
  if (s < 0.15) {
    if (l < 0.4) return 'Dark Gray';
    if (l > 0.6) return 'Light Gray';
    return 'Gray';
  }
  // Brown is orange/yellow hue with lower lightness
  if (h >= 15 && h < 45 && l < 0.45) return 'Brown';
  if (h >= 45 && h < 70 && l < 0.40) return 'Brown';
  if (h < 15 || h >= 345) return 'Red';
  if (h < 45) return 'Orange';
  if (h < 70) return 'Yellow';
  if (h < 150) return 'Green';
  if (h < 200) return 'Cyan';
  if (h < 260) return 'Blue';
  if (h < 290) return 'Purple';
  return 'Pink';
}

/**
 * Convert hex color to basic color name using HSL analysis.
 * Used as fallback when hex is not in the runtime catalog.
 */
export function hexToColorName(hex: string | null | undefined): string {
  return colorFamily(hex) ?? 'Unknown';
}

/**
 * The hex of a colour written as text — when the text IS a hex (`#ff0000`,
 * `ff0000`) or names a catalog colour (case-insensitive) — else `null`.
 * Never a guess: a swatch of an invented colour is worse than none (WS-13 E7 C03).
 */
export function hexForColorName(text: string | null | undefined): string | null {
  const value = (text ?? '').trim();
  if (!value) return null;
  const hex = /^#?([0-9a-f]{6})$/i.exec(value);
  if (hex) return `#${hex[1].toLowerCase()}`;
  const wanted = value.toLowerCase();
  for (const [key, name] of Object.entries(runtimeColorCatalog)) {
    if (name.toLowerCase() === wanted) return `#${key}`;
  }
  return null;
}

/**
 * Sort key placing a spool colour in rainbow order.
 *
 * Returns a fixed-width string so it drops straight into the Inventory table's
 * existing ``string | number`` comparison. Ascending = Red first.
 *
 * ⚠️ A straight hue → saturation → lightness sort does not survive contact with
 * a real inventory: a near-neutral still has a hue, and it can be anything.
 * Measured on a 30-spool inventory, a titanium grey (hue 210°, saturation 0.04)
 * landed among the blues and a warm grey next to the reds, and the oranges were
 * split around brown. Black, white and pure silver happen to clump correctly —
 * zero saturation sorts first within hue 0 — but anything a shade off neutral
 * flies into the colours.
 *
 * So the FAMILY leads and the continuous sort runs inside it. Within a neutral
 * family hue is discarded rather than sorted on, for the same reason it is not
 * trusted to pick the family: ordering greys by 210° against 340° is ordering
 * them by noise. Neutrals go light-to-dark instead, matching the order of the
 * families themselves.
 *
 * ⚠️ Families come from ``colorFamily`` — the same classifier that names a
 * colour the catalog does not know — so the swatch column and the Color Name
 * column cannot drift into disagreeing about what counts as brown or grey.
 *
 * Unparseable or missing colours sort last ascending, so a spool with no colour
 * recorded never leads the list.
 */
export function colorSortKey(rgba: string | null | undefined): string {
  const family = colorFamily(rgba);
  if (!family) return '99|0000|0000|0000';

  const rank = String(COLOR_FAMILY_ORDER.indexOf(family)).padStart(2, '0');
  const hsl = hexToHsl(rgba) ?? { h: 0, s: 0, l: 0 };
  const pad4 = (n: number) => String(Math.round(n)).padStart(4, '0');

  if (ACHROMATIC_FAMILIES.has(family)) {
    // Lightness descending, so lighter shades lead within the family just as
    // White leads Black across families. Hue is deliberately zeroed.
    return `${rank}|0000|${pad4(1000 - hsl.l * 1000)}|${pad4(hsl.s * 1000)}`;
  }
  return `${rank}|${pad4(hsl.h * 10)}|${pad4(hsl.s * 1000)}|${pad4(hsl.l * 1000)}`;
}

/**
 * Get color name from hex color.
 * Looks up the runtime color catalog (backend-sourced), then falls back to HSL.
 *
 * Pass `material` whenever the caller knows which variant the colour belongs to
 * -- for an AMS slot that is the printer's own `tray_sub_brands` ("PLA Matte").
 * Without it a white Matte spool reads "Jade White", the PLA Basic name that
 * shares its hex, because the flat map can only keep one name per hex (#2875).
 * An unknown material falls through to the flat lookup, so passing one can only
 * ever improve the answer.
 */
export function getColorName(hexColor: string, material?: string | null, trayInfoIdx?: string | null): string {
  if (!hexColor) return hexToColorName(hexColor);
  const clean = hexColor.replace('#', '').toLowerCase();
  if (clean.length === 8 && clean.substring(6, 8) === '00') return 'Clear';
  const hex = clean.substring(0, 6);
  // Without RFID the printer sends no tray_sub_brands, but it does report the
  // preset picked on its screen, and a Bambu preset names its product line.
  const line = (material || '').trim().toLowerCase() || runtimePresetMaterials[(trayInfoIdx || '').trim().toUpperCase()] || '';
  if (line) {
    const qualified = runtimeMaterialCatalog[`${line}|${hex}`];
    if (qualified) return qualified;
  }
  const lineColors = line ? runtimeBambuColors.filter((entry) => entry.material === line) : [];
  if (lineColors.length > 0) {
    const inLine = nearestBambuColorName(hex, line, lineColors);
    if (inLine) return inLine;
  }
  const mapped = runtimeColorCatalog[hex];
  if (mapped) return mapped;
  // Other lines only for a slot whose own line has no Bambu colours: a PLA
  // Basic grey is not Translucent Gray because PLA Basic's Gray is further off.
  if (lineColors.length === 0) {
    const anyLine = nearestBambuColorName(hex, '', runtimeBambuColors);
    if (anyLine) return anyLine;
  }
  return hexToColorName(hexColor);
}

/**
 * The colour in `entries` within NEAREST_NAME_MAX_DELTA_E of `hex`, or null.
 * Nearest wins, the first listed on a tie. `line` keys the cache: the same hex
 * has a different answer in each product line.
 */
function nearestBambuColorName(hex: string, line: string, entries: BambuCatalogColor[]): string | null {
  const cacheKey = `${line}|${hex}`;
  const cached = nearestNameCache.get(cacheKey);
  if (cached !== undefined) return cached;

  let best: string | null = null;
  let bestDistance = Infinity;
  for (const entry of entries) {
    const distance = colorDistance(hex, entry.hex);
    if (distance !== null && distance < bestDistance) {
      best = entry.name;
      bestDistance = distance;
    }
  }
  const name = bestDistance <= NEAREST_NAME_MAX_DELTA_E ? best : null;
  nearestNameCache.set(cacheKey, name);
  return name;
}

/**
 * Label two colours so a reader can tell which is which (upstream #2941).
 *
 * `getColorName` falls back to a coarse family bucket for a hex the catalogue
 * does not hold, so a slicer profile's near-pure `#0028FF` and Bambu's navy
 * `#0A2989` are both "Blue", and a mismatch warning between them reads as a
 * contradiction of the two identical names either side of it. When the names
 * collide the hex — what actually differs — is appended to both. Distinct names
 * come back untouched; a side with no name falls back to its hex; a pair with no
 * usable hex keeps the bare names rather than growing an empty "()".
 */
export function disambiguateColorNames(
  first: { name?: string | null; hex?: string | null },
  second: { name?: string | null; hex?: string | null },
): [string, string] {
  const hexLabel = (hex?: string | null): string => {
    const clean = (hex ?? '').replace('#', '').trim().slice(0, 6).toUpperCase();
    return /^[0-9A-F]{6}$/.test(clean) ? `#${clean}` : '';
  };

  const firstName = (first.name ?? '').trim();
  const secondName = (second.name ?? '').trim();
  const firstHex = hexLabel(first.hex);
  const secondHex = hexLabel(second.hex);

  if (!firstName || !secondName) return [firstName || firstHex, secondName || secondHex];
  if (firstName.toLowerCase() !== secondName.toLowerCase()) return [firstName, secondName];
  if (!firstHex && !secondHex) return [firstName, secondName];

  return [
    firstHex ? `${firstName} (${firstHex})` : firstName,
    secondHex ? `${secondName} (${secondHex})` : secondName,
  ];
}

/**
 * Resolve a spool's display color name.
 * Tries: stored color_name (if it's a readable name) → runtime catalog via rgba → null.
 * Detects Bambu internal codes (e.g. "A06-D0") and ignores them in favor of hex lookup
 * because the same code is not globally unique across material families (#857).
 */
/**
 * The name of a spool that carries more than one colour.
 *
 * ⚠️ Without this, a two-colour spool is named after ONE of its colours —
 * whichever firmware happened to list first — and that is not a rough label, it
 * is a wrong one. A black-and-white spool called "Black" is a spool somebody
 * will pick for a black print.
 *
 * No library is involved, and none is needed: `getColorName` already resolves a
 * hex against the `color_catalog` (Bambu Lab's own names win on an exact match)
 * and falls back to an HSL description for anything unknown. This only stops us
 * pretending the list has one element.
 *
 * Returns null for an empty list so callers keep their existing "-" placeholder.
 */
export function resolveMultiColorName(cols: string[] | null | undefined): string | null {
  const list = (cols ?? []).filter(Boolean);
  if (!list.length) return null;
  const names: string[] = [];
  for (const c of list) {
    const name = getColorName(c);
    // Two bands of the same family read as one name; say it once.
    if (name && !names.includes(name)) names.push(name);
  }
  if (!names.length) return null;
  // Three is where a slot tooltip stops being readable; the rest become "+N".
  if (names.length > 3) return `${names.slice(0, 3).join(' + ')} +${names.length - 3}`;
  return names.join(' + ');
}

/**
 * The colour NAME to show for a spool.
 *
 * Tries: a stored name the user (or their tag) set → the runtime catalogue via
 * rgba → a synthesised name after all → null.
 *
 * Two kinds of stored name are not answers and defer to the hex:
 * - a Bambu internal code ("A06-D0") some RFID tags carry instead of a name —
 *   not unique across material families, so untranslatable on its own (#857);
 * - a name synthesised from the spool's subtype because the inventory backend
 *   had none (upstream e4a9ef45, #3090): Spoolman has no colour-name field, so
 *   every Spoolman spool arrives with its subtype in `color_name` and
 *   `color_name_is_synthesized` set. "Silk+" is not a colour — a weaker answer
 *   than the catalogue, still better than nothing when the hex resolves to none.
 */
export function resolveSpoolColorName(
  colorName: string | null,
  rgba: string | null,
  colorNameIsSynthesized = false,
): string | null {
  const readable = colorName && !/^[A-Z]\d+-[A-Z]\d+$/.test(colorName) ? colorName : null;
  if (readable && !colorNameIsSynthesized) {
    return readable;
  }
  // Try hex color lookup from rgba via the runtime catalog
  if (rgba && rgba.length >= 6) {
    const clean = rgba.replace('#', '').toLowerCase();
    // Transparent rgba: don't fall through to the RGB-based lookup that would
    // return 'Black' for #00000000 (#1545).
    if (clean.length === 8 && clean.substring(6, 8) === '00') return 'Clear';
    const hex = clean.substring(0, 6);
    const mapped = runtimeColorCatalog[hex];
    if (mapped) return mapped;
  }
  // A synthesised subtype is a poor colour name and a fine last resort — it at
  // least says what the spool is. A bare code never is.
  if (readable) return readable;
  // Return null (displayed as "-") - better than showing a code
  return null;
}

/**
 * Build an inline-style object for a simple filament swatch (div / button
 * background). Opaque colours return a plain `backgroundColor`; transparent
 * (alpha=00) returns a checkerboard so the swatch is visible instead of an
 * invisible element (#1545). Null / unparseable input falls back to `#808080`.
 * `FilamentSwatch` already paints a richer checkerboard underlay automatically;
 * use this only when retro-fitting an existing simple swatch site.
 */
// The transparency checkerboard, shared by every swatch that shows a
// translucent colour, so the fully- and partly-transparent branches cannot
// drift apart.
const CHECKERBOARD = 'repeating-conic-gradient(#979797 0% 25%, #f5f5f5 0% 50%)';

export function getSwatchStyle(rgba: string | null | undefined): {
  backgroundColor?: string;
  backgroundImage?: string;
  backgroundSize?: string;
} {
  if (!rgba) return { backgroundColor: '#808080' };
  const clean = rgba.replace(/^#/, '');
  if (clean.length < 6) return { backgroundColor: '#808080' };
  if (clean.length >= 8) {
    const alpha = clean.substring(6, 8).toLowerCase();
    if (alpha === '00') {
      return { backgroundImage: CHECKERBOARD, backgroundSize: '8px 8px' };
    }
    if (alpha !== 'ff') {
      // Partly translucent (upstream 73912d4f, #2912): the colour at its real
      // alpha OVER the checkerboard, so the swatch shows both the tint and that
      // it is see-through. Dropping to the RGB prefix drew a 10%-alpha spool as
      // an opaque one. Two image layers rather than backgroundColor: a
      // background colour paints UNDER the image, which would put the
      // checkerboard on top of the tint.
      const translucent = `#${clean.substring(0, 8)}`;
      return {
        backgroundImage: `linear-gradient(${translucent}, ${translucent}), ${CHECKERBOARD}`,
        backgroundSize: '100% 100%, 8px 8px',
      };
    }
  }
  return { backgroundColor: `#${clean.substring(0, 6)}` };
}

/**
 * Parse an RGBA hex string (e.g., "FF0000FF") to a CSS rgba() color.
 * Returns null for empty, all-zero, or fully transparent colors.
 */
export function parseFilamentColor(rgba: string): string | null {
  if (!rgba || rgba === '00000000' || rgba.length < 6) return null;
  const r = rgba.slice(0, 2);
  const g = rgba.slice(2, 4);
  const b = rgba.slice(4, 6);
  const a = rgba.length >= 8 ? parseInt(rgba.slice(6, 8), 16) / 255 : 1;
  if (a === 0) return null;
  return `rgba(${parseInt(r, 16)}, ${parseInt(g, 16)}, ${parseInt(b, 16)}, ${a})`;
}

/**
 * Check if a hex color is light (for choosing text contrast).
 * Uses luminance formula: 0.299*R + 0.587*G + 0.114*B.
 */
export function isLightColor(hex: string | null): boolean {
  if (!hex || hex.length < 6) return false;
  const cleanHex = hex.replace('#', '');
  // Transparent swatches are painted over the light/mid-gray checkerboard
  // underlay, so treat them as light for text-contrast purposes (#1545).
  if (cleanHex.length === 8 && cleanHex.slice(6, 8).toLowerCase() === '00') return true;
  const r = parseInt(cleanHex.slice(0, 2), 16);
  const g = parseInt(cleanHex.slice(2, 4), 16);
  const b = parseInt(cleanHex.slice(4, 6), 16);
  return (0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.6;
}
