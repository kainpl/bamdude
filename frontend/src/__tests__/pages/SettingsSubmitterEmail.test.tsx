/**
 * {submitted_by_email} in print notifications only with an administrator's
 * consent (upstream #3584 follow-up): one admin-only toggle on Settings ›
 * Notifications, off by default; anyone else sees it switched off and locked.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { SettingsPage } from '../../pages/SettingsPage';
import { server } from '../mocks/server';

const mockSettings = {
  save_thumbnails: true,
  capture_finish_photo: true,
  default_filament_cost: 25.0,
  currency: 'USD',
  ams_humidity_good: 40,
  ams_humidity_fair: 60,
  ams_temp_good: 30,
  ams_temp_fair: 35,
  time_format: 'system',
  date_format: 'system',
  mqtt_enabled: false,
  spoolman_enabled: false,
  ha_enabled: false,
  check_updates: false,
  check_printer_firmware: false,
  notification_submitter_email_enabled: false,
};

async function openNotifications(overrides: Record<string, unknown> = {}) {
  server.use(http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, ...overrides })));
  const user = userEvent.setup();
  render(<SettingsPage />);
  await waitFor(() => expect(screen.getAllByText('Notifications').length).toBeGreaterThan(0));
  const buttons = screen.getAllByText('Notifications');
  await user.click(buttons.map((el) => el.closest('button')).find(Boolean) || buttons[0]);
  const toggle = await screen.findByRole('switch', { name: "Submitter's email in notifications" }, { timeout: 5000 });
  return { user, toggle };
}

describe('Settings – the submitter\'s email in notifications', () => {
  beforeEach(() => {
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/notifications/', () => HttpResponse.json([])),
      http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
    );
  });

  it('is off by default and an administrator turns it on', async () => {
    let saved: Record<string, unknown> | null = null;
    server.use(
      http.put('/api/v1/settings/', async ({ request }) => {
        saved = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...mockSettings, ...saved });
      }),
    );
    const { user, toggle } = await openNotifications();
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(toggle).toBeEnabled();
    expect(screen.getByText(/Fills \{submitted_by_email\} in print notifications/)).toBeInTheDocument();
    // The page holds back auto-save briefly after the settings load.
    await new Promise((resolve) => setTimeout(resolve, 200));

    await user.click(toggle);
    await waitFor(() => expect(saved?.notification_submitter_email_enabled).toBe(true), { timeout: 5000 });
  }, 20000);

  it('is locked for anyone but an administrator', async () => {
    server.use(
      http.get('/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 7,
          username: 'operator',
          role: 'user',
          is_active: true,
          is_admin: false,
          groups: [],
          permissions: ['settings:read', 'settings:update', 'notifications:read', 'notifications:update'],
          created_at: '2024-01-01T00:00:00Z',
        }),
      ),
    );
    const { toggle } = await openNotifications({ notification_submitter_email_enabled: true });
    await waitFor(() => expect(toggle).toBeDisabled());
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByText('Only an administrator can change this.')).toBeInTheDocument();
  }, 20000);
});
