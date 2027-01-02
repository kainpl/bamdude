/** The page opened from afar learns so before anybody signs in; at home nothing of it happens. */
import { act, render, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, setAuthToken } from '../../api/client';
import { AuthProvider, useAuth } from '../../contexts/AuthContext';
import { useRemote } from '../../hooks/useRemote';
import { isFromAfar, setFromAfar, useFromAfar } from '../../utils/fromAfar';
import { page } from '../../utils/remoteReload';
import { server } from '../mocks/server';

const REMOTE = { groups: { files: 'view' }, until: null, seconds_left: null, may_close: false };
const person = { id: 1, username: 'olena', role: 'user', is_active: true, is_admin: false, groups: [], permissions: [], created_at: '' };
let reload: ReturnType<typeof vi.spyOn>;
let asked = 0;

function serve(status: object, remote: object | null) {
  server.use(
    http.get('*/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false, ...status })),
    http.get('*/api/v1/auth/me', () => {
      asked += 1;
      return HttpResponse.json({ ...person, remote });
    }),
  );
}

function Seen() {
  const { refreshAuth, user } = useAuth();
  const fromAfar = useFromAfar();
  const remote = useRemote();
  return (
    <button type="button" onClick={() => void refreshAuth()}>
      {user ? `${fromAfar} ${remote?.groups.files ?? 'home'}` : 'nobody'}
    </button>
  );
}

beforeEach(() => {
  sessionStorage.clear();
  asked = 0;
  setAuthToken('someone');
  reload = vi.spyOn(page, 'reload').mockImplementation(() => {});
});
afterEach(() => {
  setFromAfar(false);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it('from afar: what is left to do, and one reload for a page of another version', async () => {
  serve({ remote: true, page_entry: ['/assets/index-new.js'] }, REMOTE);
  render(<AuthProvider><Seen /></AuthProvider>);
  const seen = await screen.findByText('true view');
  expect(reload).toHaveBeenCalledTimes(1);
  await act(async () => seen.click());
  await waitFor(() => expect(asked).toBe(2));
  expect(reload).toHaveBeenCalledTimes(1);
});

it('from afar it is known before the sign-in', async () => {
  setAuthToken(null);
  serve({ remote: true }, REMOTE);
  render(<AuthProvider><Seen /></AuthProvider>);
  await waitFor(() => expect(isFromAfar()).toBe(true));
  expect(screen.getByText('nobody')).toBeInTheDocument();
});

it('at home nothing is reloaded and nothing is asked again', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  serve({}, null);
  render(<AuthProvider><Seen /></AuthProvider>);
  await screen.findByText('false home');
  await act(async () => { await vi.advanceTimersByTimeAsync(11 * 60_000); });
  expect(asked).toBe(1);
  expect(reload).not.toHaveBeenCalled();
});

it('from afar the rights are read again every five minutes', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  serve({ remote: true }, REMOTE);
  render(<AuthProvider><Seen /></AuthProvider>);
  await screen.findByText('true view');
  serve({ remote: true }, { ...REMOTE, groups: { files: 'full' } });
  await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000 + 10); });
  expect(await screen.findByText('true full')).toBeInTheDocument();
});

it('a closed farm’s refusal loads the page anew', async () => {
  server.use(
    http.get('*/api/v1/auth/status', () =>
      HttpResponse.json({ detail: { error: 'remote_closed', message: 'This farm is not open from afar now.' } }, { status: 503 })),
  );
  await expect(api.getAuthStatus()).rejects.toMatchObject({ code: 'remote_closed', status: 503 });
  await expect(api.getAuthStatus()).rejects.toMatchObject({ code: 'remote_closed' });
  expect(reload).toHaveBeenCalledTimes(1);
});
