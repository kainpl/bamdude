/**
 * How much of a project one slice makes. «One file per plate» under «Slice all plates» (upstream #2818):
 * offered only for a project of several plates sliced whole, and sent only with it. «Copies of the plate»
 * (upstream #3865): for a 3MF's one plate, arranged by the slicer.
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
import { __resetSharedMemoryForTests } from '../../components/slicing-setup/memory';

const A1M = 'Bambu Lab A1 mini 0.4 nozzle';
const none = { printer: [], process: [], filament: [] };

function serve(plates: number) {
  const slices: Array<Record<string, unknown>> = [];
  server.use(
    http.get('*/api/v1/library/files/:id/plates', () =>
      HttpResponse.json({
        is_multi_plate: plates > 1,
        plates: Array.from({ length: plates }, (_, i) => ({ index: i + 1, name: `Plate ${i + 1}`, objects: [], filaments: [] })),
        design_overrides: [],
      }),
    ),
    http.get('*/api/v1/library/files/:id/filament-requirements', () =>
      HttpResponse.json({
        filaments: [{ slot_id: 1, type: 'PLA', color: '#FFFFFF', used_grams: 8, used_meters: 2, used_in_plate: true }],
        object_slot_settings: [],
        mixed_filaments: [],
        project_mixes: [],
      }),
    ),
    http.post('*/api/v1/library/files/:id/slice', async ({ request }) => {
      slices.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ job_id: 1, status: 'pending', status_url: '/api/v1/slice-jobs/1' });
    }),
    http.get('*/api/v1/slicer/presets', () =>
      HttpResponse.json({
        local: none,
        orca_cloud: none,
        cloud: none,
        standard: {
          printer: [{ id: A1M, name: A1M, source: 'standard' }],
          process: [{ id: 'p', name: '0.20mm Standard @BBL A1M', source: 'standard' }],
          filament: [{ id: 'PLA', name: 'Bambu PLA Basic @BBL A1M', source: 'standard', filament_type: 'PLA' }],
        },
        cloud_status: 'ok',
        orca_cloud_status: 'ok',
      }),
    ),
    http.get('*/api/v1/slicer/printer-models', () => HttpResponse.json({ 'Bambu Lab A1 mini': 'A1 mini' })),
    http.get('*/api/v1/slicer/loaded-filaments', () =>
      HttpResponse.json({ farm_printers: [], printers: [], families: {} }),
    ),
    http.get('*/api/v1/slicer/health/:kind', () => HttpResponse.json({ healthy: false, error: 'offline', url: null })),
    http.get('*/api/v1/slicer/preset-values', () => HttpResponse.json({ resolved: true, values: {}, reason: 'ok' })),
    http.get('*/api/v1/slicer-pipelines/', () => HttpResponse.json({ pipelines: [] })),
  );
  return slices;
}

function open(filename = 'Multi.3mf') {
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

const ready = (name: RegExp) =>
  waitFor(() => expect(screen.getByRole('button', { name })).toBeEnabled(), { timeout: 5000 });
const allPlates = () => screen.findByLabelText('Slice all plates', undefined, { timeout: 5000 });
const perPlate = () => screen.queryByRole('checkbox', { name: /^One file per plate/ });

beforeEach(() => {
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('SliceModal – one file per plate', () => {
  it('is offered with all plates, sent when ticked, and said on the button', async () => {
    const slices = serve(3);
    const user = userEvent.setup();
    open();
    await allPlates();
    expect(perPlate()).toBeNull();

    await user.click(await allPlates());
    await user.click(perPlate()!);
    await ready(/^Slice into separate files$/);
    await user.click(screen.getByRole('button', { name: 'Slice into separate files' }));

    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0]).toMatchObject({ plate: 0, one_file_per_plate: true });
  });

  it('sends nothing of it unticked, or for the one plate picked after all', async () => {
    const slices = serve(3);
    const user = userEvent.setup();
    open();
    await user.click(await allPlates());
    await user.click(perPlate()!);
    await user.click(await allPlates()); // back to one plate
    expect(perPlate()).toBeNull();
    await ready(/^Slice$/);
    await user.click(screen.getByRole('button', { name: 'Slice' }));

    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].plate).toBe(1);
    expect(slices[0]).not.toHaveProperty('one_file_per_plate');
  });

  it('is not offered for a project of one plate', async () => {
    serve(1);
    open();
    await ready(/^Slice$/);
    expect(screen.queryByLabelText('Slice all plates')).toBeNull();
    expect(perPlate()).toBeNull();
  });
});

describe('SliceModal – copies of the plate', () => {
  const copies = () => screen.findByLabelText(/^Copies of the plate/, undefined, { timeout: 5000 });
  const arrange = () => screen.getByRole('checkbox', { name: /^Auto-arrange on the bed/ });
  const slice = async (user: ReturnType<typeof userEvent.setup>) => {
    await ready(/^Slice$/);
    await user.click(screen.getByRole('button', { name: 'Slice' }));
  };

  it('sends the number, and shows the arrange the copies need as on', async () => {
    const slices = serve(1);
    const user = userEvent.setup();
    open();
    await user.clear(await copies());
    await user.type(await copies(), '4');

    expect(arrange()).toBeChecked();
    expect(arrange()).toBeDisabled();
    await slice(user);

    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].copies).toBe(4);
  });

  it('sends nothing for one copy, and leaves the arrange to the person', async () => {
    const slices = serve(1);
    const user = userEvent.setup();
    open();
    await copies();
    expect(arrange()).not.toBeChecked();
    expect(arrange()).toBeEnabled();
    await slice(user);

    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0]).not.toHaveProperty('copies');
  });

  it('is off for all plates, and its number stays for one', async () => {
    const slices = serve(2);
    const user = userEvent.setup();
    open();
    await user.clear(await copies());
    await user.type(await copies(), '3');
    await user.click(await allPlates());
    expect(await copies()).toBeDisabled();
    expect(arrange()).not.toBeChecked();
    await slice(user);

    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0]).toMatchObject({ plate: 0 });
    expect(slices[0]).not.toHaveProperty('copies');
  });

  it('is not offered for an STL, which has no plate', async () => {
    serve(1);
    open('Part.stl');
    await screen.findByRole('checkbox', { name: /^Auto-arrange on the bed/ });
    expect(screen.queryByLabelText(/^Copies of the plate/)).toBeNull();
  });
});
