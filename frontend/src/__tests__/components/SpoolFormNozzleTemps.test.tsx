/**
 * The spool's nozzle temperature range in the spool form (N27, upstream #3769 / #3768).
 *
 * The form had no field for the range but sent it as null on every save, so an
 * edit wiped what a tag, the API or an import set. Now the field is there, an
 * untouched edit leaves the range out, a copy takes the source's, and picking a
 * filament fills the range in from its presets (marked «from preset»), never
 * over a range the user typed or the spool already had.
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
    getColorCatalog: vi.fn().mockResolvedValue([]),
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
  filament_family_id: 'GFL99',
  filament_diameter: '1.75',
  nozzle_temp_min: 195,
  nozzle_temp_max: 235,
  created_at: '2025-01-01T00:00:00Z',
  updated_at: '2025-01-01T00:00:00Z',
  k_profiles: [],
} as unknown as InventorySpool;

const minInput = () => screen.findByLabelText('Min') as Promise<HTMLInputElement>;
const maxInput = () => screen.getByLabelText('Max') as HTMLInputElement;

const saveEdit = async () => {
  fireEvent.click(screen.getByRole('button', { name: /save/i }));
  await waitFor(() => expect(api.updateSpool).toHaveBeenCalledTimes(1));
  return vi.mocked(api.updateSpool).mock.calls[0][1] as Record<string, unknown>;
};

const saveNew = async () => {
  // The footer's submit button is named after the action.
  const submit = screen.getAllByRole('button', { name: /^(add spool|copy spool)$/i });
  fireEvent.click(submit[submit.length - 1]);
  await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
  return vi.mocked(api.createSpool).mock.calls[0][0] as Record<string, unknown>;
};

const pickPlaBasic = async () => {
  // The family picker is the form's first combobox (the brand and material lists are listboxes of their own).
  fireEvent.click(screen.getAllByRole('combobox')[0]);
  fireEvent.click(await screen.findByRole('option', { name: /Bambu PLA Basic/ }));
};

describe('SpoolFormModal – nozzle temperature range', () => {
  beforeEach(() => vi.clearAllMocks());

  it('an untouched edit leaves the range out, so the stored one stays (#3768)', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} currencySymbol="$" />);
    expect((await minInput()).value).toBe('195');
    expect(maxInput().value).toBe('235');
    const payload = await saveEdit();
    expect(payload).not.toHaveProperty('nozzle_temp_min');
    expect(payload).not.toHaveProperty('nozzle_temp_max');
    // Opening a spool is not a pick: its filament's range is not looked up.
    expect(api.getPresetNozzleRange).not.toHaveBeenCalled();
  });

  it('a copy takes the source spool\'s range', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} mode="copy" currencySymbol="$" />);
    await minInput();
    const payload = await saveNew();
    expect(payload).toMatchObject({ nozzle_temp_min: 195, nozzle_temp_max: 235 });
  });

  it('a typed range is sent, and an emptied one clears it', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} currencySymbol="$" />);
    fireEvent.change(await minInput(), { target: { value: '200' } });
    fireEvent.change(maxInput(), { target: { value: '230' } });
    expect(await saveEdit()).toMatchObject({ nozzle_temp_min: 200, nozzle_temp_max: 230 });

    vi.mocked(api.updateSpool).mockClear();
    fireEvent.change(await minInput(), { target: { value: '' } });
    fireEvent.change(maxInput(), { target: { value: '' } });
    expect(await saveEdit()).toMatchObject({ nozzle_temp_min: null, nozzle_temp_max: null });
  });

  it('half a range or one that does not ascend is refused under the field', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} currencySymbol="$" />);
    fireEvent.change(await minInput(), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Enter both the minimum and the maximum');

    fireEvent.change(await minInput(), { target: { value: '250' } });
    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('minimum not above the maximum');
    expect(api.updateSpool).not.toHaveBeenCalled();
  });

  it('picking a filament for a new spool fills the range in, marked «from preset», and saves it', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    expect((await minInput()).value).toBe('');
    await pickPlaBasic();
    await waitFor(() => expect(api.getPresetNozzleRange).toHaveBeenCalledWith('GFA00'));
    await waitFor(() => expect(maxInput().value).toBe('240'));
    expect(screen.getByText('from preset')).toBeInTheDocument();
    expect(await saveNew()).toMatchObject({ nozzle_temp_min: 190, nozzle_temp_max: 240 });
  });

  it('a picked filament never replaces a range the spool already has', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} currencySymbol="$" />);
    await minInput();
    await pickPlaBasic();
    await waitFor(() => expect(api.getPresetNozzleRange).toHaveBeenCalledWith('GFA00'));
    expect(maxInput().value).toBe('235');
    expect(screen.queryByText('from preset')).not.toBeInTheDocument();
  });

  it('Spoolman mode has no field: Spoolman keeps the temperature on the filament', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} spoolmanMode currencySymbol="$" />);
    await screen.findByText('Edit Spool');
    expect(screen.queryByLabelText('Min')).not.toBeInTheDocument();
  });
});
