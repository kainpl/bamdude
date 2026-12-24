/**
 * Tests for the SpoolFormModal weightTouched behavior.
 *
 * Verifies that weight_used is only included in the PATCH payload when the user
 * explicitly changes the remaining weight field. This prevents stale React Query
 * cache values from overwriting usage-tracked weight data on the backend.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { SpoolFormModal } from '../../components/SpoolFormModal';
import type { InventorySpool } from '../../api/client';
import type { PrinterWithCalibrations } from '../../components/spool-form/types';

// Mock the API client
vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    // The spool's 3D Filament Profiles link (upstream #2981): none here.
    getThreedfpSpoolLink: vi.fn().mockResolvedValue({ filament_id: null }),
    threedfpStatus: vi.fn().mockResolvedValue({ connected: false, email: null, reconnect: false }),
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    getSpoolFacets: vi.fn().mockResolvedValue({ categories: [] }),
    getSpoolmanInventoryFilaments: vi.fn().mockResolvedValue([]),
    getSpoolmanSlotAssignments: vi.fn().mockResolvedValue([]),
    updateSpoolmanInventorySpool: vi.fn().mockResolvedValue({ id: 1 }),
    getFilamentFamilies: vi.fn().mockResolvedValue([]),
    getFilamentInfo: vi.fn().mockResolvedValue({}),
    getPresetNozzleRange: vi.fn().mockResolvedValue({ nozzle_temp_min: null, nozzle_temp_max: null, source: null }),
    triggerFilamentPresetSync: vi.fn().mockResolvedValue({ queued: true }),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: false }),
    getCloudStatus: vi.fn().mockResolvedValue({ is_authenticated: false }),
    getFilamentPresets: vi.fn().mockResolvedValue([]),
    getSpoolCatalog: vi.fn().mockResolvedValue([]),
    getColorCatalog: vi.fn().mockResolvedValue([]),
    getLocalPresets: vi.fn().mockResolvedValue({ filament: [] }),
    getBuiltinFilaments: vi.fn().mockResolvedValue([]),
    getLocations: vi.fn().mockResolvedValue([]),
    getPrinters: vi.fn().mockResolvedValue([]),
    getSpoolUsageHistory: vi.fn().mockResolvedValue([]),
    createSpoolmanInventorySpool: vi.fn().mockResolvedValue({ id: 99 }),
    bulkCreateSpoolmanInventorySpools: vi.fn().mockResolvedValue([{ id: 99 }, { id: 100 }]),
    createSpool: vi.fn().mockResolvedValue({ id: 99 }),
    updateSpool: vi.fn().mockResolvedValue({ id: 1 }),
    saveSpoolKProfiles: vi.fn().mockResolvedValue([]),
    getAssignments: vi.fn().mockResolvedValue([]),
    getSpoolmanStatus: vi.fn().mockResolvedValue({ enabled: false, connected: false }),
    getSpoolsPaged: vi.fn().mockResolvedValue({ items: [], meta: { total: 0, current_page: 1, per_page: 0, last_page: 1 } }),
    linkTagToSpool: vi.fn().mockResolvedValue({ id: 73 }),
  },
}));

// Mock validateForm so we can bypass validation for the create-mode test
// (editing tests pass validation naturally since the spool has material + slicer_filament)
vi.mock('../../components/spool-form/types', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/spool-form/types')>();
  return {
    ...actual,
    validateForm: vi.fn().mockReturnValue({ isValid: true, errors: {} }),
  };
});

// Mock the toast context
const mockShowToast = vi.fn();
vi.mock('../../contexts/ToastContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/ToastContext')>();
  return {
    ...actual,
    useToast: () => ({ showToast: mockShowToast }),
  };
});

import { api } from '../../api/client';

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

describe('SpoolFormModal hand-weight lock', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  const open = async (spool: InventorySpool) => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={spool} currencySymbol="$" />);
    await waitFor(() => expect(screen.getByText('Edit Spool')).toBeInTheDocument());
  };
  const save = async () => {
    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    await waitFor(() => expect(api.updateSpool).toHaveBeenCalledTimes(1));
    return vi.mocked(api.updateSpool).mock.calls[0][1];
  };
  const UNLOCK = 'Let the AMS weight sync update this spool again';

  it('offers no unlock for a spool whose weight was never entered by hand', async () => {
    await open(existingSpool);

    expect(screen.queryByLabelText(UNLOCK)).not.toBeInTheDocument();
    expect(await save()).not.toHaveProperty('weight_locked');
  });

  it('leaves the lock alone unless the operator ticks the unlock', async () => {
    await open({ ...existingSpool, weight_locked: true });

    expect(screen.getByLabelText(UNLOCK)).not.toBeChecked();
    expect(await save()).not.toHaveProperty('weight_locked');
  });

  it('releases the lock, and sends no weight with it', async () => {
    await open({ ...existingSpool, weight_locked: true });

    fireEvent.click(screen.getByLabelText(UNLOCK));
    const payload = await save();

    expect(payload).toHaveProperty('weight_locked', false);
    expect(payload).not.toHaveProperty('weight_used');
  });

  it('a weight entered now withdraws the unlock: it is a new hand measurement', async () => {
    await open({ ...existingSpool, weight_locked: true });

    fireEvent.click(screen.getByLabelText(UNLOCK));
    const remainingInput = screen.getByDisplayValue('700');
    fireEvent.change(remainingInput, { target: { value: '500' } });
    fireEvent.blur(remainingInput);
    const payload = await save();

    expect(screen.queryByLabelText(UNLOCK)).not.toBeInTheDocument();
    expect(payload).toHaveProperty('weight_used', 500);
    expect(payload).not.toHaveProperty('weight_locked');
  });
});

describe('SpoolFormModal weightTouched', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('excludes weight_used from PATCH when editing without changing weight', async () => {
    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={existingSpool}
        currencySymbol="$"
      />
    );

    // Wait for the modal to render with the edit title
    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });

    // Click Save without touching the weight field
    const saveButton = screen.getByRole('button', { name: /save/i });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(api.updateSpool).toHaveBeenCalledTimes(1);
    });

    const [spoolId, payload] = vi.mocked(api.updateSpool).mock.calls[0];
    expect(spoolId).toBe(1);
    // weight_used must NOT be present in the payload
    expect(payload).not.toHaveProperty('weight_used');
    // Other fields should still be present
    expect(payload).toHaveProperty('material', 'PLA');
    expect(payload).toHaveProperty('label_weight', 1000);
  });

  it('includes weight_used in PATCH when editing and changing remaining weight', async () => {
    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={existingSpool}
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });

    // The remaining weight is (label_weight - weight_used) = 1000 - 300 = 700.
    // The input is a number input displaying 700. Find it by its displayed value.
    const remainingInput = screen.getByDisplayValue('700');
    expect(remainingInput).toBeInTheDocument();

    // Change the remaining weight from 700 to 500 (weight_used becomes 1000 - 500 = 500)
    fireEvent.change(remainingInput, { target: { value: '500' } });
    // Blur triggers updateField('weight_used', ...) which sets weightTouched
    fireEvent.blur(remainingInput);

    // Click Save
    const saveButton = screen.getByRole('button', { name: /save/i });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(api.updateSpool).toHaveBeenCalledTimes(1);
    });

    const [spoolId, payload] = vi.mocked(api.updateSpool).mock.calls[0];
    expect(spoolId).toBe(1);
    // weight_used MUST be present since the user changed the weight
    expect(payload).toHaveProperty('weight_used', 500);
  });

  it('includes weight_used when creating a new spool', async () => {
    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        currencySymbol="$"
      />
    );

    // Wait for the modal to render with the create title
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Add Spool' })).toBeInTheDocument();
    });

    // Click the submit button (validation is mocked to always pass).
    // The default form data has weight_used=0, and for create mode the condition
    //   if (!isEditing || weightTouched) { data.weight_used = formData.weight_used; }
    // always includes weight_used since isEditing is false.
    // The submit button also says "Add Spool" - use getAllByText and pick the button.
    const addButtons = screen.getAllByRole('button', { name: /add spool/i });
    const submitButton = addButtons.find(btn => btn.tagName === 'BUTTON' && btn.querySelector('svg.lucide-save'));
    expect(submitButton).toBeTruthy();
    fireEvent.click(submitButton!);

    await waitFor(() => {
      expect(api.createSpool).toHaveBeenCalledTimes(1);
    });

    const [payload] = vi.mocked(api.createSpool).mock.calls[0];
    // weight_used MUST be included for new spools (default value 0)
    expect(payload).toHaveProperty('weight_used', 0);
  });

  it('preserves core_weight_catalog_id when editing other fields', async () => {
    const spoolWithCatalogId: InventorySpool = {
      ...existingSpool,
      core_weight_catalog_id: 5,
    };

    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={spoolWithCatalogId}
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });

    // Change the note field (unrelated to catalog ID)
    const noteInputs = screen.getAllByPlaceholderText(/note/i);
    expect(noteInputs.length).toBeGreaterThan(0);
    fireEvent.change(noteInputs[0], { target: { value: 'Updated note' } });

    // Click Save
    const saveButton = screen.getByRole('button', { name: /save/i });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(api.updateSpool).toHaveBeenCalledTimes(1);
    });

    const [spoolId, payload] = vi.mocked(api.updateSpool).mock.calls[0];
    expect(spoolId).toBe(1);
    // core_weight_catalog_id MUST be preserved when editing other fields
    expect(payload).toHaveProperty('core_weight_catalog_id', 5);
    // Other changes should also be present
    expect(payload).toHaveProperty('note', 'Updated note');
  });

  it('includes core_weight_catalog_id when selecting from catalog', async () => {
    const mockCatalog = [
      { id: 1, name: 'Generic 250g', weight: 250, is_default: false },
      { id: 2, name: 'Bambu Lab 250g', weight: 250, is_default: false },
      { id: 3, name: 'Standard 300g', weight: 300, is_default: false },
    ];

    vi.mocked(api.getSpoolCatalog).mockResolvedValue(mockCatalog);

    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Add Spool' })).toBeInTheDocument();
    });

    // Wait for catalog to load
    await waitFor(() => {
      expect(api.getSpoolCatalog).toHaveBeenCalled();
    });

    // Click on the empty spool weight field to open dropdown
    const weightInputs = screen.getAllByPlaceholderText(/search/i);
    const weightPicker = weightInputs.find(input =>
      input.getAttribute('placeholder')?.toLowerCase().includes('spool')
    );
    expect(weightPicker).toBeTruthy();
    fireEvent.focus(weightPicker!);

    // Click on "Bambu Lab 250g" option
    const bambuOption = await screen.findByText('Bambu Lab 250g');
    fireEvent.click(bambuOption);

    // Click the add spool button
    const addButtons = screen.getAllByRole('button', { name: /add spool/i });
    const submitButton = addButtons.find(btn => btn.tagName === 'BUTTON' && btn.querySelector('svg.lucide-save'));
    expect(submitButton).toBeTruthy();
    fireEvent.click(submitButton!);

    await waitFor(() => {
      expect(api.createSpool).toHaveBeenCalledTimes(1);
    });

    const [payload] = vi.mocked(api.createSpool).mock.calls[0];
    // Both weight AND catalog ID should be sent
    expect(payload).toHaveProperty('core_weight', 250);
    expect(payload).toHaveProperty('core_weight_catalog_id', 2); // ID of "Bambu Lab 250g"
  });

  it('preserves cost_per_kg when editing spool', async () => {
    const spoolWithCost: InventorySpool = {
      ...existingSpool,
      cost_per_kg: 25.50,
    };

    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={spoolWithCost}
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });

    // Click Save without changing cost
    const saveButton = screen.getByRole('button', { name: /save/i });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(api.updateSpool).toHaveBeenCalledTimes(1);
    });

    const [spoolId, payload] = vi.mocked(api.updateSpool).mock.calls[0];
    expect(spoolId).toBe(1);
    // cost_per_kg should be preserved in the update payload
    expect(payload).toHaveProperty('cost_per_kg', 25.50);
  });

  it('sends null cost_per_kg when spool has no cost', async () => {
    const spoolWithoutCost: InventorySpool = {
      ...existingSpool,
      cost_per_kg: null,
    };

    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={spoolWithoutCost}
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });

    const saveButton = screen.getByRole('button', { name: /save/i });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(api.updateSpool).toHaveBeenCalledTimes(1);
    });

    const [, payload] = vi.mocked(api.updateSpool).mock.calls[0];
    // cost_per_kg should be null when not set
    expect(payload).toHaveProperty('cost_per_kg', null);
  });

  it('displays correct catalog name when duplicates exist', async () => {
    const spoolWithCatalogId: InventorySpool = {
      ...existingSpool,
      core_weight: 250,
      core_weight_catalog_id: 2, // "Bambu Lab 250g", not the first match
    };

    const mockCatalog = [
      { id: 1, name: 'Generic 250g', weight: 250, is_default: false },
      { id: 2, name: 'Bambu Lab 250g', weight: 250, is_default: false },
      { id: 3, name: 'Standard 300g', weight: 300, is_default: false },
    ];

    vi.mocked(api.getSpoolCatalog).mockResolvedValue(mockCatalog);

    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={spoolWithCatalogId}
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });

    // Wait for catalog to load
    await waitFor(() => {
      expect(api.getSpoolCatalog).toHaveBeenCalled();
    });

    // Should display "Bambu Lab 250g" (by ID), not "Generic 250g" (first match by weight)
    await waitFor(() => {
      const weightInputs = screen.getAllByDisplayValue(/250|Bambu/i);
      const bambuFound = weightInputs.some(input =>
        (input as HTMLInputElement).value === 'Bambu Lab 250g' ||
        input.getAttribute('value') === 'Bambu Lab 250g'
      );
      expect(bambuFound).toBeTruthy();
    });
  });
});

/* B.copy-filament follow-up — port of upstream's `SpoolFormModal copy mode`
 * test block (commit 6a130c09). Verifies the three contract guarantees of
 * copy mode that the live code at SpoolFormModal.tsx makes:
 *  1. The header title is "Copy Spool" (not "Edit Spool" or "Add Spool").
 *  2. Saving fires api.createSpool, never api.updateSpool — even though
 *     `spool` is truthy. The bug-prone shape would be `isEditing = !!spool`,
 *     which our `mode`-prop-driven implementation specifically avoids.
 *  3. weight_used in the create payload is reset to 0, regardless of how
 *     much the source spool had used — copy is a "new fresh roll" gesture.
 */
