/**
 * The form of "Assemble project", as plain data: defaults, validation and the request it becomes.
 * No React here — the dialog holds one `AssembleForm` in state and asks these functions.
 */
import type {
  AssemblyLayout,
  AssemblyProcessOverrides,
  AssemblyOrientation,
  AssemblyRecordResponse,
  AssemblyRequest,
  AssemblyRotationStep,
  BedType,
  PresetRef,
  RelayoutRequest,
} from '../../api/client';
import type { SlicerKind } from '../../hooks/useSlicerHealth';
import type { ProcessOption } from '../../types/slicerSettings';
import { bedPlateForSlicer, isBedType, rememberedBedPlate } from '../slicing-setup/bedPlates';

export const MAX_COPIES = 2000;
export const MAX_TARGETS = 8;
export const MAX_SPACING = 50;
export const MAX_PARTS = 100;
export const MAX_SOURCE_BYTES = 200 * 1024 * 1024;

// The choices the batch fields may take, in the portable names the server takes
// (AssemblyProcessOverrides' Literals; test_batch_choices_mirror_the_server.py
// holds the two together). A slicer offers those of them it has: its own value
// read as its portable name (`BATCH_PORTABLE`).
export const BATCH_CHOICES: Partial<Record<keyof AssemblyProcessOverrides, readonly string[]>> = {
  sparse_infill_pattern: [
    'rectilinear', 'alignedrectilinear', 'zigzag', 'crosszag', 'lockedzag', 'line', 'grid', 'triangles',
    'tri-hexagon', 'cubic', 'adaptivecubic', 'quartercubic', 'supportcubic', 'lightning', 'honeycomb',
    '3dhoneycomb', 'lateral-honeycomb', 'lateral-lattice', 'crosshatch', 'tpmsd', 'tpmsfk', 'gyroid',
    'concentric', 'hilbertcurve', 'archimedeanchords', 'octagramspiral',
  ],
  brim_type: ['auto_brim', 'brim_ears', 'outer_only', 'inner_only', 'outer_and_inner', 'no_brim'],
  support_type: ['normal(auto)', 'tree(auto)'],
  top_surface_pattern: [
    'monotonic', 'monotonicline', 'rectilinear', 'alignedrectilinear', 'concentric', 'hilbertcurve',
    'archimedeanchords', 'octagramspiral',
  ],
  bottom_surface_pattern: [
    'monotonic', 'monotonicline', 'rectilinear', 'alignedrectilinear', 'concentric', 'hilbertcurve',
    'archimedeanchords', 'octagramspiral',
  ],
  seam_position: ['nearest', 'aligned', 'aligned_back', 'back', 'random'],
};

// A slicer's own value under its portable name, where the two differ. Bambu
// Studio writes Rectilinear as `zig-zag` – its Zig Zag is `zigzag` – and the
// server writes it back so for a Studio slice (services/assembly/settings.py).
export const BATCH_PORTABLE: Record<SlicerKind, Partial<Record<keyof AssemblyProcessOverrides, Record<string, string>>>> = {
  orcaslicer: {},
  bambu_studio: {
    sparse_infill_pattern: { 'zig-zag': 'rectilinear' },
    top_surface_pattern: { 'zig-zag': 'rectilinear' },
    bottom_surface_pattern: { 'zig-zag': 'rectilinear' },
  },
};

/**
 * What a batch field offers on this slicer: the slicer's own choices, in their
 * portable names, that the server takes. A choice the slicer labels "Painted"
 * needs painting on a model, which an assembly has none of – Bambu Studio's
 * `brim_ears` is one, unlike OrcaSlicer's automatic mouse ears.
 */
export function offeredChoices(slicer: SlicerKind, key: keyof AssemblyProcessOverrides, option: ProcessOption) {
  const allowed = BATCH_CHOICES[key];
  if (!option.enum_values || !allowed) return null;
  const portable = BATCH_PORTABLE[slicer][key] ?? {};
  return option.enum_values
    .map((value, i) => ({ value: portable[value] ?? value, label: option.enum_labels?.[i] ?? value }))
    .filter((choice) => choice.label !== 'Painted' && allowed.includes(choice.value));
}

// Bounds of the numeric batch fields; keep the same bounds as AssemblyProcessOverrides on the server.
export const BATCH_NUMERIC_BOUNDS: Partial<Record<keyof AssemblyProcessOverrides, [min: number, max: number, integer?: true]>> = {
  layer_height: [0.01, 1],
  wall_loops: [0, 100, true],
  top_shell_layers: [0, 100, true],
  bottom_shell_layers: [0, 100, true],
  top_shell_thickness: [0, 100],
  bottom_shell_thickness: [0, 100],
  sparse_infill_density: [0, 100],
  brim_width: [0, 100],
  support_threshold_angle: [0, 90, true],
};

