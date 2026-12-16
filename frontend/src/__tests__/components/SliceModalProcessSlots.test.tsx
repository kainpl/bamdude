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
