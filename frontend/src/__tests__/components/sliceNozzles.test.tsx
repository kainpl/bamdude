/**
 * The Slice dialog's nozzles (G01·П1 §11): a flow pick per extruder that has more than one class,
 * a side per filament on a two-extruder profile without a rack, and the plan's own preview of
 * what the slice will send – the dialog has none of the plan's rules, it shows what the server
 * answers. Nothing about the nozzles is offered or asked with the file's own settings.
 */
import { afterEach, describe, expect, it } from 'vitest';
import { render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';

import { render } from '../utils';
import { server } from '../mocks/server';
import { SliceModal, type SliceSource } from '../../components/SliceModal';
import { SliceJobTrackerProvider } from '../../contexts/SliceJobTrackerContext';
import { FlowPicker } from '../../components/slice-nozzles/FlowPicker';
import type { SlicePlanPreview, SliceProfileExtruders } from '../../api/client';
import { sidecarAtLeast } from '../../utils/sidecarVersion';

const H2D = 'Bambu Lab H2D 0.4 nozzle';
const PROCESS = '0.20mm Mine';

const DUAL: SliceProfileExtruders = {
  count: 2,
  sides: [
    { extruder: 1, side: 'left', classes: ['Standard', 'High Flow'], default: 'Standard' },
    { extruder: 2, side: 'right', classes: ['Standard', 'High Flow'], default: 'Standard' },
  ],
  rack: false,
  direct_rack: false,
};

const PLAN: SlicePlanPreview = {
  extruders: [
    { extruder: 1, side: 'left', flow: 'High Flow', source: 'printer', printer_id: 7, printer_name: 'H2D Farm' },
    { extruder: 2, side: 'right', flow: 'Standard', source: 'profile', printer_id: null, printer_name: null },
  ],
  filaments: [{ index: 1, side: 1, reason: 'spool' }],
  closed_sides: [],
  all_plates_note: false,
  refusal: null,
};

type Sent = { url: string; body: Record<string, unknown> };

function serve({
  sidecarVersion = '1.5.0',
  plan = PLAN,
  plates = [{ index: 1, name: 'Plate 1' }],
  embedded = false,
  pipelines = [],
  extruders = DUAL,
}: {
  sidecarVersion?: string;
  plan?: SlicePlanPreview;
  plates?: { index: number; name: string; manual_filament_map?: boolean }[];
  embedded?: boolean;
  pipelines?: { id: number; name: string; filament_map: (0 | 1 | 2)[] | null }[];
  extruders?: SliceProfileExtruders;
} = {}) {
  const previews: Sent[] = [];
  const slices: Sent[] = [];
  const saved: Record<string, unknown>[] = [];
  let printerValues = 0;
  const ref = (id: string) => ({ source: 'local', id });
  const platesBody = {
    plates: plates.map((p) => ({ objects: [], filaments: [], has_thumbnail: false, ...p })),
    is_multi_plate: plates.length > 1,
    ...(embedded ? { embedded_printer: H2D, embedded_process: PROCESS } : {}),
  };
  server.use(
    http.get('*/api/v1/library/files/:id/plates', () => HttpResponse.json(platesBody)),
    http.get('*/api/v1/archives/:id/plates', () => HttpResponse.json(platesBody)),
    http.get('*/api/v1/library/files/:id/filament-requirements', () =>
      HttpResponse.json({ file_id: 1, filename: 'Cube.3mf', filaments: [] }),
    ),
    http.get('*/api/v1/archives/:id/filament-requirements', () =>
      HttpResponse.json({ archive_id: 5, filename: 'Cube.3mf', filaments: [] }),
    ),
    http.get('*/api/v1/slicer/presets', () =>
      HttpResponse.json({
        local: {
          printer: [{ id: 'p', name: H2D, source: 'local' }],
          process: [{ id: 'q', name: PROCESS, source: 'local' }],
          filament: [{ id: 'f', name: 'My PLA', source: 'local', filament_type: 'PLA' }],
        },
        orca_cloud: { printer: [], process: [], filament: [] },
        cloud: { printer: [], process: [], filament: [] },
        standard: { printer: [], process: [], filament: [] },
        cloud_status: 'ok',
        orca_cloud_status: 'ok',
      }),
    ),
    http.get('*/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab H2D': 'H2D' })),
    http.get('*/api/v1/slicer/health/:kind', ({ params }) =>
      params.kind === 'bambu_studio'
        ? HttpResponse.json({
            healthy: true,
            version: '2.5.0',
            url: 'http://sidecar',
            sidecar_version: sidecarVersion,
            sidecar_required: '1.5.0',
            sidecar_outdated: !sidecarAtLeast(sidecarVersion, '1.5.0'),
          })
        : HttpResponse.json({ healthy: false, error: 'offline', url: null }),
    ),
    http.get('*/api/v1/slicer/preset-values', ({ request }) => {
      if (new URL(request.url).searchParams.get('slot') !== 'printer') {
        return HttpResponse.json({ resolved: false, values: {}, reason: 'x' });
      }
      printerValues += 1;
      return HttpResponse.json({ resolved: true, values: { nozzle_diameter: ['0.4', '0.4'] }, reason: null, extruders });
    }),
    http.post('*/api/v1/library/files/:id/slice-plan', async ({ request }) => {
      previews.push({ url: request.url, body: (await request.json()) as Record<string, unknown> });
      return HttpResponse.json(plan);
    }),
    http.post('*/api/v1/archives/:id/slice-plan', async ({ request }) => {
      previews.push({ url: request.url, body: (await request.json()) as Record<string, unknown> });
      return HttpResponse.json(plan);
    }),
    http.post('*/api/v1/library/files/:id/slice', async ({ request }) => {
      slices.push({ url: request.url, body: (await request.json()) as Record<string, unknown> });
      return HttpResponse.json({ job_id: 1, status: 'pending', status_url: '/x' });
    }),
    http.get('*/api/v1/slicer-pipelines/', () =>
      HttpResponse.json({
        pipelines: pipelines.map((p) => ({
          ...p,
          description: null,
          printer_preset: ref('p'),
          process_preset: ref('q'),
          filament_presets: [ref('f')],
          bed_type: null,
          created_by: null,
          created_at: '2026-01-01T00:00:00Z',
          updated_at: '2026-01-01T00:00:00Z',
        })),
      }),
    ),
    http.post('*/api/v1/slicer-pipelines/', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      saved.push(body);
      return HttpResponse.json({ ...body, id: 9 }, { status: 201 });
    }),
  );
  return { previews, slices, saved, printerValues: () => printerValues };
}

