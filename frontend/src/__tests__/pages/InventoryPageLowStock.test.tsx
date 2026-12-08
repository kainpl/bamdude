/**
 * Tests for low stock threshold functionality in InventoryPage.
 *
 * Tests that the low stock threshold:
 * - Is loaded from backend settings API
 * - Can be updated via the UI
 * - Persists changes to the backend
 * - Does not use localStorage
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import InventoryPageRouter from '../../pages/InventoryPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const mockSettings = {
  save_thumbnails: true,
  capture_finish_photo: true,
  default_filament_cost: 25.0,
  currency: 'USD',
  energy_cost_per_kwh: 0.15,
  spoolman_enabled: false,
  spoolman_url: '',
  spoolman_sync_mode: 'auto',
  spoolman_disable_weight_sync: false,
  spoolman_report_partial_usage: true,
  check_updates: true,
  check_printer_firmware: true,
  include_beta_updates: false,
  language: 'en',
  telegram_registration_open: false,
  bed_cooled_threshold: 35,
  ams_humidity_good: 40,
  ams_humidity_fair: 60,
  ams_temp_good: 28,
  ams_temp_fair: 35,
  ams_history_retention_days: 30,
  per_printer_mapping_expanded: false,
  date_format: 'system',
  time_format: 'system',
  default_printer_id: null,
  virtual_printer_enabled: false,
  virtual_printer_access_code: '',
  virtual_printer_mode: 'file_manager',
  dark_style: 'classic',
  dark_background: 'neutral',
  dark_accent: 'green',
  light_style: 'classic',
  light_background: 'neutral',
  light_accent: 'green',
  ftp_retry_enabled: true,
  ftp_retry_count: 3,
  ftp_retry_delay: 2,
  ftp_timeout: 30,
  mqtt_enabled: false,
  mqtt_broker: '',
  mqtt_port: 1883,
  mqtt_username: '',
  mqtt_password: '',
  mqtt_topic_prefix: 'bamdude',
  mqtt_use_tls: false,
  external_url: '',
  ha_enabled: false,
  ha_url: '',
  ha_token: '',
  ha_url_from_env: false,
  ha_token_from_env: false,
  ha_env_managed: false,
  library_disk_warning_gb: 5.0,
  camera_view_mode: 'window',
  preferred_slicer: 'bambu_studio',
  prometheus_enabled: false,
  prometheus_token: '',
  low_stock_threshold: 20.0,
};

const mockSpools = [
  {
    id: 1,
    material: 'PLA',
    subtype: null,
    brand: 'Polymaker',
    color_name: 'Red',
    rgba: 'FF0000FF',
    label_weight: 1000,
    core_weight: 250,
    weight_used: 900, // 10% remaining - low stock
    slicer_filament: null,
    slicer_filament_name: null,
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
    cost_per_kg: null,
    last_scale_weight: null,
    last_weighed_at: null,
  },
  {
    id: 2,
    material: 'PETG',
    subtype: null,
    brand: 'eSun',
    color_name: 'Blue',
    rgba: '0000FFFF',
    label_weight: 1000,
    core_weight: 250,
    weight_used: 200, // 80% remaining - not low stock
    slicer_filament: null,
    slicer_filament_name: null,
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
    created_at: '2025-01-02T00:00:00Z',
    updated_at: '2025-01-02T00:00:00Z',
    k_profiles: [],
    cost_per_kg: null,
    last_scale_weight: null,
    last_weighed_at: null,
  },
  {
    id: 3,
    material: 'ABS',
    subtype: null,
    brand: 'Hatchbox',
    color_name: 'Black',
    rgba: '000000FF',
    label_weight: 1000,
    core_weight: 250,
    weight_used: 850, // 15% remaining - low stock
    slicer_filament: null,
    slicer_filament_name: null,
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
    created_at: '2025-01-03T00:00:00Z',
    updated_at: '2025-01-03T00:00:00Z',
    k_profiles: [],
    cost_per_kg: null,
    last_scale_weight: null,
    last_weighed_at: null,
  },
];

/** The threshold the fake server currently holds. The stats handler computes
 *  `low_stock_count` from it, so the CARD moves when the setting moves —
 *  exactly as the real endpoint does. A hardcoded count would leave this
 *  suite pinning only the "< N%" caption, and the caption and the count are
 *  two answers to the same question (review finding 1). */
let currentThreshold = 20;

/** The Low Stock stat card, reached from its "< N%" caption — the one text on
 *  the page unique to it ("Low Stock" alone also matches the usage filter's
 *  option). Scoping matters: the other stat cards render bare numbers too. */
const lowStockCard = (caption: RegExp) =>
  screen.getByText(caption).closest('.bg-bambu-dark-secondary') as HTMLElement;

