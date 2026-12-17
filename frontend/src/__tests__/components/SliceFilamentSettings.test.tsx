/**
 * The slice dialog's Filament tab (G01·Н §12, upstream #3878): each printed filament row opens the
 * slicing slicer's own Filament tab over the profile picked for it. A dual-nozzle profile shows the
 * variant the slice writes – one value where the plan fixes the side and flow, each possible
 * variant's otherwise, with advice to pick a side; Setting Overrides options have a third state,
 * «not overridden»; the filament's identity is shown, never changed; the printer's facts decide
 * what the tab hides; the designer's values are switched on by key. The slice carries what was
 * set, per row, and a value the slicer does not take marks its row and is not sent.
 */
import type { ReactNode } from 'react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router';
import { http, HttpResponse } from 'msw';

// For its side effect: it signs the test user in.
import '../utils';
import { server } from '../mocks/server';
import { SliceModal } from '../../components/SliceModal';
import SliceFilamentSettings from '../../components/slice-filament/SliceFilamentSettings';
import { filamentVariantView } from '../../components/slice-filament/variants';
import { AuthProvider } from '../../contexts/AuthContext';
import { SliceJobTrackerProvider } from '../../contexts/SliceJobTrackerContext';
import { ThemeProvider } from '../../contexts/ThemeContext';
import { ToastProvider } from '../../contexts/ToastContext';
import type { DesignOverride } from '../../types/plates';
import type { SettingValue } from '../../types/slicerSettings';
import { __resetSharedMemoryForTests } from '../../components/slicing-setup/memory';

const H2D_PLA = {
  filament_extruder_variant: ['Direct Drive Standard', 'Direct Drive High Flow', 'Direct Drive E3D High Flow'],
  filament_max_volumetric_speed: ['25', '40', '40'],
  filament_retraction_length: ['nil', 'nil', 'nil'],
  filament_z_hop: ['0.4', '0.4', '0.4'],
  nozzle_temperature: ['220', '220', '220'],
  filament_type: ['PLA'],
};
const H2D = {
  extruderTypes: ['Direct Drive', 'Direct Drive'],
  classes: [
    ['Standard', 'High Flow', 'E3D High Flow'],
    ['Standard', 'High Flow', 'TPU High Flow', 'E3D High Flow'],
  ],
};

interface TabProps {
  sides?: number[] | null;
  printerValues?: Record<string, string | string[]>;
  design?: DesignOverride[];
  designSelected?: Set<string>;
  onToggleDesign?: (key: string, on: boolean) => void;
  sideAdvice?: boolean;
  initial?: Record<string, SettingValue>;
  onValues?: (values: Record<string, SettingValue>) => void;
}

function Tab({ sides = [1], printerValues = {}, design = [], designSelected = new Set(), onToggleDesign = () => undefined, sideAdvice = true, initial = {}, onValues }: TabProps) {
  const [values, setValues] = useState<Record<string, SettingValue>>(initial);
  return (
    <SliceFilamentSettings
      slicer="bambu_studio"
      idPrefix="tab"
      view={filamentVariantView(H2D_PLA, H2D, sides, { 1: 'Standard', 2: 'High Flow' })}
      profileResolved
      printerValues={printerValues}
      values={values}
      onChange={(next) => {
        setValues(next);
        onValues?.(next);
      }}
      design={design}
      designSelected={designSelected}
      onToggleDesign={onToggleDesign}
      sideAdvice={sideAdvice}
    />
  );
}

const tabClient = () => new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
function showTab(props: TabProps = {}) {
  render(
    <QueryClientProvider client={tabClient()}>
      <Tab {...props} />
    </QueryClientProvider>,
  );
}

async function search(text: string, scope: HTMLElement = document.body) {
  const user = userEvent.setup();
  await user.click(await within(scope).findByRole('button', { name: 'Advanced' }, { timeout: 5000 }));
  const box = within(scope).getByPlaceholderText('Search settings');
  await user.clear(box);
  await user.type(box, text);
  return user;
}

