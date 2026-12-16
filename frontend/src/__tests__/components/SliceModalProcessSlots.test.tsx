/**
 * A slot the slice's process settings print with is open to pick (upstream
 * #3736). The plate's geometry may not use it, but a support, interface or
 * region filament in the preset, in a ticked design key or typed in the dialog
 * does, and the slice job keeps that slot's profile – so the dialog must let
 * the user choose it rather than grey it out as «not used by this plate».
 */
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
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
import type { DesignOverride, ObjectSlotSettings } from '../../types/plates';
import { __resetSharedMemoryForTests } from '../../components/slicing-setup/memory';

const A1M = 'Bambu Lab A1 mini 0.4 nozzle';
const none = { printer: [], process: [], filament: [] };
const PRESETS = {
  local: none,
  orca_cloud: none,
  cloud: none,
  standard: {
    printer: [{ id: A1M, name: A1M, source: 'standard' }],
    process: [{ id: 'p', name: '0.20mm Standard @BBL A1M', source: 'standard' }],
    filament: [
      { id: 'PLA', name: 'Bambu PLA Basic @BBL A1M', source: 'standard', filament_type: 'PLA' },
      { id: 'PETG', name: 'Bambu PETG HF @BBL A1M', source: 'standard', filament_type: 'PETG' },
    ],
  },
  cloud_status: 'ok',
  orca_cloud_status: 'ok',
};

// A third slot the plate does not use, opened by the values of the cases that expect slot 2 shut:
// once it opens, the preset values are applied, so slot 2 staying shut is the rule, not the wait.
const WITNESS = { slot_id: 3, type: 'PLA', color: '#000000', used_grams: 0, used_meters: 0, used_in_plate: false };

function serve(
  values: Record<string, unknown>,
  design_overrides: DesignOverride[] = [],
  witness = false,
  object_slot_settings: ObjectSlotSettings[] = [],
  support_carry: Record<string, unknown> | null = null,
) {
  server.use(
    http.get('*/api/v1/library/files/:id/plates', () =>
      HttpResponse.json({ plates: [{ index: 1, name: 'Plate 1' }], design_overrides }),
    ),
    http.get('*/api/v1/library/files/:id/filament-requirements', () =>
      HttpResponse.json({
        file_id: 1,
        filename: 'Helmet.3mf',
        filaments: [
          { slot_id: 1, type: 'PLA', color: '#FFFFFF', used_grams: 80, used_meters: 27, used_in_plate: true },
          { slot_id: 2, type: 'PETG', color: '#808080', used_grams: 0, used_meters: 0, used_in_plate: false },
          ...(witness ? [WITNESS] : []),
        ],
        object_slot_settings,
        ...(support_carry
          ? { project_slot_settings: { designer: {}, support_carry, as_designed: { bambu_studio: {}, orcaslicer: {} } } }
          : {}),
      }),
    ),
    http.get('*/api/v1/slicer/presets', () => HttpResponse.json(PRESETS)),
    http.get('*/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab A1 mini': 'A1 mini' })),
    http.get('*/api/v1/slicer/loaded-filaments', () =>
      HttpResponse.json({ farm_printers: [], printers: [], families: {} }),
    ),
    http.get('*/api/v1/slicer/health/:kind', () => HttpResponse.json({ healthy: false, error: 'offline', url: null })),
    http.get('*/api/v1/slicer/preset-values', () => HttpResponse.json({ resolved: true, values, reason: 'ok' })),
    http.get('*/api/v1/slicer-pipelines/', () => HttpResponse.json({ pipelines: [] })),
  );
}

function open() {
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
  render(<SliceModal source={{ kind: 'libraryFile', id: 1, filename: 'Helmet.3mf' }} onClose={() => undefined} />, {
    wrapper: Providers,
  });
}

const slot2 = () => screen.getByLabelText(/^Filament 2 \(PETG\)/) as HTMLSelectElement;
const slot3 = () => screen.getByLabelText(/^Filament 3 \(PLA\)/) as HTMLSelectElement;

