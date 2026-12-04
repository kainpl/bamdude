/**
 * The Stock tab over mocked API calls. `render` from `__tests__/utils` wraps
 * the providers and a BrowserRouter; the URL is set with pushState first, the
 * way `ProductsPage.test.tsx` does.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import userEvent from '@testing-library/user-event';
import { render } from '../../utils';
import { api } from '../../../api/client';
import type { StockFigures, StockItem, StockItemsPage, StockListPage } from '../../../api/client';
import { StockPage } from '../../../pages/stock/StockPage';
import { STOCK_ROW_DEFAULTS } from '../../wireDefaults';
import { pipeProduct } from '../../components/stock/stockFixtures';

const lamp = {
  ...STOCK_ROW_DEFAULTS,
  id: 1, name: 'Lamp', is_active: true, sku: null, version: null, category: null, status: 'ready', origin: 'catalog', kits_available: 3, reserved_kits: 2,
  parts: [
    { part_id: 11, name: 'lid', qty_per_unit: 1, balance: 5 },
    { part_id: 12, name: 'base', qty_per_unit: 1, balance: 3 },
  ],
  reservations: [{ line_id: 7, order_id: 42, order_code: 'OR-0042', order_name: 'Order for Ivan', kits: 2 }],
};
const vase = { ...STOCK_ROW_DEFAULTS, id: 2, name: 'Old vase', is_active: false, sku: null, version: null, category: null, status: 'ready', origin: 'catalog', kits_available: 0, reserved_kits: 0, parts: [{ part_id: 21, name: 'body', qty_per_unit: 1, balance: 0 }], reservations: [] };
const pageOf = (items: unknown[], total = items.length): StockListPage =>
  ({ items, meta: { total, current_page: 1, per_page: 24, last_page: Math.max(1, Math.ceil(total / 24)) } }) as StockListPage;
const figures: StockFigures = { kits: 3, kit_products: 1, parts: 8, reserved_kits: 2, incomplete: 1 };

const position: StockItem = {
  id: 3, code: 'SK-0003', product: { id: 1, name: 'Lamp', sku: null, has_cover: false },
  configuration: { choices: [], changed_parts: [] }, location: null,
  on_hand: 4, reserved: 1, available: 3, min_qty: 0, below_min: false, short_by: 0, can_assemble: 0,
};
const itemsOf = (items: StockItem[]): StockItemsPage =>
  ({ items, meta: { total: items.length, current_page: 1, per_page: 24, last_page: 1 } });

afterEach(() => {
  window.history.pushState({}, '', '/');
});

describe('StockPage', () => {
  let getPage: ReturnType<typeof vi.spyOn>;
  let getJournal: ReturnType<typeof vi.spyOn>;
  let getProducts: ReturnType<typeof vi.spyOn>;
  let getItems: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    // The parts tab is the one these tests grew up on; the finished tab and the
    // journal set their own URL.
    window.history.pushState({}, '', '/stock?tab=parts');
    getItems = vi.spyOn(api, 'getStockItems').mockResolvedValue(itemsOf([position]));
    vi.spyOn(api, 'getStockItemsSummary').mockResolvedValue({ on_hand: 4, reserved: 1, available: 3, tracked: 1, below_min: 0 });
    getPage = vi.spyOn(api, 'getStockPaged').mockResolvedValue(pageOf([lamp, vase]));
    vi.spyOn(api, 'getStockFigures').mockResolvedValue(figures);
    getJournal = vi.spyOn(api, 'getStockJournal').mockResolvedValue({ items: [], next_cursor: null, meta: null });
    vi.spyOn(api, 'getSettings').mockResolvedValue({ date_format: 'system' } as never);
    getProducts = vi.spyOn(api, 'getStockCatalog').mockResolvedValue([
      { id: 1, code: 'PR-0001', name: 'Lamp', is_active: true, sku: null, origin: 'catalog', has_cover: false, variant_groups: [] },
      { id: 2, code: 'PR-0002', name: 'Old vase', is_active: false, sku: null, origin: 'catalog', has_cover: false, variant_groups: [] },
    ]);
  });

  describe('the page (WS-13 E12 B)', () => {
    const notesPage = (total: number) => ({ items: [], meta: { total, current_page: 1, per_page: 1, last_page: Math.max(1, total) } });

    it("the farm's four tiles stand over every tab, in the mockup's words; the parts tab adds its own under them", async () => {
      render(<StockPage />);
      const onHand = await screen.findByTestId('finished-tile-on-hand');
      expect(onHand).toHaveTextContent('Finished in stock');
      expect(onHand).toHaveTextContent('in 1 position (product × configuration)');
      expect(screen.getByTestId('finished-tile-reserved')).toHaveTextContent('held for orders and issues');
      expect(screen.getByTestId('finished-tile-available')).toHaveTextContent('on hand minus reserved');
      expect(screen.getByTestId('finished-tile-below-min')).toHaveTextContent('positions need replenishing');
      // The parts tab keeps its shelf tiles — under the tabs, not instead of the farm's.
      const shelf = await screen.findByTestId('stock-tile-kits');
      const tablist = screen.getByRole('tablist', { name: 'Stock sections' });
      expect(onHand.compareDocumentPosition(tablist) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(tablist.compareDocumentPosition(shelf) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      fireEvent.click(screen.getByRole('tab', { name: 'Movements' }));
      expect(await screen.findByTestId('finished-tile-on-hand')).toBeInTheDocument();
    });

    it("the notes tab names the farm's count from the server", async () => {
      const read = vi.spyOn(api, 'getDispatchNotes').mockResolvedValue(notesPage(32) as never);
      render(<StockPage />);
      expect(await screen.findByRole('tab', { name: 'Dispatch notes (32)' })).toBeInTheDocument();
      expect(read).toHaveBeenCalledWith({ page: 1, per_page: 1 });
    });

    it('a count that could not be read is no count at all — never «(0)»', async () => {
      vi.spyOn(api, 'getDispatchNotes').mockRejectedValue(new Error('HTTP 500'));
      render(<StockPage />);
      await screen.findByTestId('stock-row-1');
      await waitFor(() => expect(api.getDispatchNotes).toHaveBeenCalled());
      expect(screen.getByRole('tab', { name: 'Dispatch notes' })).toBeInTheDocument();
      expect(screen.queryByRole('tab', { name: /\(/ })).toBeNull();
    });

    it("the heading is the page's focus target and says what the mockup says", async () => {
      render(<StockPage />);
      const heading = await screen.findByRole('heading', { level: 1, name: 'Stock' });
      expect(heading).toHaveAttribute('tabindex', '-1');
      expect(
        screen.getByText(
          'Finished goods — a position for every configuration; free printed parts; the two ledgers are linked by assembly and by making for an order',
        ),
      ).toBeInTheDocument();
    });
  });

  it('lists products with their kits and reservations and marks one that is out of the catalog', async () => {
    render(<StockPage />);
    const row = await screen.findByTestId('stock-row-1');
    expect(within(row).getByText('Lamp')).toBeInTheDocument();
    expect(within(row).getByTestId('stock-kits-1')).toHaveTextContent('3');
    expect(within(row).getByTestId('stock-reserved-1')).toHaveTextContent('2');
    expect(within(screen.getByTestId('stock-row-2')).getByText(/not in the catalog/i)).toBeInTheDocument();
    expect(getPage).toHaveBeenLastCalledWith({ sort_by: 'kits-desc', page: 1, per_page: 24 });
  });

  it('opens on the finished goods, asking for the positions on record', async () => {
    window.history.pushState({}, '', '/stock');
    render(<StockPage />);
    expect(await screen.findByTestId('finished-row-3')).toBeInTheDocument();
    expect(getItems).toHaveBeenLastCalledWith({ mode: 'tracked', sort_by: 'product-asc', page: 1, per_page: 24 });
    expect(screen.getByRole('tab', { name: 'Finished goods' })).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByTestId('finished-tile-on-hand')).toHaveTextContent('4');
    expect(getPage).not.toHaveBeenCalled();
  });

  it('keeps the mode in the URL and asks the server for it', async () => {
    window.history.pushState({}, '', '/stock');
    render(<StockPage />);
    await screen.findByTestId('finished-row-3');
    fireEvent.click(screen.getByRole('tab', { name: 'Below minimum' }));
    await waitFor(() => expect(getItems).toHaveBeenLastCalledWith(expect.objectContaining({ mode: 'low' })));
    expect(window.location.search).toContain('mode=low');
  });

  describe('the finished goods (WS-13 E12 C)', () => {
    beforeEach(() => window.history.pushState({}, '', '/stock'));

    it('the filter is an underline strip of four tabs over its panel; the search names what it searches', async () => {
      render(<StockPage />);
      await screen.findByTestId('finished-row-3');
      const strip = screen.getByRole('tablist', { name: 'Which positions' });
      expect(within(strip).getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
        'On record',
        'Below minimum',
        'Reserved',
        'All positions',
      ]);
      expect(within(strip).getByRole('tab', { name: 'On record' })).toHaveAttribute('aria-selected', 'true');
      expect(screen.getByPlaceholderText('Product, SKU, code, configuration, location…')).toBeInTheDocument();
    });

    it('an unknown mode reads as «On record», and the address is left as it is', async () => {
      window.history.pushState({}, '', '/stock?mode=bogus');
      render(<StockPage />);
      await screen.findByTestId('finished-row-3');
      expect(screen.getByRole('tab', { name: 'On record' })).toHaveAttribute('aria-selected', 'true');
      expect(getItems).toHaveBeenLastCalledWith(expect.objectContaining({ mode: 'tracked' }));
      expect(window.location.search).toContain('mode=bogus');
    });

    it('a sort the table has no header for is named above it, with a way to take it off', async () => {
      window.history.pushState({}, '', '/stock?sort=code-desc');
      render(<StockPage />);
      await screen.findByTestId('finished-row-3');
      expect(getItems).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'code-desc' }));
      const chip = screen.getByTestId('finished-sort-chip');
      expect(chip).toHaveTextContent('Sorted by: Code ↓');
      fireEvent.click(within(chip).getByRole('button', { name: 'Remove the sorting' }));
      await waitFor(() => expect(getItems).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'product-asc', page: 1 })));
      expect(window.location.search).not.toContain('sort=');
    });

    it('the first read is a skeleton of the table', async () => {
      getItems.mockReturnValue(new Promise(() => {}) as never);
      render(<StockPage />);
      expect(await screen.findByTestId('stock-skeleton')).toHaveAttribute('data-tab', 'finished');
    });

    it('a read that failed is said with a retry — never «nothing on record»', async () => {
      getItems.mockRejectedValueOnce(new Error('HTTP 500')).mockResolvedValue(itemsOf([position]));
      render(<StockPage />);
      const alert = await screen.findByRole('alert');
      expect(alert).toHaveTextContent('Could not load the finished goods');
      expect(screen.queryByText('No finished goods on record yet.')).toBeNull();
      fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
      expect(await screen.findByTestId('finished-row-3')).toBeInTheDocument();
    });

    it('a failed re-read keeps the rows and says so, once — no toast beside it', async () => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      getItems.mockResolvedValueOnce(itemsOf([position])).mockRejectedValue(new Error('HTTP 500'));
      render(
        <QueryClientProvider client={client}>
          <StockPage />
        </QueryClientProvider>,
      );
      await screen.findByTestId('finished-row-3');
      await act(async () => {
        await client.refetchQueries({ queryKey: ['stock-items'] });
      });
      expect(await screen.findByText('Could not refresh')).toBeInTheDocument();
      expect(screen.getByTestId('finished-row-3')).toBeInTheDocument();
      const meta = client
        .getQueryCache()
        .findAll({ queryKey: ['stock-items'] })
        .filter((q) => q.queryKey[1] !== 'summary')
        .map((q) => q.meta?.refreshToast);
      expect(meta.every((value) => !value)).toBe(true);
    });

    it('nothing under a search says «No positions found» with its reset; nothing at all says so plainly', async () => {
      getItems.mockResolvedValue(itemsOf([]));
      window.history.pushState({}, '', '/stock?q=zzz');
      const { unmount } = render(<StockPage />);
      expect(await screen.findByText('No positions found')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Reset filters' }));
      await waitFor(() => expect(window.location.search).not.toContain('q='));
      unmount();
      window.history.pushState({}, '', '/stock');
      render(<StockPage />);
      expect(await screen.findByText('No finished goods on record yet.')).toBeInTheDocument();
    });
  });

  it('shows the free parts and the journal on their own tabs', async () => {
    render(<StockPage />);
    expect(await screen.findByTestId('stock-row-1')).toBeInTheDocument();
    expect(getItems).not.toHaveBeenCalled();
    expect(screen.queryByTestId('stock-journal')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Movements' }));
    expect(await screen.findByTestId('stock-journal')).toBeInTheDocument();
    expect(screen.queryByTestId('stock-row-1')).not.toBeInTheDocument();
  });

  it('a tab switch starts the new tab clean — no page, search or sort carried over', async () => {
    window.history.pushState({}, '', '/stock?q=lamp&page=2&sort=code-desc');
    render(<StockPage />);
    await screen.findByTestId('finished-row-3');
    fireEvent.click(screen.getByRole('tab', { name: 'Free parts' }));
    await waitFor(() => expect(window.location.search).toBe('?tab=parts'));
    await waitFor(() => expect(getPage).toHaveBeenLastCalledWith({ sort_by: 'kits-desc', page: 1, per_page: 24 }));
    fireEvent.click(screen.getByRole('tab', { name: 'Finished goods' }));
    await waitFor(() => expect(window.location.search).toBe(''));
  });

  it("is a named keyboard tablist: arrows only move focus, Enter opens the tab on a clean URL in place, and the tab's content is its panel (WS-13 E2 C02/C03/C06)", async () => {
    const user = userEvent.setup();
    window.history.pushState({}, '', '/stock?q=lamp');
    render(<StockPage />);
    await screen.findByTestId('finished-row-3');
    const list = screen.getByRole('tablist', { name: 'Stock sections' });
    const finished = within(list).getByRole('tab', { name: 'Finished goods' });
    // The section's panel, by its tab's name: the finished tab nests its filter's own (E12 C01).
    const panel = screen.getByRole('tabpanel', { name: 'Finished goods' });
    expect(panel).toHaveAttribute('aria-labelledby', finished.id);
    expect(within(panel).getByTestId('finished-row-3')).toBeInTheDocument();
    finished.focus();
    await user.keyboard('{ArrowRight}');
    expect(within(list).getByRole('tab', { name: 'Free parts' })).toHaveFocus();
    expect(window.location.search).toBe('?q=lamp');
    expect(getPage).not.toHaveBeenCalled();
    const before = window.history.length;
    await user.keyboard('{Enter}');
    await waitFor(() => expect(window.location.search).toBe('?tab=parts'));
    expect(window.history.length).toBe(before);
  });

  it('draws no section tabs — the sidebar carries them', async () => {
    render(<StockPage />);
    await screen.findByTestId('list-page-header');
    expect(screen.queryByRole('navigation', { name: 'Projects' })).not.toBeInTheDocument();
  });

  it('re-queries when the toggle and the search change, keeping both in the URL', async () => {
    render(<StockPage />);
    await screen.findByTestId('stock-row-1');
    fireEvent.click(screen.getByLabelText(/only with stock/i));
    await waitFor(() =>
      expect(getPage).toHaveBeenLastCalledWith({ with_stock: false, sort_by: 'kits-desc', page: 1, per_page: 24 }),
    );
    expect(window.location.search).toContain('stock=0');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'lamp' } });
    await waitFor(() =>
      expect(getPage).toHaveBeenLastCalledWith({ with_stock: false, q: 'lamp', sort_by: 'kits-desc', page: 1, per_page: 24 }),
    );
    expect(window.location.search).toContain('q=lamp');
  });

  it('sorts from the headers on the server', async () => {
    render(<StockPage />);
    await screen.findByTestId('stock-row-1');
    fireEvent.click(screen.getByRole('button', { name: /^Reserved/ }));
    await waitFor(() => expect(getPage).toHaveBeenLastCalledWith(expect.objectContaining({ sort_by: 'reserved-desc' })));
    expect(window.location.search).toContain('sort=reserved-desc');
  });

  it('draws the shelf tiles and the page bar', async () => {
    getPage.mockResolvedValue(pageOf([lamp], 30));
    render(<StockPage />);
    expect(await screen.findByTestId('stock-tile-kits')).toHaveTextContent('3');
    expect(screen.getByTestId('stock-tile-incomplete')).toHaveTextContent('1');
    expect((await screen.findAllByText(/30/)).length).toBeGreaterThan(0); // the page bar's «… of 30»
  });

  it('a search that matches nothing offers a reset', async () => {
    getPage.mockResolvedValue(pageOf([]));
    window.history.pushState({}, '', '/stock?tab=parts&q=zzz');
    render(<StockPage />);
    expect(await screen.findByText('No product matches.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reset filters' }));
    await waitFor(() => expect(window.location.search).not.toContain('q='));
  });

  it('a bookmark past the last page is clamped', async () => {
    getPage.mockResolvedValue({ items: [lamp], meta: { total: 1, current_page: 5, per_page: 24, last_page: 1 } } as StockListPage);
    window.history.pushState({}, '', '/stock?tab=parts&page=5');
    render(<StockPage />);
    await waitFor(() => expect(window.location.search).not.toContain('page=5'));
  });

  it('expands a row into its parts; the orders holding its kits stand in their column', async () => {
    render(<StockPage />);
    const row = await screen.findByTestId('stock-row-1');
    fireEvent.click(within(row).getByRole('button', { name: /show parts/i }));
    const details = await screen.findByTestId('stock-details-1');
    expect(within(details).getByTestId('stock-balance-11')).toHaveTextContent('5');
    const link = within(row).getByRole('link', { name: 'OR-0042' });
    expect(link).toHaveAttribute('href', '/projects/42');
  });

  describe('the free parts (WS-13 E12 D)', () => {
    it("the toolbar searches by product and SKU, keeps «Only with stock», and says what the shelf holds", async () => {
      render(<StockPage />);
      await screen.findByTestId('stock-row-1');
      expect(screen.getByPlaceholderText('Product, SKU…')).toBeInTheDocument();
      expect(screen.getByRole('checkbox', { name: 'Only with stock' })).toBeChecked();
      expect(
        screen.getByText(
          'Order surplus (by the button) and prints without an order (automatically). A kit is as many whole products of a configuration as can be assembled.',
        ),
      ).toBeInTheDocument();
    });

    it("a row's «Assemble» opens the assembly for that product, its configuration still to choose", async () => {
      vi.spyOn(api, 'getStockProduct').mockResolvedValue({ ...pipeProduct, name: 'Lamp', variant_groups: [] } as never);
      const lookup = vi
        .spyOn(api, 'lookupStockItem')
        .mockResolvedValue({ item: null, configuration: { choices: [], changed_parts: [] }, can_assemble: 3, parts: [] });
      render(<StockPage />);
      const row = await screen.findByTestId('stock-row-1');
      fireEvent.click(within(row).getByRole('button', { name: 'Assemble' }));
      expect(await screen.findByRole('dialog', { name: 'Assemble finished goods from parts' })).toBeInTheDocument();
      await waitFor(() => expect(lookup).toHaveBeenCalledWith(1, []));
    });

    it('the first read is a skeleton of the table', async () => {
      getPage.mockReturnValue(new Promise(() => {}) as never);
      render(<StockPage />);
      expect(await screen.findByTestId('stock-skeleton')).toHaveAttribute('data-tab', 'parts');
    });

    it('a read that failed is said with a retry — never «no free parts»', async () => {
      getPage.mockRejectedValueOnce(new Error('HTTP 500')).mockResolvedValue(pageOf([lamp, vase]));
      render(<StockPage />);
      const alert = await screen.findByRole('alert');
      expect(alert).toHaveTextContent('Could not load the free parts');
      expect(screen.queryByText('No free parts.')).toBeNull();
      fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
      expect(await screen.findByTestId('stock-row-1')).toBeInTheDocument();
    });

    it('a failed re-read keeps the rows and says so, once — no toast beside it', async () => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      getPage.mockResolvedValueOnce(pageOf([lamp, vase])).mockRejectedValue(new Error('HTTP 500'));
      render(
        <QueryClientProvider client={client}>
          <StockPage />
        </QueryClientProvider>,
      );
      await screen.findByTestId('stock-row-1');
      await act(async () => {
        await client.refetchQueries({ queryKey: ['stock-summary'] });
      });
      expect(await screen.findByText('Could not refresh')).toBeInTheDocument();
      expect(screen.getByTestId('stock-row-1')).toBeInTheDocument();
      const meta = client
        .getQueryCache()
        .findAll({ queryKey: ['stock-summary'] })
        .filter((q) => q.queryKey[1] !== 'figures')
        .map((q) => q.meta?.refreshToast);
      expect(meta.length).toBeGreaterThan(0);
      expect(meta.every((value) => !value)).toBe(true);
    });

    it('nothing at all says «No free parts.» — never «finished»', async () => {
      getPage.mockResolvedValue(pageOf([]));
      render(<StockPage />);
      expect(await screen.findByText('No free parts.')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Reset filters' })).toBeNull();
    });
  });

  it('opens the adjust dialog from a row', async () => {
    render(<StockPage />);
    const row = await screen.findByTestId('stock-row-1');
    fireEvent.click(within(row).getByRole('button', { name: /adjust/i }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(screen.getByTestId('stock-adjust-submit')).toBeInTheDocument();
  });

  it('the notes tab asks the server for one page and searches there', async () => {
    // spec workshop-dispatch-notes, rule 20.
    const getNotes = vi.spyOn(api, 'getDispatchNotes').mockResolvedValue({
      items: [{
        id: 7, code: 'DN-0007', created_at: '2026-09-28T10:00:00', project_id: 1, order_code: 'OR-0001',
        order_name: 'Flasks', customer_id: 2, customer_name: 'ACME', units: 2, lines_count: 1,
        summary: [{ product_name: 'Flask', part_name: null, quantity: 2, configuration: { choices: [], changed_parts: [] } }], recipient_name: null,
        recipient_phone: null, delivery_method: null, delivery_details: null, waybill: null, note: null,
        created_by_name: 'olena',
      }],
      meta: { total: 1, current_page: 1, per_page: 24, last_page: 1 },
    });
    window.history.pushState({}, '', '/stock?tab=notes');
    render(<StockPage />);
    expect(await screen.findByRole('link', { name: 'DN-0007' })).toHaveAttribute('href', '/stock/dispatch-notes/7');
    // The tab carries the farm's count (WS-13 E12 B03) — the same mock answers that light read.
    expect(screen.getByRole('tab', { name: 'Dispatch notes (1)' })).toHaveAttribute('aria-selected', 'true');
    expect(getNotes).toHaveBeenCalledWith({ sort_by: 'created-desc', page: 1, per_page: 24 });
    fireEvent.change(screen.getByPlaceholderText(/Note, order, customer/), { target: { value: 'acme' } });
    await waitFor(() => expect(getNotes).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'acme', page: 1 })));
  });

  describe('the write-offs tab (write-offs item 16)', () => {
    const acts = {
      items: [
        {
          id: 3, code: 'WO-0003', created_at: '2026-12-04T10:00:00', note: 'flooded', units: 2, lines_count: 1,
          summary: [{ product_name: 'Flask', part_name: null, quantity: 2, configuration: null }],
          created_by_name: 'olena', project_id: null, order_code: null, order_name: null,
        },
      ],
      meta: { total: 1, current_page: 1, per_page: 24, last_page: 1 },
    };

    it('lists the acts with their code links and searches on the server', async () => {
      const get = vi.spyOn(api, 'getWriteOffs').mockResolvedValue(acts);
      window.history.pushState({}, '', '/stock?tab=write-offs');
      render(<StockPage />);
      expect(await screen.findByRole('link', { name: 'WO-0003' })).toHaveAttribute('href', '/stock/write-offs/3');
      expect(screen.getByRole('tab', { name: 'Write-off acts' })).toHaveAttribute('aria-selected', 'true');
      expect(get).toHaveBeenCalledWith({ sort_by: 'created-desc', page: 1, per_page: 24 });
      fireEvent.change(screen.getByPlaceholderText(/Search by WO or OR code/), { target: { value: 'flood' } });
      await waitFor(() => expect(get).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'flood', page: 1 })));
    });

    it('nothing yet says where acts come from', async () => {
      vi.spyOn(api, 'getWriteOffs').mockResolvedValue({ ...acts, items: [], meta: { ...acts.meta, total: 0 } });
      window.history.pushState({}, '', '/stock?tab=write-offs');
      render(<StockPage />);
      expect(await screen.findByText('No write-offs yet')).toBeInTheDocument();
    });
  });

  describe('the dispatch notes tab (WS-13 E12 J02)', () => {
    const empty = { items: [], meta: { total: 0, current_page: 1, per_page: 24, last_page: 1 } };
    beforeEach(() => {
      window.history.pushState({}, '', '/stock?tab=notes');
    });

    it('the toolbar names what it searches and says where notes come from', async () => {
      vi.spyOn(api, 'getDispatchNotes').mockResolvedValue(empty);
      render(<StockPage />);
      expect(await screen.findByPlaceholderText('Note, order, customer, product, SKU, waybill…')).toBeInTheDocument();
      expect(screen.getByText('Every issue — with an order or without — gets its own dispatch note.')).toBeInTheDocument();
    });

    it('nothing at all says where notes come from; nothing under a search offers the reset', async () => {
      vi.spyOn(api, 'getDispatchNotes').mockResolvedValue(empty);
      const { unmount } = render(<StockPage />);
      expect(await screen.findByText('No dispatch notes yet')).toBeInTheDocument();
      expect(screen.getByText('They appear with every issue.')).toBeInTheDocument();
      unmount();
      window.history.pushState({}, '', '/stock?tab=notes&q=zzz');
      render(<StockPage />);
      expect(await screen.findByText('Nothing found')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Reset filters' }));
      await waitFor(() => expect(window.location.search).toBe('?tab=notes'));
    });

    it('a read that failed is said with a retry', async () => {
      vi.spyOn(api, 'getDispatchNotes').mockRejectedValue(new Error('HTTP 500'));
      render(<StockPage />);
      const alert = await screen.findByRole('alert');
      expect(alert).toHaveTextContent('Could not load the dispatch notes.');
      expect(within(alert).getByRole('button', { name: 'Retry' })).toBeInTheDocument();
    });
  });

  it('the journal tab reads both ledgers through the one endpoint, a numbered page at a time', async () => {
    const moved = vi.spyOn(api, 'getStockJournalProducts').mockResolvedValue([]);
    window.history.pushState({}, '', '/stock?tab=journal');
    render(<StockPage />);
    expect(await screen.findByTestId('stock-journal')).toBeInTheDocument();
    await waitFor(() =>
      expect(getJournal).toHaveBeenLastCalledWith({ book: 'both', page: 1, per_page: 24, sort_by: 'date-desc' }),
    );
    // The product filter is what the books moved (ST2), not the catalog (E12 E02).
    await waitFor(() => expect(moved).toHaveBeenCalledWith('both'));
    expect(getProducts).not.toHaveBeenCalled();
  });

  it('the header opens a receipt and the assembly; a row menu opens its movement', async () => {
    window.history.pushState({}, '', '/stock');
    render(<StockPage />);
    await screen.findByTestId('finished-row-3');
    fireEvent.click(screen.getByRole('button', { name: 'Receipt' }));
    expect(await screen.findByRole('dialog', { name: 'Receipt' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Assemble from parts…' }));
    expect(await screen.findByRole('dialog', { name: 'Assemble finished goods from parts' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    fireEvent.click(screen.getByTestId('finished-3-menu'));
    fireEvent.click(within(screen.getByTestId('finished-3-menu-panel')).getByRole('menuitem', { name: 'Stocktake' }));
    expect(await screen.findByRole('dialog', { name: 'Stocktake' })).toBeInTheDocument();
    expect(within(screen.getByRole('dialog')).getByText('SK-0003')).toBeInTheDocument();
  });
});