export const ORIENTATIONS: AssemblyOrientation[] = ['as_is', 'x+90', 'x-90', 'y+90', 'y-90', 'x180'];
export const ROTATION_STEPS: AssemblyRotationStep[] = [-1, 0, 180, 90, 45, 15, 5];

export interface PartRow {
  /** Absent on a re-layout: the parts are the stored ones, in their stored order. */
  fileId?: number;
  name: string;
  quantity: number;
  fill: boolean;
  orientation: AssemblyOrientation;
  // --- a row of an order's group only (`orderAssembly.ts`) ---
  /** The product's part this file is. */
  partId?: number;
  /** Copies per kit; absent on a line of parts, which has no kits. */
  perKit?: number;
  /** This file's share of the copies the order still lacks. */
  left?: number;
  size?: number;
}

export interface TargetRow {
  /** Stable React key; never sent. */
  key: string;
  printer: PresetRef | null;
  process: PresetRef | null;
  filament: PresetRef | null;
  nozzle: number;
  bedType: BedType;
}

export interface AssembleForm {
  name: string;
  processOverrides?: AssemblyProcessOverrides;
  parts: PartRow[];
  targets: TargetRow[];
  /** Text, as typed: an input that parses on every key stroke cannot hold "2." */
  spacing: string;
  rotationStep: AssemblyRotationStep;
  centre: boolean;
  splitPlates: boolean;
  trashPrevious: boolean;
  longSearch?: boolean;
  straighten: boolean;
  // --- the form of an order's group only ---
  kits?: number;
  /** The product of the order's line: the project joins it. */
  productId?: number;
  /** A person wrote the name: it follows the kits no more. */
  named?: boolean;
}

/** The layers a nozzle takes, by its printer preset; null – the preset does not say. */
export interface LayerReach {
  /** What the printer is called in a message. */
  label: string;
  nozzle: string;
  min: number | null;
  max: number | null;
}

export interface LayerIssue {
  /** The printers that do not take the layer. */
  refusing: LayerReach[];
  /** The nearest layer all of them take; null – there is none. */
  offer: number | null;
}

// Two figures that both came out of a preset's text: 0.28 is not over 0.28.
const LAYER_SLACK = 1e-6;

/** What the printers make of a layer; null – they take it, or nobody knows. One that does not say is not judged. */
export function layerIssue(height: number | undefined, nozzles: LayerReach[]): LayerIssue | null {
  if (height === undefined) return null;
  const under = ({ min }: LayerReach) => min !== null && height < min - LAYER_SLACK;
  const over = ({ max }: LayerReach) => max !== null && height > max + LAYER_SLACK;
  const refusing = nozzles.filter((reach) => under(reach) || over(reach));
  if (refusing.length === 0) return null;
  const lowest = Math.max(0, ...nozzles.map(({ min }) => min ?? 0));
  const highest = Math.min(...nozzles.map(({ max }) => max ?? Infinity));
  return { refusing, offer: lowest > highest + LAYER_SLACK ? null : Math.min(highest, Math.max(lowest, height)) };
}

export type FormIssue = 'name' | 'targets' | 'quantity' | 'copies' | 'files' | 'size' | 'spacing' | 'process' | 'layer';

let nextKey = 0;

export function emptyTarget(): TargetRow {
  nextKey += 1;
  return { key: `target-${nextKey}`, printer: null, process: null, filament: null, nozzle: 1, bedType: rememberedBedPlate() };
}

function stem(filename: string): string {
  const dot = filename.lastIndexOf('.');
  return dot > 0 ? filename.slice(0, dot) : filename;
}

/** The single file's name without its extension; for several, the first one's plus how many more. */
export function defaultName(files: { filename: string }[]): string {
  if (files.length === 0) return '';
  const first = stem(files[0].filename);
  return files.length === 1 ? first : `${first} +${files.length - 1}`;
}

export function initialForm(files: { id: number; filename: string }[]): AssembleForm {
  return {
    name: defaultName(files),
    parts: files.map((file) => ({
      fileId: file.id,
      name: file.filename,
      quantity: 1,
      fill: false,
      orientation: 'as_is',
    })),
    targets: [emptyTarget()],
    spacing: '2',
    rotationStep: 90,
    centre: true,
    splitPlates: false,
    trashPrevious: true,
    longSearch: false,
    straighten: true,
  };
}

