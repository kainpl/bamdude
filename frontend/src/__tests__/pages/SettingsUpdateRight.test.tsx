/** Updating BamDude is a right of its own: from afar its group may be «view only» for whoever runs the farm. */
import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { setAuthToken } from '../../api/client';
import { setFromAfar } from '../../utils/fromAfar';
import { SettingsPage } from '../../pages/SettingsPage';
import { server } from '../mocks/server';
import { render } from '../utils';

beforeEach(() => {
  setAuthToken('someone');
  window.history.replaceState({}, '', '/');
  server.use(
    http.get('/api/v1/settings/', () => HttpResponse.json({ check_updates: true, currency: 'UAH', external_url: null })),
    http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false })),
    http.get('/api/v1/updates/check', () =>
      HttpResponse.json({ update_available: true, current_version: '0.7.5', latest_version: '0.7.6' })),
  );
});

afterEach(() => setFromAfar(false));

const comes = (permissions: string[]) =>
  server.use(http.get('/api/v1/auth/me', () => HttpResponse.json({
    id: 1, username: 'olena', role: 'user', is_active: true, is_admin: false, groups: [], created_at: '', permissions, remote: null,
  })));

it.each([
  [['settings:read', 'settings:update'], false],
  [['settings:read', 'settings:update', 'updates:apply'], true],
])('with %j the button works: %s', async (permissions, works) => {
  comes(permissions);
  render(<SettingsPage />);
  const button = (await screen.findByText('Install Update', {}, { timeout: 5000 })).closest('button')!;
  await waitFor(() => expect(button.disabled).toBe(!works));
  expect(button.dataset.hint).toBe(works ? undefined : 'You do not have permission to update BamDude');
  expect(screen.queryByText(/You opened the farm from afar/)).toBeNull();
});

it('from afar the page says what is changed at home only, and puts no address of its own in the settings', async () => {
  const saved: unknown[] = [];
  comes(['settings:read', 'settings:update']);
  server.use(
    http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false, remote: true })),
    http.put('/api/v1/settings/', async ({ request }) => {
      saved.push(await request.json());
      return HttpResponse.json({});
    }),
  );
  render(<SettingsPage />);
  expect(await screen.findByText(/You opened the farm from afar/)).toBeInTheDocument();
  await screen.findByText('Install Update', {}, { timeout: 5000 });
  // The page saves a changed draft by itself half a second after it has settled.
  await new Promise((resolve) => setTimeout(resolve, 900));
  expect(saved).toEqual([]);
});
