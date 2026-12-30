/**
 * "Assemble project" of an order's group, as plain data (spec drukarmy-prepare §3): which files stand in it, how many
 * kits, what it is called and which of the asked parameters become the window's own.
 */
import type { AssemblyProcessOverrides, LinePrintGroups, PartPrintParams, PrintFileProblem, PrintGroup, PrintGroupPart } from '../../api/client';
import { MAX_COPIES, initialForm, type AssembleForm, type PartRow } from './assembleForm';

export interface OrderAssembly {
  orderCode: string;
  line: LinePrintGroups;
  group: PrintGroup;
}

/** A file that gets no row, and why; `no_copies` – DrukArmy counts the part's files otherwise than the order does. */
export interface LeftOut {
  part: string;
  file: string | null;
  problem: PrintFileProblem | 'no_copies';
}

const MAX_NAME = 120;

function rowsOf(part: PrintGroupPart, line: LinePrintGroups, kits: number): PartRow[] {
  return part.files.flatMap((file) => {
    if (file.problem !== null || file.library_file_id === null) return [];
    const row: PartRow = {
      fileId: file.library_file_id,
      name: file.name ?? part.name,
      quantity: Math.max(1, line.mode === 'parts' ? file.count : file.count * kits),
      fill: false,
      orientation: 'as_is',
      partId: part.part_id,
      size: file.size ?? undefined,
    };
    return line.mode === 'parts' ? row : { ...row, perKit: file.count, left: (part.left * file.count) / part.per };
  });
}

/** The parts no plate makes yet; when every one has a plate, or none of those has a file here, all of them. */
export function orderForm(from: OrderAssembly): AssembleForm {
  const { group, line } = from;
  const kits = 1;
  const rows = (parts: PrintGroupPart[]) => parts.flatMap((part) => rowsOf(part, line, kits));
  const missing = rows(group.parts.filter((part) => part.state === 'no_plate'));
  return {
    ...initialForm([]),
    name: projectName(from, kits),
    parts: missing.length > 0 ? missing : rows(group.parts),
    productId: line.product_id,
    ...(line.mode === 'product' ? { kits } : {}),
  };
}

export const rowKey = (row: PartRow) => `${row.partId}:${row.fileId}`;

/** The files of the group the form does not hold, as they would stand in it. */
export function rowsToAdd({ line, group }: OrderAssembly, form: AssembleForm): PartRow[] {
  const held = new Set(form.parts.map(rowKey));
  return group.parts.flatMap((part) => rowsOf(part, line, form.kits ?? 1)).filter((row) => !held.has(rowKey(row)));
}

/** The file of a row is not here any more, by what the groups say now; a part that left the group says nothing. */
export function isGone({ group }: OrderAssembly, row: PartRow): boolean {
  const part = group.parts.find(({ part_id }) => part_id === row.partId);
  return part !== undefined && !part.files.some((file) => file.library_file_id === row.fileId && file.problem === null);
}

export function leftOut({ group }: OrderAssembly): LeftOut[] {
  return group.parts.flatMap((part) => [
    ...part.files.flatMap((file) => (file.problem === null ? [] : [{ part: part.name, file: file.name, problem: file.problem }])),
    ...part.others.map((file) => ({ part: part.name, file, problem: 'no_copies' as const })),
  ]);
}

/** Every row anew, also one a person corrected. */
export function withKits(form: AssembleForm, kits: number): AssembleForm {
  const count = Math.max(1, kits);
  return {
    ...form,
    kits: count,
    parts: form.parts.map((row) => (row.perKit === undefined ? row : { ...row, quantity: row.perKit * count })),
  };
}

/** Kits still to print of the rows that stand: as many as the one that lacks most needs. */
export function kitsLeft(form: AssembleForm): number {
  return Math.max(0, ...form.parts.map((row) => (row.perKit ? Math.ceil((row.left ?? 0) / row.perKit) : 0)));
}

/** The most kits whose copies one project takes. */
export function kitsThatFit(form: AssembleForm): number {
  const copies = form.parts.reduce((sum, row) => sum + (row.fill ? 0 : (row.perKit ?? 0)), 0);
  return copies > 0 ? Math.floor(MAX_COPIES / copies) : MAX_COPIES;
}

export function projectName({ line, group }: OrderAssembly, kits: number): string {
  const rest = [
    line.variant ? ` ${line.variant}` : '',
    kits > 1 ? ` ×${kits}` : '',
    line.groups.length > 1 ? ` (${group.number})` : '',
  ].join('');
  const name = line.product_name + rest;
  if (name.length <= MAX_NAME) return name;
  return `${line.product_name.slice(0, Math.max(0, MAX_NAME - 1 - rest.length))}…${rest}`.slice(0, MAX_NAME);
}

// DrukArmy's people write "any" with Cyrillic letters that look the same.
const plain = (word: string) => word.toLowerCase().replace(/а/g, 'a').replace(/у/g, 'y').replace(/[\s_-]/g, '');

export function isAnyInfill(word: string | null): boolean {
  return plain(word ?? '') === 'any';
}

/** The slicer's own pattern a word names, whatever its case, spaces and hyphens; null – none of `patterns`. */
export function infillPattern(word: string | null, patterns: readonly string[]): string | null {
  const wanted = plain(word ?? '');
  return (wanted && patterns.find((pattern) => plain(pattern) === wanted)) || null;
}

/** The window's own values for what was said. What was not said stays the profile's, with the thickness of the shells. */
export function overridesOf(params: PartPrintParams | null, patterns: readonly string[]): AssemblyProcessOverrides {
  if (params === null) return {};
  const said = {
    layer_height: params.layer_height,
    wall_loops: params.wall_loops,
    top_shell_layers: params.top_layers,
    bottom_shell_layers: params.bottom_layers,
    sparse_infill_density: params.infill_percent,
    sparse_infill_pattern: infillPattern(params.infill_type, patterns),
    enable_support: params.supports,
  };
  return Object.fromEntries(Object.entries(said).filter(([, value]) => value !== null)) as AssemblyProcessOverrides;
}
