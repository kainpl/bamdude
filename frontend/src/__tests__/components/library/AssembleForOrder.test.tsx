/**
 * «Assemble project» opened from an order (spec drukarmy-prepare §3): filled in with the group's files, counts and
 * parameters; what the printers make of the layer; what became of the result.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useQuery } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';

import type { AssemblyJobResult, PartPrintParams } from '../../../api/client';
import { AssembleProjectModal, type TargetStart } from '../../../components/library/AssembleProjectModal';
import type { OrderAssembly } from '../../../components/library/orderAssembly';
import { BED_PLATE_MEMORY_KEY } from '../../../components/slicing-setup/bedPlates';
import { SliceJobTrackerProvider } from '../../../contexts/SliceJobTrackerContext';
import { groupFile, groupPart, lineGroups, params, printGroup, REAL } from '../../fixtures/printGroups';
import { server } from '../../mocks/server';
import { render } from '../../utils';

/** The slicer's own list of settings, still on its way. */
const list = vi.hoisted(() => ({ comes: true }));
vi.mock('../../../lib/slicerProcessData', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../lib/slicerProcessData')>();
  return {
    ...actual,
    useSlicerProcessData: (slicer: Parameters<typeof actual.useSlicerProcessData>[0]) => {
      const read = actual.useSlicerProcessData(slicer);
      return list.comes ? read : { data: null, failed: false };
    },
  };
});

const preset = (id: string, name: string, extra: Record<string, unknown> = {}) => ({ id, name, source: 'local', ...extra });
const EMPTY = { printer: [], process: [], filament: [] };
const PRESETS = {
  local: {
    printer: [
      preset('1', 'Bambu Lab X1 Carbon 0.4 nozzle'),
      preset('2', 'Bambu Lab H2D 0.4 nozzle'),
      preset('3', 'Bambu Lab X1 Carbon 0.6 nozzle'),
    ],
    process: [preset('10', '0.20mm Standard')],
    filament: [preset('20', 'My PLA', { filament_type: 'PLA' }), preset('21', 'My PETG', { filament_type: 'PETG' })],
  },
  orca_cloud: EMPTY,
  cloud: EMPTY,
  standard: EMPTY,
};
const nozzle = (index: number, diameter: number, max: number) => ({
  index, area: [0, 0, 256, 256], max_height: 250, diameter, min_layer: 0.08, max_layer: max,
});
const infos = (): Record<string, Record<string, unknown>> => ({
  '1': { model: 'X1C', bed_size: [256, 256], nozzles: [nozzle(1, 0.4, 0.28)] },
  '2': { model: 'H2D', bed_size: [350, 320], nozzles: [nozzle(1, 0.4, 0.32), nozzle(2, 0.4, 0.32)] },
  '3': { model: 'X1C', bed_size: [256, 256], nozzles: [nozzle(1, 0.6, 0.42)] },
});
let INFO = infos();
const result = (product?: string): AssemblyJobResult => ({
  outcome: 'ok', reason: '', parts: [], trashed: [], removed: [], kept: [],
  printers: [{
    label: 'My X1C', model: 'X1C', status: 'ok', reason: '', detail: '', parts: [],
    files: [{ library_file_id: 77, name: 'Рукоятка – X1C.3mf', plate: null, fallback_reason: null, ...(product ? { product } : {}) }],
    plates: [], fill_counts: {}, fill_limited: [],
  }] as AssemblyJobResult['printers'],
});

let posted: Record<string, unknown>[];
let refusal: { status: number; detail: string } | null;
let joined: string | undefined;

