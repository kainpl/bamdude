import { useEffect, useId, useRef } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ChevronRight, Loader2, Pencil, Plus } from 'lucide-react';
import { api, ApiError } from '../../api/client';
import type { ProjectStatus } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { ProgressBar } from '../../components/projects/ProgressBar';
import { OrderStatusTabs, OrdersListView } from '../../components/projects/OrdersListView';
import { ORDER_TABS, ORDERS_DEFAULT_SORT } from '../../components/projects/orderList';
import { useOrderSortOptions } from '../../hooks/useOrderSortOptions';
import { DispatchNotesSection } from '../../components/stock/DispatchNotesSection';
import { useOrderActions } from '../../components/projects/orderActions/useOrderActions';
import { CustomerActionMenu } from '../../components/customers/CustomerActionMenu';
import { CustomerAvatar } from '../../components/customers/CustomerAvatar';
import { useCustomerActions } from '../../components/customers/useCustomerActions';
import { Button } from '../../components/Button';
import { ListSortControl } from '../../components/ListSortControl';
import { ListViewToggle } from '../../components/ListViewToggle';
import type { ListView } from '../../components/ListViewToggle';
import { StatTile, StatTiles } from '../../components/StatTile';
import { formatMoney } from '../../utils/currency';
import { CustomerContactsSection } from '../../components/customers/CustomerContactsSection';
import { useCardsTableViews } from '../../hooks/useCardsTableViews';
import { useForgetOnUnmount } from '../../hooks/useForgetOnUnmount';
import { useListUrlState } from '../../hooks/useListUrlState';
import { parseListView, parsePageSize, usePersistedState } from '../../hooks/usePersistedState';
import { DETAIL_COLUMNS } from '../../components/workshop/detailLayout';
import { WorkshopPanel } from '../../components/workshop/WorkshopPanel';
import { WorkshopTabPanel } from '../../components/workshop/WorkshopTabs';
import { answeredEmpty, listState } from '../../utils/listState';
import { useUiPreferences } from '../../hooks/useUiPreferences';

/**
 * One customer, as the mockup draws it (WS-13 E11 E): the header — «code · type», Edit, the
 * primary New order, a menu with Delete — and two columns, the product page's grid: on the
 * left the avatar, the contacts and the team note; on the right three tiles, one server page
 * of its orders under status tabs, and its issues from stock.
 *
 * The detail endpoint's `figures` is a superset of the list one — only it carries
 * `ordered`/`printed`/`covered_units`/`total_cost`. The `'ordered' in figures` guard is what
 * keeps a list row (which has none of them) from silently rendering an empty bar if this
 * component is ever handed one. The orders block is the orders page's own `OrdersListView`
 * with the customer fixed; its tab, sort and page live in the URL; tab counts are the
 * server's `totals`, never the rows on screen (spec workshop-lists, rules 16–17).
 */
