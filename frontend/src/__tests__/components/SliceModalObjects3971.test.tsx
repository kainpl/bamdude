/**
 * Single objects turned and moved in the Slice dialog (upstream #3971): what the slice is sent, when the
 * slicer's own preview is asked, and which file's objects are edited. The editor itself is a stand-in here;
 * it is tested in `SliceObjectOrientation.test.tsx`.
 */
import type { ComponentProps, ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router';
import { http, HttpResponse } from 'msw';

// For its side effect: it signs the test user in.
import '../utils';
import { server } from '../mocks/server';
import { SliceModal, type SliceSource } from '../../components/SliceModal';
import type RealEditor from '../../components/SliceObjectOrientation';
import { AuthProvider } from '../../contexts/AuthContext';
import { SliceJobTrackerProvider } from '../../contexts/SliceJobTrackerContext';
import { ThemeProvider } from '../../contexts/ThemeContext';
import { ToastProvider } from '../../contexts/ToastContext';
import { __resetSharedMemoryForTests } from '../../components/slicing-setup/memory';

type EditorProps = ComponentProps<typeof RealEditor>;
const editor = vi.hoisted(() => ({ props: null as EditorProps | null }));
vi.mock('../../components/SliceObjectOrientation', () => ({
  default: (props: EditorProps) => {
    editor.props = props;
    return <div data-testid="object-editor" />;
  },
}));

const none = { printer: [], process: [], filament: [] };

interface Setup {
  plates?: number;
  target?: string;
  madeFor?: string | null;
  archive?: { has_source: boolean; sliceable: boolean; filename?: string };
  keptBy?: string[] | null;
}

function serve({ plates = 1, target = 'Bambu Lab P1S 0.4 nozzle', madeFor = target, archive, keptBy }: Setup = {}) {
  const slices: Array<Record<string, unknown>> = [];
  const platesAnswer = ({ request }: { request: Request }) =>
    HttpResponse.json({
      filename: archive?.filename ?? 'Multi.3mf',
      // The plates only the project's settings name are answered when they are asked for.
      is_multi_plate: plates > 1 && (!!archive || new URL(request.url).searchParams.get('project_plates') === 'true'),
      plates: Array.from({ length: plates }, (_, i) => ({ index: i + 1, name: `Plate ${i + 1}`, objects: [], filaments: [] })),
      design_overrides: [],
      places_kept_by: keptBy,
      embedded_printer: madeFor,
      build_volume: { x: 256, y: 256, z: 250 },
    });
  const requirements = () =>
    HttpResponse.json({
      filaments: [{ slot_id: 1, type: 'PLA', color: '#FFFFFF', used_grams: 8, used_meters: 2, used_in_plate: true }],
      object_slot_settings: [],
      mixed_filaments: [],
      project_mixes: [],
    });
  const slice = async ({ request }: { request: Request }) => {
    slices.push((await request.json()) as Record<string, unknown>);
    return HttpResponse.json({ job_id: 1, status: 'pending', status_url: '/api/v1/slice-jobs/1' });
  };
  server.use(
    ...['library/files', 'archives'].flatMap((kind) => [
      http.get(`*/api/v1/${kind}/:id/plates`, platesAnswer),
      http.get(`*/api/v1/${kind}/:id/filament-requirements`, requirements),
      http.post(`*/api/v1/${kind}/:id/slice`, slice),
    ]),
    http.get('*/api/v1/archives/:id/capabilities', () => HttpResponse.json(archive ?? {})),
    http.get('*/api/v1/slicer/presets', () =>
      HttpResponse.json({
        local: none,
        orca_cloud: none,
        cloud: none,
        standard: {
          printer: [{ id: target, name: target, source: 'standard' }],
          process: [{ id: 'p', name: '0.20mm Standard', source: 'standard' }],
          filament: [{ id: 'PLA', name: 'Bambu PLA Basic', source: 'standard', filament_type: 'PLA' }],
        },
        cloud_status: 'ok',
        orca_cloud_status: 'ok',
      }),
    ),
    http.get('*/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab P1S': 'P1S', 'Bambu Lab H2D': 'H2D' })),
    http.get('*/api/v1/slicer/loaded-filaments', () => HttpResponse.json({ farm_printers: [], printers: [], families: {} })),
    http.get('*/api/v1/slicer/health/:kind', () => HttpResponse.json({ healthy: false, error: 'offline', url: null })),
    http.get('*/api/v1/slicer/preset-values', ({ request }) =>
      HttpResponse.json({
        resolved: true,
        values: new URL(request.url).searchParams.get('slot') === 'printer'
          ? { printable_area: ['0x0', '180x0', '180x180', '0x180'], printable_height: '180' }
          : {},
        reason: 'ok',
      }),
    ),
    http.get('*/api/v1/slicer-pipelines/', () => HttpResponse.json({ pipelines: [] })),
  );
  return slices;
}