describe('the Filament tab of one row', () => {
  it('shows the variant the plan fixes, and says where a value goes', async () => {
    showTab({ sides: [1] });
    await search('filament_max_volumetric_speed');
    expect((screen.getByLabelText('Max volumetric speed') as HTMLInputElement).value).toBe('25');
    expect(screen.getByText(/Values set here go into Direct Drive Standard/)).toBeInTheDocument();
    expect(screen.queryByText(/Pick a side/)).toBeNull();
  });

  it('shows each possible variant’s value where the side is not fixed, and advises a side', async () => {
    showTab({ sides: null });
    await search('filament_max_volumetric_speed');
    expect(screen.getByText('Direct Drive Standard: 25 · Direct Drive High Flow: 40')).toBeInTheDocument();
    expect(screen.getByText(/go into each of Direct Drive Standard, Direct Drive High Flow\. Pick a side/)).toBeInTheDocument();
  });

  it('reports a value set here as the slot’s one value', async () => {
    const onValues = vi.fn();
    showTab({ onValues });
    const user = await search('filament_max_volumetric_speed');
    const field = screen.getByLabelText('Max volumetric speed');
    await user.clear(field);
    await user.type(field, '22');
    expect(onValues).toHaveBeenLastCalledWith({ filament_max_volumetric_speed: '22' });
  });

  it('gives a Setting Overrides option a third state, «not overridden»', async () => {
    const onValues = vi.fn();
    showTab({ onValues });
    const user = await search('filament_retraction_length');
    // The profile leaves it to the printer: no value, the printer's holds.
    const override = screen.getByRole('checkbox', { name: 'Override Length' });
    expect(override).not.toBeChecked();
    expect(screen.getByText('Printer’s value')).toBeInTheDocument();
    await user.click(override);
    expect(onValues).toHaveBeenLastCalledWith({ filament_retraction_length: 0.8 });
    // A value the profile sets is left to the printer again by unticking it.
    await search('filament_z_hop');
    await user.click(screen.getByRole('checkbox', { name: 'Override Z hop when retract' }));
    expect(onValues).toHaveBeenLastCalledWith({ filament_retraction_length: 0.8, filament_z_hop: 'nil' });
  });

  it('shows the filament’s identity and never changes it', async () => {
    showTab();
    await search('filament_type');
    expect(screen.getByLabelText('Type')).toBeDisabled();
  });

  it('hides what the printer does not have, by its facts', async () => {
    showTab({ printerValues: { support_air_filtration: '0' } });
    await search('activate_air_filtration');
    expect(screen.queryByLabelText('Activate air filtration')).toBeNull();
  });

  it('shows what the printer has, by its facts', async () => {
    showTab({ printerValues: { support_air_filtration: '1' } });
    await search('activate_air_filtration');
    expect(screen.getByLabelText('Activate air filtration')).toBeInTheDocument();
  });

  it('switches the designer’s value on and off by key', async () => {
    const onToggleDesign = vi.fn();
    showTab({
      design: [{ key: 'nozzle_temperature', value: '230', printer_coupled: false }],
      designSelected: new Set(['nozzle_temperature']),
      onToggleDesign,
    });
    const user = await search('nozzle_temperature');
    // The row's label carries the «from file» mark beside its name.
    expect((screen.getByLabelText(/^Other layers/) as HTMLInputElement).value).toBe('230');
    await user.click(screen.getByRole('checkbox', { name: "Use the source file's value for Other layers" }));
    expect(onToggleDesign).toHaveBeenCalledWith('nozzle_temperature', false);
  });
});

// --- In the slice dialog ----------------------------------------------------------------------

const A1M = 'Bambu Lab A1 mini 0.4 nozzle';
const none = { printer: [], process: [], filament: [] };
const PRESETS = {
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
};
const A1M_PLA = {
  filament_extruder_variant: ['Direct Drive Standard'],
  nozzle_temperature: ['220'],
  filament_type: ['PLA'],
};

