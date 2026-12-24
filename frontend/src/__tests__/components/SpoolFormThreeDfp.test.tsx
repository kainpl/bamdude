/**
 * 3D Filament Profiles in the spool form (upstream #2981): a lookup fills the
 * form and links the spool, and the link is saved with the spool – on create,
 * edit, copy and in Spoolman mode – but only when it changed. The preset is
 * filled only by our identity: 3DFP's preset id must be a family we know.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { SpoolFormModal } from '../../components/SpoolFormModal';
import type { InventorySpool, ThreeDfpFilament } from '../../api/client';

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: true, requires_setup: false }),
    getSpoolFacets: vi.fn().mockResolvedValue({ categories: [] }),
    getSpoolmanInventoryFilaments: vi.fn().mockResolvedValue([]),
    getSpoolmanSlotAssignments: vi.fn().mockResolvedValue([]),
    getFilamentFamilies: vi.fn().mockResolvedValue([]),
    getFilamentInfo: vi.fn().mockResolvedValue({}),
    triggerFilamentPresetSync: vi.fn().mockResolvedValue({ queued: true }),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    getCloudStatus: vi.fn().mockResolvedValue({ is_authenticated: false }),
    getFilamentPresets: vi.fn().mockResolvedValue([]),
    getSpoolCatalog: vi.fn().mockResolvedValue([]),
    getColorCatalog: vi.fn().mockResolvedValue([]),
    getLocalPresets: vi.fn().mockResolvedValue({ filament: [] }),
    getBuiltinFilaments: vi.fn().mockResolvedValue([]),
    getLocations: vi.fn().mockResolvedValue([]),
    getPrinters: vi.fn().mockResolvedValue([]),
    getSpoolUsageHistory: vi.fn().mockResolvedValue([]),
    createSpool: vi.fn().mockResolvedValue({ id: 99 }),
    bulkCreateSpools: vi.fn().mockResolvedValue([]),
    createSpoolmanInventorySpool: vi.fn().mockResolvedValue({ id: 88 }),
    bulkCreateSpoolmanInventorySpools: vi.fn().mockResolvedValue([]),
    updateSpool: vi.fn().mockResolvedValue({ id: 1 }),
    updateSpoolmanInventorySpool: vi.fn().mockResolvedValue({ id: 42 }),
    saveSpoolKProfiles: vi.fn().mockResolvedValue([]),
    saveSpoolmanKProfiles: vi.fn().mockResolvedValue([]),
    getPresetNozzleRange: vi.fn().mockResolvedValue({ nozzle_temp_min: null, nozzle_temp_max: null, source: null }),
    getAssignments: vi.fn().mockResolvedValue([]),
    getSpoolmanStatus: vi.fn().mockResolvedValue({ enabled: false, connected: false }),
    getThreedfpSpoolLink: vi.fn().mockResolvedValue({ filament_id: null }),
    setThreedfpSpoolLink: vi.fn().mockResolvedValue({ filament_id: null }),
    threedfpStatus: vi.fn().mockResolvedValue({ connected: false, email: null, reconnect: false }),
    threedfpLookup: vi.fn().mockResolvedValue({ results: [] }),
    threedfpGetFilament: vi.fn(),
  },
  ApiError: class ApiError extends Error {
    status: number;
    code: string | null;
    constructor(message: string, status: number, code: string | null = null) {
      super(message);
      this.status = status;
      this.code = code;
    }
  },
}));

vi.mock('../../components/spool-form/types', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/spool-form/types')>();
  return { ...actual, validateForm: vi.fn().mockReturnValue({ isValid: true, errors: {} }) };
});

const mockShowToast = vi.fn();
vi.mock('../../contexts/ToastContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/ToastContext')>();
  return { ...actual, useToast: () => ({ showToast: mockShowToast }) };
});

import { api, ApiError } from '../../api/client';
import { LAST_SPOOL_KEY, LAST_SPOOL_SPOOLMAN_KEY } from '../../components/spool-form/constants';

const existingSpool: InventorySpool = {
  id: 1,
  material: 'PLA',
  cost_per_kg: null,
  purchase_date: null,
  filament_diameter: '1.75',
  lot: null,
  last_scale_weight: null,
  last_weighed_at: null,
  extra_colors: null,
  effect_type: null,
  category: null,
  low_stock_threshold_pct: null,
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
  nozzle_temp_min: null,
  nozzle_temp_max: null,
  note: null,
  added_full: null,
  last_used: null,
  encode_time: null,
  tag_uid: null,
  tray_uuid: null,
  data_origin: null,
  tag_type: null,
  archived_at: null,
  created_at: '2025-01-01T00:00:00Z',
  updated_at: '2025-01-01T00:00:00Z',
  k_profiles: [],
};

const JADE: ThreeDfpFilament = {
  id: 101,
  brand_name: 'Bambu Lab',
  material: 'PLA',
  material_type: 'Matte',
  color: 'Jade White',
  rgb: '#F0F0E8',
  bambu_filament_id: 'GFA01',
  discontinued: false,
  url: 'https://3dfilamentprofiles.com/filament/details/101',
  nominal_weight: 1000,
  spool_weight: 210,
  temp_min: 190,
  temp_max: 230,
  stores: [
    { region: 'eu', price: 24.99, currency: 'EUR', availability: 'in_stock', updated_at: null, url: 'https://3dfp.to/p/35' },
  ],
};

const MATTE_FAMILY = {
  filament_id: 'GFA01',
  ecosystem: 'bambu',
  alias: 'Bambu PLA Matte',
  vendor: 'Bambu Lab',
  filament_type: 'PLA',
  origin: 'system',
};

async function lookUp(query: string) {
  const input = await screen.findByPlaceholderText('Barcode, filament id or link');
  fireEvent.change(input, { target: { value: query } });
  fireEvent.keyDown(input, { key: 'Enter' });
}

function clickAdd() {
  const submit = screen
    .getAllByRole('button', { name: /add spool/i })
    .find((btn) => btn.tagName === 'BUTTON' && btn.querySelector('svg.lucide-save'));
  fireEvent.click(submit!);
}

describe('SpoolFormModal + 3D Filament Profiles', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Add Spool starts from the last spool saved: each test starts empty.
    localStorage.removeItem(LAST_SPOOL_KEY);
    localStorage.removeItem(LAST_SPOOL_SPOOLMAN_KEY);
    vi.mocked(api.threedfpStatus).mockResolvedValue({ connected: true, email: 'me@example.com', reconnect: false });
    vi.mocked(api.threedfpLookup).mockResolvedValue({ results: [JADE] });
    vi.mocked(api.getThreedfpSpoolLink).mockResolvedValue({ filament_id: null });
    vi.mocked(api.getFilamentFamilies).mockResolvedValue([]);
    vi.mocked(api.threedfpGetFilament).mockImplementation(async (id: number) => ({ ...JADE, id }));
  });

  it('fills the form from a lookup, takes a preset we know, and links the new spool', async () => {
    vi.mocked(api.getFilamentFamilies).mockImplementation(async (q?: string) => (q === 'GFA01' ? [MATTE_FAMILY] : []));
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);
    await lookUp('4019238055001');

    await waitFor(() => expect(screen.getByText('Bambu Lab PLA Matte Jade White')).toBeInTheDocument());
    expect(api.threedfpLookup).toHaveBeenCalledWith('4019238055001');
    expect(screen.getByRole('link', { name: /reorder/i })).toHaveAttribute('href', 'https://3dfp.to/p/35');

    clickAdd();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    const [payload] = vi.mocked(api.createSpool).mock.calls[0] as unknown as [Record<string, unknown>];
    expect(payload).toMatchObject({
      brand: 'Bambu Lab',
      material: 'PLA',
      subtype: 'Matte',
      color_name: 'Jade White',
      rgba: 'F0F0E8FF',
      label_weight: 1000,
      core_weight: 210,
      slicer_filament: 'GFA01',
    });
    await waitFor(() => expect(api.setThreedfpSpoolLink).toHaveBeenCalledWith('inventory', 99, 101));
  });

  it('saves the link of a lookup that answers in the same moment as the save', async () => {
    let answerLookup: (value: { results: ThreeDfpFilament[] }) => void = () => undefined;
    let answerCreate: (value: { id: number }) => void = () => undefined;
    vi.mocked(api.threedfpLookup).mockReturnValue(new Promise((resolve) => { answerLookup = resolve; }));
    vi.mocked(api.createSpool).mockReturnValueOnce(new Promise((resolve) => { answerCreate = resolve as typeof answerCreate; }) as never);
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);
    await lookUp('101');
    clickAdd();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));

    // Both answers land before React renders again: the save must not read the
    // link from the render that sent it.
    await act(async () => {
      answerLookup({ results: [JADE] });
      for (let turn = 0; turn < 10; turn++) await Promise.resolve();
      answerCreate({ id: 99 });
      for (let turn = 0; turn < 20; turn++) await Promise.resolve();
    });
    await waitFor(() => expect(api.setThreedfpSpoolLink).toHaveBeenCalledWith('inventory', 99, 101));
  });

  it('takes no preset whose id is not a family we know', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);
    await lookUp('101');
    await waitFor(() => expect(screen.getByText('Bambu Lab PLA Matte Jade White')).toBeInTheDocument());
    expect(api.getFilamentFamilies).toHaveBeenCalledWith('GFA01', 200);

    clickAdd();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    const [payload] = vi.mocked(api.createSpool).mock.calls[0] as unknown as [Record<string, unknown>];
    expect(payload.slicer_filament).not.toBe('GFA01');
    expect(payload.brand).toBe('Bambu Lab');
  });

  it('keeps a preset the spool already has', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="edit" currencySymbol="$" />);
    await lookUp('101');
    await waitFor(() => expect(screen.getByText('Bambu Lab PLA Matte Jade White')).toBeInTheDocument());
    // The spool has a preset: nothing is asked of the family catalogue.
    expect(api.getFilamentFamilies).not.toHaveBeenCalledWith('GFA01', 200);

    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    await waitFor(() => expect(api.updateSpool).toHaveBeenCalledTimes(1));
    const [, payload] = vi.mocked(api.updateSpool).mock.calls[0] as unknown as [number, Record<string, unknown>];
    // An edit sends what changed: the preset is not among it.
    expect(payload.slicer_filament ?? 'GFL99').toBe('GFL99');
    expect(payload.brand).toBe('Bambu Lab');
    await waitFor(() => expect(api.setThreedfpSpoolLink).toHaveBeenCalledWith('inventory', 1, 101));
  });

  it('lets the person pick when a barcode matches several filaments', async () => {
    const black = { ...JADE, id: 102, color: 'Black', stores: [], nominal_weight: null };
    vi.mocked(api.threedfpLookup).mockResolvedValue({ results: [{ ...JADE, stores: [], nominal_weight: null }, black] });
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);
    await lookUp('4019238055001');

    fireEvent.click(await screen.findByRole('button', { name: 'Bambu Lab PLA Matte Black' }));

    // A barcode answers summaries: the chosen one is fetched in full.
    await waitFor(() => expect(api.threedfpGetFilament).toHaveBeenCalledWith(102));
    await screen.findByRole('button', { name: /unlink/i });
    clickAdd();
    await waitFor(() => expect(api.setThreedfpSpoolLink).toHaveBeenCalledWith('inventory', 99, 102));
  });

  it('saves nothing when the link was left alone', async () => {
    vi.mocked(api.getThreedfpSpoolLink).mockResolvedValue({ filament_id: 101 });
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="edit" currencySymbol="$" />);
    await waitFor(() => expect(screen.getByText('Bambu Lab PLA Matte Jade White')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    await waitFor(() => expect(api.updateSpool).toHaveBeenCalledTimes(1));
    expect(api.setThreedfpSpoolLink).not.toHaveBeenCalled();
  });

  it('unlinks an edited spool', async () => {
    vi.mocked(api.getThreedfpSpoolLink).mockResolvedValue({ filament_id: 101 });
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="edit" currencySymbol="$" />);

    fireEvent.click(await screen.findByRole('button', { name: /unlink/i }));
    fireEvent.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => expect(api.setThreedfpSpoolLink).toHaveBeenCalledWith('inventory', 1, null));
  });

  it('gives a copy the link of the spool it copies', async () => {
    vi.mocked(api.getThreedfpSpoolLink).mockResolvedValue({ filament_id: 101 });
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="copy" currencySymbol="$" />);
    await waitFor(() => expect(api.getThreedfpSpoolLink).toHaveBeenCalledWith('inventory', 1));
    await screen.findByRole('button', { name: /unlink/i });

    const copy = screen
      .getAllByRole('button', { name: /copy spool/i })
      .find((btn) => btn.tagName === 'BUTTON' && btn.querySelector('svg'));
    fireEvent.click(copy!);

    await waitFor(() => expect(api.setThreedfpSpoolLink).toHaveBeenCalledWith('inventory', 99, 101));
  });

  it('links a Spoolman spool through the Spoolman inventory', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" spoolmanMode={true} />);
    await lookUp('101');
    await waitFor(() => expect(screen.getByText('Bambu Lab PLA Matte Jade White')).toBeInTheDocument());

    clickAdd();
    await waitFor(() => expect(api.createSpoolmanInventorySpool).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(api.setThreedfpSpoolLink).toHaveBeenCalledWith('spoolman', 88, 101));
  });

  it('shows only the link to a viewer who has not connected', async () => {
    vi.mocked(api.threedfpStatus).mockResolvedValue({ connected: false, email: null, reconnect: false });
    vi.mocked(api.getThreedfpSpoolLink).mockResolvedValue({ filament_id: 101 });
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="edit" currencySymbol="$" />);

    expect(await screen.findByText('Linked to 3D Filament Profiles filament #101')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /view on 3d filament profiles/i })).toHaveAttribute(
      'href',
      'https://3dfilamentprofiles.com/filament/details/101',
    );
    expect(screen.queryByPlaceholderText('Barcode, filament id or link')).not.toBeInTheDocument();
    expect(api.threedfpGetFilament).not.toHaveBeenCalled();
  });

  it("says the server's own words when a lookup is refused", async () => {
    vi.mocked(api.threedfpLookup).mockRejectedValue(
      new ApiError('3D Filament Profiles asks to wait before the next request.', 429, 'threedfp_rate_limited'),
    );
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);
    await lookUp('101');

    expect(await screen.findByText('3D Filament Profiles asks to wait before the next request.')).toBeInTheDocument();
    expect(api.setThreedfpSpoolLink).not.toHaveBeenCalled();
  });
});
