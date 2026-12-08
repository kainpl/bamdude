/**
 * `render` from `__tests__/utils` wraps in a BrowserRouter with no route
 * option — route-aware tests set the URL with pushState first, as the other
 * page tests do.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render } from '../../utils';
import { api } from '../../../api/client';
import type { FarmNeeds, OrderBoard } from '../../../api/client';
import { OrdersPage } from '../../../pages/orders/OrdersPage';
import { SEARCH_DEBOUNCE_MS } from '../../../hooks/useSearchBox';
import { ORDER_ROW_DEFAULTS } from '../../wireDefaults';
import { makeOrder } from '../../fixtures/orderDetail';
import { mockWorkingPlanApi } from '../../fixtures/workingPlan';

const rowA = { ...ORDER_ROW_DEFAULTS, id: 1, name: 'A', status: 'active', customer_id: 1, customer_name: 'ACME', ordered: 2, printed: 1, covered_units: 1, remaining: 1, from_stock_units: 0, progress: 0.5, lines_count: 1, priority: 'normal', line_products: [] };
const rowB = { ...ORDER_ROW_DEFAULTS, id: 2, name: 'B', status: 'completed', customer_id: null, customer_name: null, ordered: 1, printed: 1, covered_units: 1, remaining: 0, from_stock_units: 0, progress: 1, lines_count: 1, priority: 'normal', line_products: [] };

/** The paged envelope (spec projects-lists-parity): the tabs count from `totals`. */
const pageOf = (
  items: unknown[],
  over: { meta?: Partial<{ total: number; current_page: number; per_page: number; last_page: number }>; totals?: Partial<{ active: number; completed: number; cancelled: number; all: number }> } = {},
) => ({
  items,
  meta: { total: items.length, current_page: 1, per_page: 24, last_page: 1, ...over.meta },
  totals: { active: 1, completed: 1, cancelled: 0, all: 2, ...over.totals },
}) as never;

const boardOf = (over: Partial<OrderBoard> = {}): OrderBoard => ({
  prep: { items: [], total: 0 },
  printing: { items: [], total: 0 },
  qc: { items: [], total: 0 },
  done: { items: [], total: 0 },
  ...over,
}) as OrderBoard;

/** The detail the workspace's right pane reads — only what its header needs to name the order. */
const orderDetail = {
  code: 'OR-0001', customer_id: 1, customer_name: 'ACME', description: null, color: null, status: 'active', stage: 'prep',
  responsible_id: null, responsible_name: null, notes: null, attachments: null, tags: null, due_date: null,
  priority: 'normal', price: null, url: null, cover_image_filename: null, created_at: '2026-09-01T00:00:00Z',
  updated_at: '2026-09-01T00:00:00Z', procurement: [], other_archive_ids: [], counts: { prints: 0, issues: 0 }, lines: [],
  figures: { ordered: 0, printed: 0, covered_units: 0, complete: 0, remaining: 0, total_time_seconds: 0,
    total_filament_grams: 0, total_cost: 0, defective: 0, margin: null, progress: 0, other_prints_count: 0,
    all_printed: false, bankable_surplus: 0 },
};

/** A storage that refuses to read ONE key — the view's — and answers every other
 *  (the auth token, the theme) as usual. */
function refuseToRead(key: string) {
  const real = Storage.prototype.getItem;
  return vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function (this: Storage, k: string) {
    if (k === key) throw new Error('storage denied');
    return real.call(this, k);
  });
}

const EMPTY_FARM: FarmNeeds = { rows: [], orders_count: 0, unknown_prints: 0, stock_unavailable: false, assumptions: ['slicer_estimate'] };

afterEach(() => {
  window.history.pushState({}, '', '/');
});