function serve() {
  const slices: Array<Record<string, unknown>> = [];
  server.use(
    http.get('*/api/v1/library/files/:id/plates', () =>
      HttpResponse.json({
        plates: [{ index: 1, name: 'Plate 1' }],
        design_overrides: [],
        design_filament_overrides: {
          '1': [{ key: 'filament_flow_ratio', value: '0.95', by_variant: {}, printer_coupled: false }],
        },
      }),
    ),
    http.get('*/api/v1/library/files/:id/filament-requirements', () =>
      HttpResponse.json({
        file_id: 1,
        filename: 'Two.3mf',
        filaments: [
          { slot_id: 1, type: 'PLA', color: '#FFFFFF', used_grams: 80, used_meters: 27, used_in_plate: true },
          { slot_id: 2, type: 'PLA', color: '#00FFFF', used_grams: 0, used_meters: 0, used_in_plate: false },
        ],
        object_slot_settings: [],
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
    http.get('*/api/v1/slicer/preset-values', ({ request }) => {
      const slot = new URL(request.url).searchParams.get('slot');
      const values = slot === 'filament' ? A1M_PLA : {};
      return HttpResponse.json({ resolved: true, values, reason: 'ok' });
    }),
    http.get('*/api/v1/slicer-pipelines/', () => HttpResponse.json({ pipelines: [] })),
  );
  return { slices };
}

function openDialog() {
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
  render(<SliceModal source={{ kind: 'libraryFile', id: 1, filename: 'Two.3mf' }} onClose={() => undefined} />, {
    wrapper: Providers,
  });
}

const row = (n: number) => screen.getByLabelText(new RegExp(`^Filament ${n} \\(PLA\\)`)) as HTMLSelectElement;
const tabButton = (n: number) => screen.queryByRole('button', { name: new RegExp(`^Filament settings – Filament ${n} \\(PLA\\)`) });

beforeEach(() => {
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('the Filament tab in the slice dialog', () => {
  it('opens from each printed row; a row the plate does not print has none', async () => {
    serve();
    openDialog();
    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    expect(tabButton(1)).not.toBeNull();
    expect(tabButton(2)).toBeNull();
  });

  it('carries what was set at its row, and counts it on the button', async () => {
    const { slices } = serve();
    openDialog();
    const user = userEvent.setup();
    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    // The designer's value is on by default: one change before anything is typed.
    await waitFor(() => expect(tabButton(1)).toHaveTextContent('1 changed'), { timeout: 5000 });
    await user.click(tabButton(1)!);
    const tab = await screen.findByTestId('slice-filament-tab', undefined, { timeout: 5000 });
    await search('nozzle_temperature', tab);
    const field = within(tab).getByLabelText('Other layers');
    await user.clear(field);
    await user.type(field, '230');
    await waitFor(() => expect(tabButton(1)).toHaveTextContent('2 changed'));

    await user.click(screen.getByRole('button', { name: 'Slice' }));
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].filament_overrides).toEqual([{ nozzle_temperature: '230' }, null]);
    expect(slices[0].filament_design_overrides).toEqual([['filament_flow_ratio'], null]);
  }, 30000);

  it('marks a row whose value the slicer does not take, and sends that value never', async () => {
    const { slices } = serve();
    openDialog();
    const user = userEvent.setup();
    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    await user.click(tabButton(1)!);
    const tab = await screen.findByTestId('slice-filament-tab', undefined, { timeout: 5000 });
    await search('nozzle_temperature', tab);
    const field = within(tab).getByLabelText('Other layers');
    await user.clear(field);
    await user.type(field, '90');
    expect(await screen.findByTestId('filament-settings-invalid')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Slice' }));
    await waitFor(() => expect(slices).toHaveLength(1));
    expect(slices[0].filament_overrides).toBeUndefined();
  }, 30000);
});
