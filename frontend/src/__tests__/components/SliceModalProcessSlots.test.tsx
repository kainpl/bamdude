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
import type { DesignOverride } from '../../types/plates';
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

function serve(values: Record<string, unknown>, design_overrides: DesignOverride[] = []) {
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
        ],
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

beforeEach(() => {
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('SliceModal – the slots the process settings print with', () => {
  it.each([
    ['supports on in the preset', { enable_support: '1', support_interface_filament: '2' }, true],
    ['supports off in the preset', { enable_support: '0', support_interface_filament: '2' }, false],
    ['an infill slot in the preset', { sparse_infill_filament_id: '2' }, true],
    ['no process slot', { enable_support: '1', support_filament: '0' }, false],
  ])('%s', async (_name, values, open_to_pick) => {
    serve(values);
    open();

    await waitFor(() => expect(slot2().disabled).toBe(!open_to_pick), { timeout: 5000 });
    expect(screen.queryByText(/not used by this plate/i) !== null).toBe(!open_to_pick);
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
