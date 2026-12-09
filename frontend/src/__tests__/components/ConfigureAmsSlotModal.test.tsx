/**
 * Tests for the ConfigureAmsSlotModal component.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { render, getByHint, queryByHint } from '../utils';
import { ConfigureAmsSlotModal } from '../../components/ConfigureAmsSlotModal';
import { api } from '../../api/client';

// Mock the API client
vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    getAuthStatus: vi.fn().mockResolvedValue({ requires_setup: false }),
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    triggerFilamentPresetSync: vi.fn().mockResolvedValue({ queued: true }),
    getFilamentFamilies: vi.fn().mockResolvedValue([
      { filament_id: 'GFG99', ecosystem: 'bambu', alias: 'Generic PETG', vendor: 'Generic', filament_type: 'PETG', origin: 'system' },
      { filament_id: 'GFA00', ecosystem: 'bambu', alias: 'Bambu PLA Basic', vendor: 'Bambu Lab', filament_type: 'PLA', origin: 'system' },
      { filament_id: 'P122e532', ecosystem: 'bambu', alias: 'test PETG Basic', vendor: 'test', filament_type: 'PETG', origin: 'cloud_bambu' },
    ]),
    getSpools: vi.fn().mockResolvedValue([]),
    getSpoolFamilyColors: vi.fn().mockResolvedValue([]),
    getFilamentFamilyCatalogColors: vi.fn().mockResolvedValue([]),
    getCloudSettings: vi.fn(),
    getKProfiles: vi.fn(),
    configureAmsSlot: vi.fn(),
    getCloudSettingDetail: vi.fn(),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    updateSettings: vi.fn().mockResolvedValue({}),
    getLocalPresets: vi.fn(),
    getBuiltinFilaments: vi.fn(),
    searchColors: vi.fn(),
    getColorCatalog: vi.fn(),
    resetAmsSlot: vi.fn(),
    getPrinterModels: vi.fn(),
    getSpoolmanStatus: vi.fn().mockResolvedValue({ enabled: false, connected: false }),
    getAssignments: vi.fn().mockResolvedValue([]),
    getPrinter: vi.fn().mockResolvedValue({ id: 1, ams_policies: {} }),
    getPrinterStatus: vi.fn().mockResolvedValue({ ams: [] }),
  },
}));

// Backend PRINTER_MODEL_MAP shape ("Bambu Lab <long>" → short code). Drives
// extractPresetModel's long-form @-suffix + body-scan strategies (#1623) and
// the fullPrinterName derivation for the local-preset compatible_printers filter.
const mockPrinterModels: Record<string, string> = {
  'Bambu Lab X1 Carbon': 'X1C',
  'Bambu Lab H2D': 'H2D',
  'Bambu Lab A1 Mini': 'A1 Mini',
  'Bambu Lab A1': 'A1',
};

const mockCloudSettings = {
  filament: [
    {
      setting_id: 'GFSL05_09',
      name: 'Bambu PLA Basic @BBL X1C',
      filament_id: 'GFL05',
    },
    {
      setting_id: 'PFUScd84f663d2c2ef',
      name: '# Overture Matte PLA @BBL H2D',
      filament_id: null,
    },
  ],
};

const mockKProfiles = {
  profiles: [
    {
      id: 1,
      name: 'PLA Basic',
      k_value: '0.020',
      filament_id: 'GFL05',
      setting_id: '',
      extruder_id: 1,
      cali_idx: 1,
    },
  ],
};

const defaultProps = {
  isOpen: true,
  onClose: vi.fn(),
  printerId: 1,
  slotInfo: {
    amsId: 0,
    trayId: 0,
    trayCount: 4,
    trayType: 'PLA',
    trayColor: 'FFFFFF',
    traySubBrands: 'PLA Basic',
  },
  nozzleDiameter: '0.4',
  onSuccess: vi.fn(),
};

describe('ConfigureAmsSlotModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getFilamentFamilyCatalogColors).mockResolvedValue([]);
    vi.mocked(api.getSpoolFamilyColors).mockResolvedValue([]);
    // Mock scrollIntoView which is not available in jsdom
    Element.prototype.scrollIntoView = vi.fn();
    (api.getCloudSettings as ReturnType<typeof vi.fn>).mockResolvedValue(mockCloudSettings);
    (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue(mockKProfiles);
    (api.configureAmsSlot as ReturnType<typeof vi.fn>).mockResolvedValue({ success: true });
    (api.getLocalPresets as ReturnType<typeof vi.fn>).mockResolvedValue({ filament: [] });
    (api.getBuiltinFilaments as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    (api.searchColors as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    (api.getColorCatalog as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    (api.resetAmsSlot as ReturnType<typeof vi.fn>).mockResolvedValue({ success: true, message: 'ok' });
    (api.getPrinterModels as ReturnType<typeof vi.fn>).mockResolvedValue(mockPrinterModels);
  });

  it('renders nothing visible when closed', () => {
    render(<ConfigureAmsSlotModal {...defaultProps} isOpen={false} />);
    expect(screen.queryByText('Configure AMS Slot')).not.toBeInTheDocument();
  });

  it.each([false, true])('offers manufacturer colors without spools, separately from own colors (fullScreen=%s)', async (fullScreen) => {
    vi.mocked(api.getFilamentFamilyCatalogColors).mockResolvedValue([
      { id: 1, manufacturer: 'Bambu Lab', color_name: 'Cream', hex_color: '#F9DFB9', material: 'PLA Basic', is_default: true },
    ]);
    render(<ConfigureAmsSlotModal {...defaultProps} fullScreen={fullScreen}
      slotInfo={{ ...defaultProps.slotInfo, trayInfoIdx: 'GFA00' }} />);
    const catalog = await screen.findByRole('group', { name: 'Manufacturer colors' });
    expect(screen.queryByRole('group', { name: 'Colors from your spools' })).not.toBeInTheDocument();
    expect(api.configureAmsSlot).not.toHaveBeenCalled();
    fireEvent.click(getByHint('Cream', catalog));
    fireEvent.click(screen.getByRole('button', { name: 'Configure Slot' }));
    await waitFor(() => expect(api.configureAmsSlot).toHaveBeenCalledWith(1, 0, 0,
      expect.objectContaining({ tray_info_idx: 'GFA00', tray_color: 'F9DFB9FF' })));
  });

  it('keeps own spool shades separate and does not reuse a previous family palette', async () => {
    vi.mocked(api.getFilamentFamilyCatalogColors).mockImplementation(async id => id === 'GFA00' ? [
      { id: 1, manufacturer: 'Bambu Lab', color_name: 'Cream', hex_color: '#F9DFB9', material: 'PLA Basic', is_default: true },
    ] : []);
    vi.mocked(api.getSpoolFamilyColors).mockResolvedValue([{ color_name: 'My shade', hex_color: '#123456' }]);
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={{ ...defaultProps.slotInfo, trayInfoIdx: 'GFA00' }} />);
    await screen.findByRole('group', { name: 'Manufacturer colors' });
    const own = await screen.findByRole('group', { name: 'Colors from your spools' });
    expect(getByHint('My shade', own)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Generic PETG'));
    await waitFor(() => expect(api.getFilamentFamilyCatalogColors).toHaveBeenCalledWith('GFG99'));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Manufacturer colors' })).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Configure Slot' }));
    await waitFor(() => expect(api.configureAmsSlot).toHaveBeenCalledWith(1, 0, 0,
      expect.objectContaining({ tray_info_idx: 'GFG99', tray_color: 'FFFFFFFF' })));
  });

  it('keeps typed-name RGB compatibility and allows editing when the catalog request fails', async () => {
    vi.mocked(api.getFilamentFamilyCatalogColors).mockRejectedValue(new Error('offline'));
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={{ ...defaultProps.slotInfo, trayInfoIdx: 'GFA00' }} />);
    const input = await screen.findByPlaceholderText('Color name or hex (e.g., brown, FF8800)');
    fireEvent.change(input, { target: { value: 'jade white' } });
    fireEvent.click(screen.getByRole('button', { name: 'Configure Slot' }));
    await waitFor(() => expect(api.configureAmsSlot).toHaveBeenCalledWith(1, 0, 0,
      expect.objectContaining({ tray_color: 'FFFEF2FF' })));
  });

  it('renders modal when open', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(screen.getByText(/Configure AMS/)).toBeInTheDocument();
    });
  });

  it('displays basic color buttons', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      // Check for basic color buttons by their title attribute
      expect(getByHint('White')).toBeInTheDocument();
      expect(getByHint('Black')).toBeInTheDocument();
      expect(getByHint('Red')).toBeInTheDocument();
      expect(getByHint('Blue')).toBeInTheDocument();
      expect(getByHint('Green')).toBeInTheDocument();
      expect(getByHint('Yellow')).toBeInTheDocument();
      expect(getByHint('Orange')).toBeInTheDocument();
      expect(getByHint('Gray')).toBeInTheDocument();
    });
  });

  it('does not show extended colors by default', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(getByHint('White')).toBeInTheDocument();
    });
    // Extended colors should not be visible initially
    expect(queryByHint('Cyan')).not.toBeInTheDocument();
    expect(queryByHint('Purple')).not.toBeInTheDocument();
    expect(queryByHint('Coral')).not.toBeInTheDocument();
  });

  it('shows extended colors when expand button is clicked', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(getByHint('White')).toBeInTheDocument();
    });

    // Click the expand button (+ button)
    const expandButton = getByHint('Show more colors');
    fireEvent.click(expandButton);

    // Extended colors should now be visible
    await waitFor(() => {
      expect(getByHint('Cyan')).toBeInTheDocument();
      expect(getByHint('Purple')).toBeInTheDocument();
      expect(getByHint('Pink')).toBeInTheDocument();
      expect(getByHint('Brown')).toBeInTheDocument();
      expect(getByHint('Coral')).toBeInTheDocument();
    });
  });

  it('hides extended colors when collapse button is clicked', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(getByHint('White')).toBeInTheDocument();
    });

    // Click the expand button
    const expandButton = getByHint('Show more colors');
    fireEvent.click(expandButton);

    // Wait for extended colors to appear
    await waitFor(() => {
      expect(getByHint('Cyan')).toBeInTheDocument();
    });

    // Click the collapse button
    const collapseButton = getByHint('Show less colors');
    fireEvent.click(collapseButton);

    // Extended colors should be hidden again
    await waitFor(() => {
      expect(queryByHint('Cyan')).not.toBeInTheDocument();
    });
  });

  it('selects a color when color button is clicked', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(getByHint('Red')).toBeInTheDocument();
    });

    // Click the red color button
    const redButton = getByHint('Red');
    fireEvent.click(redButton);

    // The color input should now show "Red"
    const colorInput = screen.getByPlaceholderText(/Color name or hex/);
    expect(colorInput).toHaveValue('Red');
  });

  it('lists families with cloud badges and sends the family id on configure', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(screen.getByText('test PETG Basic')).toBeInTheDocument();
    });
    // Cloud-originated custom family carries the Bambu Cloud source badge.
    expect(screen.getAllByText('Bambu Cloud').length).toBeGreaterThan(0);

    fireEvent.click(screen.getByText('test PETG Basic'));
    fireEvent.click(screen.getByRole('button', { name: /Configure Slot/i }));
    await waitFor(() => {
      expect(api.configureAmsSlot).toHaveBeenCalled();
    });
    const [, , , payload] = (api.configureAmsSlot as ReturnType<typeof vi.fn>).mock.calls[0];
    // The FAMILY id goes out as tray_info_idx — the backend builder resolves
    // the versioned setting_id / temps / type from the catalog.
    expect(payload.tray_info_idx).toBe('P122e532');
    expect(payload.setting_id).toBe('');
  });

  it('renders configure slot button', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);

    await waitFor(() => {
      expect(screen.getByText(/Configure AMS/)).toBeInTheDocument();
    });

    // Find the Configure Slot button
    const configureButton = screen.getByRole('button', { name: /Configure Slot/i });
    expect(configureButton).toBeInTheDocument();
  });

  it('pre-selects the family the tray itself reports', async () => {
    const slotInfo = {
      ...defaultProps.slotInfo,
      trayInfoIdx: 'GFA00',
    };
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);
    await waitFor(() => {
      const familyButton = screen.getByText('Bambu PLA Basic').closest('button');
      expect(familyButton).toHaveClass('bg-bambu-green/20');
    });
  });

  it('pre-populates color from trayColor', async () => {
    const slotInfo = {
      ...defaultProps.slotInfo,
      trayColor: 'FF0000FF',  // Red with alpha
    };
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);
    await waitFor(() => {
      expect(getByHint('White')).toBeInTheDocument();
    });
    // The hex display should show the pre-populated color
    expect(screen.getByText('Hex: #FF0000', { exact: false })).toBeInTheDocument();
  });

  it('uses translated text for modal elements', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(screen.getByText('Configure AMS Slot')).toBeInTheDocument();
      expect(screen.getByText('Filament Profile')).toBeInTheDocument();
    });
    // Check footer buttons
    expect(screen.getByRole('button', { name: /Configure Slot/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Cancel/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Reset Slot/i })).toBeInTheDocument();
  });

  it('Reset Slot asks before it clears the slot', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    fireEvent.click(await screen.findByRole('button', { name: /Reset Slot/i }));

    expect(await screen.findByText('Reset this slot?')).toBeInTheDocument();
    expect(api.resetAmsSlot).not.toHaveBeenCalled();

    const confirm = screen.getAllByRole('button', { name: /Reset Slot/i }).at(-1)!;
    fireEvent.click(confirm);
    await waitFor(() => expect(api.resetAmsSlot).toHaveBeenCalledWith(1, 0, 0));
  });

  it('Reset Slot is off while a job is on the printer', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} printerBusy />);
    const reset = await screen.findByRole('button', { name: /Reset Slot/i });

    expect(reset).toBeDisabled();
    expect(reset).toHaveAttribute('data-hint', 'A job is on the printer. Reset the slot after it ends.');
  });

  it('search narrows the family list', async () => {
    render(<ConfigureAmsSlotModal {...defaultProps} />);
    await waitFor(() => {
      expect(screen.getByText('Generic PETG')).toBeInTheDocument();
    });
    // Families are model-agnostic (the backend picks the per-printer preset),
    // so there is no model filter to test — searching filters the list.
    fireEvent.change(screen.getByPlaceholderText(/Search/i), { target: { value: 'PLA' } });
    await waitFor(() => {
      expect(screen.queryByText('Generic PETG')).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByText('Bambu PLA Basic')).toBeInTheDocument();
    });
  });

  it('surfaces the bound K-profile of a slot even when it matches neither by id nor name (#1689)', async () => {
    // Profile 7 is bound on the printer (cali_idx 7) but carries a different
    // filament_id AND an unrelated name — under the old id-only filter the
    // dropdown came up empty and Save would have written cali_idx: -1.
    (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue({
      profiles: [
        { id: 1, name: 'PLA Basic', k_value: '0.020', filament_id: 'GFL05', setting_id: '', extruder_id: 1, cali_idx: 1, slot_id: 1 },
        { id: 7, name: 'Sunlu custom blend', k_value: '0.031', filament_id: 'GFG99', setting_id: '', extruder_id: 1, cali_idx: 7, slot_id: 7 },
      ],
    });
    const slotInfo = { ...defaultProps.slotInfo, trayInfoIdx: 'GFA00', caliIdx: 7, extruderId: 1 };
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

    await waitFor(() => {
      expect(screen.getByText('Bambu PLA Basic')).toBeInTheDocument();
    });
    // The bound profile is present despite matching nothing about the preset.
    await waitFor(() => {
      expect(screen.getAllByText(/Sunlu custom blend/).length).toBeGreaterThan(0);
    });
  });

  it('lists each PrintTool\'s row on a direct rack, by nozzle_pos, as "N | name" (N01 C, AMSMaterialsSetting.cpp)', async () => {
    // Two PrintTools measured the same filament under one name: Studio keeps both rows,
    // sorted by nozzle_pos, and an option is the row's cali_idx since the names repeat.
    (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue({
      profiles: [
        { name: 'PLA Basic', k_value: '0.025', filament_id: 'GFA00', setting_id: '', extruder_id: 0, slot_id: 4, nozzle_pos: 0x12 },
        { name: 'PLA Basic', k_value: '0.020', filament_id: 'GFA00', setting_id: '', extruder_id: 0, slot_id: 3, nozzle_pos: 0x10 },
      ],
      print_tool_count: 6,
    });
    const slotInfo = { ...defaultProps.slotInfo, amsId: 32, trayInfoIdx: 'GFA00', caliIdx: 4, extruderId: 0 };
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

    await waitFor(() => {
      expect(screen.getAllByText(/\| PLA Basic/).length).toBe(2);
    });
    const options = screen.getAllByRole('option').map((o) => o.textContent);
    expect(options.filter((o) => o?.includes('PLA Basic'))).toEqual(['1 | PLA Basic (K=0.020)', '3 | PLA Basic (K=0.025)']);
    // The slot's own row (cali_idx 4, PrintTool 3) is the one selected — not the first of its name.
    const select = screen.getByRole('option', { name: '3 | PLA Basic (K=0.025)' }).closest('select') as HTMLSelectElement;
    expect(select.value).toBe('4');
  });

  it('does not inject an unrelated profile when nothing is bound (caliIdx 0/absent)', async () => {
    (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue({
      profiles: [
        { id: 7, name: 'Sunlu custom blend', k_value: '0.031', filament_id: 'GFG99', setting_id: '', extruder_id: 1, cali_idx: 7, slot_id: 7 },
      ],
    });
    const slotInfo = { ...defaultProps.slotInfo, trayInfoIdx: 'GFA00', caliIdx: 0, extruderId: 1 };
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

    await waitFor(() => {
      expect(screen.getByText('Bambu PLA Basic')).toBeInTheDocument();
    });
    expect(screen.queryByText(/Sunlu custom blend/)).not.toBeInTheDocument();
  });

  it('shows the bound K-profile even when no preset resolves at all (#1689 follow-up)', async () => {
    // Audit row D1 of the same cycle: a physically-loaded but unconfigured
    // slot resolves no preset, so the old `!targetFilamentId` guard returned
    // an empty list and the modal claimed "no profile, default 0.020" while
    // the printer had one bound. The guard no longer short-circuits, so the
    // safety net still runs.
    (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue({
      profiles: [
        { id: 7, name: 'Sunlu custom blend', k_value: '0.031', filament_id: 'GFG99', setting_id: '', extruder_id: 1, cali_idx: 7, slot_id: 7 },
      ],
    });
    const slotInfo = { ...defaultProps.slotInfo, caliIdx: 7, extruderId: 1 };
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

    await waitFor(() => {
      expect(screen.getAllByText(/Sunlu custom blend/).length).toBeGreaterThan(0);
    });
  });

  it('does not carry the old filament\'s K-profile into a slot re-configured for another filament (upstream 02e39b18b)', async () => {
    // The slot holds PLA on "PLA K0.020" (index 7). Picking Generic PETG and
    // saving without touching the K list used to send PETG + cali_idx 7 — a
    // PETG slot bound to a PLA calibration. BambuStudio offers a slot only its
    // own filament's profiles and sends -1 otherwise (AMSMaterialsSetting.cpp).
    (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue({
      profiles: [
        { id: 7, name: 'PLA K0.020', k_value: '0.020', filament_id: 'GFA00', setting_id: '', extruder_id: 0, cali_idx: 7, slot_id: 7 },
      ],
    });
    const slotInfo = { ...defaultProps.slotInfo, trayInfoIdx: 'GFA00', caliIdx: 7, extruderId: 0 };
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

    await waitFor(() => expect(screen.getAllByText(/PLA K0.020/).length).toBeGreaterThan(0));
    fireEvent.click(await screen.findByText('Generic PETG'));
    await waitFor(() => expect(screen.queryByText(/PLA K0.020/)).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Configure Slot' }));
    await waitFor(() => expect(api.configureAmsSlot).toHaveBeenCalledWith(1, 0, 0,
      expect.objectContaining({ tray_info_idx: 'GFG99', cali_idx: -1 })));
  });

  describe('the K-profile table could not be read (upstream 080d866fb)', () => {
    // "Not read" used to arrive as an empty list: nothing to pre-select, and a
    // save that only meant to change the colour sent cali_idx -1 — the slot's
    // K binding was cleared.
    it('says so, and a save keeps the K-profile the slot is on', async () => {
      (api.getKProfiles as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('The printer did not answer the K-profile request'));
      const slotInfo = { ...defaultProps.slotInfo, trayInfoIdx: 'GFA00', caliIdx: 5, extruderId: 0 };
      render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

      expect(await screen.findByText(/K-profiles could not be read/)).toBeInTheDocument();
      expect(screen.queryByText(/No matching K profiles found/)).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Configure Slot' }));
      await waitFor(() => expect(api.configureAmsSlot).toHaveBeenCalledWith(1, 0, 0,
        expect.objectContaining({ tray_info_idx: 'GFA00', cali_idx: 5 })));
      // One request: the read is not retried behind the operator's back.
      expect(api.getKProfiles).toHaveBeenCalledTimes(1);
    });

    it('does not carry the old index over to another filament', async () => {
      (api.getKProfiles as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('The printer did not answer the K-profile request'));
      const slotInfo = { ...defaultProps.slotInfo, trayInfoIdx: 'GFA00', caliIdx: 5, extruderId: 0 };
      render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

      await screen.findByText(/K-profiles could not be read/);
      fireEvent.click(await screen.findByText('Generic PETG'));
      fireEvent.click(screen.getByRole('button', { name: 'Configure Slot' }));
      await waitFor(() => expect(api.configureAmsSlot).toHaveBeenCalledWith(1, 0, 0,
        expect.objectContaining({ tray_info_idx: 'GFG99', cali_idx: -1 })));
    });
  });

  it('says when the K half of the configuration did not reach the printer (upstream ab5ccc108)', async () => {
    (api.configureAmsSlot as ReturnType<typeof vi.fn>).mockResolvedValue({ success: true, message: 'ok', warnings: ['k_profile_not_sent'] });
    render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={{ ...defaultProps.slotInfo, trayInfoIdx: 'GFA00' }} />);
    await screen.findByText('Bambu PLA Basic');
    fireEvent.click(screen.getByRole('button', { name: 'Configure Slot' }));
    expect(await screen.findByText(/K-profile selection was not sent/)).toBeInTheDocument();
  });

  describe('flow type of the fitted nozzle (upstream e5a18bf5)', () => {
    // BambuStudio offers a slot only the profiles of the flow type fitted to its
    // nozzle (AMSMaterialsSetting.cpp); a K measured through a High Flow nozzle
    // says nothing about a Standard one.
    const flowProfiles = {
      profiles: [
        { name: 'PLA HF', k_value: '0.015', filament_id: 'GFA00', setting_id: '', extruder_id: 0, slot_id: 3, nozzle_id: 'HH00-0.4' },
        { name: 'PLA Std', k_value: '0.020', filament_id: 'GFA00', setting_id: '', extruder_id: 0, slot_id: 4, nozzle_id: 'HS00-0.4' },
        // A table that declares no nozzle (X1C) says nothing about flow: kept.
        { name: 'PLA Any', k_value: '0.022', filament_id: 'GFA00', setting_id: '', extruder_id: 0, slot_id: 5, nozzle_id: '' },
      ],
    };
    const slotInfo = { ...defaultProps.slotInfo, trayInfoIdx: 'GFA00' };

    it('offers only the profiles of the fitted flow type, plus those that declare none', async () => {
      (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue(flowProfiles);
      render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} nozzleFlow="high_flow" />);

      await waitFor(() => {
        expect(screen.getAllByText(/PLA HF/).length).toBeGreaterThan(0);
      });
      expect(screen.getAllByText(/PLA Any/).length).toBeGreaterThan(0);
      expect(screen.queryByText(/PLA Std/)).not.toBeInTheDocument();
    });

    it('offers every profile when the printer does not report the fitted flow', async () => {
      (api.getKProfiles as ReturnType<typeof vi.fn>).mockResolvedValue(flowProfiles);
      render(<ConfigureAmsSlotModal {...defaultProps} slotInfo={slotInfo} />);

      await waitFor(() => {
        expect(screen.getAllByText(/PLA HF/).length).toBeGreaterThan(0);
      });
      expect(screen.getAllByText(/PLA Std/).length).toBeGreaterThan(0);
    });
  });
});
