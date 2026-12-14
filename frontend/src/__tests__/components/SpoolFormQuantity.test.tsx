/**
 * Copies and the Quick Add row in the spool form (N26, upstream #3748).
 *
 * Copy has its own Quantity and names the count on its button, so N copies
 * are never hidden behind the singular «Copy Spool». The whole Quick Add row is
 * the switch, and a Quantity hidden by turning Quick Add off again is not used.
 * A failed profile save on any copy keeps the form open, as on one spool.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { SpoolFormModal } from '../../components/SpoolFormModal';
import type { InventorySpool } from '../../api/client';

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    // The spool's 3D Filament Profiles link (upstream #2981): none here.
    getThreedfpSpoolLink: vi.fn().mockResolvedValue({ filament_id: null }),
    threedfpStatus: vi.fn().mockResolvedValue({ connected: false, email: null, reconnect: false }),
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    getSpoolFacets: vi.fn().mockResolvedValue({ categories: [] }),
    getFilamentFamilies: vi.fn().mockResolvedValue([]),
    triggerFilamentPresetSync: vi.fn().mockResolvedValue({ queued: true }),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: false }),
    getCloudStatus: vi.fn().mockResolvedValue({ is_authenticated: false }),
    orcaCloudStatus: vi.fn().mockResolvedValue({ connected: false }),
    getFilamentPresets: vi.fn().mockResolvedValue([]),
    getSpoolCatalog: vi.fn().mockResolvedValue([]),
    getColorCatalog: vi.fn().mockResolvedValue([]),
    getLocalPresets: vi.fn().mockResolvedValue({ filament: [] }),
    getBuiltinFilaments: vi.fn().mockResolvedValue([]),
    getLocations: vi.fn().mockResolvedValue([]),
    getPrinters: vi.fn().mockResolvedValue([]),
    getSpoolUsageHistory: vi.fn().mockResolvedValue([]),
    getSpoolFamilyColors: vi.fn().mockResolvedValue([]),
    getPresetNozzleRange: vi.fn().mockResolvedValue({ nozzle_temp_min: null, nozzle_temp_max: null, source: null }),
    createSpool: vi.fn().mockResolvedValue({ id: 99 }),
    bulkCreateSpools: vi.fn().mockResolvedValue([
      { id: 100, k_profiles: [] },
      { id: 101, k_profiles: [] },
      { id: 102, k_profiles: [] },
    ]),
    updateSpool: vi.fn().mockResolvedValue({ id: 1 }),
    saveSpoolKProfiles: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock('../../components/spool-form/types', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/spool-form/types')>();
  return { ...actual, validateForm: vi.fn().mockReturnValue({ isValid: true, errors: {} }) };
});

vi.mock('../../contexts/ToastContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/ToastContext')>();
  return { ...actual, useToast: () => ({ showToast: vi.fn() }) };
});

import { api } from '../../api/client';

const spool = {
  id: 1,
  material: 'PLA',
  subtype: 'Basic',
  brand: 'Polymaker',
  color_name: 'Red',
  rgba: 'FF0000FF',
  label_weight: 1000,
  core_weight: 250,
  core_weight_catalog_id: null,
  weight_used: 300,
  slicer_filament: 'GFL99',
  slicer_filament_name: 'Generic PLA',
  filament_diameter: '1.75',
  created_at: '2025-01-01T00:00:00Z',
  updated_at: '2025-01-01T00:00:00Z',
  k_profiles: [],
} as unknown as InventorySpool;

const setQuantity = (value: string) => {
  const input = screen.getByText('Quantity').parentElement!.querySelector('input')!;
  fireEvent.change(input, { target: { value } });
  fireEvent.blur(input);
};

describe('SpoolFormModal – copies and the Quick Add row', () => {
  beforeEach(() => vi.clearAllMocks());

  it('the Quick Add label turns it on, not only the knob', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    const row = await screen.findByRole('switch', { name: /Quick Add/ });
    expect(row).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(screen.getByText('Quick Add (Stock)'));
    expect(row).toHaveAttribute('aria-checked', 'true');
    expect(await screen.findByText('Quantity')).toBeInTheDocument();
  });

  it('a Quantity hidden by turning Quick Add off again is not used', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    const row = await screen.findByRole('switch', { name: /Quick Add/ });
    fireEvent.click(row);
    await screen.findByText('Quantity');
    setQuantity('3');
    fireEvent.click(row);
    await waitFor(() => expect(screen.queryByText('Quantity')).not.toBeInTheDocument());
    fireEvent.click(screen.getAllByRole('button', { name: /^Add Spool$/ }).at(-1)!);
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    expect(api.bulkCreateSpools).not.toHaveBeenCalled();
  });

  it('Copy has its own Quantity and names the count on the button', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} mode="copy" currencySymbol="$" />);
    await screen.findByRole('heading', { name: 'Copy Spool' });
    expect(screen.queryByRole('switch', { name: /Quick Add/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy Spool' })).toBeInTheDocument();
    setQuantity('3');
    fireEvent.click(await screen.findByRole('button', { name: 'Create 3 copies' }));
    await waitFor(() => expect(api.bulkCreateSpools).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.bulkCreateSpools).mock.calls[0][1]).toBe(3);
  });

  it('a failed profile save on one copy keeps the form open', async () => {
    const onClose = vi.fn();
    vi.mocked(api.saveSpoolKProfiles).mockRejectedValueOnce(new Error('boom'));
    const withProfile = {
      ...spool,
      k_profiles: [
        {
          id: 5, spool_id: 1, printer_id: 1, extruder: 0, nozzle_diameter: '0.4', nozzle_type: 'standard',
          k_value: 0.02, name: 'PLA', cali_idx: 3, setting_id: null, auto_linked: false, created_at: '2025-01-01T00:00:00Z',
        },
      ],
    } as unknown as InventorySpool;
    const printers = [
      {
        printer: { id: 1, name: 'X1C', connected: true },
        calibrations: [
          { cali_idx: 3, filament_id: 'GFL99', setting_id: '', name: 'PLA', k_value: 0.02, n_coef: 0, extruder_id: 0, nozzle_diameter: '0.4', nozzle_flow: 'standard' },
        ],
      },
    ];
    render(
      <SpoolFormModal
        isOpen onClose={onClose} spool={withProfile} mode="copy" currencySymbol="$"
        printersWithCalibrations={printers as never}
      />,
    );
    await screen.findByRole('heading', { name: 'Copy Spool' });
    setQuantity('3');
    fireEvent.click(await screen.findByRole('button', { name: 'Create 3 copies' }));
    await waitFor(() => expect(api.saveSpoolKProfiles).toHaveBeenCalledTimes(3));
    expect(onClose).not.toHaveBeenCalled();
  });
});
