/**
 * «Extended maintenance» in the sidebar: switched off, Maintenance is the one link it always was;
 * switched on, the same entry opens three children — the overview, the downtime journal (its badge
 * the closed records still without a cause) and the spare parts (their badge the items below the
 * minimum), each by its own read. Neither summary is asked while the farm keeps no journal.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { findByHint, render } from '../utils';
import { Layout } from '../../components/Layout';
import { server } from '../mocks/server';

let summaryCalls = 0;
let stockSummaryCalls = 0;

function asUser(permissions: string[]) {
  server.use(
    http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false })),
    http.get('/api/v1/auth/me', () =>
      HttpResponse.json({
        id: 7,
        username: 'mechanic',
        role: 'user',
        is_active: true,
        is_admin: false,
        groups: [{ id: 9, name: 'Mechanics' }],
        permissions,
        created_at: '2026-01-01T00:00:00Z',
      }),
    ),
  );
}

function extendedMaintenance(on: boolean) {
  server.use(
    http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ extended_maintenance_enabled: on })),
  );
}

describe('the Maintenance entry and its second level', () => {
  beforeEach(() => {
    localStorage.removeItem('sidebarOrder');
    localStorage.setItem('sidebarNavOpen', JSON.stringify({ maintenance: true }));
    summaryCalls = 0;
    stockSummaryCalls = 0;
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/version', () => HttpResponse.json({ version: '0.7.5', build: 'test' })),
      http.get('/api/v1/settings/', () => HttpResponse.json({ check_updates: false, check_printer_firmware: false })),
      http.get('/api/v1/external-links/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/support/debug-logging', () => HttpResponse.json({ enabled: false })),
      http.get('/api/v1/updates/check', () => HttpResponse.json({ update_available: false })),
      http.get('/api/v1/printers/developer-mode-warnings', () => HttpResponse.json([])),
      http.get('/api/v1/maintenance/summary', () =>
        HttpResponse.json({ total_due: 0, total_warning: 0, printers_with_issues: [] }),
      ),
      http.get('/api/v1/downtime/summary', () => {
        summaryCalls += 1;
        return HttpResponse.json({ open: 1, without_cause: 4 });
      }),
      http.get('/api/v1/spare-parts/stock/summary', () => {
        stockSummaryCalls += 1;
        return HttpResponse.json({ value: 100, used_count: 0, below_minimum: 3 });
      }),
    );
  });

  it('switched off, Maintenance is one link and the journal is not asked', async () => {
    asUser(['maintenance:read', 'spare_parts:read']);
    extendedMaintenance(false);
    render(<Layout />);

    const link = await screen.findByRole('link', { name: /^Maintenance/ });
    expect(link).toHaveAttribute('href', '/maintenance');
    expect(screen.queryByRole('link', { name: /^Downtime and repairs/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /^Spare parts/ })).not.toBeInTheDocument();
    expect(summaryCalls).toBe(0);
    expect(stockSummaryCalls).toBe(0);
  });

  it('switched on, it opens the overview, the journal with its count and the catalog', async () => {
    asUser(['maintenance:read', 'spare_parts:read']);
    extendedMaintenance(true);
    render(<Layout />);

    const overview = await screen.findByRole('link', { name: /^Overview/ });
    expect(overview).toHaveAttribute('href', '/maintenance');
    const journal = screen.getByRole('link', { name: /^Downtime and repairs/ });
    expect(journal).toHaveAttribute('href', '/maintenance/downtime');
    await waitFor(() => expect(journal).toHaveTextContent('4'));
    const spareParts = screen.getByRole('link', { name: /^Spare parts/ });
    expect(spareParts).toHaveAttribute('href', '/maintenance/spare-parts');
    await waitFor(() => expect(spareParts).toHaveTextContent('3'));
  });

  it('its children’s counts ask for attention – both are yellow', async () => {
    asUser(['maintenance:read', 'spare_parts:read']);
    extendedMaintenance(true);
    render(<Layout />);

    const records = await findByHint('Closed downtime records without a cause');
    expect(records).toHaveTextContent('4');
    expect(records).toHaveClass('bg-yellow-500/20');
    const parts = await findByHint('Spare parts below the minimum');
    expect(parts).toHaveTextContent('3');
    expect(parts).toHaveClass('bg-yellow-500/20');
  });

  it('the overview counts the tasks to do – yellow while none is overdue, as the dot', async () => {
    asUser(['maintenance:read']);
    extendedMaintenance(true);
    server.use(
      http.get('/api/v1/maintenance/summary', () =>
        HttpResponse.json({ total_due: 0, total_warning: 2, printers_with_issues: [] }),
      ),
    );
    render(<Layout />);

    const count = await findByHint('Maintenance tasks needing attention: 2 (due soon – 2)');
    expect(count).toHaveTextContent('2');
    expect(count).toHaveClass('bg-yellow-500/20');
    expect(count.closest('a')).toHaveAttribute('href', '/maintenance');
    expect(await screen.findByTestId('nav-attention-maintenance')).toHaveClass('bg-yellow-500');
  });

  it('one overdue task turns the overview’s count red, as the dot', async () => {
    asUser(['maintenance:read']);
    extendedMaintenance(true);
    server.use(
      http.get('/api/v1/maintenance/summary', () =>
        HttpResponse.json({ total_due: 1, total_warning: 2, printers_with_issues: [] }),
      ),
    );
    render(<Layout />);

    const count = await findByHint('Maintenance tasks needing attention: 3 (overdue – 1, due soon – 2)');
    expect(count).toHaveTextContent('3');
    expect(count).toHaveClass('bg-red-500/20');
    expect(await screen.findByTestId('nav-attention-maintenance')).toHaveClass('bg-red-500');
  });

  it('with nothing due the overview carries no count', async () => {
    asUser(['maintenance:read']);
    extendedMaintenance(true);
    render(<Layout />);

    const journal = await screen.findByRole('link', { name: /^Downtime and repairs/ });
    await waitFor(() => expect(journal).toHaveTextContent('4'));
    expect(screen.getByRole('link', { name: /^Overview/ }).querySelector('[data-nav-mark]')).toBeNull();
  });

  it('switched on, the entry keeps its tasks-due dot', async () => {
    asUser(['maintenance:read']);
    extendedMaintenance(true);
    server.use(
      http.get('/api/v1/maintenance/summary', () =>
        HttpResponse.json({ total_due: 2, total_warning: 0, printers_with_issues: [] }),
      ),
    );
    render(<Layout />);

    await screen.findByRole('link', { name: /^Downtime and repairs/ });
    const dot = await screen.findByTestId('nav-attention-maintenance');
    expect(dot).toHaveClass('bg-red-500');
    // On the icon's corner, as the queue's and the printers' dots.
    expect(dot.closest('[data-nav-icon]')).not.toBeNull();
    expect(dot).toHaveAttribute('data-hint', 'Maintenance overdue');
  });

  it('folded, only the tasks dot on the icon stays – its children’s counts leave no dot', async () => {
    localStorage.setItem('sidebarNavOpen', JSON.stringify({ maintenance: false }));
    asUser(['maintenance:read', 'spare_parts:read']);
    extendedMaintenance(true);
    server.use(
      http.get('/api/v1/maintenance/summary', () =>
        HttpResponse.json({ total_due: 0, total_warning: 1, printers_with_issues: [] }),
      ),
    );
    render(<Layout />);

    const toggle = await screen.findByRole('button', { name: 'Maintenance' });
    // Open it once to see the counts arrive, then fold it again.
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.getByRole('link', { name: /^Downtime and repairs/ })).toHaveTextContent('4'));
    fireEvent.click(toggle);
    expect(screen.queryByRole('link', { name: /^Downtime and repairs/ })).not.toBeInTheDocument();

    const dot = await screen.findByTestId('nav-attention-maintenance');
    expect(dot).toHaveClass('bg-yellow-500');
    expect(dot.closest('[data-nav-icon]')).not.toBeNull();
    expect(Array.from(toggle.querySelectorAll('[data-nav-mark]'))).toEqual([dot]);
  });

  it('switched off, the single link carries its dot on the icon too', async () => {
    asUser(['maintenance:read']);
    extendedMaintenance(false);
    server.use(
      http.get('/api/v1/maintenance/summary', () =>
        HttpResponse.json({ total_due: 0, total_warning: 3, printers_with_issues: [] }),
      ),
    );
    render(<Layout />);

    const dot = await screen.findByTestId('nav-attention-maintenance');
    expect(dot).toHaveClass('bg-yellow-500');
    expect(dot.closest('[data-nav-icon]')).not.toBeNull();
    expect(dot).toHaveAttribute('data-hint', 'Maintenance due soon');
  });

  it('its wrench faces the other way – on the single link and on the section; the dot is not mirrored with it', async () => {
    asUser(['maintenance:read']);
    server.use(
      http.get('/api/v1/maintenance/summary', () =>
        HttpResponse.json({ total_due: 1, total_warning: 0, printers_with_issues: [] }),
      ),
    );
    extendedMaintenance(false);
    const single = render(<Layout />);
    const link = await screen.findByRole('link', { name: /^Maintenance/ });
    expect(link.querySelector('[data-nav-icon] svg')).toHaveClass('-scale-x-100');
    const dot = await screen.findByTestId('nav-attention-maintenance');
    expect(dot.closest('.-scale-x-100')).toBeNull();
    single.unmount();

    extendedMaintenance(true);
    render(<Layout />);
    const toggle = await screen.findByRole('button', { name: 'Maintenance' });
    expect(toggle.querySelector('[data-nav-icon] svg')).toHaveClass('-scale-x-100');
  });

  it('without the catalog read there is no catalog entry', async () => {
    asUser(['maintenance:read']);
    extendedMaintenance(true);
    render(<Layout />);

    await screen.findByRole('link', { name: /^Downtime and repairs/ });
    expect(screen.queryByRole('link', { name: /^Spare parts/ })).not.toBeInTheDocument();
    expect(stockSummaryCalls).toBe(0);
  });
});