function open(source: SliceSource = { kind: 'libraryFile', id: 1, filename: 'Cube.3mf' }) {
  return render(
    <SliceJobTrackerProvider>
      <SliceModal source={source} onClose={() => undefined} />
    </SliceJobTrackerProvider>,
  );
}

const sidePicker = () => screen.findByRole('combobox', { name: /^Side/ }, { timeout: 3000 });
const optionTexts = (select: HTMLElement) => within(select).getAllByRole('option').map((o) => o.textContent);

afterEach(() => localStorage.clear());

describe('SliceModal – the nozzle plan preview', () => {
  it('shows the plan preview: class and source per extruder, Auto with its side', async () => {
    const sent = serve();
    open();

    expect(await screen.findByText('High Flow – as on H2D Farm', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getByText("Standard – the profile's default")).toBeInTheDocument();
    const side = await sidePicker();
    await waitFor(() => expect(optionTexts(side)[0]).toBe('Auto – Left (loaded spool)'));
    expect((side as HTMLSelectElement).value).toBe('0');
    expect(sent.previews[0].url).toMatch(/\/library\/files\/1\/slice-plan$/);
    // Nothing changed by a person: neither nozzle field is asked about.
    expect(sent.previews[0].body).not.toHaveProperty('nozzle_volume_type');
    expect(sent.previews[0].body).not.toHaveProperty('filament_map');
  });

  it('a refusal in the preview is shown inline, not as an error toast', async () => {
    serve({ plan: { ...PLAN, refusal: 'No printer of the farm can take this slice.' } });
    open();

    const note = await screen.findByText(/This slice would be refused: No printer of the farm can take this slice\./, {}, { timeout: 3000 });
    expect(note.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('no preview request in embedded mode', async () => {
    const sent = serve({ embedded: true, plates: [{ index: 1, name: 'Plate 1' }, { index: 2, name: 'Plate 2' }] });
    open();
    const user = userEvent.setup();

    const toggle = await screen.findByRole('checkbox', { name: /Use the file's built-in settings/ }, { timeout: 3000 });
    await waitFor(() => expect(sent.previews.length).toBeGreaterThan(0), { timeout: 3000 });
    await user.click(toggle);
    const before = sent.previews.length;
    // A request of the same body would be answered from the cache: change the body.
    await user.click(screen.getByRole('checkbox', { name: /Slice all plates/ }));
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(sent.previews.length).toBe(before);
    expect(screen.queryByRole('combobox', { name: /^Side/ })).toBeNull();
    expect(screen.queryByText('High Flow – as on H2D Farm')).toBeNull();
  });

  it('the preview is asked with the body the slice sends', async () => {
    // The plan reads the colours (a spool is matched by them) and the arrange (all plates go one
    // by one): a preview of another body would answer for another slice.
    const sent = serve();
    open();
    const user = userEvent.setup();

    await waitFor(() => expect(sent.previews.length).toBeGreaterThan(0), { timeout: 3000 });
    await user.click(screen.getByRole('checkbox', { name: /Auto-arrange/ }));
    await waitFor(() => expect(sent.previews.at(-1)?.body).toMatchObject({ auto_arrange: true }), { timeout: 3000 });
    const slice = screen.getByRole('button', { name: 'Slice' });
    await waitFor(() => expect(slice).toBeEnabled());
    await user.click(slice);
    await waitFor(() => expect(sent.slices).toHaveLength(1));
    expect(sent.slices[0].body).toHaveProperty('filament_colours');
    expect(sent.previews.at(-1)?.body).toEqual(sent.slices[0].body);
  });

  it.each([
    [['library:upload', 'library:read_all'], false],
    [['library:upload', 'library:read_all', 'printers:read'], true],
  ])('the preview is printer facts: asked only with the right to read printers (%j)', async (permissions, asked) => {
    const sent = serve();
    server.use(
      http.get('*/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 2,
          username: 'slicer',
          role: 'user',
          is_active: true,
          is_admin: false,
          groups: [],
          permissions,
          created_at: '2024-01-01T00:00:00Z',
        }),
      ),
    );
    open();

    await sidePicker();
    await new Promise((resolve) => setTimeout(resolve, 900));
    expect(sent.previews.length > 0).toBe(asked);
  });

  it('the last answer stands while the next one is asked', async () => {
    const sent = serve();
    open();
    const user = userEvent.setup();

    expect(await screen.findByText('High Flow – as on H2D Farm', {}, { timeout: 3000 })).toBeInTheDocument();
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.post('*/api/v1/library/files/:id/slice-plan', async ({ request }) => {
        sent.previews.push({ url: request.url, body: (await request.json()) as Record<string, unknown> });
        await held;
        return HttpResponse.json(PLAN);
      }),
    );
    const before = sent.previews.length;
    await user.click(screen.getByRole('checkbox', { name: /Auto-arrange/ }));
    await waitFor(() => expect(sent.previews.length).toBe(before + 1), { timeout: 3000 });
    expect(screen.getByText('High Flow – as on H2D Farm')).toBeInTheDocument();
    release();
  });

  it('archive re-slice asks the archive route', async () => {
    const sent = serve();
    open({ kind: 'archive', id: 5, filename: 'Cube.3mf' });

    await waitFor(() => expect(sent.previews.length).toBeGreaterThan(0), { timeout: 3000 });
    expect(sent.previews[0].url).toMatch(/\/archives\/5\/slice-plan$/);
  });
});

describe('SliceModal – the flow and side pickers', () => {
  it('sidecar 4 offers only Standard and High Flow', () => {
    rtlRender(
      <FlowPicker
        extruders={[{ extruder: 1, side: 'single', classes: ['Standard', 'High Flow', 'TPU High Flow'], default: 'Standard' }]}
        sidecarVersion="1.4.0"
        value={[null]}
        onChange={() => undefined}
      />,
    );
    expect(optionTexts(screen.getByRole('combobox', { name: 'Nozzle flow' }))).toEqual(['Auto', 'Standard', 'High Flow']);
  });

  it('a Standard says why: a printer that did not say, an old slicer container, a profile without the variant', () => {
    rtlRender(
      <FlowPicker
        extruders={[...DUAL.sides, { extruder: 3, side: 'single', classes: ['Standard', 'High Flow'], default: 'Standard' }]}
        sidecarVersion="1.5.0"
        value={[null, null, null]}
        onChange={() => undefined}
        planned={[
          { extruder: 1, side: 'left', flow: 'Standard', source: 'unread', printer_id: 7, printer_name: 'H2D Farm' },
          { extruder: 2, side: 'right', flow: 'Standard', source: 'outdated', printer_id: null, printer_name: null },
          { extruder: 3, side: null, flow: 'Standard', source: 'standard', printer_id: 7, printer_name: 'H2D Farm' },
        ]}
      />,
    );
    expect(screen.getByText("Standard – H2D Farm did not report this nozzle's flow")).toBeInTheDocument();
    expect(screen.getByText('Standard – the slicer container knows only Standard and High Flow')).toBeInTheDocument();
    expect(screen.getByText('Standard – the profile has no variant for the nozzle on H2D Farm')).toBeInTheDocument();
  });

  it("an H3C's extruder says whose rack it is sliced for", () => {
    rtlRender(
      <FlowPicker
        extruders={[{ extruder: 1, side: 'rack', classes: ['Standard', 'High Flow', 'TPU285'], default: 'Standard' }]}
        sidecarVersion="1.8.0"
        value={[null]}
        onChange={() => undefined}
        planned={[{ extruder: 1, side: null, flow: null, source: 'rack', printer_id: 3, printer_name: 'H3C Farm' }]}
      />,
    );
    expect(screen.getByText("the hotends on H3C Farm's rack")).toBeInTheDocument();
  });

  const H3C: SliceProfileExtruders = {
    ...DUAL,
    count: 1,
    rack: true,
    direct_rack: true,
    sides: [{ extruder: 1, side: 'rack', classes: ['Standard', 'High Flow', 'TPU285'], default: 'Standard' }],
  };
  const onHotend = (reason: 'spool' | null) => ({
    ...PLAN,
    filaments: [{ index: 1, side: null, reason, hotend: 4, hotend_flow: 'High Flow' }],
  });

  it("an H3C's filament says the hotend its spool feeds", async () => {
    serve({ extruders: H3C, plan: onHotend('spool') });
    open();
    expect(await screen.findByText('PrintTool 4: High Flow (loaded spool)', {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it("an H3C's filament with no spool there says only the flow it is cut for", async () => {
    serve({ extruders: H3C, plan: onHotend(null) });
    open();
    const line = 'Flow: High Flow (no matching spool for this flow on the rack)';
    expect(await screen.findByText(line, {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it("an H2C's one filament says its side and why, with nothing to pick", async () => {
    const h2c: SliceProfileExtruders = {
      ...DUAL,
      rack: true,
      sides: [DUAL.sides[0], { ...DUAL.sides[1], side: 'rack' }],
    };
    serve({ extruders: h2c, plan: { ...PLAN, filaments: [{ index: 1, side: 2, reason: 'spool' }] } });
    open();

    expect(await screen.findByText('Side: Right (loaded spool)', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: /^Side/ })).toBeNull();
  });

  it('sidecar 2 hides side and flow pickers', async () => {
    const sent = serve({ sidecarVersion: '1.2.0' });
    open();

    await waitFor(() => expect(sent.printerValues()).toBeGreaterThan(0), { timeout: 3000 });
    await waitFor(() => expect(screen.getByText(/Ready/)).toBeInTheDocument());
    expect(screen.queryByRole('combobox', { name: /^Side/ })).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Left nozzle flow' })).toBeNull();
  });

  it('a changed flow and a picked side go with the slice, the flow as a name and the rest null', async () => {
    const sent = serve();
    open();
    const user = userEvent.setup();

    await user.selectOptions(await screen.findByRole('combobox', { name: 'Right nozzle flow' }, { timeout: 3000 }), 'High Flow');
    await user.selectOptions(await sidePicker(), 'Right');
    await waitFor(() =>
      expect(sent.previews.at(-1)?.body).toMatchObject({ nozzle_volume_type: [null, 'High Flow'], filament_map: [2] }),
    );
    const slice = screen.getByRole('button', { name: 'Slice' });
    await waitFor(() => expect(slice).toBeEnabled());
    await user.click(slice);
    await waitFor(() => expect(sent.slices).toHaveLength(1));
    expect(sent.slices[0].body).toMatchObject({ nozzle_volume_type: [null, 'High Flow'], filament_map: [2] });
  });

  it('a closed side the person picked warns', async () => {
    serve({ plan: { ...PLAN, closed_sides: [2] } });
    open();

    const side = await sidePicker();
    expect(screen.queryByText(/another nozzle size on this side/)).toBeNull();
    await userEvent.setup().selectOptions(side, 'Right');
    // Any printer read may close a side: the note names none.
    expect(await screen.findByText(/^A printer has another nozzle size on this side/, {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it('without the plan, an arranged slice of all plates keeps each plate its own map', async () => {
    // No printers:read: the dialog's own word is all a person gets.
    serve({
      plates: [
        { index: 1, name: 'Plate 1', manual_filament_map: true },
        { index: 2, name: 'Plate 2' },
      ],
    });
    server.use(
      http.get('*/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 2,
          username: 'slicer',
          role: 'user',
          is_active: true,
          is_admin: false,
          groups: [],
          permissions: ['library:upload', 'library:read_all'],
          created_at: '2024-01-01T00:00:00Z',
        }),
      ),
    );
    open();
    const user = userEvent.setup();

    await user.click(await screen.findByRole('checkbox', { name: /Slice all plates/ }, { timeout: 3000 }));
    expect(await screen.findByText(/replace the plates’ own filament maps/, {}, { timeout: 3000 })).toBeInTheDocument();
    // Arranged, all plates go one by one, each with its own map.
    await user.click(screen.getByRole('checkbox', { name: /Auto-arrange/ }));
    await waitFor(() => expect(screen.queryByText(/replace the plates’ own filament maps/)).toBeNull());
  });

  it("between two answers the dialog's own word says the all-plates note, not the last answer's", async () => {
    const sent = serve({
      plates: [
        { index: 1, name: 'Plate 1', manual_filament_map: true },
        { index: 2, name: 'Plate 2' },
      ],
    });
    open();
    const user = userEvent.setup();

    expect(await screen.findByText('High Flow – as on H2D Farm', {}, { timeout: 3000 })).toBeInTheDocument();
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.post('*/api/v1/library/files/:id/slice-plan', async ({ request }) => {
        sent.previews.push({ url: request.url, body: (await request.json()) as Record<string, unknown> });
        await held;
        return HttpResponse.json({ ...PLAN, all_plates_note: true });
      }),
    );
    const before = sent.previews.length;
    await user.click(screen.getByRole('checkbox', { name: /Slice all plates/ }));
    await waitFor(() => expect(sent.previews.length).toBe(before + 1), { timeout: 3000 });
    // The single plate's answer said no note because it was not asked about all plates.
    expect(screen.getByText(/replace the plates’ own filament maps/)).toBeInTheDocument();
    release();
  });

  it('a profile without sides never says the sides go to every plate', async () => {
    serve({
      extruders: {
        count: 1,
        sides: [{ extruder: 1, side: 'single', classes: ['Standard', 'High Flow'], default: 'Standard' }],
        rack: false,
        direct_rack: false,
      },
      plates: [
        { index: 1, name: 'Plate 1', manual_filament_map: true },
        { index: 2, name: 'Plate 2' },
      ],
    });
    server.use(
      http.get('*/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 2,
          username: 'slicer',
          role: 'user',
          is_active: true,
          is_admin: false,
          groups: [],
          permissions: ['library:upload', 'library:read_all'],
          created_at: '2024-01-01T00:00:00Z',
        }),
      ),
    );
    open();
    const user = userEvent.setup();

    await screen.findByRole('combobox', { name: 'Nozzle flow' }, { timeout: 3000 });
    await user.click(screen.getByRole('checkbox', { name: /Slice all plates/ }));
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(screen.queryByText(/replace the plates’ own filament maps/)).toBeNull();
  });

  it('all plates with a manual plate says the map applies to every plate', async () => {
    serve({
      plates: [
        { index: 1, name: 'Plate 1', manual_filament_map: true },
        { index: 2, name: 'Plate 2' },
      ],
      plan: { ...PLAN, all_plates_note: true },
    });
    open();

    const all = await screen.findByRole('checkbox', { name: /Slice all plates/ }, { timeout: 3000 });
    expect(screen.queryByText(/replace the plates’ own filament maps/)).toBeNull();
    await userEvent.setup().click(all);
    expect(await screen.findByText(/replace the plates’ own filament maps/, {}, { timeout: 3000 })).toBeInTheDocument();
  });
});

describe('SliceModal – the sides of saved settings', () => {
  it('a pipeline applies its sides to the dialog', async () => {
    serve({ pipelines: [{ id: 1, name: 'Right side', filament_map: [2] }] });
    open();
    const user = userEvent.setup();

    const side = (await sidePicker()) as HTMLSelectElement;
    const pipelines = (await screen.findByLabelText('Saved settings')) as HTMLSelectElement;
    await waitFor(() => expect(within(pipelines).getByRole('option', { name: 'Right side' })).toBeInTheDocument());
    await user.selectOptions(pipelines, 'Right side');
    await waitFor(() => expect(side.value).toBe('2'));
  });

  it('saving a pipeline from the dialog stores the sides', async () => {
    const sent = serve();
    open();
    const user = userEvent.setup();

    await user.selectOptions(await sidePicker(), 'Left');
    const save = await screen.findByRole('button', { name: 'Save these settings' });
    await waitFor(() => expect(save).toBeEnabled());
    await user.click(save);
    await user.type(screen.getByRole('textbox', { name: 'Name for these slice settings' }), 'Left PLA');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(sent.saved).toHaveLength(1));
    expect(sent.saved[0]).toMatchObject({ name: 'Left PLA', filament_map: [1] });
  });
});
