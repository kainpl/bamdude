/**
 * «Add filament» in the Slice dialog (G01·Н §13, upstream #3826): a new row after the file's own,
 * with its own profile, colour and settings; up to 16 with the file's; only the last added one is
 * removed, and not while a process setting prints with it; none with the file's own settings. In a
 * project with mixes the added slots go in before the mixes: the dialog numbers every slot the file
 * names through the same map as the slice, and a typed value naming a mix moves with it.
 */
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router';
import { http, HttpResponse } from 'msw';

// For its side effect: it signs the test user in.
import '../utils';
import { server } from '../mocks/server';
import { SliceModal } from '../../components/SliceModal';
import { AuthProvider } from '../../contexts/AuthContext';
import { SliceJobTrackerProvider } from '../../contexts/SliceJobTrackerContext';
import { ThemeProvider } from '../../contexts/ThemeContext';
import { ToastProvider } from '../../contexts/ToastContext';
import type { MixedFilament, ObjectSlotSettings } from '../../types/plates';
import { __resetSharedMemoryForTests } from '../../components/slicing-setup/memory';

const A1M = 'Bambu Lab A1 mini 0.4 nozzle';
const PROCESS = '0.20mm Standard @BBL A1M';
const none = { printer: [], process: [], filament: [] };
const PRESETS = {
  local: none,
  orca_cloud: none,
  cloud: none,
  standard: {
    printer: [{ id: A1M, name: A1M, source: 'standard' }],
    process: [{ id: 'p', name: PROCESS, source: 'standard' }],
    filament: [{ id: 'PLA', name: 'Bambu PLA Basic @BBL A1M', source: 'standard', filament_type: 'PLA' }],
  },
  cloud_status: 'ok',
  orca_cloud_status: 'ok',
};

const MIX4: MixedFilament = {
  slot: 4,
  type: 'PLA',
  colour: '#808080',
  components: [2, 3],
  ratios: [0.5, 0.5],
  gradient: null,
  curve: '',
  per_part: false,
};

interface Serve {
  rows?: number;
  mixes?: boolean;
  objects?: ObjectSlotSettings[];
  values?: Record<string, unknown>;
  embedded?: boolean;
}

function serve({ rows = 2, mixes = false, objects = [], values = {}, embedded = false }: Serve) {
  const slices: Array<Record<string, unknown>> = [];
  server.use(
    http.get('*/api/v1/library/files/:id/plates', () =>
      HttpResponse.json({
        plates: [{ index: 1, name: 'Plate 1' }],
        design_overrides: [],
        ...(embedded ? { embedded_printer: A1M, embedded_process: PROCESS } : {}),
      }),
    ),
    http.get('*/api/v1/library/files/:id/filament-requirements', () =>
      HttpResponse.json({
        file_id: 1,
        filename: 'Part.3mf',
        filaments: Array.from({ length: rows }, (_, i) => ({
          slot_id: i + 1,
          type: 'PLA',
          color: '#FFFFFF',
          used_grams: i === 0 ? 80 : 0,
          used_meters: i === 0 ? 27 : 0,
          used_in_plate: i === 0,
        })),
        object_slot_settings: objects,
        mixed_filaments: [],
        project_mixes: mixes ? [MIX4] : [],
        physical_slots: mixes ? rows : null,
        mixes_follow_physical: true,
        variable_layer_height: false,
      }),
    ),
    http.post('*/api/v1/library/files/:id/slice-mixes', () =>
      HttpResponse.json({
        plates: [{ plate: 1, mixes: [], sublayer: false, variable_layer_height: false }],
        refusal: null,
        refusal_code: null,
        refusal_facts: {},
      }),
    ),
    http.post('*/api/v1/library/files/:id/slice', async ({ request }) => {
      slices.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ job_id: 1, status: 'pending', status_url: '/api/v1/slice-jobs/1' });
    }),
    http.get('*/api/v1/slicer/presets', () => HttpResponse.json(PRESETS)),
    http.get('*/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab A1 mini': 'A1 mini' })),
    http.get('*/api/v1/slicer/loaded-filaments', () =>
      HttpResponse.json({ farm_printers: [], printers: [], families: {} }),
    ),
    http.get('*/api/v1/slicer/health/:kind', () => HttpResponse.json({ healthy: false, error: 'offline', url: null })),
    http.get('*/api/v1/slicer/preset-values', () => HttpResponse.json({ resolved: true, values, reason: 'ok' })),
    http.get('*/api/v1/slicer-pipelines/', () => HttpResponse.json({ pipelines: [] })),
  );
  return { slices };
}

function open(filename = 'Part.3mf') {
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
  render(<SliceModal source={{ kind: 'libraryFile', id: 1, filename }} onClose={() => undefined} />, {
    wrapper: Providers,
  });
}

const row = (n: number) => screen.getByLabelText(new RegExp(`^Filament ${n} \\(PLA\\)`)) as HTMLSelectElement;
const addButton = () => screen.findByRole('button', { name: 'Add filament' }, { timeout: 5000 });
const sliceButton = () => screen.getByRole('button', { name: 'Slice' });

