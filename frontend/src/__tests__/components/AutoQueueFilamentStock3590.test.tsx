/**
 * Inventory colours in AutoQueue's filament override (upstream #3590, G02 N16): a channel offers the filaments
 * loaded on the job's model and, with the farm's setting on, the inventory's – each with its stock. A pick fills
 * material and colour, pins the colour and keeps its name; the dialog warns when the inventory holds less than
 * the job needs. The setting sits in Settings → Printing and is not offered in Spoolman mode.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { AutoModeOptions } from '../../components/PrintModal/AutoModeOptions';
import { DEFAULT_AUTO_MODE_OPTIONS } from '../../components/PrintModal/types';
import { SettingsPage } from '../../pages/SettingsPage';
import type { FilamentStockEntry, RoutingPreview } from '../../api/client';

const preview: RoutingPreview = { plates: [{
  requested_plate_id: 1, plate_id: 1, model: 'P1S', status: 'ok', reason: null,
  filaments: [{ slot_id: 2, type: 'PLA', color: '#FFFFFF', nozzle_id: null, used_grams: 120 }],
  groups: [],
}] };

const entry = (overrides: Partial<FilamentStockEntry>): FilamentStockEntry => ({
  type: 'PLA', color: '#00AE42', tray_info_idx: '', subtype: 'Basic', color_name: 'Bambu Green',
  rgba: '00AE42FF', extra_colors: null, effect_type: null, spool_count: 2, remaining_grams: 1500,
  unknown_weight_spools: 0, ...overrides,
});

function serve(stock: { enabled: boolean; inventory_available: boolean; filaments: FilamentStockEntry[] }) {
  server.use(
    http.get('/api/v1/printers/available-filaments', () => HttpResponse.json([
      { type: 'PLA', color: '#000000FF', tray_info_idx: 'GFA00', tray_sub_brands: 'PLA Basic', extruder_id: null },
      { type: 'PETG', color: '#FF0000FF', tray_info_idx: 'GFG00', tray_sub_brands: 'PETG HF', extruder_id: null },
    ])),
    http.get('/api/v1/inventory/filament-stock', () => HttpResponse.json(stock)),
  );
}

function renderOptions(onOverridesChange = vi.fn(), overrides = [] as Parameters<typeof AutoModeOptions>[0]['overrides'],
  copies = 1) {
  render(<AutoModeOptions options={DEFAULT_AUTO_MODE_OPTIONS} onChange={vi.fn()} printers={[]} slicedForModel="P1S"
    preview={preview} overrides={overrides} onOverridesChange={onOverridesChange} copiesForPlate={() => copies} />);
  return onOverridesChange;
}

describe('the filament override of a channel', () => {
  it('offers what is loaded and, with the setting on, what the inventory holds that is not loaded', async () => {
    serve({ enabled: true, inventory_available: true, filaments: [
      entry({}),
      entry({ color: '#000000', color_name: 'Black', spool_count: 1, remaining_grams: 400 }),
    ] });
    const onOverridesChange = renderOptions();
    const picker = await screen.findByLabelText('Filament for channel 2');
    await waitFor(() => expect(within(picker).getAllByRole('option').length).toBe(3));
    // PETG is another material: not offered for a PLA channel. The black PLA is loaded, so it is not
    // offered again as «in inventory», and its loaded entry carries the inventory's stock.
    const loaded = within(picker).getByRole('group', { name: 'Loaded now' });
    expect(within(loaded).getByRole('option').textContent).toMatch(/^PLA Basic · .+ \(spools: 1, 400g\)$/);
    const stocked = within(picker).getByRole('group', { name: 'In inventory, not loaded' });
    const green = within(stocked).getByRole('option');
    expect(green.textContent).toBe('PLA Basic · Bambu Green (spools: 2, 1.5kg)');

    await userEvent.selectOptions(picker, green);
    expect(onOverridesChange).toHaveBeenCalledWith([{
      slot_id: 2, type: 'PLA', color: '#00AE42', tray_info_idx: null, color_name: 'Bambu Green', force_color_match: true,
    }]);
  });

  it('offers only what is loaded while the setting is off, and the setting to whoever reads the inventory', async () => {
    serve({ enabled: false, inventory_available: true, filaments: [] });
    renderOptions();
    const picker = await screen.findByLabelText('Filament for channel 2');
    expect(within(picker).queryByRole('group', { name: 'In inventory, not loaded' })).toBeNull();
    expect(await screen.findByTestId('filament-override-inventory')).not.toBeChecked();
  });

  it('turns the farm setting on from the dialog', async () => {
    serve({ enabled: false, inventory_available: true, filaments: [] });
    let saved: Record<string, unknown> | null = null;
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      saved = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({});
    }));
    renderOptions();
    await userEvent.click(await screen.findByTestId('filament-override-inventory'));
    await waitFor(() => expect(saved).toEqual({ filament_override_inventory: true }));
  });

  it('has no inventory setting in Spoolman mode', async () => {
    serve({ enabled: false, inventory_available: false, filaments: [] });
    renderOptions();
    await screen.findByLabelText('Filament for channel 2');
    expect(screen.queryByTestId('filament-override-inventory')).toBeNull();
  });

  it('warns when a pinned colour has none left', async () => {
    serve({ enabled: true, inventory_available: true, filaments: [entry({ spool_count: 0, remaining_grams: 0 })] });
    renderOptions(vi.fn(), [{ slot_id: 2, type: 'PLA', color: '#00AE42', force_color_match: true, color_name: 'Bambu Green' }]);
    expect(await screen.findByText('PLA · Bambu Green: none left in inventory.')).toBeInTheDocument();
  });

  it('warns when the job needs more than the inventory holds, over all its copies', async () => {
    serve({ enabled: true, inventory_available: true, filaments: [entry({ spool_count: 1, remaining_grams: 300 })] });
    renderOptions(vi.fn(), [{ slot_id: 2, type: 'PLA', color: '#00AE42', force_color_match: true, color_name: 'Bambu Green' }], 3);
    expect(await screen.findByText('The inventory holds 300g of PLA · Bambu Green; this job needs about 360g.'))
      .toBeInTheDocument();
  });

  it('claims no shortage from a stock whose weight is partly unknown', async () => {
    serve({ enabled: true, inventory_available: true,
      filaments: [entry({ spool_count: 2, remaining_grams: 300, unknown_weight_spools: 1 })] });
    renderOptions(vi.fn(), [{ slot_id: 2, type: 'PLA', color: '#00AE42', force_color_match: true }], 3);
    await screen.findByLabelText('Filament for channel 2');
    await new Promise(resolve => setTimeout(resolve, 50));
    expect(screen.queryByText(/this job needs about/)).toBeNull();
  });

  it('names a stock whose weight is partly unknown as a lower bound (review r1 m4)', async () => {
    serve({ enabled: true, inventory_available: true,
      filaments: [entry({ spool_count: 2, remaining_grams: 300, unknown_weight_spools: 1 })] });
    renderOptions();
    const picker = await screen.findByLabelText('Filament for channel 2');
    const stocked = await within(picker).findByRole('group', { name: 'In inventory, not loaded' });
    expect(within(stocked).getByRole('option').textContent).toBe('PLA Basic · Bambu Green (spools: 2, at least 300g)');
  });

  it('forgets the colour name when the colour is changed by hand', async () => {
    serve({ enabled: false, inventory_available: true, filaments: [] });
    const onOverridesChange = renderOptions(vi.fn(),
      [{ slot_id: 2, type: 'PLA', color: '#00AE42', force_color_match: true, color_name: 'Bambu Green' }]);
    const colour = screen.getByLabelText('Color for channel 2');
    fireEvent.change(colour, { target: { value: '#123456' } });
    expect(onOverridesChange).toHaveBeenLastCalledWith([expect.objectContaining({ color: '#123456', color_name: null })]);
  });
});

describe('Settings – inventory colours in the filament override', () => {
  const mockSettings = {
    currency: 'USD', time_format: 'system', date_format: 'system', mqtt_enabled: false, spoolman_enabled: false,
    ha_enabled: false, check_updates: false, check_printer_firmware: false, filament_override_inventory: false,
  };

  beforeEach(() => {
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/notifications/', () => HttpResponse.json([])),
      http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
      http.get('/api/v1/settings/', () => HttpResponse.json(mockSettings)),
    );
  });

  async function openPrintingTab(spoolman: boolean) {
    server.use(http.get('/api/v1/settings/spoolman', () => HttpResponse.json({
      spoolman_enabled: spoolman ? 'true' : 'false', spoolman_url: '', spoolman_sync_mode: 'auto',
      spoolman_disable_weight_sync: 'false', spoolman_report_partial_usage: 'true', auto_add_unknown_rfid: 'false',
    })));
    const user = userEvent.setup();
    render(<SettingsPage />);
    await waitFor(() => expect(screen.getAllByText('Printing').length).toBeGreaterThan(0));
    await user.click(screen.getAllByText('Printing')[0]);
    await screen.findByLabelText('Loaded filament first', {}, { timeout: 5000 });
    return user;
  }

  it('is off by default and saved when switched on', async () => {
    let saved: Record<string, unknown> | null = null;
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      saved = { ...(saved ?? {}), ...((await request.json()) as Record<string, unknown>) };
      return HttpResponse.json({ ...mockSettings, ...saved });
    }));
    const user = await openPrintingTab(false);
    const toggle = await screen.findByLabelText('Inventory colours in the filament override');
    expect(toggle).not.toBeChecked();
    // The page holds back auto-save briefly after the settings load.
    await new Promise((resolve) => setTimeout(resolve, 200));
    await user.click(toggle);
    await waitFor(() => expect(saved?.filament_override_inventory).toBe(true), { timeout: 5000 });
  }, 20000);

  it('is not offered in Spoolman mode', async () => {
    await openPrintingTab(true);
    await waitFor(() => expect(screen.queryByTestId('filament-override-inventory-setting')).toBeNull());
  }, 20000);
});
