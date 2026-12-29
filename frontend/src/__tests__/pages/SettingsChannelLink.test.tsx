/**
 * A link into Settings works while Settings is already open, and one of them opens the card of one
 * notification channel (spec notification-channel-failure, «Посилання»).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { Link } from 'react-router';

import { render } from '../utils';
import { server } from '../mocks/server';
import { SettingsPage } from '../../pages/SettingsPage';

const channel = (id: number, name: string) => ({
  id,
  name,
  provider_type: 'ntfy',
  enabled: true,
  config: {},
  quiet_hours_enabled: false,
  daily_digest_enabled: false,
  last_success: null,
  last_error: null,
  last_error_at: null,
  created_at: '2026-09-18T10:00:00Z',
  updated_at: '2026-09-18T10:00:00Z',
});

/** The ids of the elements the page scrolled to, in order. */
let scrolled: string[];
const original = Element.prototype.scrollIntoView;

const open = (address: string) => {
  window.history.replaceState({}, '', address);
  render(
    <>
      <Link to="/settings?tab=notifications&provider=2">Notice</Link>
      <Link to="/settings?tab=notifications">All channels</Link>
      <Link to="/settings?tab=camera#card-camera">Camera link</Link>
      <SettingsPage />
    </>,
  );
};
const follow = (name: string) => userEvent.setup().click(screen.getByRole('link', { name }));
const search = () => new URLSearchParams(window.location.search);

beforeEach(() => {
  scrolled = [];
  Element.prototype.scrollIntoView = function scrollIntoView(this: Element) { scrolled.push(this.id); };
  window.scrollTo = vi.fn() as never;
  server.use(
    http.get('/api/v1/settings/', () => HttpResponse.json({ currency: 'USD', time_format: 'system', date_format: 'system' })),
    http.get('/api/v1/printers/', () => HttpResponse.json([])),
    http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
    http.get('/api/v1/notifications/', () => HttpResponse.json([channel(1, 'Discord'), channel(2, 'Phone')])),
    http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
    http.get('/api/v1/mqtt/status', () => HttpResponse.json({ enabled: false })),
    http.get('/api/v1/virtual-printer/status', () => HttpResponse.json({ running: false })),
    http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
  );
});

afterEach(() => {
  Element.prototype.scrollIntoView = original;
  window.history.replaceState({}, '', '/');
});

describe('the link of a channel', () => {
  it('opens Settings at its card', async () => {
    open('/settings?tab=notifications&provider=2');
    await waitFor(() => expect(scrolled).toEqual(['notification-provider-2']), { timeout: 5000 });
    expect(within(document.getElementById('notification-provider-2')!).getByText('Phone')).toBeInTheDocument();
  }, 15000);

  it('moves Settings that are open on another page, and does it again when followed again', async () => {
    open('/settings');
    expect(await screen.findByRole('navigation', { name: 'Settings sections' })).toBeInTheDocument();
    expect(document.getElementById('notification-provider-2')).toBeNull();

    await follow('Notice');
    await waitFor(() => expect(scrolled).toEqual(['notification-provider-2']), { timeout: 5000 });
    await follow('Notice');
    await waitFor(() => expect(scrolled).toEqual(['notification-provider-2', 'notification-provider-2']));
  }, 15000);

  it('keeps the card in place while what is above it loads, until the reader moves', async () => {
    let resized = () => {};
    let disconnected = 0;
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resized = callback; }
      observe() {}
      unobserve() {}
      disconnect() { disconnected += 1; }
    });
    let height = 1000;
    const offsetHeight = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(() => height);
    try {
      open('/settings?tab=notifications&provider=2');
      await waitFor(() => expect(scrolled).toEqual(['notification-provider-2']), { timeout: 5000 });

      resized(); // the first report of an observer: nothing has moved
      expect(scrolled).toHaveLength(1);

      height = 1400;
      resized();
      expect(scrolled).toEqual(['notification-provider-2', 'notification-provider-2']);

      const before = disconnected;
      window.dispatchEvent(new Event('wheel'));
      expect(disconnected).toBeGreaterThan(before);
      height = 1800;
      resized();
      expect(scrolled).toHaveLength(2);
    } finally {
      offsetHeight.mockRestore();
      vi.unstubAllGlobals();
    }
  }, 15000);

  it('opens the list when the channel is gone', async () => {
    open('/settings?tab=notifications&provider=77');
    expect(await screen.findByText('Phone', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(scrolled).toEqual([]);
  }, 15000);

  it('is dropped from the address when the reader goes elsewhere in the tree', async () => {
    open('/settings?tab=notifications&provider=2');
    await screen.findByText('Phone', {}, { timeout: 5000 });
    const nav = screen.getByRole('navigation', { name: 'Settings sections' });
    await userEvent.setup().click(within(nav).getByRole('button', { name: /^Camera$/ }));
    await waitFor(() => expect(search().get('tab')).toBe('camera'));
    expect(search().get('provider')).toBeNull();
    expect(screen.queryByText('Phone')).toBeNull();
  }, 15000);
});

describe('every other link into open Settings', () => {
  it('moves the page too, and Back returns', async () => {
    open('/settings?tab=notifications');
    await screen.findByText('Phone', {}, { timeout: 5000 });
    await follow('Camera link');
    expect(await screen.findByText('Camera View Mode', {}, { timeout: 5000 })).toBeInTheDocument();
    await waitFor(() => expect(scrolled).toContain('card-camera'));

    window.history.back();
    expect(await screen.findByText('Phone', {}, { timeout: 5000 })).toBeInTheDocument();
  }, 20000);

  it('Back works after the reader walked the tree', async () => {
    open('/settings?tab=notifications');
    await screen.findByText('Phone', {}, { timeout: 5000 });
    const nav = screen.getByRole('navigation', { name: 'Settings sections' });
    await userEvent.setup().click(within(nav).getByRole('button', { name: /^Camera$/ }));
    await screen.findByText('Camera View Mode', {}, { timeout: 5000 });
    await follow('All channels');
    await screen.findByText('Phone', {}, { timeout: 5000 });
    window.history.back();
    expect(await screen.findByText('Camera View Mode', {}, { timeout: 5000 })).toBeInTheDocument();
  }, 20000);
});
