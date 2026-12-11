/**
 * Notifications and an app's sidebar link count in a pill on the row, as Orders do, coloured by
 * the worst of what they count: red with an error, yellow with a warning, green otherwise; nothing
 * once all is read. On the icon rail each is a dot of the same colour on its icon (owner 2026-12-11).
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { Layout } from '../../components/Layout';

const LINK = {
  id: 1, name: 'Farm app', url: 'https://example.invalid', icon: 'link', open_in_new_tab: true,
  custom_icon: null, nav_group: 'external', sort_order: 0, created_at: '', updated_at: '',
};

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
  return client;
}

async function onTheRail(body: () => Promise<void>) {
  localStorage.setItem('sidebarExpanded', 'false');
  try {
    await body();
  } finally {
    localStorage.removeItem('sidebarExpanded');
  }
}

describe('sidebar notifications and app counts', () => {
  beforeEach(() => {
    localStorage.removeItem('sidebarExpanded');
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/version', () => HttpResponse.json({ version: '0.0.0', build: 'test' })),
      http.get('/api/v1/settings/', () => HttpResponse.json({ check_updates: false })),
      http.get('/api/v1/external-links/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/support/debug-logging', () => HttpResponse.json({ enabled: false })),
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
      http.get('/api/v1/printers/developer-mode-warnings', () => HttpResponse.json([])),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
      http.get('/api/v1/auto-queue/summary', () => HttpResponse.json({ pending_count: 0 })),
      http.get('/api/v1/inbox/unread-count', () => HttpResponse.json({ unread_count: 0, unread_warning: 0, unread_error: 0 })),
      http.get('/api/v1/queues/status-summary', () => HttpResponse.json({ queues: [], attention: 'none' })),
      http.get('/api/v1/maintenance/summary', () => HttpResponse.json({ total_due: 0, total_warning: 0, printers_with_issues: [] })),
    );
  });

  it.each([
    [{ unread_count: 3, unread_warning: 0, unread_error: 0 }, 'bg-bambu-green/20', 'Unread notifications: 3'],
    [{ unread_count: 3, unread_warning: 2, unread_error: 0 }, 'bg-yellow-500/20', 'Unread notifications: 3 (warnings – 2)'],
    [{ unread_count: 3, unread_warning: 1, unread_error: 1 }, 'bg-red-500/20', 'Unread notifications: 3 (errors – 1, warnings – 1)'],
  ])('Notifications counts its unread in a pill on the row, coloured by the worst of them (%#)', async (body, colour, hint) => {
    server.use(http.get('/api/v1/inbox/unread-count', () => HttpResponse.json(body)));
    mount();
    const pill = await screen.findByTestId('nav-count-notifications', {}, { timeout: 3000 });
    expect(pill).toHaveTextContent(/^3$/);
    expect(pill).toHaveClass(colour);
    expect(pill).toHaveAttribute('data-hint', hint);
    expect(pill.closest('[data-nav-icon]')).toBeNull();
    expect(pill.closest('a[href="/notifications"]')).not.toBeNull();
  });

  it('shows the whole unread number, not 99+', async () => {
    server.use(http.get('/api/v1/inbox/unread-count', () => HttpResponse.json({ unread_count: 1234, unread_warning: 0, unread_error: 0 })));
    mount();
    const pill = await screen.findByTestId('nav-count-notifications', {}, { timeout: 3000 });
    expect(pill).toHaveTextContent(/^1234$/);
  });

  it('all read, Notifications carries no mark', async () => {
    let asked = 0;
    server.use(http.get('/api/v1/inbox/unread-count', () => {
      asked += 1;
      return HttpResponse.json({ unread_count: 0, unread_warning: 0, unread_error: 0 });
    }));
    const client = mount();
    await waitFor(() => expect(asked).toBeGreaterThan(0));
    await waitFor(() => expect(client.getQueryState(['inbox', 'unread-count'])?.status).toBe('success'));
    const link = document.querySelector('a[href="/notifications"]')!;
    expect(link.querySelector('[data-nav-mark]')).toBeNull();
  });

  it('on the icon rail, Notifications is a dot of the same colour on its icon', async () => {
    await onTheRail(async () => {
      server.use(http.get('/api/v1/inbox/unread-count', () => HttpResponse.json({ unread_count: 3, unread_warning: 0, unread_error: 1 })));
      mount();
      const dot = await screen.findByTestId('nav-dot-notifications', {}, { timeout: 3000 });
      expect(dot).toHaveClass('bg-red-500');
      expect(dot.closest('[data-nav-icon]')).not.toBeNull();
      expect(dot).toHaveAttribute('data-hint', 'Unread notifications: 3 (errors – 1)');
      expect(dot).not.toHaveTextContent(/./);
      expect(screen.queryByTestId('nav-count-notifications')).toBeNull();
    });
  });

  it.each([
    [null, 'bg-bambu-green/20', 'Count reported by Farm app: 2'],
    ['info', 'bg-bambu-green/20', 'Count reported by Farm app: 2'],
    ['warning', 'bg-yellow-500/20', 'Count reported by Farm app: 2 – the app reports a warning'],
    ['error', 'bg-red-500/20', 'Count reported by Farm app: 2 – the app reports an error'],
  ])('an app’s link counts in a pill on its row, coloured by the level the app gave (%s)', async (level, colour, hint) => {
    server.use(http.get('/api/v1/external-links/', () => HttpResponse.json([{ ...LINK, badge_count: 2, badge_level: level }])));
    mount();
    const pill = await screen.findByTestId('external-link-badge-1', {}, { timeout: 3000 });
    expect(pill).toHaveTextContent(/^2$/);
    expect(pill).toHaveClass(colour);
    expect(pill).toHaveAttribute('data-hint', hint);
    expect(pill.closest('[data-nav-icon]')).toBeNull();
    // At the row's right edge, the name giving way to it.
    expect(pill.nextElementSibling).toBeNull();
    expect(pill.previousElementSibling).toHaveClass('min-w-0', 'flex-1', 'truncate');
  });

  it('on the icon rail, an app’s link is a dot of its level’s colour on its icon', async () => {
    await onTheRail(async () => {
      server.use(http.get('/api/v1/external-links/', () => HttpResponse.json([{ ...LINK, badge_count: 2, badge_level: 'warning' }])));
      mount();
      const dot = await screen.findByTestId('external-link-dot-1', {}, { timeout: 3000 });
      expect(dot).toHaveClass('bg-yellow-500');
      expect(dot.closest('[data-nav-icon]')).not.toBeNull();
      expect(dot).toHaveAttribute('data-hint', 'Count reported by Farm app: 2 – the app reports a warning');
      expect(screen.queryByTestId('external-link-badge-1')).toBeNull();
    });
  });
});