describe('SpoolFormModal copy mode', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows "Copy Spool" as the modal title when spool and mode="copy" are passed', async () => {
    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={existingSpool}
        mode="copy"
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Copy Spool' })).toBeInTheDocument();
    });
  });

  it('offers its own Quantity in copy mode instead of the Quick Add toggle', async () => {
    // Copy batch-clones N fresh spools (usage fields stay cleared) through its
    // own Quantity, and the button names the count (upstream #3748); the Quick
    // Add toggle is for adding only.
    render(
      <SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="copy" currencySymbol="$" />
    );
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Copy Spool' })).toBeInTheDocument();
    });
    expect(screen.queryByText('Quick Add (Stock)')).not.toBeInTheDocument();
    expect(screen.getByText('Quantity')).toBeInTheDocument();
  });

  it('hides the Quick Add (batch) toggle in edit mode', async () => {
    render(
      <SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="edit" currencySymbol="$" />
    );
    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });
    expect(screen.queryByText('Quick Add (Stock)')).not.toBeInTheDocument();
  });

  it('calls api.createSpool (not api.updateSpool) when saving in copy mode', async () => {
    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={existingSpool}
        mode="copy"
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Copy Spool' })).toBeInTheDocument();
    });

    // The footer save button label is "Copy Spool" in copy mode — find
    // the <button> (not the <h2> heading) that carries the matching name.
    const saveBtn = screen.getAllByRole('button', { name: /copy spool/i })
      .find(btn => btn.tagName === 'BUTTON' && btn.querySelector('svg'));
    expect(saveBtn).toBeTruthy();
    fireEvent.click(saveBtn!);

    await waitFor(() => {
      expect(api.createSpool).toHaveBeenCalledTimes(1);
    });
    expect(api.updateSpool).not.toHaveBeenCalled();
  });

  it('resets weight_used to 0 in the create payload when copying a spool with non-zero usage', async () => {
    // existingSpool has weight_used: 300 — copy mode must reset it to 0.
    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={existingSpool}
        mode="copy"
        currencySymbol="$"
      />
    );

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Copy Spool' })).toBeInTheDocument();
    });

    const saveBtn = screen.getAllByRole('button', { name: /copy spool/i })
      .find(btn => btn.tagName === 'BUTTON' && btn.querySelector('svg'));
    expect(saveBtn).toBeTruthy();
    fireEvent.click(saveBtn!);

    await waitFor(() => {
      expect(api.createSpool).toHaveBeenCalledTimes(1);
    });

    const [payload] = vi.mocked(api.createSpool).mock.calls[0];
    expect((payload as Record<string, unknown>).weight_used).toBe(0);
  });
});