beforeEach(() => {
  localStorage.removeItem(BED_PLATE_MEMORY_KEY);
  posted = [];
  INFO = infos();
  refusal = null;
  joined = 'joined';
  list.comes = true;
  server.use(
    http.get('/api/v1/slicer/presets', () => HttpResponse.json(PRESETS)),
    http.get('/api/v1/slicer/printer-models', () => HttpResponse.json({})),
    http.get('/api/v1/library/assemble/printer-info', ({ request }) =>
      HttpResponse.json(INFO[new URL(request.url).searchParams.get('id') ?? '']),
    ),
    http.post('/api/v1/library/assemble', async ({ request }) => {
      if (refusal) return HttpResponse.json({ detail: refusal.detail }, { status: refusal.status });
      posted.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ job_id: 31, status: 'pending', status_url: '/api/v1/slice-jobs/31' }, { status: 202 });
    }),
    http.get('/api/v1/slice-jobs/31', () =>
      HttpResponse.json({ job_id: 31, status: 'completed', kind: 'assembly', progress: null, result: result(joined) }),
    ),
  );
});

const PARTS = [
  groupPart(1, 'body'),
  groupPart(2, 'lid', { per: 2 }),
  groupPart(3, 'bush', { per: 4, state: 'sliced' }),
];
const EASY = params({ layer_height: 0.2, wall_loops: 3, infill_type: 'gyroid', materials: ['PLA', 'PETG'], nozzles: ['0.4', '0.6'] });
const from = (parts = PARTS, asked: PartPrintParams | null = EASY, line: Parameters<typeof lineGroups>[1] = {}): OrderAssembly => {
  const group = printGroup(parts, { params: asked });
  return { orderCode: 'OR-0024', line: lineGroups([group], line), group };
};
const asked = vi.fn();
/** Somebody on the page who shows the order's groups. */
function Groups() {
  useQuery({ queryKey: ['order-print-groups', 1], queryFn: () => asked() ?? null });
  return null;
}
const onStarted = vi.fn();
const onRefused = vi.fn();
function open(of: OrderAssembly = from(), start?: TargetStart) {
  asked.mockReset();
  onStarted.mockReset();
  onRefused.mockReset();
  const modal = (now: OrderAssembly) => (
    <SliceJobTrackerProvider>
      <Groups />
      <AssembleProjectModal
        mode={{ kind: 'order', from: now, start }}
        onClose={vi.fn()}
        onStarted={onStarted}
        onRefused={onRefused}
      />
    </SliceJobTrackerProvider>
  );
  const { rerender } = render(modal(of));
  return { again: (now: OrderAssembly) => rerender(modal(now)) };
}
const formOpen = () => screen.findByTestId('assemble-part-0');
const part = (index: number) => screen.getByTestId(`assemble-part-${index}`);
const copies = () => screen.getAllByRole('spinbutton', { name: /^Copies of / }).map((input) => Number((input as HTMLInputElement).value));
const kits = () => screen.getByRole('spinbutton', { name: 'Kits' });
const target = (index: number) => screen.getByTestId(`assemble-target-${index}`);
const picked = (slot: string, index = 0) => within(target(index)).getByRole('combobox', { name: slot });
const pick = (slot: string, value: string, index = 0) => fireEvent.change(picked(slot, index), { target: { value } });
const start = () => screen.getByRole('button', { name: 'Assemble' });
const assembles = async () => {
  await waitFor(() => expect(start()).toBeEnabled());
  fireEvent.click(start());
  return screen.findByTestId('assemble-summary');
};

