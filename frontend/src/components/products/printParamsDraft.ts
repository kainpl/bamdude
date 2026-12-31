/** The section «Print parameters» of a part's window, as plain data (spec drukarmy-files §1). */
import type { PartPrintParams, PartPrintParamsIn } from '../../api/client';

/** Sense only, the server's bounds; whether a nozzle takes such a layer, «Assemble project» says. */
export const BOUNDS = {
  layer_height: [0.01, 2],
  wall_loops: [0, 99],
  top_layers: [0, 99],
  bottom_layers: [0, 99],
  infill_percent: [0, 100],
  nozzles: [0.1, 2],
} as const satisfies Partial<Record<keyof PartPrintParamsIn, readonly [number, number]>>;
export type NumberField = Exclude<keyof typeof BOUNDS, 'nozzles'>;
const NUMBERS = ['layer_height', 'wall_loops', 'top_layers', 'bottom_layers', 'infill_percent'] as const satisfies readonly NumberField[];
const WHOLE: readonly string[] = ['wall_loops', 'top_layers', 'bottom_layers'];
type TextField = NumberField | 'infill_type' | 'color' | 'notes';
export type ListField = 'materials' | 'nozzles';
export type ParamsField = TextField | ListField | 'supports';

/** Of the source alone: nobody types them. */
const ESTIMATED: readonly string[] = ['print_minutes', 'weight_g', 'supports_g'];

/** The fields as they are typed; an empty one is «not said». */
export type ParamsDraft = Record<TextField, string> & Record<ListField, string[]> & {
  supports: boolean | null;
  /** What was said and could not be read; it stands until it is crossed out or a value takes its place. */
  unread: Partial<Record<ParamsField, string>>;
};

export function draftOf(params: PartPrintParams | null | undefined): ParamsDraft {
  const text = (value: string | number | null | undefined) => (value === null || value === undefined ? '' : String(value));
  const unread = Object.fromEntries(Object.entries(params?.unread ?? {}).filter(([field]) => !ESTIMATED.includes(field)));
  const number = params?.source?.infill_number;
  if (typeof number === 'number' && !params?.infill_type && !unread.infill_type) unread.infill_type = `№${number}`;
  return {
    layer_height: text(params?.layer_height),
    wall_loops: text(params?.wall_loops),
    top_layers: text(params?.top_layers),
    bottom_layers: text(params?.bottom_layers),
    infill_percent: text(params?.infill_percent),
    infill_type: text(params?.infill_type),
    color: text(params?.color),
    notes: text(params?.notes),
    supports: params?.supports ?? null,
    materials: params?.materials ?? [],
    nozzles: params?.nozzles ?? [],
    unread,
  };
}

const numberOf = (text: string) => Number(text.trim().replace(',', '.'));

/** The draft as the server takes it, with the words that still stand. */
function said(draft: ParamsDraft): PartPrintParamsIn {
  const number = (field: NumberField) => (draft[field].trim() === '' ? null : numberOf(draft[field]));
  const words = (field: 'infill_type' | 'color' | 'notes') => draft[field].trim() || null;
  const fields = {
    layer_height: number('layer_height'),
    wall_loops: number('wall_loops'),
    top_layers: number('top_layers'),
    bottom_layers: number('bottom_layers'),
    infill_percent: number('infill_percent'),
    infill_type: words('infill_type'),
    supports: draft.supports,
    materials: draft.materials.length > 0 ? draft.materials : null,
    nozzles: draft.nozzles.length > 0 ? draft.nozzles.map(numberOf) : null,
    color: words('color'),
    notes: words('notes'),
  };
  return { ...fields, keep_unread: (Object.keys(draft.unread) as ParamsField[]).filter((field) => fields[field] === null) };
}

/** The words of a field nobody could read, while they stand. */
export function unreadOf(draft: ParamsDraft, field: ParamsField): string | null {
  return said(draft).keep_unread.includes(field) ? draft.unread[field]! : null;
}

export function withoutWords(draft: ParamsDraft, field: ParamsField): ParamsDraft {
  return { ...draft, unread: Object.fromEntries(Object.entries(draft.unread).filter(([other]) => other !== field)) };
}

/** What a save sends; `undefined` – the section says what is saved already. */
export function paramsBody(draft: ParamsDraft, stored: PartPrintParams | null | undefined): PartPrintParamsIn | undefined {
  const body = said(draft);
  return JSON.stringify(body) === JSON.stringify(said(draftOf(stored))) ? undefined : body;
}

/** The first field whose value cannot be. */
export function wrongField(draft: ParamsDraft): NumberField | 'nozzles' | null {
  const fits = (field: keyof typeof BOUNDS, text: string) => {
    const [min, max] = BOUNDS[field];
    const value = numberOf(text);
    return value >= min && value <= max && (!WHOLE.includes(field) || Number.isInteger(value));
  };
  const wrong = NUMBERS.find((field) => draft[field].trim() !== '' && !fits(field, draft[field]));
  return wrong ?? (draft.nozzles.every((nozzle) => fits('nozzles', nozzle)) ? null : 'nozzles');
}

export const paramFieldId = (id: string, field: ParamsField) => `${id}-${field}`;

export const isWhole = (field: string) => WHOLE.includes(field);

/** What divides parts into groups, to be compared – as the server compares it. */
function dividing(draft: ParamsDraft): string {
  const { keep_unread, ...fields } = said({ ...draft, notes: '' });
  const plain = (value: unknown): unknown => {
    if (Array.isArray(value)) return [...new Set(value.map(plain))].sort();
    return typeof value === 'string' ? value.trim().toLowerCase() : value;
  };
  const unread = keep_unread.filter((field) => field !== 'notes').map((field) => [field, plain(draft.unread[field as ParamsField])]);
  return JSON.stringify([Object.values(fields).map(plain), unread.sort()]);
}

export const saysNothing = (draft: ParamsDraft) => dividing(draft) === dividing(draftOf(null));

/** Another part is printed the same way already: the two stand in one group. */
export function sameAlready(draft: ParamsDraft, of: PartPrintParams | null | undefined): boolean {
  return dividing(draft) === dividing(draftOf(of));
}