async function openPanelOption(user: ReturnType<typeof userEvent.setup>, key: string, label: RegExp) {
  const settings = screen.getByRole('button', { name: /^Process settings/ });
  if (settings.getAttribute('aria-expanded') !== 'true') await user.click(settings);
  const advanced = screen.queryByRole('button', { name: 'Advanced' });
  if (advanced) await user.click(advanced);
  const search = await screen.findByPlaceholderText('Search settings', undefined, { timeout: 5000 });
  await user.clear(search);
  await user.type(search, key);
  return (await screen.findByLabelText(label, undefined, { timeout: 5000 })) as HTMLSelectElement;
}

beforeEach(() => {
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('SliceModal – add a filament', () => {
  it('adds a row after the file’s own, keeps what the rows had, and the slice carries it', async () => {
    const { slices } = serve({});
    open();
    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    // A colour picked on a file row before the add stays after it.
    fireEvent.change(screen.getAllByLabelText('Filament colour')[0], { target: { value: '#123456' } });

    await userEvent.setup().click(await addButton());
    // The new row is open to pick and starts on row 1's profile.
    await waitFor(() => expect(row(3).disabled).toBe(false));
    expect(row(3).value).toBe(row(1).value);
    expect((screen.getAllByLabelText('Filament colour')[0] as HTMLInputElement).value).toBe('#123456');

    await waitFor(() => expect(sliceButton()).toBeEnabled(), { timeout: 5000 });
    await userEvent.setup().click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].filament_presets).toHaveLength(3);
    expect(slices[0].filament_colours).toEqual(['#123456', '#FFFFFF', expect.any(String)]);
    expect(slices[0].added_slots).toBe(1);
  }, 30000);

  it('removes only the last added row, and not while a process setting prints with it', async () => {
    serve({ values: { enable_support: '1', support_filament: '0' } });
    open();
    const user = userEvent.setup();
    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    await user.click(await addButton());
    await user.click(await addButton());
    await waitFor(() => expect(row(4).disabled).toBe(false));
    // One Remove: on the last added row.
    expect(screen.getAllByRole('button', { name: 'Remove filament' })).toHaveLength(1);
    // An added slot nothing prints with is cut from a project without mixes: said.
    expect(screen.getAllByText(/Not used yet/)).toHaveLength(2);

    const control = await openPanelOption(user, 'support_filament', /^Support\/raft base/);
    await user.selectOptions(control, '4');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Remove filament' })).toBeDisabled());
    expect(screen.getByRole('button', { name: 'Remove filament' })).toHaveAttribute(
      'data-hint',
      'Used by a process setting. Change that setting first.',
    );

    await user.selectOptions(control, '0');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Remove filament' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Remove filament' }));
    expect(screen.queryByLabelText(/^Filament 4 \(PLA\)/)).toBeNull();
    expect(row(3)).toBeInTheDocument();
  }, 30000);

  it('stops at 16 filaments with the file’s own', async () => {
    serve({ rows: 15 });
    open();
    const user = userEvent.setup();
    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    await user.click(await addButton());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Add filament' })).toBeDisabled());
    expect(screen.getByText('At most 16 filaments')).toBeInTheDocument();
  }, 30000);

  it('is not offered with the file’s own settings, and the added rows are not shown', async () => {
    serve({ embedded: true });
    open();
    const user = userEvent.setup();
    await user.click(await addButton());
    await waitFor(() => expect(row(3)).toBeInTheDocument());
    await user.click(await screen.findByLabelText(/^Use the file's built-in settings/, undefined, { timeout: 5000 }));
    // The slice as designed adds nothing: no button, no added row.
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Add filament' })).toBeNull());
    expect(screen.queryByLabelText(/^Filament 3 \(PLA\)/)).toBeNull();
  }, 30000);

  it('is offered for an STL', async () => {
    serve({ rows: 1 });
    open('Cube.stl');
    expect(await addButton()).toBeInTheDocument();
  }, 30000);
});

describe('SliceModal – an added filament in a project with mixes', () => {
  it('numbers the file’s slots through the map: the mix, an object’s setting, a typed mix value', async () => {
    // The file's object prints its sparse infill with mix 4 (of 2 and 3); support interface typed as mix 4.
    const { slices } = serve({
      rows: 3,
      mixes: true,
      objects: [{ own: { sparse_infill_filament: '4' }, parts: [] }],
      values: { enable_support: '1', support_interface_filament: '0' },
    });
    open();
    const user = userEvent.setup();
    await waitFor(() => expect(row(2).disabled).toBe(false), { timeout: 5000 });
    const control = await openPanelOption(user, 'support_interface_filament', /^Support\/raft interface/);
    await user.selectOptions(control, '4');

    await user.click(await addButton());
    await waitFor(() => expect(row(4).disabled).toBe(false));
    // The object's mix is still mix 4 of the file, printed from rows 2 and 3, and shown as 5.
    expect(row(2).disabled).toBe(false);
    expect(row(3).disabled).toBe(false);
    expect(within(await screen.findByTestId('slice-mix-block')).getByText('Mixed filament 5')).toBeInTheDocument();
    // The typed mix moved with it.
    expect(control.value).toBe('5');
    expect(Array.from(control.options).map((o) => o.value)).toEqual(expect.arrayContaining(['4', '5']));

    await waitFor(() => expect(sliceButton()).toBeEnabled(), { timeout: 5000 });
    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].added_slots).toBe(1);
    expect(slices[0].filament_presets).toHaveLength(4);
    expect((slices[0].process_overrides as Record<string, unknown>).support_interface_filament).toBe('5');
  }, 30000);
});