/**
 * Saving the PA tab re-sends the profile that was linked, of ITS nozzle.
 *
 * The printer numbers its calibration table per nozzle diameter, so a spool
 * linked to index 3 of the 0.6 mm table sits next to an unrelated index 3 of
 * the 0.4 mm table. The save looked the index up alone and re-linked whichever
 * came first — an untouched 0.6 mm link came back as the 0.4 mm profile.
 */
describe('SpoolFormModal PA profiles per nozzle', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('re-sends the linked 0.6 mm profile, not the 0.4 mm one under the same index', async () => {
    const spool: InventorySpool = {
      ...existingSpool,
      k_profiles: [
        {
          id: 5,
          spool_id: 1,
          printer_id: 1,
          extruder: 0,
          nozzle_diameter: '0.6',
          nozzle_type: 'standard',
          k_value: 0.03,
          name: 'PLA 0.6',
          cali_idx: 3,
          setting_id: null,
          auto_linked: false,
          created_at: '2025-01-01T00:00:00Z',
        },
      ],
    };
    const cal = (k: number, nozzle: string) => ({
      cali_idx: 3,
      filament_id: 'GFL99',
      setting_id: '',
      name: `PLA ${nozzle}`,
      k_value: k,
      n_coef: 0,
      extruder_id: 0,
      nozzle_diameter: nozzle,
      nozzle_flow: 'standard',
    });
    const withCalibrations = [
      { printer: { id: 1, name: 'X1C', connected: true }, calibrations: [cal(0.02, '0.4'), cal(0.03, '0.6')] },
    ] as unknown as PrinterWithCalibrations[];

    render(
      <SpoolFormModal
        isOpen={true}
        onClose={vi.fn()}
        spool={spool}
        currencySymbol="$"
        printersWithCalibrations={withCalibrations}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Edit Spool')).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => {
      expect(api.saveSpoolKProfiles).toHaveBeenCalledTimes(1);
    });
    const [, profiles] = vi.mocked(api.saveSpoolKProfiles).mock.calls[0];
    expect(profiles).toEqual([
      expect.objectContaining({ printer_id: 1, extruder: 0, nozzle_diameter: '0.6', k_value: 0.03, cali_idx: 3 }),
    ]);
  });
});

