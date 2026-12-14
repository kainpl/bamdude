/**
 * A spool's product line is never written twice (N26, upstream #3671): upstream's
 * form filled the subtype from the slicer preset, so «PLA Basic» as Material and
 * «Bambu PLA Basic» as the preset made «PLA Basic Basic». Ours picks a filament
 * family, which fills the material and brand when they are empty and never the
 * subtype: whatever the order, the subtype stays what the user typed.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { SpoolFormModal } from '../../components/SpoolFormModal';

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    // The spool's 3D Filament Profiles link (upstream #2981): none here.
    getThreedfpSpoolLink: vi.fn().mockResolvedValue({ filament_id: null }),
    threedfpStatus: vi.fn().mockResolvedValue({ connected: false, email: null, reconnect: false }),
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    getSpoolFacets: vi.fn().mockResolvedValue({ categories: [] }),
    getFilamentFamilies: vi.fn().mockResolvedValue([
      { filament_id: 'GFA00', ecosystem: 'bambu', alias: 'Bambu PLA Basic', vendor: 'Bambu Lab', filament_type: 'PLA', origin: 'system' },
    ]),
    triggerFilamentPresetSync: vi.fn().mockResolvedValue({ queued: true }),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: false }),
    getCloudStatus: vi.fn().mockResolvedValue({ is_authenticated: false }),
    orcaCloudStatus: vi.fn().mockResolvedValue({ connected: false }),
    getFilamentPresets: vi.fn().mockResolvedValue([]),
    getSpoolCatalog: vi.fn().mockResolvedValue([]),
    getColorCatalog: vi.fn().mockResolvedValue([
      { manufacturer: 'Bambu Lab', color_name: 'Jade White', hex_color: '#FFFFFF', material: 'PLA Basic' },
    ]),
    getLocalPresets: vi.fn().mockResolvedValue({ filament: [] }),
    getBuiltinFilaments: vi.fn().mockResolvedValue([]),
    getLocations: vi.fn().mockResolvedValue([]),
    getPrinters: vi.fn().mockResolvedValue([]),
    getSpoolUsageHistory: vi.fn().mockResolvedValue([]),
    getSpoolFamilyColors: vi.fn().mockResolvedValue([]),
    getPresetNozzleRange: vi.fn().mockResolvedValue({ nozzle_temp_min: 190, nozzle_temp_max: 240, source: 'system' }),
    createSpool: vi.fn().mockResolvedValue({ id: 99 }),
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

const pickFamily = async () => {
  // The family picker is the form's first combobox.
  fireEvent.click(screen.getAllByRole('combobox')[0]);
  fireEvent.click(await screen.findByRole('option', { name: /Bambu PLA Basic/ }));
};

const pickMaterial = async (name: string) => {
  fireEvent.focus(screen.getByPlaceholderText('Select material...'));
  fireEvent.click(await screen.findByRole('button', { name }));
};

const submitted = async () => {
  fireEvent.click(screen.getAllByRole('button', { name: /^add spool$/i }).at(-1)!);
  await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
  return vi.mocked(api.createSpool).mock.calls[0][0] as Record<string, unknown>;
};

describe('SpoolFormModal – the product line is written once', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('material «PLA Basic», then the family «Bambu PLA Basic»: no subtype is added', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    await pickMaterial('PLA Basic');
    await pickFamily();
    const data = await submitted();
    expect(data).toMatchObject({ material: 'PLA Basic', subtype: null, filament_family_id: 'GFA00' });
  });

  it('the family first fills the material «PLA», and the subtype stays the user\'s', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    await pickFamily();
    fireEvent.focus(screen.getByPlaceholderText('Basic, Matte, Silk...'));
    fireEvent.click(await screen.findByRole('button', { name: 'Basic' }));
    const data = await submitted();
    expect(data).toMatchObject({ material: 'PLA', subtype: 'Basic', brand: 'Bambu Lab', filament_family_id: 'GFA00' });
  });
});
