/**
 * The variant(s) of a filament profile a value set in the Filament tab goes into (G01·Н §12).
 *
 * A filament profile of a dual-nozzle printer holds one value per variant
 * (`filament_extruder_variant`: H2D PLA `filament_max_volumetric_speed` 25 / 40 / 40 for
 * Standard, High Flow and E3D High Flow). The slice writes a typed value only into the variants
 * the slot can print with – by the sides the nozzle plan may put it on and the flow of each side
 * (`filament_overrides.variant_indices` on the server, which decides; the preview names the
 * sides from the slice's own rule, `slot_sides`). The tab reads the same here only to show that
 * variant's value, or each possible one's.
 */
import type { NozzleFlowName, SliceProfileExtruders } from '../../api/client';
import type { SettingValue } from '../../types/slicerSettings';

/** Bambu Studio's flow classes, in its order: a side the printer profile names none for takes any. */
const FLOW_NAMES: readonly NozzleFlowName[] = ['Standard', 'High Flow', 'TPU High Flow', 'TPU285', 'E3D High Flow'];
/** Bambu Studio's default `extruder_type`. */
const DIRECT_DRIVE = 'Direct Drive';

/** What the printer profile says of its sides: each one's extruder type and the flows it has a variant for. */
export interface PrinterVariants {
  extruderTypes: string[];
  classes: string[][];
}

/** The printer profile's sides as the variants read them; `null` when the profile could not be read. */
export function printerVariants(
  values: Record<string, string | string[]> | undefined,
  extruders: SliceProfileExtruders | null | undefined,
): PrinterVariants | null {
  if (!extruders || extruders.count < 1) return null;
  const raw = values?.extruder_type;
  const types = raw === undefined ? [] : Array.isArray(raw) ? raw.map(String) : String(raw).split(',');
  const classes = Array.from({ length: extruders.count }, (_, i) => extruders.sides.find((s) => s.extruder === i + 1)?.classes ?? []);
  return { extruderTypes: types.map((t) => t.trim()), classes };
}

/**
 * The positions in the profile's variant list a typed value goes into: by the sides the slot may
 * print on (`null` – any side of the printer) and the flow of each (a side without one – every
 * flow it has a variant for). `null` for a profile of one variant, whose single value is the
 * slot's; every position when the printer profile is unread or nothing matches, so a typed value
 * is never lost.
 */
export function variantPositions(
  names: readonly string[],
  printer: PrinterVariants | null,
  sides: readonly number[] | null,
  flows: Readonly<Record<number, string | null | undefined>>,
): number[] | null {
  if (names.length <= 1) return null;
  const every = names.map((_, i) => i);
  if (!printer) return every;
  const count = printer.classes.length;
  const wanted = new Set<string>();
  const sideList = sides && sides.length > 0 ? [...sides].sort((a, b) => a - b) : Array.from({ length: count }, (_, i) => i + 1);
  for (const side of sideList) {
    if (side < 1 || side > count) continue;
    const kind = printer.extruderTypes[side - 1] || DIRECT_DRIVE;
    const flow = flows[side];
    const own = printer.classes[side - 1];
    const classes = flow ? [flow] : own.length > 0 ? own : FLOW_NAMES;
    for (const name of classes) wanted.add(`${kind} ${name}`);
  }
  const hits = every.filter((i) => wanted.has(names[i].trim()));
  return hits.length > 0 ? hits : every;
}

/** What the tab shows of one slot's profile for this slice. */
export interface FilamentVariantView {
  /** The variants a value set here goes into, by name; empty for a profile of one variant. */
  variants: string[];
  /** Their positions in the profile's list; `null` for a profile of one variant. */
  positions: number[] | null;
  /** The value each option shows: the first of those variants'. */
  baseline: Record<string, SettingValue>;
  /** The options whose variants hold different values: each variant's, by name. */
  differing: Record<string, { name: string; value: string }[]>;
}

/** The tab's view of a flattened filament profile for the sides and flows of this slice. */
export function filamentVariantView(
  values: Record<string, string | string[]>,
  printer: PrinterVariants | null,
  sides: readonly number[] | null,
  flows: Readonly<Record<number, string | null | undefined>>,
): FilamentVariantView {
  const rawNames = values.filament_extruder_variant;
  const names = rawNames === undefined ? [] : Array.isArray(rawNames) ? rawNames.map(String) : [String(rawNames)];
  const positions = variantPositions(names, printer, sides, flows);
  const baseline: Record<string, SettingValue> = {};
  const differing: Record<string, { name: string; value: string }[]> = {};
  for (const [key, value] of Object.entries(values)) {
    if (!Array.isArray(value)) {
      baseline[key] = value;
      continue;
    }
    if (positions !== null && value.length === names.length) {
      const picked = positions.map((p) => String(value[p]));
      baseline[key] = picked[0];
      if (picked.some((v) => v !== picked[0])) {
        differing[key] = positions.map((p) => ({ name: names[p], value: String(value[p]) }));
      }
    } else if (value.length > 0) {
      baseline[key] = String(value[0]);
    }
  }
  return { variants: positions === null ? [] : positions.map((p) => names[p]), positions, baseline, differing };
}