describe('SpoolFormModal Clear RFID Tag (upstream #3109)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  // A Bambu Lab spool is linked by its 32-char tray UUID and carries no tag_uid;
  // in Spoolman mode that is every Bambu spool synced from the AMS.
  const uuidOnly: InventorySpool = { ...existingSpool, tag_uid: null, tray_uuid: 'A1B2C3D4E5F60718293A4B5C6D7E8F90' };

  it('is enabled for a spool linked by its tray UUID alone, and clears both identifiers', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={uuidOnly} currencySymbol="$" />);
    const clear = await screen.findByRole('button', { name: /clear rfid tag/i });
    expect(clear).toBeEnabled();

    fireEvent.click(clear);

    await waitFor(() => expect(api.updateSpool).toHaveBeenCalledTimes(1));
    const [, payload] = vi.mocked(api.updateSpool).mock.calls[0];
    expect(payload).toMatchObject({ tag_uid: null, tray_uuid: null });
  });

  it('stays disabled for a spool with no identifier at all', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} currencySymbol="$" />);
    expect(await screen.findByRole('button', { name: /clear rfid tag/i })).toBeDisabled();
  });
});

describe('SpoolFormModal — Move Tag (upstream #3658)', () => {
  const tagged = {
    ...existingSpool,
    id: 61,
    material: 'PETG',
    rgba: '179CB0FF',
    tag_uid: 'AABBCCDD11223344',
    tray_uuid: 'AABBCCDDEEFF4011AABBCCDDEEFF0011',
    tag_type: 'bambulab',
    data_origin: 'rfid_linked',
  } as InventorySpool;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getSpoolmanStatus).mockResolvedValue({ enabled: false, connected: false } as never);
  });

  it('moves the tag, and the slot it holds, to the spool picked; the form stays open', async () => {
    vi.mocked(api.getAssignments).mockResolvedValue([
      { id: 1, spool_id: 61, printer_id: 3, ams_id: 0, tray_id: 1 },
    ] as never);
    const other = { ...tagged, id: 73, tag_uid: null, tray_uuid: null, tag_type: null, data_origin: null, weight_used: 175, archived_at: null };
    vi.mocked(api.getSpoolsPaged).mockResolvedValue({
      items: [tagged, other],
      meta: { total: 2, current_page: 1, per_page: 2, last_page: 1 },
    } as never);
    const onClose = vi.fn();
    render(<SpoolFormModal isOpen={true} onClose={onClose} spool={tagged} mode="edit" currencySymbol="$" />);

    const trigger = await screen.findByRole('button', { name: 'Move Tag…' });
    await waitFor(() => expect(trigger).toBeEnabled());
    trigger.focus();
    fireEvent.click(trigger);
    await screen.findByText(/already booked to #61 stays with #61/);
    // Esc closes the chooser only, and gives focus back to its button.
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByText(/already booked to #61/)).toBeNull());
    expect(onClose).not.toHaveBeenCalled();
    await waitFor(() => expect(trigger).toHaveFocus());

    fireEvent.click(trigger);
    fireEvent.click(await screen.findByRole('radio'));
    fireEvent.click(screen.getByRole('button', { name: 'Move to #73' }));

    await waitFor(() =>
      expect(api.linkTagToSpool).toHaveBeenCalledWith(73, {
        tag_uid: 'AABBCCDD11223344',
        tray_uuid: 'AABBCCDDEEFF4011AABBCCDDEEFF0011',
        tag_type: 'bambulab',
        data_origin: 'rfid_linked',
        move: true,
        source_spool_id: 61,
        printer_id: 3,
        ams_id: 0,
        tray_id: 1,
      }),
    );
    await waitFor(() => expect(screen.queryByText(/already booked to #61/)).toBeNull());
    expect(onClose).not.toHaveBeenCalled();
    // The tag is gone from this spool: nothing more to move or clear here.
    expect(screen.queryByRole('button', { name: 'Move Tag…' })).toBeNull();
    expect(screen.getByRole('button', { name: /clear rfid tag/i })).toBeDisabled();
  });

  it('is not offered in Spoolman mode', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={tagged} mode="edit" currencySymbol="$" spoolmanMode={true} />);

    await screen.findByRole('button', { name: /clear rfid tag/i });
    expect(screen.queryByRole('button', { name: 'Move Tag…' })).not.toBeInTheDocument();
  });

  it('is not offered for a spool with no tag', async () => {
    render(<SpoolFormModal isOpen={true} onClose={vi.fn()} spool={existingSpool} mode="edit" currencySymbol="$" />);

    await screen.findByRole('button', { name: /clear rfid tag/i });
    await waitFor(() => expect(api.getSpoolmanStatus).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: 'Move Tag…' })).not.toBeInTheDocument();
  });
});

