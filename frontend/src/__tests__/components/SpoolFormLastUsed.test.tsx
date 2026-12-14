/**
 * Add Spool starts from the last spool created in this browser (N26, upstream
 * #3619): the product and where it lives are carried, the spool's own details
 * are not; «Clear» empties the form; Edit and Copy never use the memory; a
 * remembered record that is gone never reaches the request.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { SpoolFormModal } from '../../components/SpoolFormModal';
import { LAST_SPOOL_KEY, LAST_SPOOL_SPOOLMAN_KEY } from '../../components/spool-form/constants';
import { loadLastSpool } from '../../components/spool-form/utils';
import type { InventorySpool } from '../../api/client';

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  ApiError: class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) { super(message); this.status = status; }
  },
  api: {
    // The spool's 3D Filament Profiles link (upstream #2981): none here.
    getThreedfpSpoolLink: vi.fn().mockResolvedValue({ filament_id: null }),
    threedfpStatus: vi.fn().mockResolvedValue({ connected: false, email: null, reconnect: false }),
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    getSpoolFacets: vi.fn().mockResolvedValue({ categories: [] }),
    getFilamentFamilies: vi.fn().mockResolvedValue([]),
    getFilamentInfo: vi.fn().mockResolvedValue({}),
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
    getLocations: vi.fn().mockResolvedValue([]),
    getPrinters: vi.fn().mockResolvedValue([]),
    getSpoolUsageHistory: vi.fn().mockResolvedValue([]),
    getPresetNozzleRange: vi.fn().mockResolvedValue({ nozzle_temp_min: null, nozzle_temp_max: null, source: null }),
    getSpoolmanInventoryFilaments: vi.fn().mockResolvedValue([]),
    createSpool: vi.fn().mockResolvedValue({ id: 99 }),
    createSpoolmanInventorySpool: vi.fn().mockResolvedValue({ id: 77 }),
    saveSpoolKProfiles: vi.fn().mockResolvedValue([]),
    saveSpoolmanKProfiles: vi.fn().mockResolvedValue([]),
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

const remembered = {
  v: 1,
  brand: 'Polymaker',
  material: 'PLA',
  subtype: 'Matte',
  filament_family_id: 'GFL99',
  slicer_filament: 'GFL99',
  slicer_filament_name: 'Generic PLA',
  label_weight: 750,
  core_weight: 180,
  core_weight_catalog_id: null,
  location_id: 3,
  cost_per_kg: 20,
  category: 'Shelf A',
};

const submit = () => fireEvent.click(screen.getAllByRole('button', { name: /^(add spool|copy spool)$/i }).at(-1)!);
const sent = () => vi.mocked(api.createSpool).mock.calls[0][0] as Record<string, unknown>;

describe('SpoolFormModal – Add Spool starts from the last spool', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('fills the new spool in from the last one and says so', async () => {
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify(remembered));
    vi.mocked(api.getLocations).mockResolvedValueOnce([{ id: 3, name: 'Rack' }] as never);
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    expect(await screen.findByText('Started with your last spool (Polymaker PLA Matte)')).toBeInTheDocument();
    await waitFor(() => expect(api.getLocations).toHaveBeenCalled());
    submit();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    expect(sent()).toMatchObject({
      brand: 'Polymaker', material: 'PLA', subtype: 'Matte',
      filament_family_id: 'GFL99', slicer_filament: 'GFL99', slicer_filament_name: 'Generic PLA',
      label_weight: 750, core_weight: 180, location_id: 3, cost_per_kg: 20, category: 'Shelf A',
      color_name: null, note: null, weight_used: 0,
    });
  });

  it('does not send a remembered location that no longer exists', async () => {
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify(remembered));
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    await screen.findByText(/Started with your last spool/);
    await waitFor(() => expect(api.getLocations).toHaveBeenCalled());
    submit();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    expect(sent().location_id).toBeNull();
  });

  it('«Clear» empties the form', async () => {
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify(remembered));
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Clear the form' }));
    expect(screen.queryByText(/Started with your last spool/)).not.toBeInTheDocument();
    submit();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    expect(sent()).toMatchObject({
      brand: null, material: null, subtype: null, filament_family_id: null,
      label_weight: 1000, category: null, cost_per_kg: null, location_id: null,
    });
  });

  it('a create is remembered for the next one, without the spool’s own details', async () => {
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify({ ...remembered, location_id: null }));
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    await screen.findByText(/Started with your last spool/);
    fireEvent.change(screen.getByPlaceholderText(/Jade White/), { target: { value: 'Sky Blue' } });
    submit();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(JSON.parse(localStorage.getItem(LAST_SPOOL_KEY)!).subtype).toBe('Matte'));
    const stored = JSON.parse(localStorage.getItem(LAST_SPOOL_KEY)!);
    expect(stored).toMatchObject({ brand: 'Polymaker', filament_family_id: 'GFL99', slicer_filament_name: 'Generic PLA', label_weight: 750 });
    expect(JSON.stringify(stored)).not.toContain('Sky Blue');
    expect(stored).not.toHaveProperty('rgba');
    expect(stored).not.toHaveProperty('note');
  });

  it('Copy neither starts from the memory nor writes it', async () => {
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify(remembered));
    const spool = {
      id: 1, material: 'PETG', subtype: '', brand: 'Sunlu', color_name: 'Red', rgba: 'FF0000FF',
      label_weight: 1000, core_weight: 250, core_weight_catalog_id: null, weight_used: 100,
      slicer_filament: '', slicer_filament_name: null, filament_family_id: null, filament_diameter: '1.75',
      created_at: '2025-01-01T00:00:00Z', updated_at: '2025-01-01T00:00:00Z', k_profiles: [],
    } as unknown as InventorySpool;
    render(<SpoolFormModal isOpen onClose={vi.fn()} spool={spool} mode="copy" currencySymbol="$" />);
    await screen.findByRole('heading', { name: 'Copy Spool' });
    expect(screen.queryByText(/Started with your last spool/)).not.toBeInTheDocument();
    submit();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    expect(sent()).toMatchObject({ brand: 'Sunlu', material: 'PETG' });
    expect(JSON.parse(localStorage.getItem(LAST_SPOOL_KEY)!)).toEqual(remembered);
  });

  it('Spoolman: a remembered tare is sent, and a picked Spoolman filament releases it', async () => {
    localStorage.setItem(LAST_SPOOL_SPOOLMAN_KEY, JSON.stringify({ ...remembered, core_weight: 196, location_id: null }));
    vi.mocked(api.getSpoolmanInventoryFilaments).mockResolvedValue([{
      id: 7, name: 'PLA Basic', material: 'PLA', color_hex: 'FF0000', color_name: null,
      vendor: { id: 3, name: 'Bambu Lab' }, weight: 1000, spool_weight: null,
    }] as never);
    const { unmount } = render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" spoolmanMode />);
    await screen.findByText(/Started with your last spool/);
    submit();
    await waitFor(() => expect(api.createSpoolmanInventorySpool).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.createSpoolmanInventorySpool).mock.calls[0][0]).toMatchObject({ core_weight: 196 });
    unmount();

    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" spoolmanMode />);
    await screen.findByText(/Started with your last spool/);
    fireEvent.click(await screen.findByRole('button', { name: /spoolman filament catalog/i }));
    fireEvent.click(await screen.findByText('Bambu Lab – PLA Basic'));
    submit();
    await waitFor(() => expect(api.createSpoolmanInventorySpool).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.createSpoolmanInventorySpool).mock.calls[1][0]).not.toHaveProperty('core_weight');
  });
});

describe('loadLastSpool', () => {
  beforeEach(() => localStorage.clear());

  it('keeps only well-typed fields of its own version', () => {
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify({
      v: 1, brand: 'Elegoo', material: 42, label_weight: -5, core_weight: 0, location_id: 2.5, cost_per_kg: 'x',
    }));
    expect(loadLastSpool('builtin')).toEqual({ brand: 'Elegoo', core_weight: 0 });
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify({ v: 2, brand: 'Elegoo' }));
    expect(loadLastSpool('builtin')).toBeNull();
    localStorage.setItem(LAST_SPOOL_KEY, '{broken');
    expect(loadLastSpool('builtin')).toBeNull();
  });

  it('the two inventories remember apart', () => {
    localStorage.setItem(LAST_SPOOL_KEY, JSON.stringify({ v: 1, brand: 'Elegoo' }));
    expect(loadLastSpool('spoolman')).toBeNull();
  });
});
