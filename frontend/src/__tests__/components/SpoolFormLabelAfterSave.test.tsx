/**
 * «Print a label after saving» in the new-spool form (upstream #3612): offered only
 * when device labels are on and a label printer is adopted, remembered in this
 * browser, and a label that cannot be queued only warns – the spool is saved.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { SpoolFormModal } from '../../components/SpoolFormModal';
import type { InventorySpool, LabelDevice } from '../../api/client';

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
    getLabelDevices: vi.fn().mockResolvedValue([]),
    createLabelJobs: vi.fn().mockResolvedValue([]),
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

import { api } from '../../api/client';
import {
  LABEL_DEVICE_KEY,
  LAST_SPOOL_KEY,
  PRINT_LABEL_AFTER_SAVE_KEY,
} from '../../components/spool-form/constants';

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

const printer = (over: Partial<LabelDevice> = {}) =>
  ({
    id: 5,
    installation_id: 'net:abc',
    name: 'Shelf printer',
    model: 'QL-820NWB',
    enabled: true,
    network: true,
    media: '62',
    ...over,
  }) as LabelDevice;

function clickAdd() {
  const submit = screen
    .getAllByRole('button', { name: /add spool/i })
    .find((btn) => btn.tagName === 'BUTTON' && btn.querySelector('svg.lucide-save'));
  fireEvent.click(submit!);
}

describe('SpoolFormModal – print a label after saving', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.removeItem(LAST_SPOOL_KEY);
    localStorage.removeItem(PRINT_LABEL_AFTER_SAVE_KEY);
    localStorage.removeItem(LABEL_DEVICE_KEY);
    vi.mocked(api.getUiPreferences).mockResolvedValue({ device_labels_enabled: true } as never);
    vi.mocked(api.getLabelDevices).mockResolvedValue([printer()]);
    vi.mocked(api.createSpool).mockResolvedValue({ id: 99 } as never);
    vi.mocked(api.createLabelJobs).mockResolvedValue([{ id: 1 }] as never);
  });

  it('is not offered while device labels are off', async () => {
    vi.mocked(api.getUiPreferences).mockResolvedValue({ device_labels_enabled: false } as never);
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);

    await waitFor(() => expect(api.getUiPreferences).toHaveBeenCalled());
    expect(screen.queryByTestId('print-label-after-save')).not.toBeInTheDocument();
    expect(api.getLabelDevices).not.toHaveBeenCalled();
  });

  it('is not offered without an adopted label printer', async () => {
    vi.mocked(api.getLabelDevices).mockResolvedValue([printer({ enabled: false })]);
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);

    await waitFor(() => expect(api.getLabelDevices).toHaveBeenCalled());
    expect(screen.queryByTestId('print-label-after-save')).not.toBeInTheDocument();
  });

  it('is not offered when editing a spool', async () => {
    render(
      <SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" mode="edit" spool={existingSpool} />,
    );

    await screen.findByRole('button', { name: /save/i });
    expect(screen.queryByTestId('print-label-after-save')).not.toBeInTheDocument();
    expect(api.getLabelDevices).not.toHaveBeenCalled();
  });

  it('prints nothing unless it is ticked', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);
    await screen.findByTestId('print-label-after-save');

    clickAdd();
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    expect(api.createLabelJobs).not.toHaveBeenCalled();
  });

  it('queues the new spool on the printer, leaving the design to it, and remembers the choice', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);
    fireEvent.click(await screen.findByTestId('print-label-after-save'));

    clickAdd();
    await waitFor(() => expect(api.createLabelJobs).toHaveBeenCalledTimes(1));
    const [body] = vi.mocked(api.createLabelJobs).mock.calls[0];
    expect(body).toEqual({ device_id: 5, spools: [{ id: 99 }] });
    expect(body).not.toHaveProperty('template_id');
    expect(localStorage.getItem(PRINT_LABEL_AFTER_SAVE_KEY)).toBe('true');
  });

  it('goes to the printer remembered in this browser', async () => {
    localStorage.setItem(PRINT_LABEL_AFTER_SAVE_KEY, 'true');
    localStorage.setItem(LABEL_DEVICE_KEY, '6');
    vi.mocked(api.getLabelDevices).mockResolvedValue([printer(), printer({ id: 6, name: 'Desk printer' })]);
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} currencySymbol="$" />);

    expect(await screen.findByTestId('print-label-after-save')).toBeChecked();
    expect(screen.getByRole('combobox', { name: /label printer/i })).toHaveValue('6');
    clickAdd();

    await waitFor(() => expect(api.createLabelJobs).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.createLabelJobs).mock.calls[0][0]).toMatchObject({ device_id: 6 });
  });

  it('saves the spool and only warns when the label is refused', async () => {
    const onClose = vi.fn();
    localStorage.setItem(PRINT_LABEL_AFTER_SAVE_KEY, 'true');
    vi.mocked(api.createLabelJobs).mockRejectedValue(new Error('No label design fits the 62 media'));
    render(<SpoolFormModal isOpen={true} onClose={onClose} currencySymbol="$" />);
    await screen.findByTestId('print-label-after-save');

    clickAdd();
    await waitFor(() =>
      expect(mockShowToast).toHaveBeenCalledWith(expect.stringContaining('No label design fits the 62 media'), 'warning'),
    );
    expect(onClose).toHaveBeenCalled();
  });
});