describe('SpoolFormModal preset identity', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  function openPresetSpool(spool: InventorySpool, mode: 'edit' | 'copy' = 'edit', spoolmanMode = false) {
    return render(<SpoolFormModal
      isOpen onClose={vi.fn()} spool={spool} mode={mode} currencySymbol="$" spoolmanMode={spoolmanMode}
    />);
  }

  function savePresetSpool() {
    fireEvent.click(screen.getByRole('button', { name: /save/i }));
  }

  it('keeps the stored preset when the family search is used without choosing a result', async () => {
    const spool = { ...existingSpool, slicer_filament_name: 'My saved PLA' };
    openPresetSpool(spool);
    const picker = screen.getByText('My saved PLA').closest('button')!;
    fireEvent.focus(picker);
    fireEvent.click(picker);
    const search = await screen.findByPlaceholderText(/search families/i);
    fireEvent.change(search, { target: { value: 'temporary search' } });
    fireEvent.blur(search);
    fireEvent.mouseDown(document.body);

    expect(picker).toHaveTextContent('My saved PLA');
    savePresetSpool();
    await waitFor(() => expect(api.updateSpool).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(api.updateSpool).mock.calls[0][1];
    expect(payload).not.toHaveProperty('slicer_filament');
    expect(payload).not.toHaveProperty('slicer_filament_name');
    expect(payload).not.toHaveProperty('filament_family_id');
  });

  it.each([null, 'GFA00'])('removes the current link and legacy fields for family=%s', async (family) => {
    const modal = openPresetSpool({ ...existingSpool, filament_family_id: family });
    fireEvent.click(await screen.findByRole('button', { name: 'Clear filament family or preset' }));
    expect(screen.queryByRole('button', { name: 'Clear filament family or preset' })).not.toBeInTheDocument();
    savePresetSpool();
    await waitFor(() => expect(api.updateSpool).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(api.updateSpool).mock.calls[0][1];
    expect(payload).toMatchObject({ filament_family_id: null, slicer_filament: null, slicer_filament_name: null });
    modal.unmount();

    openPresetSpool({ ...existingSpool, filament_family_id: null, slicer_filament: null, slicer_filament_name: null });
    expect(screen.getByText(/link a filament family/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Clear filament family or preset' })).not.toBeInTheDocument();
  });

  const catalogOnlySpool = {
    ...existingSpool,
    filament_family_id: null,
    slicer_filament: null,
    slicer_filament_name: 'PLA Basic',
    stored_slicer_filament_name: null,
  };

  it.each([null, 'GFL99'])('clears a stored Spoolman preset with code=%s and reopens without it', async (code) => {
    const spool = {
      ...catalogOnlySpool,
      slicer_filament: code,
      slicer_filament_name: 'Legacy PLA',
      stored_slicer_filament_name: 'Legacy PLA',
    };
    const modal = openPresetSpool(spool, 'edit', true);
    expect(screen.getByText('Legacy PLA')).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Clear filament family or preset' }));
    savePresetSpool();
    await waitFor(() => expect(api.updateSpoolmanInventorySpool).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.updateSpoolmanInventorySpool).mock.calls[0][1]).toMatchObject({
      filament_family_id: null, slicer_filament: null, slicer_filament_name: null,
    });
    modal.unmount();

    openPresetSpool(catalogOnlySpool, 'edit', true);
    expect(screen.getByText(/link a filament family/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Clear filament family or preset' })).not.toBeInTheDocument();
  });

  it.each([
    { quantity: 1, title: 'leaves a catalog-only name behind', storedName: null, clear: false, expectedName: null },
    { quantity: 1, title: 'preserves a saved catalog-matching name', storedName: 'PLA Basic', clear: false, expectedName: 'PLA Basic' },
    { quantity: 1, title: 'clears the copied name on request', storedName: 'My PLA', clear: true, expectedName: null },
    { quantity: 2, title: 'leaves a catalog-only name behind', storedName: null, clear: false, expectedName: null },
    { quantity: 2, title: 'preserves a saved catalog-matching name', storedName: 'PLA Basic', clear: false, expectedName: 'PLA Basic' },
    { quantity: 2, title: 'clears the copied name on request', storedName: 'My PLA', clear: true, expectedName: null },
  ])('Spoolman Copy Spool with quantity $quantity $title', async ({ quantity, storedName, clear, expectedName }) => {
    vi.mocked(api.getSpoolmanInventoryFilaments).mockResolvedValueOnce([{
      id: 7, name: 'PLA Basic', material: 'PLA', color_hex: 'FF0000', color_name: null,
      vendor: { id: 3, name: 'Bambu Lab' }, weight: 1000, spool_weight: null,
    }]);
    const spool = {
      ...catalogOnlySpool,
      slicer_filament_name: storedName ?? catalogOnlySpool.slicer_filament_name,
      stored_slicer_filament_name: storedName,
    };
    openPresetSpool(spool, 'copy', true);
    const clearButton = screen.queryByRole('button', { name: 'Clear filament family or preset' });
    if (clear) {
      expect(clearButton).toBeInTheDocument();
      fireEvent.click(clearButton!);
    } else if (storedName === null) {
      expect(clearButton).not.toBeInTheDocument();
    }
    fireEvent.click(await screen.findByRole('button', { name: /spoolman filament catalog/i }));
    fireEvent.click(await screen.findByText('Bambu Lab – PLA Basic'));
    if (quantity > 1) {
      const quantityInput = screen.getByText('Quantity').parentElement!.querySelector('input')!;
      fireEvent.change(quantityInput, { target: { value: String(quantity) } });
      fireEvent.blur(quantityInput);
    }
    fireEvent.click(screen.getByRole('button', { name: quantity > 1 ? `Create ${quantity} copies` : 'Copy Spool' }));
    const expected = expect.objectContaining({
      spoolman_filament_id: 7, filament_family_id: null, slicer_filament: null, slicer_filament_name: expectedName,
    });
    if (quantity === 1) {
      await waitFor(() => expect(api.createSpoolmanInventorySpool).toHaveBeenCalledWith(expected));
      expect(api.bulkCreateSpoolmanInventorySpools).not.toHaveBeenCalled();
    } else {
      await waitFor(() => expect(api.bulkCreateSpoolmanInventorySpools).toHaveBeenCalledWith(expected, quantity));
      expect(api.createSpoolmanInventorySpool).not.toHaveBeenCalled();
    }
  });

  it('allows an explicit clear when copying a legacy spool', async () => {
    openPresetSpool(existingSpool, 'copy');
    fireEvent.click(await screen.findByRole('button', { name: 'Clear filament family or preset' }));
    fireEvent.click(screen.getByRole('button', { name: 'Copy Spool' }));
    await waitFor(() => expect(api.createSpool).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.createSpool).mock.calls[0][0]).toMatchObject({
      filament_family_id: null, slicer_filament: null, slicer_filament_name: null,
    });
  });
});

describe('SpoolFormModal brand', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.mocked(api.getColorCatalog).mockResolvedValue([{ id: 1, manufacturer: 'Sunlu', color_name: 'Black', hex_color: '#000000', material: 'PETG', is_default: true }] as never);
    vi.mocked(api.getCloudStatus).mockResolvedValue({ is_authenticated: true } as never);
    vi.mocked(api.getFilamentPresets).mockResolvedValue([
      { setting_id: 'P1', name: 'A1 Mini Sunlu PETG', type: 'filament', version: null, user_id: '1', updated_time: null, is_custom: true, filament_vendor: 'Sunlu' },
      { setting_id: 'P2', name: 'P1S Sunlu PLA', type: 'filament', version: null, user_id: '1', updated_time: null, is_custom: true, filament_vendor: 'Sunlu Labs' },
    ]);
  });

  afterEach(() => {
    vi.mocked(api.getColorCatalog).mockResolvedValue([]);
    vi.mocked(api.getCloudStatus).mockResolvedValue({ is_authenticated: false } as never);
    vi.mocked(api.getFilamentPresets).mockResolvedValue([]);
    vi.mocked(api.getFilamentFamilies).mockResolvedValue([]);
  });

  it('lists a brand once and never the name of a preset', async () => {
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    const brand = screen.getByPlaceholderText('Search brand...');
    fireEvent.focus(brand);
    fireEvent.change(brand, { target: { value: 'sunlu' } });

    // The second preset's vendor shows that the presets have reached the list.
    await screen.findByRole('button', { name: 'Sunlu Labs' });
    expect(screen.getAllByRole('button', { name: /sunlu/i }).map((entry) => entry.textContent)).toEqual([
      'Sunlu', 'Sunlu Labs', expect.stringContaining('sunlu'),
    ]);
  });

  it('takes the brand of a picked family in the spelling of the list', async () => {
    vi.mocked(api.getFilamentFamilies).mockResolvedValue([
      { filament_id: 'GFSNL08', ecosystem: 'bambu', alias: 'SUNLU PETG', vendor: 'SUNLU', filament_type: 'PETG', origin: 'system' },
    ] as never);
    render(<SpoolFormModal isOpen onClose={vi.fn()} currencySymbol="$" />);
    await waitFor(() => expect(api.getColorCatalog).toHaveBeenCalled());
    fireEvent.click(screen.getByText(/link a filament family/i).closest('button')!);
    fireEvent.click(await screen.findByRole('option', { name: /SUNLU PETG/ }));

    expect(screen.getByPlaceholderText('Search brand...')).toHaveValue('Sunlu');
  });
});
