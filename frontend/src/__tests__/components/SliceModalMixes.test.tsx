/**
 * The Slice dialog of a project with mixed filaments (G01·Н §9–§11): the mixes the slice prints –
 * by the plate's geometry or by a process setting – stand in a block under the filament rows; their
 * swatch, the broken-mix check and the sublayer indicator come from the mix preview only; a broken
 * mix the plate prints holds Slice back; a mix is tuned for this slice; and a refusal of the slice
 * door is said from its code and facts with the number the dialog shows.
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
import type { MixedFilament } from '../../types/plates';
import type { SliceMixPreview } from '../../api/client';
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

type Mix = SliceMixPreview['plates'][number]['mixes'][number];
const previewMix = (over: Partial<Mix> = {}): Mix => ({
  slot: 4,
  components: [2, 3],
  colour: '#7F7FFF',
  ratios: [0.5, 0.5],
  gradient: null,
  curve: '',
  per_part: false,
  broken: null,
  ...over,
});

interface Serve {
  values?: Record<string, unknown>;
  /** The plate's geometry prints mix 4. */
  geometryMix?: boolean;
  /** Mix 4 is the file's support filament: the plate's as designed, not its geometry's. */
  supportMix?: boolean;
  /** A second plate whose object prints mix 4 by its own support setting (its plate list says so). */
  otherPlateMix?: boolean;
  preview?: (body: Record<string, unknown>) => SliceMixPreview;
}

function serve({ values = {}, geometryMix = false, supportMix = false, otherPlateMix = false, preview }: Serve) {
  const previews: Array<Record<string, unknown>> = [];
  const slices: Array<Record<string, unknown>> = [];
  server.use(
    http.get('*/api/v1/library/files/:id/plates', () =>
      HttpResponse.json({
        plates: otherPlateMix
          ? [
              { index: 1, name: 'Plate 1', objects: [], filaments: [], mixed_filaments: [] },
              { index: 2, name: 'Plate 2', objects: [], filaments: [], mixed_filaments: [MIX4] },
            ]
          : [{ index: 1, name: 'Plate 1' }],
        is_multi_plate: otherPlateMix,
        design_overrides: [],
      }),
    ),
    http.get('*/api/v1/library/files/:id/filament-requirements', () =>
      HttpResponse.json({
        file_id: 1,
        filename: 'Mix.3mf',
        filaments: [
          { slot_id: 1, type: 'PLA', color: '#FFFFFF', used_grams: 80, used_meters: 27, used_in_plate: true },
          { slot_id: 2, type: 'PLA', color: '#00FFFF', used_grams: 0, used_meters: 0, used_in_plate: geometryMix },
          { slot_id: 3, type: 'PLA', color: '#FF00FF', used_grams: 0, used_meters: 0, used_in_plate: geometryMix },
        ],
        object_slot_settings: [],
        mixed_filaments: geometryMix || supportMix ? [MIX4] : [],
        project_mixes: [MIX4],
        model_mixes: geometryMix ? [4] : [],
        physical_slots: 3,
        mixes_follow_physical: true,
        variable_layer_height: false,
      }),
    ),
    http.post('*/api/v1/library/files/:id/slice-mixes', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      previews.push(body);
      return HttpResponse.json(
        preview?.(body) ?? {
          plates: [{ plate: 1, mixes: geometryMix ? [previewMix()] : [], sublayer: false, variable_layer_height: false }],
          refusal: null,
          refusal_code: null,
          refusal_facts: {},
        },
      );
    }),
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
  return { previews, slices };
}

const plain = (mixes: Mix[], sublayer: boolean | null = false, variable = false): SliceMixPreview => ({
  plates: [{ plate: 1, mixes, sublayer, variable_layer_height: variable }],
  refusal: null,
  refusal_code: null,
  refusal_facts: {},
});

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
  render(<SliceModal source={{ kind: 'libraryFile', id: 1, filename: 'Mix.3mf' }} onClose={() => undefined} />, {
    wrapper: Providers,
  });
}

const row = (n: number) => screen.getByLabelText(new RegExp(`^Filament ${n} \\(PLA\\)`)) as HTMLSelectElement;
const block = () => screen.findByTestId('slice-mix-block', undefined, { timeout: 5000 });
const sliceButton = () => screen.getByRole('button', { name: 'Slice' });

beforeEach(() => {
  localStorage.clear();
  __resetSharedMemoryForTests();
  localStorage.setItem('bamdude:presets:source-filter', 'all');
});
afterEach(() => localStorage.clear());