function open(source: SliceSource = { kind: 'libraryFile', id: 7, filename: 'Multi.3mf' }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const Providers = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <ThemeProvider>
          <AuthProvider>
            <ToastProvider>
              <SliceJobTrackerProvider>{children}</SliceJobTrackerProvider>
            </ToastProvider>
          </AuthProvider>
        </ThemeProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
  render(<SliceModal source={source} onClose={() => undefined} />, { wrapper: Providers });
}

const disclosure = () => screen.findByRole('button', { name: /^Orientation and placement of objects/ }, { timeout: 5000 });
const sliceButton = () => screen.getByRole('button', { name: /^Slice$/ });
async function openEditor(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await disclosure());
  await screen.findByTestId('object-editor');
  await waitFor(() => expect(sliceButton()).toBeEnabled(), { timeout: 5000 });
}

beforeEach(() => {
  editor.props = null;
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('SliceModal – single objects', () => {
  it('opens the editor only when asked, with the file, the beds and nothing for the slicer to preview', async () => {
    serve();
    const user = userEvent.setup();
    open();
    await disclosure();
    expect(editor.props).toBeNull();
    await openEditor(user);
    expect(editor.props).toMatchObject({
      modelUrl: '/api/v1/library/files/7/download',
      fileType: '3mf',
      sourceBed: { x: 256, y: 256, z: 250 },
      autoArrange: false,
      previewRequest: null,
    });
    await waitFor(() => expect(editor.props!.previewBed).toEqual({ x: 180, y: 180, z: 180 }));
  });

  it('sends one entry per edited object, also after the editor is closed', async () => {
    const slices = serve();
    const user = userEvent.setup();
    open();
    await openEditor(user);
    act(() => {
      editor.props!.onRotationsChange({ 5: { x: 0, y: 0, z: 90 }, 2: { x: 90, y: 0, z: 0 } });
      editor.props!.onPositionsChange({ 5: { x: 12, y: -4.5 }, 8: { x: 1, y: 0 } });
    });
    await user.click(await disclosure());
    expect(screen.queryByTestId('object-editor')).toBeNull();
    expect(await disclosure()).toHaveTextContent('3 objects changed');

    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].object_rotations).toEqual([
      { instance_index: 2, x: 90, y: 0, z: 0 },
      { instance_index: 5, x: 0, y: 0, z: 90, translate_x_mm: 12, translate_y_mm: -4.5 },
      { instance_index: 8, x: 0, y: 0, z: 0, translate_x_mm: 1, translate_y_mm: 0 },
    ]);
  });

  it('says nothing of objects in a slice without edits', async () => {
    const slices = serve();
    const user = userEvent.setup();
    open();
    await openEditor(user);
    act(() => editor.props!.onRotationsChange({ 3: { x: 90, y: 0, z: 0 } }));
    act(() => editor.props!.onRotationsChange({}));
    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0]).not.toHaveProperty('object_rotations');
  });

  it('leaves the moves out where the slicer arranges, and asks it for a preview with the same body', async () => {
    const slices = serve();
    const user = userEvent.setup();
    open();
    await openEditor(user);
    act(() => {
      editor.props!.onRotationsChange({ 0: { x: 0, y: 15, z: 0 } });
      editor.props!.onPositionsChange({ 0: { x: 8, y: 4 }, 1: { x: 3, y: 3 } });
    });
    await user.click(screen.getByRole('checkbox', { name: /^Auto-arrange on the bed/ }));
    const turned = [{ instance_index: 0, x: 0, y: 15, z: 0 }];
    await waitFor(() => expect(editor.props!.previewRequest).toMatchObject({ auto_arrange: true, object_rotations: turned }));
    expect(editor.props!.autoArrange).toBe(true);
    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].object_rotations).toEqual(turned);
  });

  it('leaves every edit out where the slicer turns the objects, and brings them back after', async () => {
    const slices = serve();
    const user = userEvent.setup();
    open();
    await openEditor(user);
    act(() => {
      editor.props!.onRotationsChange({ 0: { x: 0, y: 15, z: 0 } });
      editor.props!.onPositionsChange({ 0: { x: 8, y: 4 } });
    });
    const orient = screen.getByRole('checkbox', { name: /^Auto-orient objects/ });
    await user.click(orient);
    await waitFor(() => expect(editor.props!.previewRequest).toMatchObject({ auto_orient: true }));
    expect(editor.props!.previewRequest).not.toHaveProperty('object_rotations');
    await user.click(orient);
    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].object_rotations).toEqual([
      { instance_index: 0, x: 0, y: 15, z: 0, translate_x_mm: 8, translate_y_mm: 4 },
    ]);
  });

  it('knows the arrange the server adds for a printer with another number of nozzles', async () => {
    serve({ madeFor: 'Bambu Lab H2D 0.4 nozzle' });
    const user = userEvent.setup();
    open();
    await openEditor(user);
    await waitFor(() => expect(editor.props!.autoArrange).toBe(true));
    expect(editor.props!.copiesPlacement).toBe(false);
    act(() => editor.props!.onPositionsChange({ 0: { x: 8, y: 4 } }));
    await waitFor(() => expect(editor.props!.previewRequest).not.toBeNull());
    // the box is the person's: the server's own arrange is not sent for it
    expect(editor.props!.previewRequest).not.toHaveProperty('auto_arrange');
    expect(editor.props!.previewRequest).not.toHaveProperty('object_rotations');
  });

  it('locks the moves of a file whose objects the slicer places itself, and shows where it puts them', async () => {
    const slices = serve({ keptBy: [] });
    const user = userEvent.setup();
    open();
    await openEditor(user);
    await waitFor(() => expect(editor.props!.placedBySlicer).toBe(true));
    act(() => {
      editor.props!.onRotationsChange({ 0: { x: 0, y: 15, z: 0 } });
      editor.props!.onPositionsChange({ 0: { x: 8, y: 4 } });
    });
    const turned = [{ instance_index: 0, x: 0, y: 15, z: 0 }];
    await waitFor(() => expect(editor.props!.previewRequest).toMatchObject({ object_rotations: turned }));
    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].object_rotations).toEqual(turned);
    expect(slices[0]).not.toHaveProperty('auto_arrange');
  });

  it.each([[['bambu_studio', 'orcaslicer']], [null]])('leaves the moves of a project free (%s)', async (keptBy) => {
    serve({ keptBy });
    const user = userEvent.setup();
    open();
    await openEditor(user);
    expect(editor.props).toMatchObject({ placedBySlicer: false, autoArrange: false, previewRequest: null });
  });

  it('locks the moves for copies, which the preview does not show', async () => {
    const slices = serve();
    const user = userEvent.setup();
    open();
    await openEditor(user);
    act(() => editor.props!.onPositionsChange({ 0: { x: 8, y: 4 } }));
    const copies = screen.getByRole('spinbutton', { name: /^Copies of the plate/ });
    await user.clear(copies);
    await user.type(copies, '2');
    await waitFor(() => expect(editor.props!.copiesPlacement).toBe(true));
    expect(editor.props!.autoArrange).toBe(true);
    expect(editor.props!.previewRequest).toBeNull();
    await user.click(screen.getByRole('checkbox', { name: /^Auto-orient objects/ }));
    await waitFor(() => expect(editor.props!.previewRequest).toMatchObject({ auto_orient: true }));
    expect(editor.props!.previewRequest).not.toHaveProperty('copies');
    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0]).toMatchObject({ copies: 2 });
    expect(slices[0]).not.toHaveProperty('object_rotations');
  });

  it('previews all plates as one, a file per plate or not', async () => {
    serve({ plates: 2 });
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByLabelText('Slice all plates', undefined, { timeout: 5000 }));
    await user.click(screen.getByRole('checkbox', { name: /^One file per plate/ }));
    await user.click(await disclosure());
    await screen.findByTestId('object-editor');
    await user.click(screen.getByRole('checkbox', { name: /^Auto-orient objects/ }));
    await waitFor(() => expect(editor.props!.previewRequest).toMatchObject({ plate: 0 }), { timeout: 5000 });
    expect(editor.props!.previewRequest!.one_file_per_plate).toBeUndefined();
    expect(editor.props!.sliceAllPlates).toBe(true);
  });

  it.each([
    { has_source: true, url: '/api/v1/archives/42/source' },
    { has_source: false, url: '/api/v1/archives/42/download' },
  ])('edits the file an archive is sliced from (project kept: $has_source)', async ({ has_source, url }) => {
    serve({ archive: { has_source, sliceable: true, filename: 'Print.gcode.3mf' } });
    const user = userEvent.setup();
    open({ kind: 'archive', id: 42, filename: 'A name without an extension' });
    await openEditor(user);
    expect(editor.props).toMatchObject({ modelUrl: url, fileType: '3mf' });
  });

  it('offers no editor where there are no objects to edit', async () => {
    serve({ archive: { has_source: false, sliceable: false, filename: 'Print.gcode.3mf' } });
    open({ kind: 'archive', id: 42, filename: 'Print' });
    await screen.findByRole('checkbox', { name: /^Auto-orient objects/ }, { timeout: 5000 });
    expect(screen.queryByRole('button', { name: /^Orientation and placement of objects/ })).toBeNull();
  });

  it('offers no editor for a STEP, which only the slicer turns into objects', async () => {
    serve({ madeFor: null });
    open({ kind: 'libraryFile', id: 7, filename: 'Bracket.step' });
    await screen.findByRole('checkbox', { name: /^Auto-orient objects/ }, { timeout: 5000 });
    expect(screen.queryByRole('button', { name: /^Orientation and placement of objects/ })).toBeNull();
  });
});