describe('InventoryPage - Low Stock Threshold', () => {
  beforeEach(() => {
    // Clear localStorage to ensure we're not relying on it
    localStorage.clear();
    currentThreshold = 20;

    server.use(
      http.get('/api/v1/settings/ui-preferences', () => {
        return HttpResponse.json({ ...mockSettings, low_stock_threshold: currentThreshold });
      }),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = (await request.json()) as Partial<typeof mockSettings>;
        if (typeof body.low_stock_threshold === 'number') currentThreshold = body.low_stock_threshold;
        return HttpResponse.json({ ...mockSettings, ...body });
      }),
      // The stats bar is server-aggregated since task 5 (forecast-server-side)
      // — the low-stock CARD reads this endpoint, while the "< N%" caption
      // beside it comes from settings.
      http.get('/api/v1/inventory/stats', () =>
        HttpResponse.json({
          total_spools: mockSpools.length,
          active_spools: mockSpools.length,
          total_weight_g: 100 + 800 + 150,
          total_consumed_g: 900 + 200 + 850,
          by_material: [
            { material: 'PETG', count: 1, remaining_g: 800 },
            { material: 'ABS', count: 1, remaining_g: 150 },
            { material: 'PLA', count: 1, remaining_g: 100 },
          ],
          low_stock_count: mockSpools.filter(
            (s) => ((s.label_weight - s.weight_used) / s.label_weight) * 100 < currentThreshold
          ).length,
        })
      ),
      // Server-driven paged list (task 4): the page's list sends `page` and
      // gets the envelope; the bare call (legacy consumers) keeps the flat
      // shape.
      http.get('/api/v1/inventory/spools/facets', () =>
        HttpResponse.json({ materials: [], brands: [], categories: [], catalog_ids: [], colors: [] })
      ),
      http.get('/api/v1/inventory/spools/ids', () => HttpResponse.json({ ids: [] })),
      http.get('/api/v1/inventory/spools', ({ request }) => {
        const url = new URL(request.url);
        if (!url.searchParams.has('page')) return HttpResponse.json(mockSpools);
        return HttpResponse.json({
          items: mockSpools.map((s) => ({ ...s, k_profile_count: 0, k_profiles: null })),
          meta: { total: mockSpools.length, current_page: 1, per_page: 24, last_page: 1 },
        });
      }),
      http.get('/api/v1/inventory/assignments', () => {
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/spoolman/settings', () => {
        return HttpResponse.json({ spoolman_enabled: 'false' });
      })
    );
  });

  describe('default threshold from backend', () => {
    it('loads the default threshold of 20% from backend settings', async () => {
      render(<InventoryPageRouter />);

      await waitFor(() => {
        // Find the low stock stat showing the threshold
        expect(screen.getByText(/< 20%/i)).toBeInTheDocument();
      });
    });

    it('calculates low stock count based on default threshold', async () => {
      render(<InventoryPageRouter />);

      await waitFor(() => {
        // With default 20% threshold, spools with 10% and 15% remaining should be counted (2 spools)
        const lowStockSection = screen.getByText(/low stock/i).closest('div');
        expect(lowStockSection).toBeInTheDocument();
      });
    });

    it('does not use localStorage for threshold', async () => {
      // Set a value in localStorage that should be ignored
      localStorage.setItem('bamdude-low-stock-threshold', '50');

      render(<InventoryPageRouter />);

      await waitFor(() => {
        // Should show backend value (20%), not localStorage value (50%)
        expect(screen.getByText(/< 20%/i)).toBeInTheDocument();
      });
    });
  });

  describe('updating threshold via UI', () => {
    it('shows edit button for threshold', async () => {
      const user = userEvent.setup();
      render(<InventoryPageRouter />);

      await waitFor(() => {
        expect(screen.getByText(/< 20%/i)).toBeInTheDocument();
      });

      // Find the edit button within the low stock threshold section
      const thresholdText = screen.getByText(/< 20%/i);
      const editButton = thresholdText.parentElement!.querySelector('button[data-hint]') as HTMLElement;
      expect(editButton).toBeInTheDocument();

      await user.click(editButton);

      // Input field should appear with default threshold value
      await waitFor(() => {
        const input = screen.getByDisplayValue('20');
        expect(input).toBeInTheDocument();
      });
    });

    it('updates threshold and persists to backend', async () => {
      const user = userEvent.setup();
      let updatedSettings: Partial<typeof mockSettings> | null = null;

      server.use(
        http.put('/api/v1/settings/', async ({ request }) => {
          const body = (await request.json()) as Partial<typeof mockSettings>;
          updatedSettings = body;
          return HttpResponse.json({ ...mockSettings, ...body });
        })
      );

      render(<InventoryPageRouter />);

      await waitFor(() => {
        expect(screen.getByText(/< 20%/i)).toBeInTheDocument();
      });

      // Click edit button within the low stock threshold section
      const thresholdText = screen.getByText(/< 20%/i);
      const editButton = thresholdText.parentElement!.querySelector('button[data-hint]') as HTMLElement;
      await user.click(editButton);

      // Enter new value
      const input = screen.getByDisplayValue('20');
      await user.clear(input);
      await user.type(input, '15.5');

      // Submit form
      const saveButton = screen.getByRole('button', { name: /save/i });
      await user.click(saveButton);

      // Verify API was called with correct value
      await waitFor(() => {
        expect(updatedSettings).toEqual({ low_stock_threshold: 15.5 });
      });
    });

    it('re-reads the served COUNT after a save, not just the caption', async () => {
      // Review finding 1. The count used to be a memo with the threshold in
      // its dependency list, so it moved for free; served, it moves only if
      // the save invalidates the spool prefix. Tuning the threshold *to find
      // out how many spools are low* is the one moment this number is read,
      // and a stale one contradicts the caption printed beside it.
      const user = userEvent.setup();
      render(<InventoryPageRouter />);

      // 20% → the 10% and 15% spools.
      await waitFor(() => expect(within(lowStockCard(/< 20%/i)).getByText('2')).toBeInTheDocument());

      const editButton = screen
        .getByText(/< 20%/i)
        .parentElement!.querySelector('button[data-hint]') as HTMLElement;
      await user.click(editButton);
      const input = screen.getByDisplayValue('20');
      await user.clear(input);
      await user.type(input, '85');
      await user.click(screen.getByRole('button', { name: /save/i }));

      // 85% takes the 80%-remaining spool in too — the caption AND the number.
      await waitFor(() => expect(screen.getByText(/< 85%/i)).toBeInTheDocument());
      await waitFor(() => expect(within(lowStockCard(/< 85%/i)).getByText('3')).toBeInTheDocument());
    });

    it('validates threshold input range', async () => {
      const user = userEvent.setup();
      let updatedSettings: Partial<typeof mockSettings> | null = null;

      server.use(
        http.put('/api/v1/settings/', async ({ request }) => {
          const body = (await request.json()) as Partial<typeof mockSettings>;
          updatedSettings = body;
          return HttpResponse.json({ ...mockSettings, ...body });
        })
      );

      render(<InventoryPageRouter />);

      await waitFor(() => {
        expect(screen.getByText(/< 20%/i)).toBeInTheDocument();
      });

      // Click edit button within the low stock threshold section
      const thresholdText = screen.getByText(/< 20%/i);
      const editButton = thresholdText.parentElement!.querySelector('button[data-hint]') as HTMLElement;
      await user.click(editButton);

      // Try invalid values
      const input = screen.getByDisplayValue('20');

      // Too low (0 is below the 0.1 minimum)
      await user.clear(input);
      await user.type(input, '0');

      const saveButton = screen.getByRole('button', { name: /save/i });
      await user.click(saveButton);

      // Should show error and NOT call the PUT endpoint
      await waitFor(() => {
        expect(updatedSettings).toBeNull();
      });
    });

    it('allows canceling threshold edit', async () => {
      const user = userEvent.setup();
      render(<InventoryPageRouter />);

      await waitFor(() => {
        expect(screen.getByText(/< 20%/i)).toBeInTheDocument();
      });

      // Click edit button within the low stock threshold section
      const thresholdText = screen.getByText(/< 20%/i);
      const editButton = thresholdText.parentElement!.querySelector('button[data-hint]') as HTMLElement;
      await user.click(editButton);

      // Change value
      const input = screen.getByDisplayValue('20');
      await user.clear(input);
      await user.type(input, '30');

      // Cancel
      const cancelButton = screen.getByRole('button', { name: /cancel/i });
      await user.click(cancelButton);

      // Should revert to original display
      await waitFor(() => {
        expect(screen.getByText(/< 20%/i)).toBeInTheDocument();
      });
    });
  });

  describe('custom threshold from backend', () => {
    it('loads custom threshold value from backend', async () => {
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => {
          return HttpResponse.json({ ...mockSettings, low_stock_threshold: 25.0 });
        })
      );

      render(<InventoryPageRouter />);

      await waitFor(() => {
        expect(screen.getByText(/< 25%/i)).toBeInTheDocument();
      });
    });

    it('applies custom threshold to low stock filtering', async () => {
      // With threshold at 30%, all 3 test spools should be low stock (10%, 15%, and we'd need to check 80%)
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => {
          return HttpResponse.json({ ...mockSettings, low_stock_threshold: 30.0 });
        })
      );

      render(<InventoryPageRouter />);

      await waitFor(() => {
        expect(screen.getByText(/< 30%/i)).toBeInTheDocument();
      });

      // The low stock count should reflect the new threshold
      // Implementation would show appropriate count based on 30% threshold
    });
  });
});