describe('the window of an order’s group', () => {
  it('opens filled: title, kits, rows, parameters', async () => {
    open();
    expect(await screen.findByRole('dialog', { name: 'Assemble project · OR-0024 · Рукоятка 600, чорна' })).toBeInTheDocument();
    await formOpen();
    expect(kits()).toHaveValue(1);
    expect(copies()).toEqual([1, 2]);
    expect(part(1)).toHaveTextContent('lid.stl');
    expect(within(part(1)).getByText('2', { selector: '[data-testid="per-kit"]' })).toBeInTheDocument();
    expect(screen.getByText(/^Asked for these parts:/)).toHaveTextContent('Asked for these parts: 0.2 mm · 3 walls · gyroid');
    expect(screen.getByText(/^Choose yourself:/)).toHaveTextContent('Choose yourself: PLA or PETG · nozzle 0.4 or 0.6');
    const summary = await assembles();
    expect(posted[0]).toMatchObject({
      product_id: 7,
      name: 'Рукоятка 600, чорна',
      parts: [
        { file_id: 10, part_id: 1, quantity: 1 },
        { file_id: 20, part_id: 2, quantity: 2 },
      ],
      targets: [{ process_overrides: { layer_height: 0.2, wall_loops: 3, sparse_infill_pattern: 'gyroid' } }],
    });
    expect(within(summary).queryByText(/product/)).toBeNull();
    expect(onStarted).toHaveBeenCalledWith({ printer: { source: 'local', id: '1' }, bedType: 'Textured PEI Plate', nozzle: 1 });
    // Plates it had not may be in the plan now, whoever shows it.
    await waitFor(() => expect(asked).toHaveBeenCalledTimes(2));
  });

  it('waits for the slicer’s own list of infills: nothing is started without the one asked for', async () => {
    list.comes = false;
    const { again } = open();
    // The rest is here well before that.
    await expect(screen.findByTestId('assemble-part-0', undefined, { timeout: 500 })).rejects.toThrow();
    list.comes = true;
    again(from());
    await formOpen();
  });

  it('the kits set the copies and the name, until a person writes their own', async () => {
    open();
    await formOpen();
    const name = screen.getByRole('textbox', { name: 'Name of the result' });
    fireEvent.change(kits(), { target: { value: '5' } });
    expect(copies()).toEqual([5, 10]);
    expect(name).toHaveValue('Рукоятка 600, чорна ×5');
    fireEvent.change(name, { target: { value: 'Партія' } });
    fireEvent.change(kits(), { target: { value: '6' } });
    expect(copies()).toEqual([6, 12]);
    expect(name).toHaveValue('Партія');
  });

  it('«What is left» sets the kits', async () => {
    open(from([groupPart(1, 'body', { left: 17 }), groupPart(2, 'lid', { per: 2, left: 40 })]));
    await formOpen();
    fireEvent.click(screen.getByRole('button', { name: 'What is left: 20' }));
    expect(kits()).toHaveValue(20);
    expect(copies()).toEqual([20, 40]);
    expect(screen.queryByText(/One project takes/)).toBeNull();
  });

  it('over 2000 copies it says how many kits fit and sets that', async () => {
    open(from([groupPart(1, 'body', { per: 3, left: 6000 })]));
    await formOpen();
    expect(screen.getByText('One project takes up to 666 kits.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'What is left: 2000' }));
    expect(kits()).toHaveValue(666);
    await waitFor(() => expect(start()).toBeEnabled());
  });

  it('nothing is left: there is nothing to set', async () => {
    open(from([groupPart(1, 'body', { left: 0 })]));
    await formOpen();
    expect(screen.queryByRole('button', { name: /What is left/ })).toBeNull();
  });

  it('a line of parts has no kits: what is left stands', async () => {
    open(from([groupPart(1, 'bush', { per: 40, left: 7, files: [groupFile(10, { name: 'bush.stl', count: 7 })] })], EASY, { mode: 'parts', variant: null }));
    await formOpen();
    expect(screen.queryByRole('spinbutton', { name: 'Kits' })).toBeNull();
    expect(copies()).toEqual([7]);
    expect(screen.queryByTestId('per-kit')).toBeNull();
  });

  it('a row is removed, but not the last; «Add» brings a part that has a plate', async () => {
    open();
    await formOpen();
    fireEvent.change(kits(), { target: { value: '3' } });
    fireEvent.click(screen.getByRole('button', { name: 'Remove body.stl' }));
    expect(copies()).toEqual([6]);
    expect(screen.queryByRole('button', { name: /^Remove .*stl/ })).toBeNull();
    // What was removed can come back; what has a plate says so.
    expect(screen.getByText('Already has a plate: bush.stl')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Add bush.stl' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add body.stl' }));
    expect(copies()).toEqual([6, 12, 3]);
    expect(screen.queryByRole('button', { name: /^Add .*stl/ })).toBeNull();
  });

  it('what did not come in is named with its reason', async () => {
    const lost = (id: number, name: string, problem: 'loading' | 'not_loaded' | 'hidden' | 'too_large' | 'no_step') =>
      groupPart(id, name, { files: [groupFile(null, { name: problem === 'hidden' ? null : `${name}.step`, problem })] });
    open(from(
      [
        groupPart(1, 'body', { others: ['spare.stl'] }),
        lost(2, 'lid', 'loading'), lost(3, 'bush', 'not_loaded'), lost(4, 'hook', 'hidden'), lost(5, 'case', 'too_large'), lost(6, 'pin', 'no_step'),
      ],
      EASY,
      { files_with: 'olena' },
    ));
    await formOpen();
    expect(within(screen.getByRole('list', { name: 'Not included' })).getAllByRole('listitem').map((row) => row.textContent)).toEqual([
      'spare.stl – the order counts body otherwise than PrintArmy, and its other file got all the copies',
      'lid.step – the file is still loading',
      'bush.step – the file did not load',
      'hook – the file is with olena',
      'case.step – a STEP file larger than 64 MB',
      'pin.step – STEP support is not installed on this server',
    ]);
  });

  it('a newer version warns and does not stand in the way', async () => {
    open(from([groupPart(1, 'body', { files: [groupFile(10, { name: 'body.stl', newer: true })] })]));
    await formOpen();
    expect(screen.getByText('PrintArmy has a newer version of body.stl. The project takes the one in your library.')).toBeInTheDocument();
    await waitFor(() => expect(start()).toBeEnabled());
  });

  it('what a person decides is told: an infill nobody knows, a value nobody could read', async () => {
    const asked = params({ infill_type: 'зірка', wall_loops: 2, unread: { top_layers: 'три' }, color: 'any' });
    open(from(PARTS, asked));
    await formOpen();
    expect(screen.getByText(/^Asked for these parts:/)).toHaveTextContent('Asked for these parts: 2 walls');
    expect(screen.getByText(/^Choose yourself:/)).toHaveTextContent('Choose yourself: Colour: Any · Infill type: зірка · Top layers: три');
    await assembles();
    expect(posted[0].targets).toMatchObject([{ process_overrides: { wall_loops: 2 } }]);
  });

  it('«any» infill, with DrukArmy’s Cyrillic letter, is the profile’s own', async () => {
    open(from(PARTS, { ...REAL, layer_height: 0.2 }));
    await formOpen();
    expect(screen.getByText(/^Choose yourself:/)).toHaveTextContent('Choose yourself: PLA or PETG · nozzle 0.4 or 0.6 · Infill type: аny');
    await assembles();
    const [{ process_overrides: sent }] = posted[0].targets as { process_overrides: Record<string, unknown> }[];
    expect(sent).toEqual({
      layer_height: 0.2, wall_loops: 3, top_shell_layers: 3, bottom_shell_layers: 3, sparse_infill_density: 15, enable_support: false,
    });
  });

  it('nothing is asked: the window has no words about it', async () => {
    open(from(PARTS, null));
    await formOpen();
    expect(screen.queryByText(/^Asked for these parts:/)).toBeNull();
    expect(screen.queryByText(/^Choose yourself:/)).toBeNull();
  });
});