describe('OrdersPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    vi.spyOn(api, 'getCustomerOptions').mockResolvedValue([{ id: 1, code: 'CU-0001', name: 'ACME' }]);
    vi.spyOn(api, 'getOrdersFilament').mockResolvedValue(EMPTY_FARM);
    vi.spyOn(api, 'getOrdersSummary').mockResolvedValue({ active: 4, overdue: 1, urgent: 2, printing: 3, queued: 7, remaining: 12, all_covered: 1, qc: 0 });
    vi.spyOn(api, 'getOrderAssignees').mockResolvedValue([]);
    vi.spyOn(api, 'getOrderBoard').mockResolvedValue(boardOf());
  });
  it('filters by responsible – «Mine» asks for the signed-in user, and the choice lands in the URL', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    vi.spyOn(api, 'getOrderAssignees').mockResolvedValue([{ id: 1, username: 'admin' }, { id: 7, username: 'ira' }]);
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    const select = await screen.findByLabelText('Responsible');
    await screen.findByRole('option', { name: 'ira' });
    fireEvent.change(select, { target: { value: '7' } });
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ responsible_id: 7, page: 1 })));
    expect(window.location.search).toContain('responsible=7');
    fireEvent.change(select, { target: { value: 'me' } });
    // The msw user is id 1 (__tests__/mocks/handlers.ts, /auth/me).
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ responsible_id: 1 })));
  });
  it('draws the farm tiles from the summary, whatever the filter', async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects?customer=1&q=lamp');
    render(<OrdersPage />);
    expect(await screen.findByTestId('orders-tile-active')).toHaveTextContent('4');
    expect(screen.getByTestId('orders-tile-active')).toHaveTextContent('1 overdue · 2 urgent');
    expect(screen.getByTestId('orders-tile-printing')).toHaveTextContent('3 / 7');
    expect(screen.getByTestId('orders-tile-remaining')).toHaveTextContent('12');
    expect(screen.getByTestId('orders-tile-qc')).toHaveTextContent('0'); // the QC stage, not all_covered (E7 C02)
    expect(api.getOrdersSummary).toHaveBeenCalledWith();
  });
  it('says the search also looks in tags', async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    expect(await screen.findByRole('searchbox')).toHaveAttribute('placeholder', expect.stringMatching(/tag/i));
  });
  it('puts the view switch in the page header, beside the title', async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    const header = await screen.findByTestId('list-page-header');
    const toggle = within(header).getByRole('group', { name: 'View' });
    const buttons = within(toggle).getAllByRole('button');
    expect(buttons[0]).toHaveAccessibleName('Cards');
    expect(buttons[1]).toHaveAccessibleName('Table');
    expect(within(header).getByRole('heading', { level: 1 })).toBeInTheDocument();
  });

  it('draws no section tabs – the sidebar carries them', async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    await screen.findByTestId('list-page-header');
    expect(screen.queryByRole('navigation', { name: 'Projects' })).not.toBeInTheDocument();
  });
  it('falls back to cards when the stored view is not a mode', async () => {
    localStorage.setItem('projects.view', 'timeline');
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    expect(await screen.findByRole('button', { name: 'Cards' })).toHaveAttribute('aria-pressed', 'true');
  });
  it('opens as cards when nothing was chosen', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    expect(await screen.findByRole('button', { name: 'Cards' })).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'updated-desc' })));
    // Nothing was chosen, so nothing is written.
    expect(localStorage.getItem('projects.view')).toBeNull();
  });
  it('keeps a stored table view and its due-date order', async () => {
    localStorage.setItem('projects.view', 'table');
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    expect(await screen.findByRole('button', { name: 'Table' })).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'due-asc' })));
  });
  it('an explicit sort in the URL wins over the default of whichever view (WS-13 E2 B05/R03)', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects?sort=name-asc');
    render(<OrdersPage />);
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'name-asc' })));
  });
  it('a storage that cannot be read still renders the list as cards', async () => {
    refuseToRead('projects.view');
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    expect(await screen.findByRole('button', { name: 'Cards' })).toHaveAttribute('aria-pressed', 'true');
    expect(await screen.findByText('A')).toBeInTheDocument();
  });
  it('asks the server for one page of the active tab and counts every tab from totals', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA], { totals: { active: 1, completed: 5, cancelled: 0, all: 6 } }));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    expect(await screen.findByText('A')).toBeInTheDocument();
    expect(get).toHaveBeenLastCalledWith({ status: 'active', sort_by: 'updated-desc', page: 1, per_page: 24 });
    // Counts come from the server's totals, not from the rows on this page.
    expect(screen.getByRole('tab', { name: /active/i }).textContent).toContain('1');
    expect(screen.getByRole('tab', { name: /completed/i }).textContent).toContain('5');
    expect(screen.getByRole('tab', { name: /all/i }).textContent).toContain('6');
  });
  it('shows an unknown count as a dash until the totals arrive, never a zero (WS-13 E2 C05)', async () => {
    let answer!: (page: never) => void;
    vi.spyOn(api, 'getOrdersPaged').mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    const all = await screen.findByRole('tab', { name: /^All/ });
    expect(all).toHaveTextContent('(–)');
    expect(all).not.toHaveTextContent('(0)');
    await act(async () => answer(pageOf([rowA], { totals: { active: 1, completed: 0, cancelled: 0, all: 1 } })));
    // A real zero is a zero.
    await waitFor(() => expect(screen.getByRole('tab', { name: /completed/i })).toHaveTextContent('(0)'));
  });
  it('the status tabs move focus on the arrows without asking the server; Enter asks once, on page 1, in place (WS-13 E2 C03/C06)', async () => {
    const user = userEvent.setup();
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA], { meta: { current_page: 3, last_page: 3, total: 60 } }));
    window.history.pushState({}, '', '/projects?page=3');
    render(<OrdersPage />);
    await screen.findByText('A');
    const list = screen.getByRole('tablist', { name: 'Order status' });
    const calls = get.mock.calls.length;
    within(list).getByRole('tab', { name: /active/i }).focus();
    await user.keyboard('{ArrowRight}');
    expect(within(list).getByRole('tab', { name: /completed/i })).toHaveFocus();
    expect(get.mock.calls.length).toBe(calls);
    expect(window.location.search).toBe('?page=3');
    const before = window.history.length;
    await user.keyboard('{Enter}');
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'completed', page: 1 })));
    expect(get.mock.calls.length).toBe(calls + 1);
    expect(window.location.search).toBe('?tab=completed');
    // Replaced, not pushed: a tab is not a step of the history.
    expect(window.history.length).toBe(before);
  });
  it("the list is the active tab's panel, and the filters are not in it (WS-13 E2 C02)", async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    await screen.findByText('A');
    const panel = screen.getByRole('tabpanel');
    const active = screen.getByRole('tab', { name: /active/i });
    expect(panel).toHaveAttribute('aria-labelledby', active.id);
    expect(active).toHaveAttribute('aria-controls', panel.id);
    expect(within(panel).getByText('A')).toBeInTheDocument();
    expect(within(panel).queryByRole('searchbox')).not.toBeInTheDocument();
  });
  it('reads tab, customer, search and page from the URL', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowB]));
    window.history.pushState({}, '', '/projects?tab=completed&customer=1&q=lamp&page=2');
    render(<OrdersPage />);
    await waitFor(() =>
      expect(get).toHaveBeenLastCalledWith({ status: 'completed', customer_id: 1, q: 'lamp', sort_by: 'updated-desc', page: 2, per_page: 24 }),
    );
    expect(screen.getByRole('searchbox')).toHaveValue('lamp');
  });
  it('changing the tab or typing a search goes back to page 1 and lands in the URL', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA], { meta: { current_page: 3, last_page: 3, total: 60 } }));
    window.history.pushState({}, '', '/projects?page=3');
    render(<OrdersPage />);
    await screen.findByText('A');
    fireEvent.click(screen.getByRole('tab', { name: /all/i }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith({ sort_by: 'updated-desc', page: 1, per_page: 24 }));
    expect(window.location.search).toBe('?tab=all');
    // Exercise the debounce, not the speed of a loaded four-worker host.
    vi.useFakeTimers();
    try {
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'gear' } });
      await act(() => vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS));
    } finally {
      vi.useRealTimers();
    }
    await waitFor(() => expect(get).toHaveBeenLastCalledWith({ q: 'gear', sort_by: 'updated-desc', page: 1, per_page: 24 }));
    expect(window.location.search).toContain('q=gear');
  });
  it('filters by customer and groups the page when asked', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA, rowB]));
    window.history.pushState({}, '', '/projects?tab=all');
    render(<OrdersPage />);
    await screen.findByText('A');
    fireEvent.click(screen.getByLabelText(/group by customer/i));
    // Each group heading carries how many of ITS rows are on this page (WS-13 E7 D04).
    expect(await screen.findByRole('heading', { name: 'ACME 1 on this page' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /^no customer/i })).toBeInTheDocument();
    fireEvent.change(await screen.findByDisplayValue('All customers'), { target: { value: '1' } });
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ customer_id: 1, page: 1 })));
    expect(window.location.search).toContain('customer=1');
  });
  it('the table sorts the whole list on the server – the forecast columns too', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    vi.spyOn(api, 'getOrdersForecast').mockResolvedValue({ orders: [] } as never);
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Table' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Order / customer' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'name-asc' })));
    fireEvent.click(screen.getByRole('button', { name: /^Ready/ }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'ready-asc', page: 1 })));
    expect(window.location.search).toContain('sort=ready-asc');
  });
  it('an empty search offers to reset it, and the reset keeps the tab', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([], { totals: { active: 0, completed: 0, cancelled: 0, all: 0 } }));
    window.history.pushState({}, '', '/projects?tab=completed&q=zzz');
    render(<OrdersPage />);
    expect(await screen.findByText('Nothing matches your search or filters.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith({ status: 'completed', sort_by: 'updated-desc', page: 1, per_page: 24 }));
    expect(window.location.search).toBe('?tab=completed');
  });
  it('«Mine» with nothing of mine is a filter that matched nothing, with Reset – not an empty farm', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([], { totals: { active: 0, completed: 0, cancelled: 0, all: 0 } }));
    window.history.pushState({}, '', '/projects?tab=all&responsible=me');
    render(<OrdersPage />);
    expect(await screen.findByText('Nothing matches your search or filters.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.not.objectContaining({ responsible_id: expect.anything() })));
    expect(window.location.search).not.toContain('responsible');
  });
  it('a responsible user no longer offered still shows as the live filter', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    vi.spyOn(api, 'getOrderAssignees').mockResolvedValue([{ id: 7, username: 'ira' }]);
    window.history.pushState({}, '', '/projects?responsible=9');
    render(<OrdersPage />);
    await screen.findByRole('option', { name: 'ira' });
    expect(screen.getByLabelText('Responsible')).toHaveValue('9');
    expect(screen.getByRole('option', { name: '#9' })).toBeInTheDocument();
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ responsible_id: 9 })));
  });
  it('the switch offers five views; kanban and deadlines hide the status tabs and the page bar', async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA], { meta: { total: 30, last_page: 2 } }));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    await screen.findByText('Showing 1-24 of 30 orders');
    for (const name of ['Table', 'Cards', 'Kanban', 'Workspace', 'Deadlines']) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole('button', { name: 'Kanban' }));
    await waitFor(() => expect(screen.queryByRole('tablist')).not.toBeInTheDocument());
    expect(screen.queryByText('Showing 1-24 of 30 orders')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Deadlines' }));
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Workspace' }));
    expect(await screen.findByRole('tablist')).toBeInTheDocument(); // the workspace pages like the list
    fireEvent.click(screen.getByRole('button', { name: 'Table' }));
    expect(await screen.findByText('Showing 1-24 of 30 orders')).toBeInTheDocument();
  });
  it('a stored kanban is restored, asks for the board with the shared filters and never for the list page', async () => {
    localStorage.setItem('projects.view', 'kanban');
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    const board = vi.spyOn(api, 'getOrderBoard').mockResolvedValue(boardOf());
    window.history.pushState({}, '', '/projects?customer=1&q=lamp');
    render(<OrdersPage />);
    expect(await screen.findByRole('button', { name: 'Kanban' })).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(board).toHaveBeenCalledWith({ customer_id: 1, q: 'lamp' }));
    expect(screen.getByRole('region', { name: 'Quality check' })).toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });
  describe('the deadlines', () => {
    beforeEach(() => {
      localStorage.setItem('projects.view', 'deadlines');
      vi.useFakeTimers({ toFake: ['Date'] });
      vi.setSystemTime(new Date(2026, 9, 7, 12)); // a Wednesday
    });
    afterEach(() => {
      vi.useRealTimers();
    });
    it('reads the week from the URL, asks with the shared filters and writes a step back to the URL', async () => {
      const get = vi
        .spyOn(api, 'getOrderDeadlines')
        .mockResolvedValue({ start: '2026-10-12', days: 14, due: [], eta_marks: [], attention: [] });
      const paged = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
      window.history.pushState({}, '', '/projects?week=1&customer=1');
      render(<OrdersPage />);
      await waitFor(() => expect(get).toHaveBeenCalledWith({ start: '2026-10-12', days: 14, customer_id: 1 }));
      fireEvent.click(await screen.findByRole('button', { name: 'Previous' }));
      await waitFor(() => expect(get).toHaveBeenLastCalledWith({ start: '2026-10-05', days: 14, customer_id: 1 }));
      expect(window.location.search).not.toContain('week');
      expect(paged).not.toHaveBeenCalled();
    });
    it('a week that is not a whole number is this week', async () => {
      const get = vi
        .spyOn(api, 'getOrderDeadlines')
        .mockResolvedValue({ start: '2026-10-05', days: 14, due: [], eta_marks: [], attention: [] });
      window.history.pushState({}, '', '/projects?week=1.5');
      render(<OrdersPage />);
      await waitFor(() => expect(get).toHaveBeenCalledWith({ start: '2026-10-05', days: 14 }));
    });
  });
  describe('the workspace', () => {
    const rowC = { ...rowA, id: 3, name: 'C', code: 'OR-0003' };
    beforeEach(() => {
      localStorage.setItem('projects.view', 'workspace');
      // Tailwind's `lg`: the workspace has its right pane only from there.
      vi.spyOn(window, 'matchMedia').mockImplementation(
        (query: string) =>
          ({ matches: query.includes('min-width: 1024px'), media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }) as never,
      );
      vi.spyOn(api, 'getOrder').mockImplementation(async (id: number) => ({ ...orderDetail, id, name: id === 3 ? 'C' : 'A' }) as never);
      vi.spyOn(api, 'getOrderPlan').mockResolvedValue({ lines: [], totals: { rows: 0, prints: 0, print_time_seconds: 0, filament_used_grams: 0, cost: null } });
      vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([{ ...rowA, code: 'OR-0001' }, rowC]));
    });
    it('keeps the whole-plate calculator connected through the real workspace page host', async () => {
      const order = makeOrder({ id: 1 });
      const line = order.lines[0];
      vi.mocked(api.getOrder).mockResolvedValue(order);
      // The calculator is offered only beside work still to plan: a shared draft
      // that loads, and a product line with an outstanding part.
      mockWorkingPlanApi();
      vi.mocked(api.getOrderPlan).mockResolvedValue({
        lines: [{ line_id: line.id, product_id: line.product_id, product_name: line.product_name, material: null,
          outstanding_before: [{ part_id: 1, name: 'Part A', count: 1 }], rows: [], surplus_after: [],
          unsatisfiable: [], candidates: [], not_sliced: [] }],
        totals: { rows: 0, prints: 0, print_time_seconds: 0, filament_used_grams: 0, cost: null }, truncated: false,
      });
      window.history.pushState({}, '', '/projects?order=1');
      render(<OrdersPage />);
      fireEvent.click(await screen.findByRole('button', { name: 'Adjust without surplus' }));
      expect(await screen.findByRole('dialog', { name: 'Adjust without surplus' })).toBeInTheDocument();
      expect(await within(screen.getByRole('dialog')).findByRole('spinbutton')).toHaveValue(10);
    });
    // V02 (Codex r1), through the real router: history moves to a page whose answer is held. The
    // previous rows stand in, the order shown stays on its tab, the first stand-in row is never
    // opened, and the URL is left as history set it; the answer then decides.
    it.each([
      ['answers', true],
      ['is refused', false],
    ])('keeps the shown order while history moves to a page that %s', async (_name, answers) => {
      let settle!: () => void;
      const get = vi.spyOn(api, 'getOrdersPaged').mockImplementation((async (params: { page?: number }) => {
        if ((params.page ?? 1) === 1) return pageOf([{ ...rowA, code: 'OR-0001' }, rowC]);
        await new Promise<void>((r) => { settle = r; });
        if (!answers) throw new Error('down');
        return pageOf([{ ...rowA, id: 4, name: 'D', code: 'OR-0004' }], { meta: { current_page: 2, last_page: 2, total: 25 } });
      }) as never);
      vi.spyOn(api, 'getOrder').mockImplementation(async (id: number) => ({ ...orderDetail, id, name: ({ 1: 'A', 3: 'C', 4: 'D' } as Record<number, string>)[id] }) as never);
      window.history.pushState({}, '', '/projects?order=3&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      expect(await screen.findByRole('tab', { name: /^Notes/ })).toHaveAttribute('aria-selected', 'true');
      act(() => {
        window.history.pushState({}, '', '/projects?page=2&order=4');
        window.dispatchEvent(new PopStateEvent('popstate'));
      });
      await waitFor(() => expect(get).toHaveBeenCalledWith(expect.objectContaining({ page: 2 })));
      expect(screen.getByRole('heading', { name: 'C' })).toBeInTheDocument();
      expect(screen.getByRole('tab', { name: /^Notes/ })).toHaveAttribute('aria-selected', 'true');
      expect(api.getOrder).not.toHaveBeenCalledWith(1);
      expect(window.location.search).toBe('?page=2&order=4');
      await act(async () => settle());
      if (answers) {
        expect(await screen.findByRole('heading', { name: 'D' })).toBeInTheDocument();
      } else {
        expect(await screen.findByRole('alert', {}, { timeout: 4000 })).toHaveTextContent('Could not load the orders');
        expect(screen.queryByRole('heading', { name: 'A' })).not.toBeInTheDocument();
        expect(window.location.search).toBe('?page=2&order=4');
      }
    });

    // V01 (Codex r1): an empty answer, then a re-read that fails — the empty explanation stays and
    // the failure is said with its retry; the retry's answer takes the note away. Also after rows.
    it('says a failed re-read of an empty answer beside its explanation, and the retry clears it', async () => {
      const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([{ ...rowA, code: 'OR-0001' }]) as never);
      window.history.pushState({}, '', '/projects');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'A' });
      const reread = async () => {
        await act(async () => {
          window.dispatchEvent(new Event('visibilitychange'));
        });
      };
      get.mockResolvedValue(pageOf([], { totals: { active: 0, all: 0 } }) as never);
      await reread();
      expect(await screen.findByText('No active orders')).toBeInTheDocument();
      get.mockRejectedValue(new Error('down'));
      await reread();
      expect(await screen.findByText('Could not refresh')).toBeInTheDocument();
      expect(screen.getByText('No active orders')).toBeInTheDocument();
      get.mockResolvedValue(pageOf([], { totals: { active: 0, all: 0 } }) as never);
      await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
      await waitFor(() => expect(screen.queryByText('Could not refresh')).not.toBeInTheDocument());
      expect(screen.getByText('No active orders')).toBeInTheDocument();
    });

    it('the order in the URL is the one shown; a click on another row moves it', async () => {
      window.history.pushState({}, '', '/projects?order=3');
      render(<OrdersPage />);
      expect(await screen.findByRole('heading', { name: 'C' })).toBeInTheDocument();
      fireEvent.click(within(screen.getByRole('list', { name: 'Orders' })).getByRole('button', { name: /^OR-0001/ }));
      await waitFor(() => expect(window.location.search).toContain('order=1'));
      expect(await screen.findByRole('heading', { name: 'A' })).toBeInTheDocument();
    });
    it('opens the order the URL names on the tab the URL names (WS-13 E3 F03)', async () => {
      window.history.pushState({}, '', '/projects?order=3&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      expect(await screen.findByRole('tab', { name: /^Notes/ })).toHaveAttribute('aria-selected', 'true');
    });
    it('a tab named for another order is not carried over to the one shown (R01)', async () => {
      // The URL names order 9, which is not on this page: the first row is shown, on the plan.
      window.history.pushState({}, '', '/projects?order=9&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'A' });
      expect(await screen.findByRole('tab', { name: /^Print plan/ })).toHaveAttribute('aria-selected', 'true');
      // …and the pair stays in the URL, harmless, for when that order is back.
      expect(window.location.search).toContain('order=9');
    });
    it('a tab chosen on the first-row fallback writes that order and the tab in one go (R01)', async () => {
      window.history.pushState({}, '', '/projects');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'A' });
      const depth = window.history.length;
      fireEvent.click(await screen.findByRole('tab', { name: /^Prints/ }));
      await waitFor(() => expect(window.location.search).toBe('?order=1&section=prints'));
      expect(window.history.length).toBe(depth);
      expect(screen.getByRole('tab', { name: /^Prints/ })).toHaveAttribute('aria-selected', 'true');
    });
    it('picking another order opens it on the plan, in one write (WS-13 E3 F03)', async () => {
      window.history.pushState({}, '', '/projects?order=3&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      const depth = window.history.length;
      fireEvent.click(within(screen.getByRole('list', { name: 'Orders' })).getByRole('button', { name: /^OR-0001/ }));
      await waitFor(() => expect(window.location.search).toBe('?order=1'));
      expect(window.history.length).toBe(depth);
      expect(await screen.findByRole('tab', { name: /^Print plan/ })).toHaveAttribute('aria-selected', 'true');
    });
    it('picking the order already shown keeps its tab – nothing is written', async () => {
      window.history.pushState({}, '', '/projects?order=3&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      fireEvent.click(within(screen.getByRole('list', { name: 'Orders' })).getByRole('button', { name: /^OR-0003/ }));
      expect(window.location.search).toBe('?order=3&section=notes');
      expect(screen.getByRole('tab', { name: /^Notes/ })).toHaveAttribute('aria-selected', 'true');
    });
    it('a click on the row shown only as the fallback pins it (review 3)', async () => {
      // The URL names order 9, which is not on this page; the first row stands in.
      window.history.pushState({}, '', '/projects?order=9&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'A' });
      fireEvent.click(within(screen.getByRole('list', { name: 'Orders' })).getByRole('button', { name: /^OR-0001/ }));
      await waitFor(() => expect(window.location.search).toBe('?order=1'));
    });
    it('another page opens on its first order’s plan, and waits on the previous page meanwhile (R01)', async () => {
      const rowD = { ...rowA, id: 4, name: 'D', code: 'OR-0004' };
      let second: (value: unknown) => void = () => {};
      vi.spyOn(api, 'getOrder').mockImplementation(async (id: number) => ({ ...orderDetail, id, name: ({ 1: 'A', 3: 'C', 4: 'D' } as Record<number, string>)[id] }) as never);
      vi.spyOn(api, 'getOrdersPaged').mockImplementation(((params: { page?: number }) =>
        (params?.page ?? 1) > 1
          ? new Promise((resolve) => (second = resolve))
          : Promise.resolve(pageOf([{ ...rowA, code: 'OR-0001' }, rowC], { meta: { total: 4, last_page: 2 } }))) as never);
      window.history.pushState({}, '', '/projects?order=3&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      expect(await screen.findByRole('tab', { name: /^Notes/ })).toHaveAttribute('aria-selected', 'true');

      fireEvent.click(screen.getAllByRole('button', { name: 'Next page' })[0]);
      // The placeholder is the previous page: C and its tab hold until the new answer.
      expect(screen.getByRole('heading', { name: 'C' })).toBeInTheDocument();
      expect(screen.getByRole('tab', { name: /^Notes/ })).toHaveAttribute('aria-selected', 'true');

      second(pageOf([rowD, { ...rowA, id: 5, name: 'E', code: 'OR-0005' }], { meta: { total: 4, current_page: 2, last_page: 2 } }));
      expect(await screen.findByRole('heading', { name: 'D' })).toBeInTheDocument();
      expect(await screen.findByRole('tab', { name: /^Print plan/ })).toHaveAttribute('aria-selected', 'true');
      // The pair stays, harmless, for when order 3 is on screen again.
      expect(window.location.search).toContain('order=3');
      expect(window.location.search).toContain('section=notes');
    });
    it('Back from the full page restores the workspace’s order and tab (R01)', async () => {
      window.history.pushState({}, '', '/projects?order=3&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      // The fixture's detail keeps one code for every id; the link is the shown order's.
      fireEvent.click(screen.getByRole('link', { name: /^Open the full page of order/ }));
      await waitFor(() => expect(window.location.pathname).toBe('/projects/3'));
      window.history.back();
      await waitFor(() => expect(window.location.search).toBe('?order=3&section=notes'));
      // The router hears the popstate after the location moved: wait for the render too.
      await waitFor(() => expect(screen.getByRole('tab', { name: /^Notes/ })).toHaveAttribute('aria-selected', 'true'));
      expect(screen.getByRole('heading', { name: 'C' })).toBeInTheDocument();
    });
    it('deleting the shown order drops it and its tab from the URL', async () => {
      vi.spyOn(api, 'deleteOrder').mockResolvedValue(undefined as never);
      window.history.pushState({}, '', '/projects?order=3&section=notes');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      fireEvent.click(screen.getByRole('button', { name: /^Order actions/ }));
      fireEvent.click(await screen.findByRole('menuitem', { name: /^delete$/i }));
      fireEvent.click(within(await screen.findByRole('dialog', { name: 'Delete order?' })).getByRole('button', { name: 'Delete' }));
      await waitFor(() => expect(window.location.search).toBe(''));
    });
    it('deleting the shown order drops it from the URL and stays on the list', async () => {
      vi.spyOn(api, 'deleteOrder').mockResolvedValue(undefined as never);
      window.history.pushState({}, '', '/projects?order=3');
      render(<OrdersPage />);
      await screen.findByRole('heading', { name: 'C' });
      // The header's other actions live in its menu (WS-13 E3 C04).
      fireEvent.click(screen.getByRole('button', { name: /^Order actions/ }));
      fireEvent.click(await screen.findByRole('menuitem', { name: /^delete$/i }));
      fireEvent.click(within(await screen.findByRole('dialog', { name: 'Delete order?' })).getByRole('button', { name: 'Delete' }));
      await waitFor(() => expect(window.location.search).not.toContain('order='));
      expect(window.location.pathname).toBe('/projects');
    });
  });
  it('«…and N more» on the board opens the table with the column’s stage', async () => {
    localStorage.setItem('projects.view', 'kanban');
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    vi.spyOn(api, 'getOrderBoard').mockResolvedValue(
      boardOf({ printing: { items: [{ ...rowA, code: 'OR-0001', stage: 'printing', prints_in_progress: 0, prints_queued: 0 } as never], total: 3 } }),
    );
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    fireEvent.click(await screen.findByRole('link', { name: 'and 2 more in the list' }));
    expect(await screen.findByText('Stage: Printing')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Table' })).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'active', stage: 'printing' })));
  });
  it('a stage filter from the URL reaches the request and shows a chip that clears it', async () => {
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects?stage=qc');
    render(<OrdersPage />);
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ stage: 'qc' })));
    expect(screen.getByText('Stage: Quality check')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Remove the stage filter' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.not.objectContaining({ stage: expect.anything() })));
    expect(window.location.search).not.toContain('stage');
  });
  it('draws the pagination bar from meta', async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA], { meta: { total: 30, last_page: 2 } }));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    expect(await screen.findByText('Showing 1-24 of 30 orders')).toBeInTheDocument();
  });
  it('the table defaults to the due date, the cards to the last change – an explicit sort holds in both', async () => {
    localStorage.setItem('projects.view', 'cards'); // a test about the cards (WS-13 E2 B05)
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA], { meta: { total: 60, last_page: 3, current_page: 2 } }));
    vi.spyOn(api, 'getOrdersForecast').mockResolvedValue({ orders: [] } as never);
    window.history.pushState({}, '', '/projects?page=2');
    render(<OrdersPage />);
    await screen.findByText('A');
    expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'updated-desc', page: 2 }));
    // Another view is another default order, so the page it stood on means nothing there.
    fireEvent.click(screen.getByRole('button', { name: 'Table' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'due-asc', page: 1 })));
    expect(window.location.search).toBe('');
    fireEvent.click(await screen.findByRole('button', { name: 'Order / customer' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'name-asc' })));
    fireEvent.click(screen.getByRole('button', { name: 'Cards' }));
    await waitFor(() => expect(localStorage.getItem('projects.view')).toBe('cards'));
    expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'name-asc' }));
  });
  it('in cards, sorts from the toolbar – every server key, both ways', async () => {
    localStorage.setItem('projects.view', 'cards'); // a test about the cards (WS-13 E2 B05)
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    await screen.findByText('A');
    fireEvent.change(screen.getByLabelText('Sort by'), { target: { value: 'priority' } });
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'priority-desc', page: 1 })));
    fireEvent.click(screen.getByRole('button', { name: 'Descending' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'priority-asc' })));
  });
  // WS-13 E7 D01 (R05): the table sorts from five headers; a key none of them carries
  // (chosen in the cards, or in a link) still sorts — and the toolbar says so.
  it('names a sort no table header carries, and removing it returns the table default', async () => {
    localStorage.setItem('projects.view', 'table');
    const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    vi.spyOn(api, 'getOrdersForecast').mockResolvedValue({ orders: [] } as never);
    window.history.pushState({}, '', '/projects?sort=hours-desc&page=2');
    render(<OrdersPage />);
    const chip = await screen.findByTestId('orders-sort-chip');
    expect(chip).toHaveTextContent('Sorted by: Machine h ↓');
    expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'hours-desc' }));
    expect(screen.getAllByRole('columnheader').filter((h) => h.hasAttribute('aria-sort'))).toHaveLength(0);
    await userEvent.click(within(chip).getByRole('button', { name: 'Back to the table’s default order' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'due-asc', page: 1 })));
    expect(screen.queryByTestId('orders-sort-chip')).not.toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: /^Due/ })).toHaveAttribute('aria-sort', 'ascending');
  });

  it('carries no sort chip for a header key, nor outside the table', async () => {
    localStorage.setItem('projects.view', 'cards');
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    window.history.pushState({}, '', '/projects?sort=hours-desc');
    const { unmount } = render(<OrdersPage />);
    await screen.findByText('A');
    expect(screen.queryByTestId('orders-sort-chip')).not.toBeInTheDocument();
    unmount();
    localStorage.setItem('projects.view', 'table');
    window.history.pushState({}, '', '/projects?sort=name-desc');
    render(<OrdersPage />);
    await screen.findByRole('link', { name: 'A' });
    expect(screen.queryByTestId('orders-sort-chip')).not.toBeInTheDocument();
  });
  it('in the table, the page bar sits inside the table card', async () => {
    localStorage.setItem('projects.view', 'table');
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA], { meta: { total: 30, last_page: 2 } }));
    vi.spyOn(api, 'getOrdersForecast').mockResolvedValue({ orders: [] } as never);
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    const range = await screen.findByText('Showing 1-24 of 30 orders');
    expect(range.closest('.rounded-xl')?.querySelector('table')).toBeTruthy();
  });
  it('marks the list busy while the next page is on its way', async () => {
    let release: () => void = () => {};
    vi.spyOn(api, 'getOrdersPaged').mockImplementation((params) =>
      params.page === 2
        ? new Promise((r) => {
            release = () => r(pageOf([rowA], { meta: { total: 30, last_page: 2, current_page: 2 } }));
          })
        : Promise.resolve(pageOf([rowA], { meta: { total: 30, last_page: 2 } })),
    );
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);
    await screen.findByText('A');
    expect(screen.getByTestId('list-body')).toHaveAttribute('aria-busy', 'false');
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    await waitFor(() => expect(screen.getByTestId('list-body')).toHaveAttribute('aria-busy', 'true'));
    release();
    await waitFor(() => expect(screen.getByTestId('list-body')).toHaveAttribute('aria-busy', 'false'));
  });
  it('Back to a later page is not clamped by the previous answer still on screen', async () => {
    let release: () => void = () => {};
    const get = vi.spyOn(api, 'getOrdersPaged').mockImplementation((params) =>
      params.page === 3
        ? new Promise((r) => {
            release = () => r(pageOf([rowA], { meta: { total: 60, last_page: 3, current_page: 3 } }));
          })
        : Promise.resolve(pageOf([rowA])),
    );
    window.history.pushState({}, '', '/projects?q=a');
    render(<OrdersPage />);
    await screen.findByText('A');
    window.history.pushState({}, '', '/projects?page=3');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ page: 3 })));
    release();
    expect(await screen.findByText('Showing 49-60 of 60 orders')).toBeInTheDocument();
    expect(window.location.search).toContain('page=3');
  });
  it('draws a skeleton grid while the FIRST fetch is in flight, and never over data', async () => {
    // ⚠️ `isLoading`, not `isFetching`. Every order mutation invalidates
    // `['projects']`, so a background refetch is routine — replacing the grid
    // with grey boxes each time would be worse than figures one request old.
    let resolve: (page: unknown) => void = () => {};
    vi.spyOn(api, 'getOrdersPaged').mockReturnValue(
      new Promise((r) => {
        resolve = r as (page: unknown) => void;
      }) as never,
    );
    window.history.pushState({}, '', '/projects');
    render(<OrdersPage />);

    const skeleton = await screen.findByTestId('orders-skeleton');
    expect(skeleton).toBeInTheDocument();
    // ⚠️ The grey boxes are `aria-hidden`, so without this the wait is SILENCE
    // to a screen reader and the page reads as having no orders. The status
    // role carries one visually-hidden sentence; the cards stay hidden so
    // nobody hears six empty ones.
    expect(skeleton).toHaveAttribute('role', 'status');
    expect(skeleton).toHaveAttribute('aria-busy', 'true');
    expect(within(skeleton).getByText('Loading...')).toBeInTheDocument();
    // The empty-state sentence is not the loading state — it would read as
    // "you have no orders" over a list that is simply still on its way.
    expect(screen.queryByText(/no active orders/i)).not.toBeInTheDocument();

    resolve(pageOf([rowA]));
    expect(await screen.findByText('A')).toBeInTheDocument();
    expect(screen.queryByTestId('orders-skeleton')).not.toBeInTheDocument();
  });

  it('drops the deleted order from the cache, so a click on a reused id cannot render it', async () => {
    localStorage.setItem('projects.view', 'cards'); // a test about the cards (WS-13 E2 B05)
    // ⚠️ Nothing on THIS page watches `['project', 1]`, so an entry left in the
    // cache is never refetched and never noticed — and the app's `staleTime` is
    // a minute, long enough for the next navigation to render the order that
    // was just deleted straight out of cache. The order PAGE has the opposite
    // problem and removes its entry on unmount instead; the difference is why
    // the id is a parameter (`utils/queryInvalidation`).
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    vi.spyOn(api, 'deleteOrder').mockResolvedValue({} as never);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(['project', 1], { id: 1, name: 'A' });

    window.history.pushState({}, '', '/projects');
    render(
      <QueryClientProvider client={client}>
        <OrdersPage />
      </QueryClientProvider>,
    );
    await screen.findByText('A');

    fireEvent.click(screen.getByTestId('order-1-menu'));
    fireEvent.click(await screen.findByRole('menuitem', { name: /delete/i }));
    fireEvent.click(within(await screen.findByRole('dialog', { name: 'Delete order?' })).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(client.getQueryState(['project', 1])).toBeUndefined());
  });

  // WS-13 E7 C03: the panel reads its own query; its states are pinned in FilamentStrip.test.
  it('draws the farm filament panel over the list, whatever the filter', async () => {
    vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
    vi.spyOn(api, 'getOrdersFilament').mockResolvedValue({
      ...EMPTY_FARM, orders_count: 3,
      rows: [{ material: 'PETG', colour: 'black', need_g: 3200, have_g: 1100, have_type_g: 4200, short_g: 2100, unknown_prints: 0, orders_count: 2 }],
    });
    window.history.pushState({}, '', '/projects?customer=1');
    render(<OrdersPage />);
    const chip = await screen.findByTestId('filament-chip-PETG-black');
    expect(chip).toHaveTextContent('PETG black · need 3.2kg / have 1.1kg · short 2.1kg');
    expect(api.getOrdersFilament).toHaveBeenCalledWith();
  });

  describe('the toolbar and the list states (WS-13 E7 C04, C05)', () => {
    it('names the customer filter and says what kanban and deadlines show instead of tabs', async () => {
      vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
      window.history.pushState({}, '', '/projects');
      const { unmount } = render(<OrdersPage />);
      const filter = await screen.findByRole('combobox', { name: 'Customer' });
      // The filter names customers from their option list — an orders reader without the
      // customers' directory filters too (WS-13 E13 O19).
      expect(await within(filter).findByRole('option', { name: 'ACME' })).toBeInTheDocument();
      expect(screen.getByRole('searchbox')).toHaveAttribute('placeholder', 'Search: name, code, external ID, customer, tag…');
      expect(screen.queryByTestId('orders-statusless-hint')).not.toBeInTheDocument();
      unmount();
      localStorage.setItem('projects.view', 'kanban');
      const board = render(<OrdersPage />);
      expect(await screen.findByTestId('orders-statusless-hint')).toHaveTextContent('Kanban: active orders by stage and the latest completed');
      expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
      board.unmount();
      localStorage.setItem('projects.view', 'deadlines');
      vi.spyOn(api, 'getOrderDeadlines').mockResolvedValue({ start: '2026-10-12', days: 14, due: [], eta_marks: [], attention: [] });
      render(<OrdersPage />);
      expect(await screen.findByTestId('orders-statusless-hint')).toHaveTextContent('Deadlines: active and completed orders by deadline');
    });

    it('offers Reset only while a condition holds; it clears them and puts the focus in the search', async () => {
      const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
      window.history.pushState({}, '', '/projects?tab=completed');
      const { unmount } = render(<OrdersPage />);
      await screen.findByText('A');
      expect(screen.queryByRole('button', { name: 'Reset' })).not.toBeInTheDocument();
      unmount();
      window.history.pushState({}, '', '/projects?tab=completed&q=lamp&customer=1&page=3');
      render(<OrdersPage />);
      const reset = await screen.findByRole('button', { name: 'Reset' });
      await userEvent.click(reset);
      await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ page: 1, status: 'completed' })));
      expect(get.mock.lastCall?.[0]).not.toHaveProperty('q');
      expect(get.mock.lastCall?.[0]).not.toHaveProperty('customer_id');
      expect(window.location.search).not.toContain('q=');
      expect(window.location.search).toContain('tab=completed');
      expect(screen.getByRole('searchbox')).toHaveFocus();
      expect(screen.queryByRole('button', { name: 'Reset' })).not.toBeInTheDocument();
    });

    it('Reset clears the conditions, never the place: the tab, the chosen order and its section, the week', async () => {
      vi.spyOn(api, 'getOrdersPaged').mockResolvedValue(pageOf([rowA]));
      window.history.pushState({}, '', '/projects?tab=completed&q=lamp&order=31&section=prints&week=2');
      render(<OrdersPage />);
      await userEvent.click(await screen.findByRole('button', { name: 'Reset' }));
      await waitFor(() => expect(window.location.search).not.toContain('q='));
      for (const kept of ['tab=completed', 'order=31', 'section=prints', 'week=2']) expect(window.location.search).toContain(kept);
    });

    it('says the list could not be read – never «no orders» – and retries the same page', async () => {
      const get = vi.spyOn(api, 'getOrdersPaged').mockRejectedValue(new Error('down'));
      window.history.pushState({}, '', '/projects?page=4');
      render(<OrdersPage />);
      const alert = await screen.findByRole('alert', {}, { timeout: 4000 });
      expect(alert).toHaveTextContent('Could not load the orders');
      expect(screen.queryByText(/No active orders/i)).not.toBeInTheDocument();
      expect(screen.queryByText('Nothing matches your search or filters.')).not.toBeInTheDocument();
      expect(window.location.search).toContain('page=4');
      const before = get.mock.calls.length;
      get.mockResolvedValue(pageOf([rowA], { meta: { current_page: 4, last_page: 4, total: 80 } }));
      await userEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
      await screen.findByText('A');
      expect(get.mock.calls.length).toBeGreaterThan(before);
      expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ page: 4 }));
    });

    it('drops the previous rows when a new search fails (R03)', async () => {
      const get = vi.spyOn(api, 'getOrdersPaged').mockResolvedValueOnce(pageOf([rowA])).mockRejectedValue(new Error('down'));
      window.history.pushState({}, '', '/projects');
      render(<OrdersPage />);
      await screen.findByText('A');
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zzz' } });
      expect(await screen.findByRole('alert', {}, { timeout: 4000 })).toHaveTextContent('Could not load the orders');
      expect(screen.queryByText('A')).not.toBeInTheDocument();
      expect(window.location.search).toContain('q=zzz');
      expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'zzz' }));
    });
  });
});
