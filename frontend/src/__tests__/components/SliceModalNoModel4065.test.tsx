/**
 * An archive whose only file is a print file without a 3D model cannot be sliced (upstream #4065):
 * the dialog says so and what to do, and Slice stays off – by the server's own answer
 * (`sliceable`), the same one its slice door refuses by. Nothing is said while that is unknown.
 */
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router';
import { http, HttpResponse } from 'msw';

// For its side effect: it signs the test user in.
import '../utils';
import { server } from '../mocks/server';
import { SliceModal, type SliceSource } from '../../components/SliceModal';
import { AuthProvider } from '../../contexts/AuthContext';
import { SliceJobTrackerProvider } from '../../contexts/SliceJobTrackerContext';
import { ThemeProvider } from '../../contexts/ThemeContext';
import { ToastProvider } from '../../contexts/ToastContext';
import { __resetSharedMemoryForTests } from '../../components/slicing-setup/memory';

const A1M = 'Bambu Lab A1 mini 0.4 nozzle';
const none = { printer: [], process: [], filament: [] };

function serve(sliceable: boolean | null) {
  const asked = { capabilities: 0, previews: 0 };
  const one = (kind: string) => [
    http.get(`*/api/v1/${kind}/:id/plates`, () =>
      HttpResponse.json({ plates: [{ index: 1, name: 'Plate 1' }], design_overrides: [] }),
    ),
    http.get(`*/api/v1/${kind}/:id/filament-requirements`, () =>
      HttpResponse.json({
        filaments: [{ slot_id: 1, type: 'PLA', color: '#FFFFFF', used_grams: 8, used_meters: 2, used_in_plate: true }],
        object_slot_settings: [],
        mixed_filaments: [],
        project_mixes: [],
      }),
    ),
    http.post(`*/api/v1/${kind}/:id/slice-plan`, () => {
      asked.previews += 1;
      return HttpResponse.json({ refusal: null });
    }),
  ];
  server.use(
    ...one('archives'),
    ...one('library/files'),
    http.get('*/api/v1/archives/:id/capabilities', () => {
      asked.capabilities += 1;
      return sliceable === null
        ? HttpResponse.json({ detail: 'File not found' }, { status: 404 })
        : HttpResponse.json({ has_model: false, has_gcode: true, has_source: false, sliceable });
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
  return asked;
}

function open(source: SliceSource) {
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

const ARCHIVE: SliceSource = { kind: 'archive', id: 12, filename: 'Cube.gcode.3mf' };
const slice = () => screen.getByRole('button', { name: 'Slice' });
const notice = () => screen.queryByText(/no 3D model/);
const filled = () =>
  waitFor(() => expect((screen.getByLabelText(/^Filament profile/) as HTMLSelectElement).value).not.toBe(''), {
    timeout: 5000,
  });

beforeEach(() => {
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('SliceModal – a print file without a model', () => {
  it('says why the archive cannot be sliced and keeps Slice off', async () => {
    serve(false);
    open(ARCHIVE);
    await screen.findByText(/no 3D model/, undefined, { timeout: 5000 });
    await filled();
    expect(slice()).toBeDisabled();
  });

  it('slices an archive that has a model', async () => {
    serve(true);
    open(ARCHIVE);
    await filled();
    await waitFor(() => expect(slice()).toBeEnabled(), { timeout: 5000 });
    expect(notice()).toBeNull();
  });

  it('leaves the answer to the server when the archive’s file could not be read', async () => {
    const asked = serve(null);
    open(ARCHIVE);
    await filled();
    await waitFor(() => expect(slice()).toBeEnabled(), { timeout: 5000 });
    expect(asked.capabilities).toBeGreaterThan(0);
    expect(notice()).toBeNull();
  });

  it('asks nothing for a library file', async () => {
    const asked = serve(false);
    open({ kind: 'libraryFile', id: 3, filename: 'Cube.3mf' });
    await filled();
    await waitFor(() => expect(slice()).toBeEnabled(), { timeout: 5000 });
    expect(asked.capabilities).toBe(0);
  });
});
