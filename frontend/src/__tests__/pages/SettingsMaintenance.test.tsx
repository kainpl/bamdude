/**
 * Settings → Maintenance: the two maintenance switches (saved with the page's
 * draft), the task types and intervals, and — only while «Extended
 * maintenance» is on — the downtime causes and the HMS codes that open no record.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { SettingsPage } from '../../pages/SettingsPage';

const mockSettings = {
  save_thumbnails: true,
  capture_finish_photo: true,
  default_filament_cost: 25.0,
  currency: 'USD',
  time_format: 'system',
  date_format: 'system',
  mqtt_enabled: false,
  spoolman_enabled: false,
  ha_enabled: false,
  check_updates: false,
  check_printer_firmware: false,
  extended_maintenance_enabled: false,
};

let saved: Record<string, unknown> | null;

beforeEach(() => {
  saved = null;
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([])),
    http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
    http.get('/api/v1/notifications/', () => HttpResponse.json([])),
    http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
    http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
    http.get('/api/v1/maintenance/overview', () => HttpResponse.json([])),
    http.get('/api/v1/maintenance/types', () =>
      HttpResponse.json([
        {
          id: 1,
          name: 'Lubricate Rods',
          type_code: null,
          description: null,
          default_interval_hours: 100,
          interval_type: 'hours',
          icon: null,
          wiki_url: null,
          printer_models: ['*'],
          is_system: false,
          created_at: '2026-01-01T00:00:00Z',
        },
      ]),
    ),
    http.get('/api/v1/downtime/causes', () => HttpResponse.json([])),
    http.get('/api/v1/downtime/hms-exclusions', () => HttpResponse.json([])),
    http.put('/api/v1/settings/', async ({ request }) => {
      saved = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ ...mockSettings, ...saved });
    }),
  );
});

afterEach(() => {
  window.history.pushState({}, '', '/');
});

async function openMaintenance(overrides: Record<string, unknown> = {}) {
  server.use(http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, ...overrides })));
  window.history.pushState({}, '', '/settings?tab=maintenance');
  render(<SettingsPage />);
  const toggle = await screen.findByRole('switch', { name: 'Show the reset confirmation dialog' }, { timeout: 5000 });
  // The page holds back auto-save briefly after the settings load.
  await new Promise((resolve) => setTimeout(resolve, 200));
  return toggle;
}

describe('Settings – Maintenance', () => {
  it('switches the reset dialog off for the whole farm', async () => {
    const user = userEvent.setup();
    const toggle = await openMaintenance();
    // A farm that never saved the switch asks first.
    expect(toggle).toHaveAttribute('aria-checked', 'true');

    await user.click(toggle);
    await waitFor(() => expect(saved?.maintenance_confirm_reset).toBe(false), { timeout: 5000 });
  }, 20000);

  it('holds the task types and the per-printer intervals', async () => {
    await openMaintenance();

    expect(await screen.findByText('Lubricate Rods')).toBeInTheDocument();
    expect(document.getElementById('card-maintenance-types')).toBeInTheDocument();
    expect(document.getElementById('card-maintenance-intervals')).toBeInTheDocument();
  }, 20000);

  it('shows the downtime causes and HMS codes only while extended maintenance is on', async () => {
    const user = userEvent.setup();
    await openMaintenance();
    expect(document.getElementById('card-downtime-causes')).not.toBeInTheDocument();
    expect(document.getElementById('card-downtime-hms')).not.toBeInTheDocument();

    await user.click(screen.getByRole('switch', { name: 'Extended maintenance' }));
    expect(await screen.findByRole('heading', { name: 'Causes' })).toBeInTheDocument();
    expect(document.getElementById('card-downtime-hms')).toBeInTheDocument();
    await waitFor(() => expect(saved?.extended_maintenance_enabled).toBe(true), { timeout: 5000 });
  }, 20000);
});