describe('SliceModal – the mixes the slice prints', () => {
  it('a mix only in a typed support interface opens its components and joins the block', async () => {
    serve({ values: { enable_support: '1', support_interface_filament: '0' } });
    open();
    const user = userEvent.setup();

    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    expect(row(2).disabled).toBe(true);
    expect(screen.queryByTestId('slice-mix-block')).toBeNull();

    const settings = screen.getByRole('button', { name: /^Process settings/ });
    if (settings.getAttribute('aria-expanded') !== 'true') await user.click(settings);
    await user.click(await screen.findByRole('button', { name: 'Advanced' }, { timeout: 5000 }));
    const search = screen.getByPlaceholderText('Search settings');
    await user.type(search, 'support_interface_filament');
    const control = (await screen.findByLabelText(/^Support\/raft interface/, undefined, { timeout: 5000 })) as HTMLSelectElement;
    // Bambu Studio offers a mix for the support interface.
    expect(Array.from(control.options).map((o) => o.value)).toContain('4');
    await user.selectOptions(control, '4');

    await waitFor(() => expect(row(2).disabled).toBe(false), { timeout: 5000 });
    expect(row(3).disabled).toBe(false);
    expect(within(await block()).getByText('Mixed filament 4')).toBeInTheDocument();
  }, 30000);

  it("leaves out a file's support mix the dialog's settings do not print", async () => {
    serve({ supportMix: true });
    open();

    await waitFor(() => expect(row(1).disabled).toBe(false), { timeout: 5000 });
    expect(row(2).disabled).toBe(true);
    expect(row(3).disabled).toBe(true);
    expect(screen.queryByTestId('slice-mix-block')).toBeNull();
  });

  it("on all plates lists a mix another plate's object prints by its own settings", async () => {
    serve({ otherPlateMix: true });
    open();
    const user = userEvent.setup();

    await user.click(await screen.findByRole('checkbox', { name: 'Slice all plates' }, { timeout: 5000 }));
    expect(within(await block()).getByText('Mixed filament 4')).toBeInTheDocument();
  }, 30000);

  it('holds Slice back while the plate prints a broken mix, and says why', async () => {
    serve({ geometryMix: true, preview: () => plain([previewMix({ broken: 'types_differ' })]) });
    open();

    expect(
      await within(await block()).findByText(/Mixed filament 4 mixes filaments of different types/, undefined, {
        timeout: 5000,
      }),
    ).toBeInTheDocument();
    expect(sliceButton()).toBeDisabled();
  });

  it('lets a sound mix slice', async () => {
    serve({ geometryMix: true, preview: () => plain([previewMix()]) });
    open();

    await waitFor(() => expect(sliceButton()).toBeEnabled(), { timeout: 5000 });
  });

  it('shows the swatch only from the preview', async () => {
    serve({ geometryMix: true, preview: () => plain([previewMix({ colour: '#123456' })]) });
    open();

    // Until the preview answers the swatch only waits; then it is the preview's colour.
    const shown = await block();
    const swatch = await within(shown).findByTestId('slice-mix-swatch', undefined, { timeout: 5000 });
    expect(swatch.style.background).toBe('rgb(18, 52, 86)');
    expect(within(shown).queryByTestId('slice-mix-swatch-pending')).toBeNull();
  });

  it.each<[string, boolean | null, boolean]>([
    ['off', false, true],
    ['unknown', null, false],
    ['on', true, false],
  ])('the sublayer indicator with sublayers %s', async (_name, sublayer, shown) => {
    serve({ geometryMix: true, preview: () => plain([previewMix()], sublayer) });
    open();

    await within(await block()).findByTestId('slice-mix-swatch');
    await waitFor(() => expect(sliceButton()).toBeEnabled(), { timeout: 5000 });
    expect(screen.queryByText(/sublayers are off/) !== null).toBe(shown);
  });

  it('warns of a variable layer height while sublayers are on', async () => {
    serve({ geometryMix: true, preview: () => plain([previewMix()], true, true) });
    open();

    expect(await screen.findByText(/variable layer height/, undefined, { timeout: 5000 })).toBeInTheDocument();
  });
});

describe('SliceModal – a mix tuned for this slice', () => {
  it("sends the edit by the file's number to the preview and the slice", async () => {
    const { previews, slices } = serve({ geometryMix: true });
    open();
    const user = userEvent.setup();

    await user.click(within(await block()).getByRole('button', { name: 'Tune' }));
    fireEvent.change(screen.getAllByRole('slider', { name: /^Share of/ })[0], { target: { value: '30' } });
    await waitFor(
      () => expect(previews.some((b) => JSON.stringify(b.mix_edits) === JSON.stringify([{ slot: 4, ratios: [30, 70] }]))).toBe(true),
      { timeout: 5000 },
    );
    await waitFor(() => expect(sliceButton()).toBeEnabled(), { timeout: 5000 });
    await user.click(sliceButton());
    await waitFor(() => expect(slices).toHaveLength(1), { timeout: 5000 });
    expect(slices[0].mix_edits).toEqual([{ slot: 4, ratios: [30, 70] }]);
  });
});

describe('SliceModal – a refusal of the slice door', () => {
  it.each<[string, Record<string, unknown>, RegExp]>([
    [
      'a broken mix',
      { error: 'mixed_filament_broken', slot: 4, reason: 'diameters_differ' },
      /Mixed filament 4 mixes filaments on nozzles of different diameters/,
    ],
    ['a filament after a mix', { error: 'mixed_filament_order' }, /stands after a mix/],
  ])('%s is said from its code and facts', async (_name, facts, text) => {
    serve({ geometryMix: true });
    server.use(
      http.post('*/api/v1/library/files/:id/slice', () =>
        HttpResponse.json({ detail: { ...facts, message: 'THE SERVER SENTENCE' } }, { status: 422 }),
      ),
    );
    open();
    const user = userEvent.setup();

    await waitFor(() => expect(sliceButton()).toBeEnabled(), { timeout: 5000 });
    await user.click(sliceButton());
    const alert = await screen.findByRole('alert', undefined, { timeout: 5000 });
    expect(alert).toHaveTextContent(text);
    expect(alert).not.toHaveTextContent('THE SERVER SENTENCE');
  });
});
