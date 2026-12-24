/**
 * The whole app: a person opens a shared link signed out, signs in, and lands on that link. The sign-in sets the
 * user before its own navigation takes place, and the "already signed in" effect of the login page used to win
 * that race with `/`.
 */

import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { render, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { delay, http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const LINK = 'https://makerworld.com/en/models/1';
const USER = {
  id: 2, username: 'olena', role: 'user', is_active: true, is_admin: true, groups: [],
  permissions: ['makerworld:view', 'library:read_all', 'printers:read'], created_at: '2026-01-01T00:00:00Z',
};
/** The router reads the address as its module loads, so the app is loaded only once the address is set. */
async function openApp(address: string, token: string | null) {
  window.history.replaceState({}, '', address);
  vi.resetModules();
  const { setAuthToken } = await import('../../api/client');
  setAuthToken(token);
  const { default: App } = await import('../../App');
  return render(<App />);
}

let signedIn: boolean;
let resolved: string[];

beforeEach(() => {
  signedIn = false;
  resolved = [];
  const session = () => {
    signedIn = true;
    return HttpResponse.json({ access_token: 't', token_type: 'bearer', user: USER });
  };
  server.use(
    http.get('/api/v1/auth/me', () =>
      signedIn ? HttpResponse.json(USER) : HttpResponse.json({ detail: 'User not found or inactive' }, { status: 401 }),
    ),
    http.post('/api/v1/auth/login', session),
    http.post('/api/v1/auth/oidc/exchange', session),
    http.get('/api/v1/printers/', () => HttpResponse.json([])),
    http.post('/api/v1/makerworld/resolve', async ({ request }) => {
      resolved.push(((await request.json()) as { url: string }).url);
      return HttpResponse.json({
        model_id: 1, profile_id: null, design: { id: 1, title: 'Seed Starter', summary: '' }, instances: [],
        already_imported_library_ids: [], already_imported_by_profile_id: {},
      });
    }),
  );
});

afterEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});

it('with a password', async () => {
  const { container } = await openApp(`/model-sources?url=${encodeURIComponent(LINK)}`, 'ended');
  const password = await waitFor(() => {
    const field = container.querySelector<HTMLInputElement>('input[type=password]');
    expect(field).not.toBeNull();
    return field as HTMLInputElement;
  }, { timeout: 8000 });
  expect(window.location.pathname).toBe('/login');

  const user = userEvent.setup();
  await user.type(container.querySelector('input[autocomplete=username]') as HTMLInputElement, 'olena');
  await user.type(password, 'secret');
  await user.keyboard('{Enter}');

  await waitFor(() => expect(resolved).toEqual([LINK]), { timeout: 8000 });
  expect(window.location.pathname).toBe('/model-sources');
}, 30000);

it('through an identity provider', async () => {
  sessionStorage.setItem('auth_post_login_redirect', `/model-sources?url=${encodeURIComponent(LINK)}`);
  await openApp('/login#oidc_token=one-time', null);
  await waitFor(() => expect(resolved).toEqual([LINK]), { timeout: 8000 });
  expect(window.location.pathname).toBe('/model-sources');
}, 30000);

it('a person already signed in does not stay on the form after a refused provider return', async () => {
  signedIn = true;
  server.use(http.post('/api/v1/auth/oidc/exchange', async () => {
    await delay(300);
    return HttpResponse.json({ detail: 'Invalid or expired OIDC exchange token' }, { status: 401 });
  }));
  await openApp('/login#oidc_token=old', 'live');
  await waitFor(() => expect(window.location.pathname).not.toBe('/login'), { timeout: 8000 });
}, 30000);