beforeEach(() => {
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('SliceModal – the slots the process settings print with', () => {
  it.each<[string, Record<string, unknown>]>([
    ['supports on in the preset', { enable_support: '1', support_interface_filament: '2' }],
    ['an infill slot in the preset', { sparse_infill_filament_id: '2' }],
    ["Bambu Studio's own infill slot in the preset", { sparse_infill_filament: '2' }],
    ['a raft in the preset, supports off', { enable_support: '0', raft_layers: '2', support_filament: '2' }],
    [
      'support enforced for the first layers, supports off',
      { enable_support: '0', enforce_support_layers: '3', support_interface_filament: '2' },
    ],
  ])('%s opens the slot', async (_name, values) => {
    serve(values);
    open();

    await waitFor(() => expect(slot2().disabled).toBe(false), { timeout: 5000 });
    expect(screen.queryByText(/not used by this plate/i)).toBeNull();
  });

  it.each<[string, Record<string, unknown>]>([
    ['supports off in the preset', { enable_support: '0', support_interface_filament: '2' }],
    ['no process slot', { enable_support: '1', support_filament: '0' }],
  ])('%s keeps the slot shut', async (_name, values) => {
    serve({ ...values, sparse_infill_filament_id: '3' }, [], true);
    open();

    await waitFor(() => expect(slot3().disabled).toBe(false), { timeout: 5000 });
    expect(slot2().disabled).toBe(true);
    expect(screen.queryByText(/not used by this plate/i)).not.toBeNull();
  });

  it("an object that switches its own supports on opens the preset's support slot", async () => {
    serve({ enable_support: '0', support_filament: '2' }, [], false, [{ own: { enable_support: '1' }, parts: [] }]);
    open();

    await waitFor(() => expect(slot2().disabled).toBe(false), { timeout: 5000 });
  });

  it('a ticked design key counts as the preset does', async () => {
    serve({ enable_support: '0' }, [
      { key: 'enable_support', value: '1', printer_coupled: false },
      { key: 'support_filament', value: '2', printer_coupled: false },
    ]);
    open();

    await waitFor(() => expect(slot2().disabled).toBe(false), { timeout: 5000 });
  });
});

describe('SliceModal – values the slicer refuses in combination', () => {
  it('opens no slot for a ticked file value a refused combination holds back', async () => {
    // The file turns on the spiral vase and supports; the spiral vase refuses
    // supports, so both stay out of the slice and the support slot stays shut.
    serve(
      {
        enable_support: '0',
        support_interface_filament: '2',
        wall_loops: '1',
        sparse_infill_density: '0%',
        top_shell_layers: '0',
        sparse_infill_filament_id: '3',
      },
      [
        { key: 'spiral_mode', value: '1', printer_coupled: false },
        { key: 'enable_support', value: '1', printer_coupled: false },
      ],
      true,
    );
    open();

    await waitFor(() => expect(slot3().disabled).toBe(false), { timeout: 5000 });
    expect(slot2().disabled).toBe(true);
  });

  it("carries none of the file's support settings a refused combination holds back", async () => {
    // The file has supports on with its interface in slot 2, and the spiral
    // vase: the server carries the support settings over the preset, less the
    // offered ones the request does not name – the held ones.
    serve(
      { enable_support: '0', wall_loops: '1', sparse_infill_density: '0%', top_shell_layers: '0', sparse_infill_filament_id: '3' },
      [
        { key: 'spiral_mode', value: '1', printer_coupled: false },
        { key: 'enable_support', value: '1', printer_coupled: false },
      ],
      true,
      [],
      { enable_support: '1', support_interface_filament: '2' },
    );
    open();

    await waitFor(() => expect(slot3().disabled).toBe(false), { timeout: 5000 });
    expect(slot2().disabled).toBe(true);
  });

  it('carries the support settings the file does not offer among its own', async () => {
    serve(
      { enable_support: '0', sparse_infill_filament_id: '3' },
      [{ key: 'enable_support', value: '1', printer_coupled: false }],
      true,
      [],
      { enable_support: '1', support_interface_filament: '2' },
    );
    open();

    await waitFor(() => expect(slot2().disabled).toBe(false), { timeout: 5000 });
  });

  it("opens no slot for a panel value held back while the preset's values are not known", async () => {
    // The sidecar cannot read the preset: the slots start from the file's own settings, supports off with
    // the interface in slot 2. Supports and the spiral vase turned on here refuse each other whatever the
    // preset holds, so both are held back and the slice runs without supports.
    serve({});
    server.use(
      http.get('*/api/v1/slicer/preset-values', ({ request }) =>
        new URL(request.url).searchParams.get('slot') === 'printer'
          ? HttpResponse.json({ resolved: true, values: { nozzle_diameter: ['0.4'] }, reason: 'ok' })
          : HttpResponse.json({ resolved: false, values: {}, reason: 'sidecar_outdated' }),
      ),
      http.get('*/api/v1/library/files/:id/filament-requirements', () =>
        HttpResponse.json({
          file_id: 1,
          filename: 'Helmet.3mf',
          filaments: [
            { slot_id: 1, type: 'PLA', color: '#FFFFFF', used_grams: 80, used_meters: 27, used_in_plate: true },
            { slot_id: 2, type: 'PETG', color: '#808080', used_grams: 0, used_meters: 0, used_in_plate: false },
            WITNESS,
          ],
          object_slot_settings: [],
          project_slot_settings: {
            designer: { enable_support: '0', support_interface_filament: '2', sparse_infill_filament_id: '3' },
            support_carry: {},
            as_designed: { bambu_studio: {}, orcaslicer: {} },
          },
        }),
      ),
    );
    open();
    const user = userEvent.setup();

    await waitFor(() => expect(slot3().disabled).toBe(false), { timeout: 5000 });
    expect(slot2().disabled).toBe(true);
    // Open in a narrow window; always open in a wide one.
    const settings = screen.getByRole('button', { name: /^Process settings/ });
    if (settings.getAttribute('aria-expanded') !== 'true') await user.click(settings);
    await user.click(await screen.findByRole('button', { name: 'Advanced' }, { timeout: 5000 }));
    const search = screen.getByPlaceholderText('Search settings');
    for (const [label, words] of [
      ['Enable support', 'enable support'],
      ['Spiral vase', 'spiral vase'],
    ]) {
      await user.clear(search);
      await user.type(search, words);
      await user.click(await screen.findByLabelText(new RegExp(`^${label}`), undefined, { timeout: 5000 }));
    }

    expect(await screen.findByText(/Not sent: Spiral vase, Enable support\./, undefined, { timeout: 5000 })).toBeInTheDocument();
    expect(slot2().disabled).toBe(true);
  }, 30000);

  it("asks the printer preset's values, whose nozzles the line widths are held to", async () => {
    const asked: string[] = [];
    serve({ sparse_infill_filament_id: '3' }, [], true);
    server.use(
      http.get('*/api/v1/slicer/preset-values', ({ request }) => {
        asked.push(new URL(request.url).search);
        return HttpResponse.json({ resolved: true, values: { sparse_infill_filament_id: '3', nozzle_diameter: ['0.4'] }, reason: 'ok' });
      }),
    );
    open();

    await waitFor(() => expect(asked.some((q) => q.includes('slot=printer'))).toBe(true), { timeout: 5000 });
    const printer = asked.find((q) => q.includes('slot=printer'))!;
    expect(new URLSearchParams(printer).get('id')).toBe(A1M);
  });
});

describe('SliceModal – what the slice request carries of the file’s settings', () => {
  it('sends a ticked file value the slicer takes, and leaves out one a refused combination holds back', async () => {
    const posted: Array<Record<string, unknown>> = [];
    serve(
      { enable_support: '0', wall_loops: '1', sparse_infill_density: '0%', top_shell_layers: '0', sparse_infill_filament_id: '3' },
      [
        { key: 'spiral_mode', value: '1', printer_coupled: false },
        { key: 'enable_support', value: '1', printer_coupled: false },
        { key: 'outer_wall_speed', value: '120', printer_coupled: false },
      ],
      true,
    );
    server.use(
      http.post('*/api/v1/library/files/:id/slice', async ({ request }) => {
        posted.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({ job_id: 1, status: 'pending', status_url: '/api/v1/slice-jobs/1' });
      }),
    );
    open();
    const user = userEvent.setup();

    await waitFor(() => expect(slot3().disabled).toBe(false), { timeout: 5000 });
    const slice = screen.getByRole('button', { name: 'Slice' });
    await waitFor(() => expect(slice).toBeEnabled(), { timeout: 5000 });
    await user.click(slice);

    await waitFor(() => expect(posted).toHaveLength(1), { timeout: 5000 });
    expect(posted[0].design_overrides).toEqual(['outer_wall_speed']);
  });

  it("holds a file's line width to the printer preset's own nozzle, not to the first it lists", async () => {
    const posted: Array<Record<string, unknown>> = [];
    // 1.2 mm is within 2.5 times the 0.6 nozzle listed first, beyond 2.5 times the preset's own 0.4.
    serve(
      { sparse_infill_filament_id: '3', nozzle_diameter: ['0.6', '0.4'], printer_variant: '0.4' },
      [
        { key: 'line_width', value: '1.2', printer_coupled: false },
        { key: 'outer_wall_speed', value: '120', printer_coupled: false },
      ],
      true,
    );
    server.use(
      http.post('*/api/v1/library/files/:id/slice', async ({ request }) => {
        posted.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({ job_id: 1, status: 'pending', status_url: '/api/v1/slice-jobs/1' });
      }),
    );
    open();
    const user = userEvent.setup();

    await waitFor(() => expect(slot3().disabled).toBe(false), { timeout: 5000 });
    await user.click(screen.getByRole('button', { name: /The designer's print settings/ }));
    // Once the printer preset's nozzles are read, the list says the value is held back.
    expect(
      await screen.findByText(/The file's value 1\.2 is not sent/, undefined, { timeout: 5000 }),
    ).toBeInTheDocument();
    const slice = screen.getByRole('button', { name: 'Slice' });
    await waitFor(() => expect(slice).toBeEnabled(), { timeout: 5000 });
    await user.click(slice);

    await waitFor(() => expect(posted).toHaveLength(1), { timeout: 5000 });
    expect(posted[0].design_overrides).toEqual(['outer_wall_speed']);
  });
});