/** A re-layout opens with the values the file was made with. */
export function formFromRecord(record: AssemblyRecordResponse): AssembleForm {
  return {
    name: record.base_name,
    processOverrides: record.printer.process_overrides ?? {},
    parts: record.parts.map((part) => ({
      name: part.name,
      quantity: part.quantity,
      fill: part.fill,
      // the models inside the file are already turned: a new choice turns them further
      orientation: 'as_is',
    })),
    targets: [
      {
        ...emptyTarget(),
        printer: record.printer.printer,
        process: record.printer.process,
        filament: record.printer.filament,
        nozzle: record.printer.nozzle,
        ...(isBedType(record.printer.bed_type) ? { bedType: record.printer.bed_type } : {}),
      },
    ],
    spacing: String(record.layout.spacing),
    rotationStep: record.layout.rotation_step,
    longSearch: record.layout.long_search ?? false,
    straighten: record.layout.straighten ?? false,
    centre: record.layout.centre,
    splitPlates: record.layout.split_plates,
    trashPrevious: true,
  };
}

export function parseSpacing(text: string): number | null {
  const value = Number(text.trim().replace(',', '.'));
  return text.trim() !== '' && Number.isFinite(value) && value >= 0 && value <= MAX_SPACING ? value : null;
}

/** Copies the request asks for by number; a "fill plate" part asks for none. */
export function totalCopies(form: AssembleForm): number {
  return form.parts.reduce((sum, part) => sum + (part.fill ? 0 : part.quantity), 0);
}

/** Bytes the server will read; a file that is two parts is read once. */
function sourceBytes(parts: PartRow[]): number {
  return [...new Map(parts.map((part) => [part.fileId, part.size ?? 0])).values()].reduce((sum, size) => sum + size, 0);
}

/** `nozzles` – the ones the form's printers print with, for a form whose layer came from an order. */
export function validate(form: AssembleForm, nozzles: LayerReach[] = []): FormIssue[] {
  const issues: FormIssue[] = [];
  if (form.name.trim() === '') issues.push('name');
  if (
    form.targets.length === 0 ||
    form.targets.length > MAX_TARGETS ||
    form.targets.some((target) => !target.printer || !target.process || !target.filament)
  ) {
    issues.push('targets');
  }
  if (
    form.parts.some(
      (part) => !part.fill && (!Number.isInteger(part.quantity) || part.quantity < 1 || part.quantity > MAX_COPIES),
    )
  ) {
    issues.push('quantity');
  } else if (totalCopies(form) > MAX_COPIES) {
    issues.push('copies');
  }
  // The Library asks both before it opens the window.
  if (form.productId !== undefined) {
    if (form.parts.length > MAX_PARTS) issues.push('files');
    else if (sourceBytes(form.parts) > MAX_SOURCE_BYTES) issues.push('size');
  }
  const invalidProcess = Object.entries(form.processOverrides ?? {}).some(([key, value]) => {
    const bounds = BATCH_NUMERIC_BOUNDS[key as keyof AssemblyProcessOverrides];
    if (!bounds) return false;
    const [min, max, integer] = bounds;
    return typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max
      || (integer && !Number.isInteger(value));
  });
  if (invalidProcess) issues.push('process');
  else if (layerIssue(form.processOverrides?.layer_height, nozzles)) issues.push('layer');
  if (parseSpacing(form.spacing) === null) issues.push('spacing');
  return issues;
}

/** "Do not rotate" and "only by 180°" are about the direction of a part on the bed, so nothing straightens it. */
export function canStraighten(step: AssemblyRotationStep): boolean {
  return step !== 0 && step !== 180;
}

function layoutOf(form: AssembleForm): AssemblyLayout {
  return {
    spacing: parseSpacing(form.spacing) ?? 2,
    rotation_step: form.rotationStep,
    centre: form.centre,
    split_plates: form.splitPlates,
    straighten: form.straighten,
    ...(form.longSearch ? { long_search: true } : {}),
  };
}

/** Call only for a form `validate` found nothing in. */
export function toRequest(form: AssembleForm, slicer: SlicerKind | null = null): AssemblyRequest {
  return {
    parts: form.parts.map((part) => ({
      ...(part.fileId !== undefined ? { file_id: part.fileId } : {}),
      quantity: part.fill ? 1 : part.quantity,
      fill: part.fill,
      orientation: part.orientation,
      ...(part.partId !== undefined ? { part_id: part.partId } : {}),
    })),
    targets: form.targets.map((target) => ({
      printer_preset: target.printer as PresetRef,
      process_preset: target.process as PresetRef,
      filament_preset: target.filament as PresetRef,
      nozzle: target.nozzle,
      bed_type: bedPlateForSlicer(target.bedType, slicer),
      ...(Object.keys(form.processOverrides ?? {}).length ? { process_overrides: form.processOverrides } : {}),
    })),
    layout: layoutOf(form),
    name: form.name.trim(),
    ...(slicer ? { slicer } : {}),
    ...(form.productId !== undefined ? { product_id: form.productId } : {}),
  };
}

export function toRelayoutRequest(form: AssembleForm, slicer: SlicerKind | null = null): RelayoutRequest {
  return { ...toRequest(form, slicer), trash_previous: form.trashPrevious };
}