export function CustomerPage() {
  const { t } = useTranslation();
  const { id: idParam } = useParams<{ id: string }>();
  const id = Number(idParam);
  const { hasPermission } = useAuth();
  const navigate = useNavigate();
  const forgetCustomer = useForgetOnUnmount(['customer', id]);

  // Nothing chosen → the table, sorted by due date like the orders page (WS-13 E2 B05, S03).
  const [view, setViewPref] = usePersistedState<ListView>('bamdude-customer-orders-view', 'table', parseListView);
  const tabsId = useId();
  const views = useCardsTableViews();
  const sortOptions = useOrderSortOptions();
  const { page, sort, extra, setPage, setSort, setExtra, clampToLastPage } = useListUrlState({
    defaults: { sort: ORDERS_DEFAULT_SORT[view], extra: { tab: 'active' } },
  });
  // Another view is another default order, so the page it stood on means nothing there.
  const setView = (next: ListView) => {
    setViewPref(next);
    setPage(1);
  };
  const [perPage, setPerPage] = usePersistedState<number>('bamdude-customer-orders-perPage', 24, parsePageSize);
  const tab: ProjectStatus | 'all' = (ORDER_TABS as readonly string[]).includes(extra.tab)
    ? (extra.tab as ProjectStatus | 'all')
    : 'active';
  // The page's order action host (WS-13 E6 B01) and its customer action host (E11 H),
  // declared before the early returns — their dialogs outlive the doors they were opened
  // from; focus with nowhere to return lands on the customer's heading.
  const heading = useRef<HTMLHeadingElement>(null);
  const { run, create, dialogs } = useOrderActions({ fallbackFocusRef: heading });
  const customerActions = useCustomerActions({
    context: 'detail',
    fallbackFocusRef: heading,
    // ⚠️ The entry goes when this page UNMOUNTS, not now: a `removeQueries` while the page
    // is still mounted would make its own observer refetch the customer just deleted.
    // Armed here, dropped on unmount — see `useForgetOnUnmount`. Without it a Back inside
    // the 60 s `staleTime` renders the deleted customer out of cache.
    onDeleted: () => {
      forgetCustomer();
      navigate('/customers');
    },
  });

  const {
    data: customer,
    isLoading,
    isError,
    error,
  } = useQuery({
    queryKey: ['customer', id],
    queryFn: () => api.getCustomer(id),
    enabled: Number.isFinite(id),
    // This page keeps its data when a REFETCH fails (see the note below), so
    // it is the cache's job to say the figures are older than they look.
    meta: { refreshToast: true },
  });
  const orderParams = {
    customer_id: id,
    ...(tab !== 'all' ? { status: tab } : {}),
    sort_by: sort,
    page,
    ...(perPage === -1 ? { all: true } : { per_page: perPage }),
  };
  // The orders are the orders' (WS-13 E13 O19): without their read there is no list to load —
  // the server would answer it 403 — and the section is not drawn.
  const readsOrders = hasPermission('orders:read');
  const ordersQuery = useQuery({
    queryKey: ['projects', orderParams],
    queryFn: () => api.getOrdersPaged(orderParams),
    enabled: Number.isFinite(id) && readsOrders,
    // The previous page stays on screen while the next one loads — but only
    // THIS customer's: another customer's orders, even dimmed, would be a lie.
    placeholderData: (previous, previousQuery) =>
      (previousQuery?.queryKey[1] as { customer_id?: number } | undefined)?.customer_id === id ? previous : undefined,
  });
  // A delete can leave us past the last page. Only an answer for THIS view may
  // clamp — the previous page's knows nothing about the new filter.
  useEffect(() => {
    if (ordersQuery.data && !ordersQuery.isPlaceholderData) clampToLastPage(ordersQuery.data.meta.last_page);
  }, [ordersQuery.data, ordersQuery.isPlaceholderData, clampToLastPage]);
  // The app-wide currency, fetched the way every other money-showing screen
  // fetches it; `formatMoney` covers the unresolved first paint.
  const { data: settings } = useUiPreferences();

  if (isLoading) {
    return (
      <div className="p-4 flex items-center gap-2 text-bambu-gray">
        <Loader2 className="w-4 h-4 animate-spin" />
        {t('common.loading')}
      </div>
    );
  }
  // ⚠️ Data presence first, then `isError` — see the long note on ProductPage.
  // A failed background refetch (this page invalidates `['customer', id]` on
  // every order it creates, edits or deletes) must not replace a customer the
  // cache still holds; and with no data, a failed fetch is not a customer
  // somebody removed.
  if (!customer) {
    // A 404 is a customer that is not there: «not found» and the way back to the list
    // (WS-13 E13 H05), as a product and a stock position say it; any other failure could not load it.
    const missing = !isError || (error instanceof ApiError && error.status === 404);
    return missing ? (
      <div className="p-4 space-y-2 text-sm">
        <p className="text-bambu-gray">{t('customers.page.notFound')}</p>
        <Link to="/customers" className="text-bambu-green hover:underline">
          {t('customers.page.toList')}
        </Link>
      </div>
    ) : (
      <div className="p-4 text-sm text-red-500">
        {t('customers.page.loadFailed')} {(error as Error)?.message}
      </div>
    );
  }

  const figures = customer.figures;
  // The orders' figures are the orders' — «—» without their read (WS-13 E13 O12).
  const detailed = figures != null && 'ordered' in figures ? figures : null;
  // WS-13 E7 C05 (R03): a failed read of this customer's orders is not «no orders».
  const ordersState = listState({
    data: ordersQuery.data,
    isError: ordersQuery.isError,
    isPlaceholderData: ordersQuery.isPlaceholderData,
  });

  return (
    <div className="workshop p-4 space-y-4">
      <nav className="flex items-center gap-1 text-sm text-bambu-gray">
        <Link to="/customers" className="hover:text-white transition-colors">
          {t('projects.tabs.customers')}
        </Link>
        <ChevronRight className="w-4 h-4" />
        <span className="text-white break-words">{customer.name}</span>
      </nav>

      <header data-testid="customer-header" className="flex items-start justify-between gap-4 flex-wrap">
        <div className="min-w-0 space-y-1">
          <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold text-white outline-none break-words">
            {customer.name}
          </h1>
          <p className="text-sm text-bambu-gray">{`${customer.code} · ${t(`customers.kind.${customer.kind}`)}`}</p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {hasPermission('customers:update') && (
            <Button variant="secondary" onClick={() => customerActions.run('edit', customer)}>
              <Pencil className="w-4 h-4" />
              {t('common.edit')}
            </Button>
          )}
          {hasPermission('orders:create') && (
            <Button onClick={() => create(id)}>
              <Plus className="w-4 h-4" />
              {t('customers.page.newOrder')}
            </Button>
          )}
          <CustomerActionMenu customer={customer} actions={customerActions} exclude={['edit', 'newOrder']} />
        </div>
      </header>

      <div data-testid="customer-layout" className={DETAIL_COLUMNS}>
        <aside data-testid="customer-side" className="min-w-0">
          <WorkshopPanel>
            <div className="mb-3">
              <CustomerAvatar name={customer.name} size="lg" />
            </div>
            <CustomerContactsSection contacts={customer.contacts} />
            <h3 className="text-sm font-semibold text-white mb-1.5">{t('customers.page.teamNote')}</h3>
            {customer.notes ? (
              <p className="text-sm text-bambu-gray-light whitespace-pre-wrap break-words">{customer.notes}</p>
            ) : (
              <p className="text-sm text-bambu-gray">{t('customers.page.noNotes')}</p>
            )}
          </WorkshopPanel>
        </aside>

        <div data-testid="customer-main" className="min-w-0 space-y-4">
          <StatTiles columns={3}>
            <StatTile
              testId="customer-tile-orders"
              label={t('customers.page.tiles.orders')}
              value={figures ? figures.projects : '–'}
              sub={
                figures
                  ? t('customers.page.tiles.ordersSub', {
                      active: figures.active,
                      completed: figures.completed,
                      cancelled: figures.cancelled,
                    })
                  : undefined
              }
            />
            <StatTile
              testId="customer-tile-money"
              label={t('customers.page.tiles.money')}
              value={figures ? formatMoney(figures.total_price, settings?.currency) : '–'}
              sub={
                detailed
                  ? t('customers.page.tiles.moneySub', { cost: formatMoney(detailed.total_cost, settings?.currency) })
                  : undefined
              }
            />
            <StatTile
              testId="customer-tile-covered"
              label={t('customers.page.tiles.covered')}
              value={detailed && detailed.ordered > 0 ? detailed.covered_units : undefined}
              suffix={detailed && detailed.ordered > 0 ? detailed.ordered : undefined}
              sub={
                detailed
                  ? detailed.ordered > 0
                    ? t('customers.page.tiles.coveredSub', { printed: detailed.printed })
                    : t('customers.page.tiles.nothingOrdered')
                  : undefined
              }
            >
              {detailed && detailed.ordered > 0 && (
                <ProgressBar value={detailed.covered_units} max={detailed.ordered} caption="none" testId="customer-covered" />
              )}
            </StatTile>
          </StatTiles>

          {readsOrders && (
          <section className="space-y-3">
            <div data-testid="customer-orders-head" className="flex items-center justify-between gap-3 flex-wrap">
              <h2 className="text-lg font-medium text-white">{t('customers.page.orders')}</h2>
              <div className="flex items-center gap-3 flex-wrap min-w-0">
                <OrderStatusTabs
                  idBase={tabsId}
                  tab={tab}
                  totals={ordersQuery.data?.totals}
                  busy={ordersQuery.isPlaceholderData}
                  onChange={(key) => setExtra('tab', key)}
                />
                <ListViewToggle value={view} options={views} onChange={setView} />
              </div>
            </div>
            {/* A table sorts from its headers; the cards need a control of their own. */}
            {view === 'cards' && (
              <div className="flex justify-end">
                <ListSortControl sort={sort} options={sortOptions} onChange={setSort} />
              </div>
            )}

            {/* The tab's panel is the orders list or its empty state (WS-13 E2 C02). */}
            <WorkshopTabPanel idBase={tabsId} value={tab}>
              {/* The empty explanation stays under a failed re-read of an empty answer (Codex r1 V01). */}
              {answeredEmpty(ordersState, ordersQuery.data) && (
                <p className="text-bambu-gray text-sm">{t(`orders.list.empty.${tab}`)}</p>
              )}
              {ordersState !== 'empty' && (
                <OrdersListView
                  data={ordersQuery.data}
                  isError={ordersQuery.isError}
                  onRetry={() => ordersQuery.refetch()}
                  isPlaceholderData={ordersQuery.isPlaceholderData}
                  view={view}
                  sort={sort}
                  onSortChange={setSort}
                  perPage={perPage}
                  onPageChange={setPage}
                  onPerPageChange={(n) => {
                    setPerPage(n);
                    setPage(1);
                  }}
                  actions={{ run, create }}
                />
              )}
            </WorkshopTabPanel>
          </section>
          )}

          {/* Keyed by its owner: another customer starts on its first page (E09). */}
          <DispatchNotesSection
            key={customer.id}
            customerId={customer.id}
            canEdit={hasPermission('stock:move')}
            title={t('customers.page.issues')}
            caption={t('customers.page.issuesCaption')}
          />
        </div>
      </div>

      {dialogs}
      {customerActions.host}
    </div>
  );
}
