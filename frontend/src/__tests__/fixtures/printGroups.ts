/** What of an order can be printed as one project, as our server answers with it. */
import type { LinePrintGroups, PartPrintParams, PrintGroup, PrintGroupFile, PrintGroupPart, PrintGroupPlate } from '../../api/client';

export const params = (over: Partial<PartPrintParams> = {}): PartPrintParams => ({
  layer_height: null,
  wall_loops: null,
  top_layers: null,
  bottom_layers: null,
  infill_percent: null,
  infill_type: null,
  supports: null,
  materials: null,
  nozzles: null,
  color: null,
  print_minutes: null,
  weight_g: null,
  supports_g: null,
  notes: null,
  unread: {},
  source: null,
  ...over,
});

/** The parameters of the real request: a layer Bambu's 0.4 nozzles do not take, and «any» infill with a Cyrillic letter. */
export const REAL = params({
  layer_height: 0.3,
  wall_loops: 3,
  top_layers: 3,
  bottom_layers: 3,
  infill_percent: 15,
  infill_type: 'аny',
  supports: false,
  materials: ['PLA', 'PETG'],
  nozzles: ['0.4', '0.6'],
});

export const groupFile = (id: number | null, over: Partial<PrintGroupFile> = {}): PrintGroupFile => ({
  library_file_id: id,
  name: id === null ? null : `file ${id}.stl`,
  drukarmy_file: null,
  count: 1,
  size: 1000,
  problem: null,
  newer: false,
  asked: null,
  ...over,
});

/** A part with one file of its own; `per` is the file's count too. */
export const groupPart = (id: number, name: string, over: Partial<PrintGroupPart> = {}): PrintGroupPart => {
  const per = over.per ?? 1;
  return {
    part_id: id,
    name,
    per,
    left: 20 * per,
    state: 'no_plate',
    wrong_material: [],
    files: [groupFile(id * 10, { name: `${name}.stl`, count: per })],
    others: [],
    ...over,
  };
};

export const groupPlate = (id: number | null, over: Partial<PrintGroupPlate> = {}): PrintGroupPlate => ({
  library_file_id: id,
  name: id === null ? null : `plate ${id}.gcode.3mf`,
  hidden: id === null,
  state: 'sliced',
  counts: {},
  layer: null,
  materials: [],
  outdated: false,
  ...over,
});

export const printGroup = (parts: PrintGroupPart[], over: Partial<PrintGroup> = {}): PrintGroup => ({
  key: `key-${over.number ?? 1}`,
  number: 1,
  params: null,
  infill_unread: false,
  state: parts.some((part) => part.state === 'no_plate') ? 'no_plate' : 'sliced',
  parts,
  plates: [],
  ...over,
});

export const lineGroups = (groups: PrintGroup[], over: Partial<LinePrintGroups> = {}): LinePrintGroups => ({
  line_id: 10,
  product_id: 7,
  product_name: 'Рукоятка',
  variant: '600, чорна',
  mode: 'product',
  material: null,
  files_with: null,
  groups,
  no_model: [],
  ...over,
});