describe('the layer and the nozzle', () => {
  it('0.3 with a 0.4 nozzle: said at once, «Take 0.28», start only after it', async () => {
    open(from(PARTS, REAL));
    await formOpen();
    const said = await screen.findByText('X1C: a 0.4 nozzle takes a layer of up to 0.28 mm, and 0.3 is set.');
    // Beside the button it holds back, wherever the fields are scrolled to.
    expect(said.closest('.overflow-y-auto')).not.toContainElement(screen.getByRole('textbox', { name: 'Name of the result' }));
    expect(start()).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Take 0.28' }));
    expect(screen.queryByText(/takes a layer of up to/)).toBeNull();
    await assembles();
    expect(posted[0].targets).toMatchObject([{ process_overrides: { layer_height: 0.28 } }]);
  });

  it('nothing is started before the printer has said which layers it takes', async () => {
    let answer = () => {};
    const waits = new Promise<void>((resolve) => { answer = resolve; });
    server.use(
      http.get('/api/v1/library/assemble/printer-info', async ({ request }) => {
        await waits;
        return HttpResponse.json(INFO[new URL(request.url).searchParams.get('id') ?? '']);
      }),
    );
    open(from(PARTS, params({ layer_height: 0.3 })));
    await formOpen();
    await waitFor(() => expect(picked('Filament')).toHaveValue('local:20'));
    expect(start()).toBeDisabled();
    answer();
    expect(await screen.findByRole('button', { name: 'Take 0.28' })).toBeInTheDocument();
    expect(start()).toBeDisabled();
  });

  it('two printers: the one that refuses is named', async () => {
    open(from(PARTS, REAL));
    await formOpen();
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    pick('Printer', 'local:2', 1);
    expect(await screen.findByText(/^X1C: a 0.4 nozzle/)).toBeInTheDocument();
    expect(screen.queryByText(/^H2D: a 0.4 nozzle/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Remove printer 1' }));
    await waitFor(() => expect(screen.queryByText(/takes a layer of up to/)).toBeNull());
  });

  it('another nozzle answers later: the warning follows it', async () => {
    open(from(PARTS, REAL));
    await screen.findByText(/^X1C: a 0.4 nozzle/);
    pick('Printer', 'local:3');
    await waitFor(() => expect(screen.queryByText(/takes a layer of up to/)).toBeNull());
    await waitFor(() => expect(start()).toBeEnabled());
    pick('Printer', 'local:1');
    expect(await screen.findByText(/^X1C: a 0.4 nozzle/)).toBeInTheDocument();
  });

  it('a layer that is too thin is said the same way', async () => {
    open(from(PARTS, params({ layer_height: 0.05 })));
    await formOpen();
    expect(await screen.findByText('X1C: a 0.4 nozzle takes a layer from 0.08 mm, and 0.05 is set.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Take 0.08' })).toBeInTheDocument();
  });

  it('no layer suits all the printers: there is nothing to take', async () => {
    INFO['3'] = { model: 'H2D', bed_size: [350, 320], nozzles: [{ ...nozzle(1, 0.8, 0.56), min_layer: 0.3 }] };
    open(from(PARTS, params({ layer_height: 0.29 })));
    await formOpen();
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    pick('Printer', 'local:3', 1);
    expect(await screen.findByText('No layer suits all these printers: assemble for them one by one.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Take / })).toBeNull();
    expect(start()).toBeDisabled();
  });

  it('the opened settings show the layer that was taken', async () => {
    open(from(PARTS, REAL));
    await formOpen();
    fireEvent.click(within(screen.getByTestId('batch-process-panel')).getByRole('button', { name: 'Configure for the whole batch' }));
    const box = await screen.findByRole('spinbutton', { name: 'Layer height: value' });
    expect(box).toHaveValue(0.3);
    fireEvent.click(await screen.findByRole('button', { name: 'Take 0.28' }));
    expect(screen.getByRole('spinbutton', { name: 'Layer height: value' })).toHaveValue(0.28);
  });

  it('the printer starts with a nozzle of the group', async () => {
    open(from(PARTS, params({ nozzles: ['0.6'] })));
    await formOpen();
    await waitFor(() => expect(picked('Printer')).toHaveValue('local:3'));
  });
});

describe('the presets it starts with', () => {
  it('the material of the line picks the filament; another one warns', async () => {
    open(from(PARTS, EASY, { material: 'PETG' }));
    await formOpen();
    await waitFor(() => expect(picked('Filament')).toHaveValue('local:21'));
    expect(screen.getByText(/^Choose yourself:/)).toHaveTextContent('Choose yourself: PETG · nozzle 0.4 or 0.6');
    expect(screen.queryByText(/The line asks for/)).toBeNull();
    pick('Filament', 'local:20');
    expect(screen.getByText('The line asks for PETG: the plan will not take such a plate.')).toBeInTheDocument();
    await waitFor(() => expect(start()).toBeEnabled());
  });

  it('without one, the first material of the group there is a preset for', async () => {
    open(from(PARTS, params({ materials: ['TPU', 'PETG'] })));
    await formOpen();
    await waitFor(() => expect(picked('Filament')).toHaveValue('local:21'));
  });

  it('the second group starts from the first one’s printer, plate and nozzle', async () => {
    open(from(), { printer: { source: 'local', id: '2' }, bedType: 'Cool Plate', nozzle: 2 });
    await formOpen();
    await waitFor(() => expect(picked('Printer')).toHaveValue('local:2'));
    expect(await within(target(0)).findByRole('combobox', { name: 'Nozzle of printer 1' })).toHaveValue('2');
    expect(picked('Bed plate')).toHaveValue('Cool Plate');
  });

  it('a printer that is not there any more is picked anew', async () => {
    open(from(), { printer: { source: 'local', id: '99' }, bedType: 'Cool Plate', nozzle: 1 });
    await formOpen();
    await waitFor(() => expect(picked('Printer')).toHaveValue('local:1'));
  });
});

describe('what became of it', () => {
  it.each([
    ['no_right', 'The project is in the Library, but not in the product: that takes the right to change products.'],
    ['gone', 'The project is in the Library, but the product is no longer there.'],
    ['failed', 'The project is in the Library, but could not be added to the product. Link the file to it there.'],
  ])('the summary says the project did not join the product (%s)', async (said, words) => {
    joined = said;
    open();
    await formOpen();
    expect(within(await assembles()).getByText(words)).toBeInTheDocument();
  });

  it('a file gone meanwhile: the refusal is shown, the groups are read again, the row is marked', async () => {
    const { again } = open();
    await formOpen();
    await waitFor(() => expect(start()).toBeEnabled());
    refusal = { status: 404, detail: 'File not found' };
    fireEvent.click(start());
    expect(await screen.findByRole('alert')).toHaveTextContent('File not found');
    expect(onRefused).toHaveBeenCalledTimes(1);
    expect(onStarted).not.toHaveBeenCalled();
    again(from([groupPart(1, 'body', { files: [groupFile(null, { problem: 'hidden' })] }), ...PARTS.slice(1)]));
    expect(within(part(0)).getByText('This file is not available any more.')).toBeInTheDocument();
    expect(within(part(1)).queryByText('This file is not available any more.')).toBeNull();
    expect(copies()).toEqual([1, 2]);
  });

  it('more files than one project takes is said', async () => {
    open(from(Array.from({ length: 101 }, (_, index) => groupPart(index + 1, `part ${index}`))));
    await formOpen();
    expect(screen.getByText('At most 100 files in one project')).toBeInTheDocument();
    expect(start()).toBeDisabled();
  });

  it('more bytes than one project takes is said', async () => {
    open(from([groupPart(1, 'body', { files: [groupFile(10, { size: 201 * 1024 * 1024 })] })]));
    await formOpen();
    expect(screen.getByText('The files are larger than 200 MB in total')).toBeInTheDocument();
    expect(start()).toBeDisabled();
  });
});
