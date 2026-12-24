/**
 * An address opened with a session that ended long ago – a link shared from a phone – survives the sign-in.
 * The invalidated-session handler navigates hard to /login; on a page that is only opening it must leave that
 * to the route guard, which carries the address along.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import type { ReactNode } from 'react';
import { AuthProvider, useAuth } from '../../contexts/AuthContext';
import { getAuthToken, setAuthToken } from '../../api/client';
import { server } from '../mocks/server';

const ADDRESS = '/model-sources?url=https%3A%2F%2Fmakerworld.com%2Fmodels%2F1';
const wrapper = ({ children }: { children: ReactNode }) => <AuthProvider>{children}</AuthProvider>;
const real = window.location;
let goneTo: string | null;

beforeEach(() => {
  goneTo = null;
  window.history.replaceState({}, '', ADDRESS);
  vi.stubGlobal('location', new Proxy(real, {
    get: (target, key) => {
      const value = Reflect.get(target, key, target);
      return typeof value === 'function' ? value.bind(target) : value;
    },
    set: (_target, key, value) => {
      if (key === 'href') goneTo = value;
      return true;
    },
  }));
  setAuthToken('ended-session');
});

afterEach(() => {
  vi.unstubAllGlobals();
  setAuthToken(null);
  window.history.replaceState({}, '', '/');
});

const refused = http.get('/api/v1/auth/me', () =>
  HttpResponse.json({ detail: 'User not found or inactive' }, { status: 401 }),
);

describe('a session found ended', () => {
  it('while the page opens leaves the address to the route guard', async () => {
    server.use(refused);
    const { result } = renderHook(() => useAuth(), { wrapper });

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.user).toBeNull();
    expect(getAuthToken()).toBeNull();
    expect(goneTo).toBeNull();
  });

  it('under a signed-in person still goes to the sign-in page', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper });
    await waitFor(() => expect(result.current.user).not.toBeNull());

    act(() => { window.dispatchEvent(new Event('bamdude:auth-invalidated')); });
    expect(goneTo).toBe('/login');
  });
});
