/**
 * "Assemble project": the dialog from its form to its summary, against the wire the backend speaks.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import type { AssemblyJobResult, LibraryFileListItem } from '../../../api/client';
import { AssembleProjectModal, type AssembleMode } from '../../../components/library/AssembleProjectModal';
import { SliceJobTrackerProvider } from '../../../contexts/SliceJobTrackerContext';
import { server } from '../../mocks/server';
import { render } from '../../utils';
import { __resetSharedMemoryForTests } from '../../../components/slicing-setup/memory';
import { BED_PLATE_MEMORY_KEY } from '../../../components/slicing-setup/bedPlates';

const preset = (id: string, name: string, extra: Record<string, unknown> = {}) => ({ id, name, source: 'local', ...extra });
const EMPTY = { printer: [], process: [], filament: [] };
// Machine presets (a name stating model and nozzle): a row's printer is picked
// only from those, never from a model card (spec slicing-setup R5, as Slice §4.4.4).
const PRESETS = {
  local: {
    printer: [preset('1', 'Bambu Lab X1 Carbon 0.4 nozzle'), preset('2', 'Bambu Lab H2D 0.4 nozzle')],
    process: [preset('10', '0.20mm Standard')],
    filament: [preset('20', 'My PLA', { filament_type: 'PLA' })],
  },
  orca_cloud: EMPTY,
  cloud: EMPTY,
  standard: EMPTY,
};
const INFO: Record<string, Record<string, unknown>> = {
  '1': { model: 'X1C', bed_size: [256, 256], nozzles: [{ index: 1, area: [0, 0, 256, 256], max_height: 250 }] },
  '2': {
    model: 'H2D',
    bed_size: [350, 320],
    nozzles: [
      { index: 1, area: [0, 0, 325, 320], max_height: 320 },
      { index: 2, area: [25, 0, 350, 320], max_height: 325 },
    ],
  },
};
const FILES = [
  { id: 4, filename: 'jar.stl', file_type: 'stl' },
  { id: 9, filename: 'lid.stl', file_type: 'stl' },
] as LibraryFileListItem[];

const PICTURE = 'data:image/png;base64,iVBORw0KGgo=';
const okResult = (over: Partial<AssemblyJobResult> = {}): AssemblyJobResult => ({
  outcome: 'ok',
  reason: '',
  parts: [],
  printers: [
    {
      label: 'My X1C',
      model: 'X1C',
      status: 'ok',
      reason: '',
      detail: '',
      parts: [],
      files: [{ library_file_id: 77, name: 'jar +1 – X1C.3mf', plate: null, fallback_reason: null }],
      plates: [
        { plate: 0, picture: PICTURE, counts: { '0': 1 }, fill: false },
        { plate: 1, picture: PICTURE, counts: { '1': 14 }, fill: true },
      ],
      fill_counts: { '1': 14 },
      fill_limited: [],
    },
  ],
  trashed: [],
  removed: [],
  kept: [],
  ...over,
});

let posted: { url: string; body: Record<string, unknown> }[];
let jobState: Record<string, unknown>;
let cancelled: number;

function open(
  mode: AssembleMode = { kind: 'new', files: FILES },
  onOpenFile = vi.fn(),
  onSliceFile?: (fileId: number, name: string) => void,
) {
  const onClose = vi.fn();
  render(
    <SliceJobTrackerProvider>
      <AssembleProjectModal mode={mode} onClose={onClose} onOpenFile={onOpenFile} onSliceFile={onSliceFile} />
    </SliceJobTrackerProvider>,
  );
  return { onClose, onOpenFile };
}

const part = (index: number) => screen.getByTestId(`assemble-part-${index}`);
const target = (index: number) => screen.getByTestId(`assemble-target-${index}`);

describe('long layout search', () => {
  it('finishes two explicitly submitted searches after editing, each by its own job ID', async () => {
    let nextId = 31;
    const finishes: number[] = [];
    const done = new Set<number>();
    server.use(
      http.post('/api/v1/library/assemble', async ({ request }) => {
        const id = nextId++;
        posted.push({ url: '/api/v1/library/assemble', body: await request.json() as Record<string, unknown> });
        return HttpResponse.json({ job_id: id, status: 'pending', status_url: `/api/v1/slice-jobs/${id}` }, { status: 202 });
      }),
      http.get('/api/v1/slice-jobs/:id', ({ params }) => HttpResponse.json({
        job_id: Number(params.id), kind: 'assembly', status: done.has(Number(params.id)) ? 'completed' : 'running',
        progress: { stage: 'packing', printer_index: 0, printer_count: 1, search_best_plates: 1, search_best_copies: 4 },
        result: done.has(Number(params.id)) ? okResult() : null,
      })),
      http.post('/api/v1/slice-jobs/:id/finish-search', ({ params }) => {
        finishes.push(Number(params.id)); done.add(Number(params.id));
        return new HttpResponse(null, { status: 204 });
      }),
      http.delete('/api/v1/slice-jobs/:id', () => { cancelled += 1; return new HttpResponse(null, { status: 204 }); }),
    );
    open();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(screen.getByRole('checkbox', { name: 'Search for a denser layout – up to 5 minutes' }));
    for (const id of [31, 32]) {
      fireEvent.click(screen.getByRole('button', { name: 'Assemble' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Stop searching and use the best layout' }));
      await screen.findByTestId('assemble-summary', {}, { timeout: 5_000 });
      expect(finishes).toEqual(id === 31 ? [31] : [31, 32]);
      if (id === 31) {
        fireEvent.click(screen.getByRole('button', { name: 'Edit and try again' }));
        await screen.findByTestId('assemble-part-0');
        expect(posted).toHaveLength(1);
        fireEvent.change(screen.getByLabelText('Gap between parts, mm'), { target: { value: '3' } });
      }
    }
    expect(posted).toHaveLength(2);
    expect(cancelled).toBe(0);
  }, 15_000);

  it('offers the visible opt-in and sends any-angle search explicitly', async () => {
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    const checkbox = await within(dialog).findByRole('checkbox', { name: 'Search for a denser layout – up to 5 minutes' });
    expect(checkbox).not.toBeChecked();
    fireEvent.change(within(dialog).getByRole('combobox', { name: 'Rotation of parts on the plate' }), { target: { value: '-1' } });
    fireEvent.click(checkbox);
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    await screen.findByTestId('assemble-summary');
    expect(posted[0].body.layout).toMatchObject({ rotation_step: -1, long_search: true });
  });

  it('straightens parts unless switched off, and not where the step keeps their direction', async () => {
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    const toggle = await within(dialog).findByRole('switch', { name: 'Straighten parts' });
    const rotation = within(dialog).getByRole('combobox', { name: 'Rotation of parts on the plate' });
    expect(toggle).toBeChecked();
    for (const step of ['0', '180']) {
      fireEvent.change(rotation, { target: { value: step } });
      expect(toggle).toBeDisabled();
      expect(toggle).not.toBeChecked();
    }
    fireEvent.change(rotation, { target: { value: '90' } });
    expect(toggle).toBeEnabled();
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    await screen.findByTestId('assemble-summary');
    expect(posted[0].body.layout).toMatchObject({ rotation_step: 90, straighten: false });
  });

  it('finishes with the best result without sending a cancel', async () => {
    let finishes = 0;
    server.use(http.post('/api/v1/slice-jobs/31/finish-search', () => {
      finishes += 1;
      return new HttpResponse(null, { status: 204 });
    }));
    jobState = {
      job_id: 31, status: 'running', kind: 'assembly', created_at: new Date().toISOString(),
      started_at: new Date().toISOString(), progress: {
        stage: 'packing', printer_index: 0, printer_count: 1, search_best_plates: 1, search_best_copies: 8,
      },
    };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    const finish = await screen.findByRole('button', { name: 'Stop searching and use the best layout' });
    expect(screen.getByText(/best layout – 8 copies/)).toBeInTheDocument();
    fireEvent.click(finish);
    await waitFor(() => expect(finishes).toBe(1));
    expect(cancelled).toBe(0);
    await waitFor(() => expect(finish).toBeDisabled());
  });
});

beforeEach(() => {
  localStorage.removeItem(BED_PLATE_MEMORY_KEY);
  posted = [];
  cancelled = 0;
  jobState = { job_id: 31, status: 'completed', kind: 'assembly', progress: null, result: okResult() };
  const capture = async ({ request }: { request: Request }) => {
    posted.push({ url: new URL(request.url).pathname, body: (await request.json()) as Record<string, unknown> });
    return HttpResponse.json({ job_id: 31, status: 'pending', status_url: '/api/v1/slice-jobs/31' }, { status: 202 });
  };
  server.use(
    http.get('/api/v1/slicer/presets', () => HttpResponse.json(PRESETS)),
    http.get('/api/v1/slicer/printer-models', () => HttpResponse.json({})),
    http.get('/api/v1/library/assemble/printer-info', ({ request }) =>
      HttpResponse.json(INFO[new URL(request.url).searchParams.get('id') ?? '']),
    ),
    http.post('/api/v1/library/assemble', capture),
    http.post('/api/v1/library/files/:id/relayout', capture),
    http.get('/api/v1/slice-jobs/31', () => HttpResponse.json(jobState)),
    http.delete('/api/v1/slice-jobs/31', () => {
      cancelled += 1;
      return new HttpResponse(null, { status: 204 });
    }),
  );
});

describe('AssembleProjectModal', () => {
  it('shows a row per file and a first printer with presets already picked', async () => {
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await screen.findByTestId('assemble-part-0'); // the form waits for the preset listing
    expect(within(part(0)).getByText('jar.stl')).toBeInTheDocument();
    expect(within(part(1)).getByText('lid.stl')).toBeInTheDocument();
    await waitFor(() => expect(within(target(0)).getByRole('combobox', { name: 'Printer' })).toHaveValue('local:1'));
    expect(within(target(0)).getByRole('combobox', { name: 'Process' })).toHaveValue('local:10');
    expect(within(target(0)).getByRole('combobox', { name: 'Filament' })).toHaveValue('local:20');
    expect(within(dialog).getByRole('textbox', { name: 'Name of the result' })).toHaveValue('jar +1');
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
  });

  it('lets "Fill a plate" stand in for the number of copies', async () => {
    open();
    await screen.findByTestId('assemble-part-0');
    const quantity = within(part(1)).getByRole('spinbutton', { name: 'Copies of lid.stl' });
    fireEvent.click(within(part(1)).getByRole('button', { name: 'More copies of lid.stl' }));
    expect(quantity).toHaveValue(2);
    fireEvent.click(within(part(1)).getByRole('checkbox', { name: 'Fill a plate with lid.stl' }));
    expect(quantity).toBeDisabled();
    expect(within(part(1)).getByRole('button', { name: 'More copies of lid.stl' })).toBeDisabled();
  });

  it('adds and removes printers, and offers the nozzle only where there are two', async () => {
    open();
    await waitFor(() => expect(within(target(0)).getByRole('combobox', { name: 'Printer' })).toHaveValue('local:1'));
    expect(within(target(0)).queryByRole('combobox', { name: 'Nozzle of printer 1' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Remove printer 1' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    fireEvent.change(within(target(1)).getByRole('combobox', { name: 'Printer' }), { target: { value: 'local:2' } });
    const nozzle = await within(target(1)).findByRole('combobox', { name: 'Nozzle of printer 2' });
    expect(within(nozzle).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'Left nozzle',
      'Right nozzle',
    ]);
    fireEvent.click(screen.getByRole('button', { name: 'Remove printer 1' }));
    expect(screen.queryByTestId('assemble-target-1')).not.toBeInTheDocument();
    expect(within(target(0)).getByRole('combobox', { name: 'Printer' })).toHaveValue('local:2');
  });

  it('posts the form and shows the plates of the finished job', async () => {
    const { onOpenFile } = open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(part(1)).getByRole('checkbox', { name: 'Fill a plate with lid.stl' }));
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Gap between parts, mm' }), { target: { value: '3' } });
    fireEvent.click(within(dialog).getByRole('switch', { name: 'A separate file for each plate' }));
    fireEvent.change(within(target(0)).getByRole('combobox', { name: 'Bed plate' }), { target: { value: 'Cool Plate' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));

    const summary = await screen.findByTestId('assemble-summary');
    expect(posted).toHaveLength(1);
    expect(posted[0].url).toBe('/api/v1/library/assemble');
    expect(posted[0].body).toEqual({
      parts: [
        { file_id: 4, quantity: 1, fill: false, orientation: 'as_is' },
        { file_id: 9, quantity: 1, fill: true, orientation: 'as_is' },
      ],
      targets: [
        {
          printer_preset: { source: 'local', id: '1' },
          process_preset: { source: 'local', id: '10' },
          filament_preset: { source: 'local', id: '20' },
          nozzle: 1,
          bed_type: 'Cool Plate',
        },
      ],
      slicer: 'bambu_studio',
      layout: { spacing: 3, rotation_step: 90, centre: true, split_plates: true, straighten: true },
      name: 'jar +1',
    });
    expect(within(summary).getByText('The project is assembled.')).toBeInTheDocument();
    expect(within(summary).getAllByRole('img')).toHaveLength(2);
    expect(within(summary).getByText('lid.stl – 14 per plate')).toBeInTheDocument();
    fireEvent.click(within(summary).getByRole('button', { name: 'jar +1 – X1C.3mf' }));
    expect(onOpenFile).toHaveBeenCalledWith(77);
  });

  it('offers to slice each file it wrote, and hands over that file', async () => {
    const onSliceFile = vi.fn();
    const { onOpenFile } = open(undefined, vi.fn(), onSliceFile);
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));

    const summary = await screen.findByTestId('assemble-summary');
    const files = okResult().printers.flatMap((row) => row.files);
    expect(within(summary).getAllByRole('button', { name: /^Slice / })).toHaveLength(files.length);
    fireEvent.click(within(summary).getByRole('button', { name: 'Slice jar +1 – X1C.3mf' }));

    expect(onSliceFile).toHaveBeenCalledTimes(1);
    expect(onSliceFile).toHaveBeenCalledWith(77, 'jar +1 – X1C.3mf');
    // slicing a file is not opening it
    expect(onOpenFile).not.toHaveBeenCalled();
  });

  it('offers no slicing where the page gave it no way to slice', async () => {
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));

    const summary = await screen.findByTestId('assemble-summary');
    expect(within(summary).queryByRole('button', { name: /^Slice / })).not.toBeInTheDocument();
  });

  it('names the parts a printer could not take, beside the printer that could', async () => {
    const result = okResult();
    result.printers.push({
      label: 'My A1 mini',
      model: 'A1MINI',
      status: 'failed',
      reason: 'part_rejected',
      detail: '',
      parts: [{ index: 0, name: 'jar.stl', reason: 'too_large' }],
      files: [],
      plates: [],
      fill_counts: {},
      fill_limited: [],
    });
    jobState = { ...jobState, result };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    const rows = await screen.findAllByTestId('assemble-summary-row');
    expect(rows).toHaveLength(2);
    expect(within(rows[1]).getByText('Some parts do not fit this printer')).toBeInTheDocument();
    expect(within(rows[1]).getByText('jar.stl – larger than the print area')).toBeInTheDocument();
    expect(screen.getByText(/assembled, but not for every printer/)).toBeInTheDocument();
    expect(screen.queryByText('The project is assembled.')).not.toBeInTheDocument();
  });

  it('says how many plates are too many for one project, and which part fits only around the blocked corner', async () => {
    const result = okResult({ outcome: 'failed', reason: 'nothing_published' });
    const failed = { ...result.printers[0], status: 'failed' as const, files: [], plates: [] };
    result.printers = [
      { ...failed, reason: 'too_many_plates', reason_args: { plates: 40, limit: 36 } },
      { ...failed, reason: 'part_rejected', parts: [{ index: 0, name: 'jar.stl', reason: 'blocked_corner' }] },
    ];
    jobState = { ...jobState, result };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    const rows = await screen.findAllByTestId('assemble-summary-row');
    expect(rows[0]).toHaveTextContent('This needs 40 plates');
    expect(rows[0]).toHaveTextContent('holds at most 36. Turn on “A separate file for each plate” or place fewer copies');
    expect(rows[1]).toHaveTextContent('jar.stl – fits only around the blocked corner of the plate');
  });

  it('says why a job that saved nothing failed', async () => {
    jobState = { ...jobState, result: okResult({ outcome: 'failed', reason: 'source_changed', printers: [] }) };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    const summary = await screen.findByTestId('assemble-summary');
    expect(within(summary).getByText(/A source file changed while the project was being assembled/)).toBeInTheDocument();
  });

  it('can stop a running job, and closing does not stop it', async () => {
    jobState = {
      job_id: 31,
      status: 'running',
      kind: 'assembly',
      progress: { stage: 'packing', printer_index: 0, printer_count: 2, placed: 5, total: 9 },
    };
    const { onClose } = open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    expect(await screen.findByText('Printer 1 of 2 – placed 5 of 9')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(cancelled).toBe(1));
    fireEvent.click(within(dialog).getAllByRole('button', { name: 'Close' })[0]);
    expect(onClose).toHaveBeenCalled();
    expect(cancelled).toBe(1);
  });

  it('does not start a re-layout with a preset that is no longer there', async () => {
    server.use(
      http.get('/api/v1/library/files/57/assembly', () =>
        HttpResponse.json({
          set_id: 'b'.repeat(32),
          base_name: 'jars',
          parts: [{ name: 'jar.stl', quantity: 1, fill: false, orientation: 'as_is' }],
          printer: {
            printer: { source: 'local', id: '1' },
            process: { source: 'local', id: '99' },
            filament: { source: 'local', id: '20' },
            nozzle: 1,
            model: 'X1C',
          },
          layout: { spacing: 2, rotation_step: 90, centre: true, split_plates: false },
          plates: [],
          set_files: [{ id: 57, filename: 'jars.3mf' }],
        }),
      ),
    );
    open({ kind: 'relayout', fileId: 57, filename: 'jars.3mf' });
    const dialog = await screen.findByRole('dialog', { name: 'Re-layout project' });
    expect(
      await within(dialog).findByText('A chosen preset is no longer available – choose another one'),
    ).toBeInTheDocument();
    const start = within(dialog).getByRole('button', { name: 'Re-layout' });
    expect(start).toBeDisabled();
    fireEvent.change(within(target(0)).getByRole('combobox', { name: 'Process' }), { target: { value: 'local:10' } });
    await waitFor(() => expect(start).toBeEnabled());
    expect(within(dialog).queryByText(/no longer available/)).not.toBeInTheDocument();
  });

  it('says that a previous file on an external share was removed, not trashed', async () => {
    jobState = { job_id: 31, status: 'completed', kind: 'assembly', result: okResult({ removed: [5] }) };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    const summary = await screen.findByTestId('assemble-summary');
    expect(
      within(summary).getByText('1 previous file was removed from the library; the file itself stays on its share.'),
    ).toBeInTheDocument();
  });

  it('says which STEP file is being converted before anything is laid out', async () => {
    jobState = {
      job_id: 31,
      status: 'running',
      kind: 'assembly',
      progress: { stage: 'converting', convert: 2, convert_count: 3 },
    };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    expect(await screen.findByText('Converting STEP file 2 of 3…')).toBeInTheDocument();
  });

  it('counts what is placed while a plate is being filled, without a made-up total', async () => {
    jobState = {
      job_id: 31,
      status: 'running',
      kind: 'assembly',
      progress: { stage: 'packing', printer_index: 1, printer_count: 2, placed: 41, total: 1000, fill_part: 1 },
    };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    expect(await screen.findByText('Printer 2 of 2 – filling a plate, 41 placed')).toBeInTheDocument();
    expect(screen.queryByText(/1000/)).not.toBeInTheDocument();
  });

  it('says it is laying out before the first count arrives', async () => {
    jobState = { job_id: 31, status: 'running', kind: 'assembly', progress: { stage: 'packing' } };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    expect(await screen.findByText('Laying out…')).toBeInTheDocument();
  });

  it('says so when the state of the job can no longer be read', async () => {
    server.use(http.get('/api/v1/slice-jobs/31', () => HttpResponse.json({ detail: 'Slice job not found or expired' }, { status: 404 })));
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    expect(await screen.findByText(/The state of the assembly can no longer be read/)).toBeInTheDocument();
  });

  it('does not offer to stop a job that is already saving its files', async () => {
    jobState = { job_id: 31, status: 'running', kind: 'assembly', progress: { stage: 'publishing' } };
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    expect(await screen.findByText('Saving to the library…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Stop' })).toBeDisabled();
  });

  it('shows the server’s refusal beside the button and stays on the form', async () => {
    server.use(
      http.post('/api/v1/library/assemble', () =>
        HttpResponse.json({ detail: 'STEP files cannot be assembled yet: drawing.step' }, { status: 400 }),
      ),
    );
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Assemble' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('STEP files cannot be assembled yet: drawing.step');
    expect(screen.getByTestId('assemble-part-0')).toBeInTheDocument();
  });

  it('opens a re-layout with the stored values and posts what to do with the previous file', async () => {
    server.use(
      http.get('/api/v1/library/files/55/assembly', () =>
        HttpResponse.json({
          set_id: 'a'.repeat(32),
          base_name: 'jars',
          parts: [
            { name: 'jar.stl', quantity: 6, fill: false, orientation: 'as_is' },
            { name: 'lid.stl', quantity: 1, fill: true, orientation: 'as_is' },
          ],
          printer: {
            printer: { source: 'local', id: '2' },
            process: { source: 'local', id: '10' },
            filament: { source: 'local', id: '20' },
            nozzle: 2,
            model: 'H2D',
            bed_type: 'Engineering Plate',
          },
          layout: { spacing: 4, rotation_step: 45, centre: false, split_plates: false },
          plates: [],
          set_files: [{ id: 55, filename: 'jars – H2D.3mf' }],
        }),
      ),
    );
    open({ kind: 'relayout', fileId: 55, filename: 'jars – H2D.3mf' });
    const dialog = await screen.findByRole('dialog', { name: 'Re-layout project' });
    expect(await within(dialog).findByRole('spinbutton', { name: 'Copies of jar.stl' })).toHaveValue(6);
    expect(within(part(1)).getByRole('checkbox', { name: 'Fill a plate with lid.stl' })).toBeChecked();
    expect(within(target(0)).getByRole('combobox', { name: 'Printer' })).toHaveValue('local:2');
    await waitFor(() => expect(within(target(0)).getByRole('combobox', { name: 'Nozzle of printer 1' })).toHaveValue('2'));
    expect(within(target(0)).getByRole('combobox', { name: 'Bed plate' })).toHaveValue('Engineering Plate');
    expect(within(dialog).getByRole('textbox', { name: 'Gap between parts, mm' })).toHaveValue('4');
    const trash = within(dialog).getByRole('checkbox', { name: 'Move the previous file to the trash' });
    expect(trash).toBeChecked();
    fireEvent.click(trash);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Re-layout' }));
    await screen.findByTestId('assemble-summary');
    expect(posted[0].url).toBe('/api/v1/library/files/55/relayout');
    expect(posted[0].body).toMatchObject({
      trash_previous: false,
      name: 'jars',
      parts: [
        { quantity: 6, fill: false, orientation: 'as_is' },
        { quantity: 1, fill: true, orientation: 'as_is' },
      ],
      layout: { spacing: 4, rotation_step: 45, centre: false, split_plates: false },
    });
    expect(posted[0].body.targets).toMatchObject([{ nozzle: 2, bed_type: 'Engineering Plate' }]);
  });

  it('starts on a machine preset, not on a model card that has no print area', async () => {
    server.use(
      http.get('/api/v1/slicer/presets', () =>
        HttpResponse.json({
          ...PRESETS,
          local: EMPTY,
          standard: {
            printer: [
              { id: 'Bambu Lab A1', name: 'Bambu Lab A1', source: 'standard' },
              { id: 'Bambu Lab A1 0.4 nozzle', name: 'Bambu Lab A1 0.4 nozzle', source: 'standard' },
            ],
            process: [{ id: 'p', name: '0.20mm Standard @BBL A1', source: 'standard' }],
            filament: [{ id: 'f', name: 'Bambu PLA Basic @BBL A1', source: 'standard', filament_type: 'PLA' }],
          },
        }),
      ),
      http.get('/api/v1/library/assemble/printer-info', ({ request }) =>
        new URL(request.url).searchParams.get('id') === 'Bambu Lab A1'
          ? HttpResponse.json(
              { detail: { error: 'geometry_unknown', message: 'The printer preset does not describe its print area' } },
              { status: 422 },
            )
          : HttpResponse.json(INFO['1']),
      ),
    );
    open();
    const dialog = await screen.findByRole('dialog', { name: 'Assemble project' });
    const printer = await within(dialog).findByRole('combobox', { name: 'Printer' });
    await waitFor(() => expect(printer).toHaveValue('standard:Bambu Lab A1 0.4 nozzle'));
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeEnabled());

    fireEvent.change(printer, { target: { value: 'standard:Bambu Lab A1' } });
    expect(await within(dialog).findByText('The printer preset does not describe its print area')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Assemble' })).toBeDisabled();
  });

  it('says so when the file carries no record', async () => {
    server.use(
      http.get('/api/v1/library/files/56/assembly', () =>
        HttpResponse.json(
          { detail: { error: 'not_assembled', message: 'This file was not assembled here, or its record is damaged' } },
          { status: 409 },
        ),
      ),
    );
    open({ kind: 'relayout', fileId: 56, filename: 'other.3mf' });
    expect(await screen.findByText('This file was not assembled here, or its record is damaged')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Re-layout' })).not.toBeInTheDocument();
  });
  it.each(['completed', 'failed'] as const)('returns from a %s assembly to the same form and submits only on request', async (status) => {
    if (status === 'failed') {
      jobState = { job_id: 31, status, kind: 'assembly', error_detail: 'Could not lay out this model' };
    }
    open();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Assemble' })).toBeEnabled());
    fireEvent.change(screen.getByLabelText('Gap between parts, mm'), { target: { value: '3' } });
    fireEvent.click(screen.getByRole('button', { name: 'Assemble' }));
    await screen.findByTestId('assemble-summary');
    expect(posted).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Edit and try again' }));
    await screen.findByTestId('assemble-part-0');
    expect(screen.getByLabelText('Gap between parts, mm')).toHaveValue('3');
    expect(within(target(0)).getByRole('combobox', { name: 'Process' })).toHaveValue('local:10');
    expect(posted).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Assemble' }));
    await waitFor(() => expect(posted).toHaveLength(2));
    expect(posted[1].body).toEqual(posted[0].body);
  });

});

// --- The rows on the slicing-setup family (plan r6 Task 19, spec §7.3, R5, R6) ---

type Listing = Record<keyof typeof PRESETS, typeof PRESETS.local>;
let listing: Listing = PRESETS;
const withLocal = (over: Partial<Listing['local']>): Listing => ({ ...PRESETS, local: { ...PRESETS.local, ...over } });
const serveListing = () => server.use(http.get('/api/v1/slicer/presets', () => HttpResponse.json(listing)));
const field = (row: number, name: 'Printer' | 'Process' | 'Filament') =>
  within(target(row)).getByRole('combobox', { name }) as HTMLSelectElement;
const ready = async () => {
  await waitFor(() => expect(field(0, 'Printer')).toHaveValue('local:1'));
};
const assembleButton = () => screen.getByRole('button', { name: /^(Assemble|Re-layout)$/ });
const refresh = () => fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
const record = (over: { process?: string } = {}) => ({
  set_id: 'c'.repeat(32),
  base_name: 'jars',
  parts: [{ name: 'jar.stl', quantity: 1, fill: false, orientation: 'as_is' }],
  printer: {
    printer: { source: 'local', id: '1' },
    process: { source: 'local', id: over.process ?? '10' },
    filament: { source: 'local', id: '20' },
    nozzle: 1,
    model: 'X1C',
  },
  layout: { spacing: 2, rotation_step: 90, centre: true, split_plates: false },
  plates: [],
  set_files: [{ id: 58, filename: 'jars.3mf' }],
});
const deferred = () => {
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => (release = resolve));
  return { gate, release };
};

describe('AssembleProjectModal – rows on the slicing-setup family', () => {
  beforeEach(() => {
    localStorage.clear();
    __resetSharedMemoryForTests();
    listing = PRESETS;
    serveListing();
  });

  it('filters once above the rows', async () => {
    open();
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    await waitFor(() => expect(field(1, 'Printer')).toHaveValue('local:1'));
    expect(screen.getAllByRole('group', { name: 'Preset source' })).toHaveLength(1);
    expect(screen.getAllByRole('checkbox', { name: 'Only models of my farm' })).toHaveLength(1);
    expect(screen.getAllByRole('checkbox', { name: 'Only filaments that are loaded' })).toHaveLength(1);
    expect(within(target(0)).queryByRole('group', { name: 'Preset source' })).toBeNull();
  });

  it('starts from the preferred slicer and scopes every row without a sidecar', async () => {
    const cloudTier = (source: 'cloud' | 'orca_cloud', tag: string) => ({
      printer: [preset(`${tag}1`, 'Bambu Lab X1 Carbon 0.4 nozzle', { source })],
      process: [preset(`${tag}2`, '0.20mm Standard @BBL X1C', { source })],
      filament: [preset(`${tag}3`, 'Generic PLA @BBL X1C', { source, filament_type: 'PLA' })],
    });
    listing = { ...PRESETS, cloud: cloudTier('cloud', 'PPUS'), orca_cloud: cloudTier('orca_cloud', 'o') };
    server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ preferred_slicer: 'orcaslicer' })));
    open();
    await ready();
    expect(screen.getByRole('button', { name: 'OrcaSlicer' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    const expectVisible = (allowed: string, hidden: string) => {
      for (const row of [0, 1]) {
        for (const label of ['Printer', 'Process', 'Filament'] as const) {
          const values = Array.from(field(row, label).options, (option) => option.value);
          expect(values.some((value) => value.startsWith(allowed))).toBe(true);
          expect(values.some((value) => value.startsWith(hidden))).toBe(false);
        }
      }
    };
    expectVisible('orca_cloud:', 'cloud:');
    fireEvent.click(screen.getByRole('button', { name: 'BambuStudio' }));
    expectVisible('cloud:', 'orca_cloud:');
  });

  it('new row: 0.4 machine preset, no pick when only model cards', async () => {
    listing = withLocal({
      printer: [preset('c', 'Bambu Lab A1'), preset('6', 'Bambu Lab A1 0.6 nozzle'), preset('4', 'Bambu Lab A1 0.4 nozzle')],
    });
    const first = render(
      <SliceJobTrackerProvider>
        <AssembleProjectModal mode={{ kind: 'new', files: FILES }} onClose={() => {}} />
      </SliceJobTrackerProvider>,
    );
    await waitFor(() => expect(field(0, 'Printer')).toHaveValue('local:4'));
    first.unmount();
    listing = withLocal({ printer: [preset('c', 'Bambu Lab A1')] });
    open();
    await screen.findByTestId('assemble-target-0');
    await new Promise((r) => setTimeout(r, 30));
    expect(field(0, 'Printer')).toHaveValue('');
  });

  it('a printer change keeps an explicit process and filament', async () => {
    listing = withLocal({
      process: [preset('10', '0.20mm Standard'), preset('11', '0.28mm Draft')],
      filament: [preset('20', 'My PLA', { filament_type: 'PLA' }), preset('21', 'My PETG', { filament_type: 'PETG' })],
    });
    open();
    await ready();
    fireEvent.change(field(0, 'Process'), { target: { value: 'local:11' } });
    fireEvent.change(field(0, 'Filament'), { target: { value: 'local:21' } });
    fireEvent.change(field(0, 'Printer'), { target: { value: 'local:2' } });
    await waitFor(() => expect(field(0, 'Printer')).toHaveValue('local:2'));
    expect(field(0, 'Process')).toHaveValue('local:11');
    expect(field(0, 'Filament')).toHaveValue('local:21');
  });

  it('changing source on the same printer re-picks automatic settings and preserves a manual selection', async () => {
    const printer = 'Bambu Lab X1 Carbon 0.4 nozzle';
    const fit = { compatible_printers: [printer] };
    listing = {
      ...PRESETS,
      local: {
        ...PRESETS.local,
        process: [preset('10', '0.20mm Standard', fit)],
        filament: [preset('20', 'PLA', { ...fit, filament_type: 'PLA' })],
      },
      cloud: {
        printer: [preset('PMUS1', printer, { source: 'cloud' })],
        process: [preset('PPUS10', '0.20mm Standard', { ...fit, source: 'cloud' })],
        filament: [preset('PFUS20', 'PLA', { ...fit, source: 'cloud', filament_type: 'PLA' })],
      },
    };
    open();
    await ready();
    expect(field(0, 'Process')).toHaveValue('local:10');
    expect(field(0, 'Filament')).toHaveValue('local:20');
    fireEvent.change(field(0, 'Printer'), { target: { value: 'cloud:PMUS1' } });
    expect(field(0, 'Process')).toHaveValue('cloud:PPUS10');
    expect(field(0, 'Filament')).toHaveValue('cloud:PFUS20');

    fireEvent.change(field(0, 'Process'), { target: { value: 'local:10' } });
    fireEvent.change(field(0, 'Printer'), { target: { value: 'local:1' } });
    fireEvent.change(field(0, 'Printer'), { target: { value: 'cloud:PMUS1' } });
    expect(field(0, 'Process')).toHaveValue('local:10');
    expect(field(0, 'Filament')).toHaveValue('cloud:PFUS20');
  });

  it('an automatic process re-picks after a refresh drops it; an explicit one blocks', async () => {
    listing = withLocal({ process: [preset('10', '0.20mm Standard'), preset('11', '0.28mm Draft')] });
    open();
    await ready();
    expect(field(0, 'Process')).toHaveValue('local:10');
    listing = withLocal({ process: [preset('11', '0.28mm Draft')] });
    refresh();
    await waitFor(() => expect(field(0, 'Process')).toHaveValue('local:11'));
    await waitFor(() => expect(assembleButton()).toBeEnabled());

    fireEvent.change(field(0, 'Process'), { target: { value: 'local:11' } });
    listing = withLocal({ process: [preset('12', '0.12mm Fine')] });
    refresh();
    expect(await within(target(0)).findByText(/no longer available/)).toBeInTheDocument();
    expect(assembleButton()).toBeDisabled();
  });

  it('a record ref the listing lacks blocks its row; the same ref returning restores it', async () => {
    server.use(http.get('/api/v1/library/files/58/assembly', () => HttpResponse.json(record({ process: '99' }))));
    open({ kind: 'relayout', fileId: 58, filename: 'jars.3mf' });
    expect(await within(await screen.findByTestId('assemble-target-0')).findByText(/no longer available/)).toBeInTheDocument();
    expect(assembleButton()).toBeDisabled();
    listing = withLocal({ process: [preset('10', '0.20mm Standard'), preset('99', 'Old process')] });
    refresh();
    await waitFor(() => expect(within(target(0)).queryByText(/no longer available/)).toBeNull());
    expect(field(0, 'Process')).toHaveValue('local:99');
    await waitFor(() => expect(assembleButton()).toBeEnabled());
  });

  it('record seed: a listed ref is kept; an unlisted ref with the catalogue already loaded blocks; a catalogue arriving after the record seeds then', async () => {
    // listed: kept
    server.use(http.get('/api/v1/library/files/58/assembly', () => HttpResponse.json(record())));
    const one = render(
      <SliceJobTrackerProvider>
        <AssembleProjectModal mode={{ kind: 'relayout', fileId: 58, filename: 'jars.3mf' }} onClose={() => {}} />
      </SliceJobTrackerProvider>,
    );
    await waitFor(() => expect(field(0, 'Process')).toHaveValue('local:10'));
    one.unmount();

    // unlisted, the catalogue in first: blocks
    const late = deferred();
    server.use(
      http.get('/api/v1/library/files/59/assembly', async () => {
        await late.gate;
        return HttpResponse.json(record({ process: '98' }));
      }),
    );
    const two = render(
      <SliceJobTrackerProvider>
        <AssembleProjectModal mode={{ kind: 'relayout', fileId: 59, filename: 'jars.3mf' }} onClose={() => {}} />
      </SliceJobTrackerProvider>,
    );
    await new Promise((r) => setTimeout(r, 30));
    late.release();
    expect(await within(await screen.findByTestId('assemble-target-0')).findByText(/no longer available/)).toBeInTheDocument();
    two.unmount();

    // the catalogue after the record: seeds then
    const slow = deferred();
    server.use(
      http.get('/api/v1/library/files/60/assembly', () => HttpResponse.json(record())),
      http.get('/api/v1/slicer/presets', async () => {
        await slow.gate;
        return HttpResponse.json(listing);
      }),
    );
    open({ kind: 'relayout', fileId: 60, filename: 'jars.3mf' });
    await new Promise((r) => setTimeout(r, 30));
    slow.release();
    await waitFor(() => expect(field(0, 'Process')).toHaveValue('local:10'));
    expect(field(0, 'Printer')).toHaveValue('local:1');
  });

  it('Mine narrows the display, but the initial process is still pickProcessDefault on the whole catalogue', async () => {
    listing = {
      ...PRESETS,
      local: { ...PRESETS.local, process: [preset('10', 'My process')] },
      standard: { ...EMPTY, process: [{ id: 'std', name: '0.20mm Standard @BBL X1C', source: 'standard' }] },
    } as unknown as Listing;
    server.use(http.get('/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab X1 Carbon': 'X1C' })));
    open();
    await ready();
    await waitFor(() => expect(field(0, 'Process')).toHaveValue('standard:std'));
    // the display under Mine: the own process, and the chosen standard one pinned
    const values = Array.from(field(0, 'Process').options).map((o) => o.value).filter(Boolean);
    expect(values).toContain('local:10');
  });

  it('the placeholder does not clear a block', async () => {
    server.use(http.get('/api/v1/library/files/58/assembly', () => HttpResponse.json(record({ process: '99' }))));
    open({ kind: 'relayout', fileId: 58, filename: 'jars.3mf' });
    expect(await within(await screen.findByTestId('assemble-target-0')).findByText(/no longer available/)).toBeInTheDocument();
    fireEvent.change(field(0, 'Process'), { target: { value: '' } });
    expect(within(target(0)).getByText(/no longer available/)).toBeInTheDocument();
    expect(assembleButton()).toBeDisabled();
  });

  it('removing the middle row moves no choice or note', async () => {
    open();
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    await waitFor(() => expect(field(2, 'Printer')).toHaveValue('local:1'));
    fireEvent.change(field(2, 'Printer'), { target: { value: 'local:2' } });
    fireEvent.change(field(1, 'Process'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Remove printer 2' }));
    await waitFor(() => expect(screen.queryByTestId('assemble-target-2')).toBeNull());
    expect(field(0, 'Printer')).toHaveValue('local:1');
    expect(field(0, 'Process')).toHaveValue('local:10');
    expect(field(1, 'Printer')).toHaveValue('local:2');
  });

  it('the loaded predicate differs per row printer', async () => {
    server.use(
      http.get('/api/v1/slicer/loaded-filaments', () =>
        HttpResponse.json({
          printers: [{ printer_id: 2, model: 'H2D', accepts: [], nozzle_diameters: [0.4], filaments: [{ kind: 'ams', material: 'PLA', family_id: 'GFL99', by_material: false }] }],
          farm_printers: [{ printer_id: 2, model: 'H2D', accepts: [], nozzle_diameters: [0.4] }],
          families: { GFL99: { name: 'My PLA', cloud: [], orca_cloud: [], local: ['20'], standard: [], cloud_aliases: [] } },
        }),
      ),
      http.get('/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab X1 Carbon': 'X1C', 'Bambu Lab H2D': 'H2D' })),
    );
    open();
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    await waitFor(() => expect(field(1, 'Printer')).toHaveValue('local:1'));
    fireEvent.change(field(1, 'Printer'), { target: { value: 'local:2' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Only filaments that are loaded' }));
    // the X1C row has nothing of its model loaded: its field relaxes, the H2D row's does not
    expect(await within(target(0)).findByText(/No profile of a loaded filament fits here/)).toBeInTheDocument();
    expect(within(target(1)).queryByText(/No profile of a loaded filament fits here/)).toBeNull();
  });

  it('a pipeline fills one row only', async () => {
    listing = withLocal({ process: [preset('10', '0.20mm Standard'), preset('11', '0.28mm Draft')] });
    server.use(
      http.get('/api/v1/slicer-pipelines/', () =>
        HttpResponse.json({
          pipelines: [
            {
              id: 5,
              name: 'Draft on H2D',
              printer_preset: { source: 'local', id: '2' },
              process_preset: { source: 'local', id: '11' },
              filament_presets: [{ source: 'local', id: '20' }],
              bed_type: 'Engineering Plate',
            },
          ],
        }),
      ),
    );
    open();
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    await waitFor(() => expect(field(1, 'Printer')).toHaveValue('local:1'));
    const sets = within(target(1)).getByRole('combobox', { name: 'Saved settings' });
    await waitFor(() => expect(within(sets).getAllByRole('option')).toHaveLength(2));
    fireEvent.change(sets, { target: { value: '5' } });
    await waitFor(() => expect(field(1, 'Process')).toHaveValue('local:11'));
    expect(field(1, 'Printer')).toHaveValue('local:2');
    expect(field(0, 'Printer')).toHaveValue('local:1');
    expect(field(0, 'Process')).toHaveValue('local:10');
    expect(within(target(1)).getByRole('combobox', { name: 'Bed plate' })).toHaveValue('Engineering Plate');
    expect(within(target(0)).getByRole('combobox', { name: 'Bed plate' })).toHaveValue('Textured PEI Plate');
  });

  it('saves the chosen row and uses the slicer-compatible plate in both requests', async () => {
    let saved: Record<string, unknown> | undefined;
    server.use(
      http.get('/api/v1/slicer-pipelines/', () => HttpResponse.json({ pipelines: saved ? [{ ...saved, id: 9 }] : [] })),
      http.post('/api/v1/slicer-pipelines/', async ({ request }) => {
        saved = await request.json() as Record<string, unknown>;
        return HttpResponse.json({ ...saved, id: 9 }, { status: 201 });
      }),
    );
    open();
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'OrcaSlicer' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add printer' }));
    await waitFor(() => expect(field(1, 'Printer')).toHaveValue('local:1'));
    fireEvent.change(field(1, 'Printer'), { target: { value: 'local:2' } });
    const first = within(target(0)).getByRole('combobox', { name: 'Bed plate' });
    const second = within(target(1)).getByRole('combobox', { name: 'Bed plate' });
    fireEvent.change(first, { target: { value: 'Cool Plate' } });
    fireEvent.change(second, { target: { value: 'Textured Cool Plate' } });
    fireEvent.click(screen.getByRole('button', { name: 'BambuStudio' }));
    expect(first).toHaveValue('Cool Plate');
    expect(second).toHaveValue('Textured PEI Plate');
    expect(within(target(1)).getByText(/available only with OrcaSlicer/)).toBeInTheDocument();
    const row = within(target(1));
    const save = row.getByRole('button', { name: 'Save these settings' });
    await waitFor(() => expect(save).toBeEnabled());
    fireEvent.click(save);
    fireEvent.change(row.getByRole('textbox', { name: 'Name for these slice settings' }), { target: { value: 'H2D PEI' } });
    fireEvent.click(row.getByRole('button', { name: 'Save' }));
    expect(await within(target(0)).findByRole('option', { name: 'H2D PEI' })).toBeInTheDocument();
    expect(saved).toEqual({
      name: 'H2D PEI',
      printer_preset: { source: 'local', id: '2' },
      process_preset: { source: 'local', id: '10' },
      filament_presets: [{ source: 'local', id: '20' }],
      bed_type: 'Textured PEI Plate',
    });
    fireEvent.click(screen.getByRole('button', { name: 'OrcaSlicer' }));
    expect(second).toHaveValue('Textured Cool Plate');
    fireEvent.click(screen.getByRole('button', { name: 'BambuStudio' }));
    const submit = screen.getByRole('button', { name: 'Assemble' });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);
    await screen.findByTestId('assemble-summary');
    expect(posted[0].body).toMatchObject({
      slicer: 'bambu_studio',
      targets: [{ bed_type: 'Cool Plate' }, { bed_type: 'Textured PEI Plate' }],
    });
  });

  it('a set that changes the printer re-picks the automatic field it could not fill', async () => {
    // As Slice and calibration: the row's automatic picks follow ANY printer
    // change, a set's included; the field the set names but cannot resolve is
    // reported, and an automatic value made for the old printer is not kept.
    listing = withLocal({
      filament: [
        preset('22', 'My PLA @BBL X1C', { filament_type: 'PLA' }),
        preset('23', 'My PLA @BBL H2D', { filament_type: 'PLA' }),
      ],
    });
    server.use(
      http.get('/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab X1 Carbon': 'X1C', 'Bambu Lab H2D': 'H2D' })),
      http.get('/api/v1/slicer-pipelines/', () =>
        HttpResponse.json({
          pipelines: [
            {
              id: 6,
              name: 'H2D, gone filament',
              printer_preset: { source: 'local', id: '2' },
              process_preset: { source: 'local', id: '10' },
              filament_presets: [{ source: 'local', id: '99' }],
              bed_type: null,
            },
          ],
        }),
      ),
    );
    open();
    await ready();
    await waitFor(() => expect(field(0, 'Filament')).toHaveValue('local:22'));
    const sets = within(target(0)).getByRole('combobox', { name: 'Saved settings' });
    await waitFor(() => expect(within(sets).getAllByRole('option')).toHaveLength(2));
    fireEvent.change(sets, { target: { value: '6' } });
    await waitFor(() => expect(field(0, 'Printer')).toHaveValue('local:2'));
    await waitFor(() => expect(field(0, 'Filament')).toHaveValue('local:23'));
    expect(within(target(0)).getByText(/These stayed on their current selection: Filament/)).toBeInTheDocument();
    await waitFor(() => expect(within(target(0)).getByRole('combobox', { name: 'Nozzle of printer 1' })).toHaveValue('1'));
  });
});
