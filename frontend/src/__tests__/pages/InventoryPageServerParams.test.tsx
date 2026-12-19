/**
 * Server-driven InventoryPage (task 4, 2026-08-29 server-driven-lists).
 *
 * The page now states its filters/sort/search/page as request params on
 * GET /inventory/spools (tasks 1-3 built the server side) — so these tests
 * pin the PARAMS the page sends, replacing the client-side filter
 * assertions that died with the client pipeline. The load-bearing pins:
 *
 * - `archived` is ALWAYS sent (the paged branch ignores the legacy
 *   `include_archived` — T1 review finding 6);
 * - a swatch-column sort remaps to `color_name` (operator ruling — the
 *   server has no rgba sort key);
 * - grouped mode never sends a sort outside its allowed subset (the server
 *   400s on those — the page must sanitize, not crash);
 * - "Select all N matching" rides the ids endpoint under the SAME filter
 *   params and materializes an explicit selection id set (the CLAUDE.md
 *   bulk invariant);
 * - the cards view opts into `include_k_profiles` (the slim-projection gap).
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { screen, waitFor, fireEvent, act, within } from '@testing-library/react';
import { focusManager } from '@tanstack/react-query';
import { render, findByHint, getByHint } from '../utils';
import InventoryPageRouter from '../../pages/InventoryPage';
import { http, HttpResponse, delay } from 'msw';
import { server } from '../mocks/server';
import type { SkuForecastRow } from '../../api/client';
import { formatDateInput, parseUTCDate } from '../../utils/date';
import { startNativeDownload } from '../../utils/nativeDownload';

vi.mock('../../utils/nativeDownload', () => ({ startNativeDownload: vi.fn() }));

const baseSpool = {
  subtype: null,
  color_name: 'Blue',
  rgba: '0000FFFF',
  extra_colors: null,
  effect_type: null,
  label_weight: 1000,
  core_weight: 250,
  core_weight_catalog_id: null,
  weight_used: 0,
  slicer_filament: null,
  slicer_filament_name: null,
  nozzle_temp_min: null,
  nozzle_temp_max: null,
  note: null,
  added_full: null,
  last_used: null,
  encode_time: null,
  tag_uid: null,
  tray_uuid: null,
  data_origin: null,
  tag_type: null,
  archived_at: null,
  created_at: '2025-01-01T00:00:00Z',
  updated_at: '2025-01-01T00:00:00Z',
  cost_per_kg: null,
  last_scale_weight: null,
  last_weighed_at: null,
  storage_location: null,
  location_id: null,
  purchase_location: null,
  purchase_date: null,
  filament_diameter: '1.75',
  lot: null,
  category: null,
  low_stock_threshold_pct: null,
};

const SPOOLS = [
  { ...baseSpool, id: 1, material: 'PLA', brand: 'eSun' },
  { ...baseSpool, id: 2, material: 'PETG', brand: 'SUNLU' },
];

const SETTINGS = {
  currency: 'USD',
  language: 'en',
  date_format: 'system',
  time_format: 'system',
  low_stock_threshold: 20.0,
};

let listRequests: URL[] = [];
let idsRequests: URL[] = [];
let facetsRequests: URL[] = [];
let forecastRequests: URL[] = [];
let statsRequests: URL[] = [];

// GET /inventory/stats (task 5) — the stats bar's five cards, aggregated
// server-side. It replaced the page's last full-table `all=true` fetch, so
// every test in this file that renders the page needs it answered or the bar
// never appears.
const STATS = {
  total_spools: SPOOLS.length,
  active_spools: SPOOLS.length,
  total_weight_g: 2000,
  total_consumed_g: 0,
  by_material: [
    { material: 'PLA', count: 1, remaining_g: 1000 },
    { material: 'PETG', count: 1, remaining_g: 1000 },
  ],
  low_stock_count: 0,
};

// The Forecast tab renders SERVER-computed rows since task 4 of the
// 2026-08-29 forecast-server-side cycle — the panel's old all=true spool
// feed is gone; opening the tab hits GET /inventory/forecast instead.
// ⚠️ TYPED on purpose: an untyped fixture serves a shape the server cannot
// send, and the next field added to SkuForecastRow goes missing here in
// silence (`avg_spool_label_g` already had).
//
// ⚠️ …but the annotation is documentation, NOT an armed guard, today. `npm run
// typecheck` is `tsc -b`; the root tsconfig references only app+node, and
// tsconfig.app.json EXCLUDES src/__tests__. `tsconfig.test.json` covers this
// tree but nothing references it — measured 2026-08-30: deleting a required
// field here still passes the gate, and `tsc -p tsconfig.test.json` reports
// 170 pre-existing errors (mostly missing `vite/client` types for asset
// imports and `import.meta.env`). Wiring the test project into the build is
// its own piece of work; this annotation starts failing red the day it lands,
// which is why it is written now.
const FORECAST_ROWS: SkuForecastRow[] = SPOOLS.map((s) => ({
  material: s.material,
  subtype: null,
  brand: s.brand,
  color_name: s.color_name,
  rgba: s.rgba,
  total_spools: 1,
  total_remaining_g: 1000,
  total_label_g: 1000,
  avg_spool_label_g: 1000,
  total_used_g: 0,
  rate_g_day: null,
  rate_tier: 'none',
  std_dev: null,
  eff_lead_time_days: 0,
  safety_stock_g: 70,
  reorder_point_g: 0,
  days_remaining: null,
  projected_empty_date: null,
  days_until_rop: null,
  reorder_trigger_date: null,
  stock_break_alert: false,
  reorder_alert: false,
  alerts_snoozed: false,
  spool_ids: [s.id],
  reserved_g: 0,
  free_g: 1000,
  over_committed: false,
}));

function setupHandlers() {
  listRequests = [];
  idsRequests = [];
  facetsRequests = [];
  forecastRequests = [];
  statsRequests = [];
  server.use(
    http.get('/api/v1/inventory/stats', ({ request }) => {
      statsRequests.push(new URL(request.url));
      return HttpResponse.json(STATS);
    }),
    http.get('/api/v1/inventory/forecast', ({ request }) => {
      forecastRequests.push(new URL(request.url));
      return HttpResponse.json({
        items: FORECAST_ROWS,
        meta: { total: FORECAST_ROWS.length, current_page: 1, per_page: 50, last_page: 1 },
        alert_count: 0,
        unmatched_reserved: [],
        global_lead_time_days: 0,
      });
    }),
    http.get('/api/v1/inventory/forecast/chart', () => HttpResponse.json({ series: [] })),
    http.get('/api/v1/inventory/forecast/logistics', () => HttpResponse.json([])),
    http.get('/api/v1/settings/', () => HttpResponse.json(SETTINGS)),
    http.get('/api/v1/settings/spoolman', () =>
      HttpResponse.json({ spoolman_enabled: 'false', spoolman_url: '' })
    ),
    http.get('/api/v1/inventory/spools/facets', ({ request }) => {
      facetsRequests.push(new URL(request.url));
      return HttpResponse.json({
        materials: ['PLA', 'PETG'],
        brands: ['eSun', 'SUNLU'],
        categories: [],
        catalog_ids: [],
        colors: [{ color_name: 'Blue', rgba: '0000FFFF' }],
      });
    }),
    http.get('/api/v1/inventory/spools/ids', ({ request }) => {
      idsRequests.push(new URL(request.url));
      return HttpResponse.json({ ids: SPOOLS.map((s) => s.id) });
    }),
    http.get('/api/v1/inventory/spools', ({ request }) => {
      const url = new URL(request.url);
      // ⚠️ Record BEFORE the page-less early return. The legacy flat-array
      // shape (`?include_archived=…`, no paging params) is a full download
      // too — recording only paged calls gave the "ZERO all=true" guard a
      // blind spot exactly where the last full fetch hides.
      listRequests.push(url);
      if (!url.searchParams.has('page')) return HttpResponse.json(SPOOLS);
      if (url.searchParams.get('group_similar') === 'true') {
        return HttpResponse.json({
          items: SPOOLS.map((s) => ({
            material: s.material,
            subtype: s.subtype ?? '',
            brand: s.brand ?? '',
            color_name: s.color_name ?? '',
            rgba: s.rgba ?? '',
            label_weight: s.label_weight,
            lot: s.lot ?? null,
            group_count: 1,
            ids: [s.id],
            remaining_total: Math.max(0, s.label_weight - s.weight_used),
            weight_used_total: s.weight_used,
            representative: { ...s, k_profile_count: 0, k_profiles: null },
          })),
          meta: { total: SPOOLS.length, current_page: 1, per_page: 24, last_page: 1 },
        });
      }
      return HttpResponse.json({
        items: SPOOLS.map((s) => ({ ...s, k_profile_count: 0, k_profiles: null })),
        meta: { total: SPOOLS.length, current_page: 1, per_page: 24, last_page: 1 },
      });
    }),
    http.get('/api/v1/inventory/assignments', () => HttpResponse.json([])),
    http.get('/api/v1/inventory/catalog', () => HttpResponse.json([])),
    http.get('/api/v1/inventory/locations', () => HttpResponse.json([])),
  );
}

/** The list request driving the visible page. */
const pageRequests = () =>
  listRequests.filter((u) => u.searchParams.has('page') && u.searchParams.get('all') !== 'true');
/** The LEGACY page-less shape — `GET /inventory/spools?include_archived=…`,
 *  answered as a bare full array. It carries no `all=true`, so the full-set
 *  filter below can never see it; it is a full download all the same, and the
 *  rule it must obey is the same one: never on a plain visit, modal-gated
 *  only. Its last caller is SpoolFormModal's category datalist. */
const legacyArrayRequests = () => listRequests.filter((u) => !u.searchParams.has('page'));
/** The full-set slim fetches. Since forecast-server-side task 5 a plain visit
 *  fires NONE: the stats bar reads GET /inventory/stats, ForecastPanel renders
 *  server-computed rows, and the remaining full-set consumers (bulk edit,
 *  "Reset all usage") fetch only while their own surface is open. */
const fullSetRequests = () => listRequests.filter((u) => u.searchParams.get('all') === 'true');

describe('InventoryPage – server-driven params (task 4)', () => {
  beforeEach(() => {
    localStorage.clear();
    setupHandlers();
  });

  it('sends page, per_page and an EXPLICIT archived=active on first load – never include_archived', async () => {
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));
    const u = pageRequests()[0];
    expect(u.searchParams.get('page')).toBe('1');
    expect(u.searchParams.get('per_page')).toBe('24');
    // The paged branch ignores include_archived entirely (T1 finding 6):
    // the page must state the tab explicitly on every call.
    expect(u.searchParams.get('archived')).toBe('active');
    expect(u.searchParams.has('include_archived')).toBe(false);
  });

  it('the full-set feed survives ONLY behind bulk edit – slim, both tabs, never on the render path', async () => {
    // Task 5 replaced the page-load stats feed with GET /inventory/stats. The
    // full spool SET still has two consumers that need every spool OBJECT
    // (bulk edit's cross-page selection + suggestion pool, and "Reset all
    // usage"'s id list), so it did not disappear — it became modal-gated.
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));
    expect(fullSetRequests()).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: /Bulk edit/ }));

    await waitFor(() => expect(fullSetRequests().length).toBe(1));
    const fullSet = fullSetRequests()[0];
    // Spans BOTH tabs (the selection and the suggestion pool are not
    // tab-scoped) — deliberately no archived param, and never the
    // k_profiles opt-in.
    expect(fullSet.searchParams.has('archived')).toBe(false);
    expect(fullSet.searchParams.has('include_k_profiles')).toBe(false);
    // And the modal waits for it rather than mounting empty and filling.
    await waitFor(() => expect(screen.getByText('Bulk edit spools')).toBeInTheDocument());
  });

  it('a FAILED id fetch leaves the reset dialog dismissable – and refuses to post an empty list', async () => {
    // Review finding 2. ConfirmModal treats `isLoading` as modal-WIDE: it
    // disables Cancel as well as Confirm, swallows Escape and nulls the
    // backdrop click. A failed fetch settles with `data === undefined`
    // forever, so gating on data alone left the dialog with two dead buttons
    // and no way out but a page reload — losing filters and selection.
    let resetPosts = 0;
    server.use(
      http.get('/api/v1/inventory/stats', () =>
        HttpResponse.json({ ...STATS, total_consumed_g: 1234, total_spools: 2 })
      ),
      http.get('/api/v1/inventory/spools', ({ request }) => {
        const url = new URL(request.url);
        listRequests.push(url);
        if (url.searchParams.get('all') === 'true') return new HttpResponse(null, { status: 500 });
        if (!url.searchParams.has('page')) return HttpResponse.json(SPOOLS);
        return HttpResponse.json({
          items: SPOOLS.map((s) => ({ ...s, k_profile_count: 0, k_profiles: null })),
          meta: { total: SPOOLS.length, current_page: 1, per_page: 24, last_page: 1 },
        });
      }),
      http.post('/api/v1/inventory/spools/reset-consumed-counter-bulk', () => {
        resetPosts += 1;
        return HttpResponse.json({ reset: 0 });
      })
    );
    render(<InventoryPageRouter />);

    fireEvent.click(await screen.findByLabelText('Reset all counters'));
    const cancel = await screen.findByRole('button', { name: 'Cancel' });
    // The query's one retry has to burn before it settles into error.
    await waitFor(() => expect(cancel).toBeEnabled(), { timeout: 5000 });

    // Confirming in this state must not report success over nothing…
    fireEvent.click(screen.getByRole('button', { name: 'Reset counter' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull());
    expect(resetPosts).toBe(0);

    // …and the way out is a working Cancel, not a page reload.
    fireEvent.click(await screen.findByLabelText('Reset all counters'));
    const cancelAgain = await screen.findByRole('button', { name: 'Cancel' });
    await waitFor(() => expect(cancelAgain).toBeEnabled(), { timeout: 5000 });
    fireEvent.click(cancelAgain);
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull());
  });

  it('a FAILED full-set fetch makes "Bulk edit" say so instead of dying silently', async () => {
    // Review finding 3, the twin of the loading guards: "error is not
    // loading". The modal renders nothing until the set arrives, so without
    // this the button simply stops responding — and re-clicking it re-sets
    // state it already holds, so nothing re-renders and nothing refetches.
    let fullSetAttempts = 0;
    server.use(
      http.get('/api/v1/inventory/spools', ({ request }) => {
        const url = new URL(request.url);
        listRequests.push(url);
        if (url.searchParams.get('all') === 'true') {
          fullSetAttempts += 1;
          return new HttpResponse(null, { status: 500 });
        }
        if (!url.searchParams.has('page')) return HttpResponse.json(SPOOLS);
        return HttpResponse.json({
          items: SPOOLS.map((s) => ({ ...s, k_profile_count: 0, k_profiles: null })),
          meta: { total: SPOOLS.length, current_page: 1, per_page: 24, last_page: 1 },
        });
      })
    );
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));

    fireEvent.click(screen.getByRole('button', { name: /Bulk edit/ }));
    expect(await screen.findByText('Bulk action failed')).toBeInTheDocument();
    expect(screen.queryByText('Bulk edit spools')).toBeNull();

    // And the button is live again: closing on the error disables the query,
    // so the next click re-enables it and a fresh attempt starts.
    const attemptsAfterFirst = fullSetAttempts;
    fireEvent.click(screen.getByRole('button', { name: /Bulk edit/ }));
    await waitFor(() => expect(fullSetAttempts).toBeGreaterThan(attemptsAfterFirst), { timeout: 5000 });
  });

  it('"Reset all counters" offers itself off the SERVED count and fetches its ids only once armed', async () => {
    // The button used to be gated on a fetched id list — which is why the
    // list had to be fetched on every visit. It now reads the served counts,
    // and the ids arrive behind the confirmation.
    let resetBody: { spool_ids: number[] } | null = null;
    server.use(
      http.get('/api/v1/inventory/stats', () =>
        HttpResponse.json({ ...STATS, total_consumed_g: 1234, total_spools: 2 })
      ),
      http.post('/api/v1/inventory/spools/reset-consumed-counter-bulk', async ({ request }) => {
        resetBody = (await request.json()) as { spool_ids: number[] };
        return HttpResponse.json({ reset: resetBody.spool_ids.length });
      })
    );
    render(<InventoryPageRouter />);

    const eraser = await screen.findByLabelText('Reset all counters');
    expect(fullSetRequests()).toEqual([]); // offered without fetching anything

    fireEvent.click(eraser);
    // The confirmation's count is served, so it is right immediately.
    await waitFor(() => expect(screen.getByText(/all 2 active spools/)).toBeInTheDocument());
    await waitFor(() => expect(fullSetRequests().length).toBe(1));

    fireEvent.click(screen.getByRole('button', { name: 'Reset counter' }));
    // Every id, archived included — the mutation is unchanged, only its
    // source moved behind the arming click.
    await waitFor(() => expect(resetBody).toEqual({ spool_ids: [1, 2] }));
  });

  it('the Archived tab re-states archived=archived on the list AND the facets', async () => {
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));

    fireEvent.click(screen.getByRole('button', { name: /^Archived$/ }));

    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('archived') === 'archived')).toBe(true)
    );
    await waitFor(() =>
      expect(facetsRequests.some((u) => u.searchParams.get('archived') === 'archived')).toBe(true)
    );
  });

  it('a usage chip becomes the usage param', async () => {
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));

    fireEvent.click(screen.getByRole('button', { name: /^Used$/ }));

    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('usage') === 'used')).toBe(true)
    );
  });

  it('search reaches the server as q (debounced)', async () => {
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));

    fireEvent.change(screen.getByPlaceholderText(/search/i), { target: { value: 'sun' } });

    await waitFor(
      () => expect(pageRequests().some((u) => u.searchParams.get('q') === 'sun')).toBe(true),
      { timeout: 2000 },
    );
  });

  it('a swatch-column sort is remapped to color_name (operator ruling – no rgba sort key server-side)', async () => {
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'rgba', direction: 'asc' }));
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));
    const u = pageRequests()[0];
    expect(u.searchParams.get('sort_by')).toBe('color_name_asc');
  });

  it('passes storage temperature sort to the server before pagination', async () => {
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'temperature', direction: 'desc' }));
    render(<InventoryPageRouter />);
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('sort_by') === 'temperature_desc')).toBe(true)
    );
  });

  it('grouped mode drops a sort outside the group-key subset instead of sending it (the server 400s on those)', async () => {
    localStorage.setItem('bamdude-inventory-group', 'true');
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'weight_check', direction: 'desc' }));
    render(<InventoryPageRouter />);
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('group_similar') === 'true')).toBe(true)
    );
    const grouped = pageRequests().find((u) => u.searchParams.get('group_similar') === 'true')!;
    expect(grouped.searchParams.has('sort_by')).toBe(false);
  });

  it('grouped mode keeps a group-key sort (color_name via the swatch remap included)', async () => {
    localStorage.setItem('bamdude-inventory-group', 'true');
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'color_combined', direction: 'desc' }));
    render(<InventoryPageRouter />);
    await waitFor(() =>
      expect(
        pageRequests().some(
          (u) =>
            u.searchParams.get('group_similar') === 'true' &&
            u.searchParams.get('sort_by') === 'color_name_desc',
        ),
      ).toBe(true)
    );
  });

  it.each([
    ['#', 'id'], ['Lot', 'lot'], ['Purchased', 'purchase_date'], ['Location', 'location'],
    ['Label', 'label_weight'], ['Net', 'net'], ['Remaining', 'remaining'],
  ])('sorts grouped rows by %s in both directions on the server', async (label, key) => {
    localStorage.setItem('bamdude-inventory-group', 'true');
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'material', direction: 'asc' }));
    render(<InventoryPageRouter />);
    const header = await screen.findByRole('columnheader', { name: label });
    for (const direction of ['asc', 'desc']) {
      fireEvent.click(header);
      await waitFor(() => expect(pageRequests().some((u) =>
        u.searchParams.get('group_similar') === 'true' && u.searchParams.get('sort_by') === `${key}_${direction}`,
      )).toBe(true));
    }
  });

  it.each([['#', 'id'], ['Lot', 'lot'], ['Purchased', 'purchase_date'], ['Net', 'net'], ['Remaining', 'remaining']])(
    'sorts lazily fetched group members by %s in both directions', async (label, key) => {
      localStorage.setItem('bamdude-inventory-group', 'true');
      localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'material', direction: 'asc' }));
      const members = [
        { ...SPOOLS[0], id: 30, lot: 1, purchase_date: '2026-01-01T00:00:00Z', weight_used: 900 },
        { ...SPOOLS[0], id: 10, lot: 3, purchase_date: '2026-03-01T00:00:00Z', weight_used: 100 },
        { ...SPOOLS[0], id: 20, lot: 2, purchase_date: '2026-02-01T00:00:00Z', weight_used: 500 },
      ];
      server.use(
        http.get('/api/v1/inventory/spools', ({ request }) => {
          listRequests.push(new URL(request.url));
          return HttpResponse.json({ items: [{
            ...SPOOLS[0], group_count: 3, ids: [10, 20, 30], remaining_total: 1500, weight_used_total: 1500,
            representative: members[1],
          }], meta: { total: 1, current_page: 1, per_page: 50, last_page: 1 } });
        }),
        http.get('/api/v1/inventory/spools/:id', ({ params }) =>
          HttpResponse.json(members.find((m) => m.id === Number(params.id))),
        ),
      );
      render(<InventoryPageRouter />);
      fireEvent.click(await findByHint('#10, #20, #30'));
      const header = screen.getByRole('columnheader', { name: label });
      const memberIds = () => screen.getAllByRole('row').slice(2).map((row) =>
        members.find((m) => within(row).queryByText(String(m.id), { exact: true }))?.id,
      );
      await waitFor(() => expect(memberIds()).toHaveLength(3));
      const ascending = key === 'lot' || key === 'purchase_date' || key === 'net' || key === 'remaining'
        ? [30, 20, 10] : [10, 20, 30];
      fireEvent.click(header);
      await waitFor(() => expect(memberIds()).toEqual(ascending));
      fireEvent.click(header);
      await waitFor(() => expect(memberIds()).toEqual([...ascending].reverse()));
      // Sorting members must not replace the stable header's representative.
      const lotColumn = screen.getAllByRole('columnheader').indexOf(screen.getByRole('columnheader', { name: 'Lot' }));
      expect(within(screen.getAllByRole('row')[1]).getAllByRole('cell')[lotColumn]).toHaveTextContent(/^3$/);
    },
  );

  it.each([1250, null])('uses the complete group weight for Weight Check (%s)', async (scaleWeight) => {
    localStorage.setItem('bamdude-inventory-group', 'true');
    localStorage.setItem('bamdude-inventory-columns', JSON.stringify([
      { id: 'weight_check', label: 'Weight Check', visible: true },
    ]));
    const members = [
      { ...SPOOLS[0], id: 10, core_weight: 100, last_scale_weight: 1100 },
      { ...SPOOLS[0], id: 20, core_weight: 150, weight_used: 1200, last_scale_weight: scaleWeight === null ? null : 150 },
    ];
    server.use(
      http.get('/api/v1/inventory/spools', () => HttpResponse.json({
        items: [{
          ...members[0], group_count: 2, ids: [10, 20], representative: members[0],
          remaining_total: 1000, weight_used_total: 1200, core_weight_total: 250, scale_weight_total: scaleWeight,
        }],
        meta: { total: 1, current_page: 1, per_page: 50, last_page: 1 },
      })),
      http.get('/api/v1/inventory/spools/:id', ({ params }) =>
        HttpResponse.json(members.find((spool) => spool.id === Number(params.id))),
      ),
    );
    render(<InventoryPageRouter />);
    const open = await findByHint('#10, #20');
    const group = open.closest('tr')!;
    expect(within(group).queryByText('1100g')).toBeNull();
    if (scaleWeight === null) {
      expect(getByHint('No scale measurement', group)).toBeInTheDocument();
    } else {
      expect(getByHint(/Calculated: 1250g.*within tolerance/s, group)).toHaveTextContent('1250g');
    }
    fireEvent.click(open);
    expect(await screen.findByText('1100g')).toBeInTheDocument();
  });

  it.each([true, false])('reports a group shortfall below total tare (first column: %s)', async (firstColumn) => {
    localStorage.setItem('bamdude-inventory-group', 'true');
    const weight = { id: 'weight_check', label: 'Weight Check', visible: true };
    const material = { id: 'material', label: 'Material', visible: true };
    localStorage.setItem('bamdude-inventory-columns', JSON.stringify(firstColumn ? [weight, material] : [material, weight]));
    const members = [
      { ...SPOOLS[0], id: 10, core_weight: 100, last_scale_weight: 90 },
      { ...SPOOLS[0], id: 20, core_weight: 150, weight_used: 1200, last_scale_weight: 140 },
    ];
    server.use(
      http.get('/api/v1/inventory/spools', () => HttpResponse.json({
        items: [{
          ...members[0], group_count: 2, ids: [10, 20], representative: members[0],
          remaining_total: 1000, weight_used_total: 1200, core_weight_total: 250, scale_weight_total: 230,
        }],
        meta: { total: 1, current_page: 1, per_page: 50, last_page: 1 },
      })),
      http.get('/api/v1/inventory/spools/:id', ({ params }) =>
        HttpResponse.json(members.find((spool) => spool.id === Number(params.id))),
      ),
    );
    render(<InventoryPageRouter />);
    const open = await findByHint('#10, #20');
    const group = open.closest('tr')!;
    expect(within(group).getByText('230g').parentElement).toHaveAttribute(
      'data-hint', 'Scale: 230g\nCalculated: 1250g\nDifference: -1020g (mismatch!)',
    );
    fireEvent.click(open);
    expect((await screen.findByText('90g')).parentElement).toHaveAttribute(
      'data-hint', 'Scale: 90g\nCalculated: 1100g\nDifference: -10g (within tolerance)',
    );
  });

  it('orders Spoolman groups by total net weight rather than the first member weight', async () => {
    localStorage.setItem('bamdude-inventory-group', 'true');
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'net', direction: 'asc' }));
    server.use(
      http.get('/api/v1/settings/spoolman', () => HttpResponse.json({ spoolman_enabled: 'true', spoolman_url: '' })),
      http.get('/api/v1/spoolman/inventory/spools', () => HttpResponse.json([
        { ...SPOOLS[0], id: 10, weight_used: 800 },
        { ...SPOOLS[0], id: 20, weight_used: 800 },
        { ...SPOOLS[1], id: 30, weight_used: 700 },
      ])),
      http.get('/api/v1/spoolman/inventory/slot-assignments/all', () => HttpResponse.json([])),
    );
    render(<InventoryPageRouter />);
    const group = await findByHint(/#(?:10, #20|20, #10)/);
    const single = screen.getByText('30', { exact: true });
    expect(screen.getAllByRole('row').slice(1)).toEqual([single.closest('tr'), group.closest('tr')]);
    fireEvent.click(screen.getByRole('columnheader', { name: 'Net' }));
    await waitFor(() => expect(screen.getAllByRole('row').slice(1)).toEqual([group.closest('tr'), single.closest('tr')]));
  });

  it('exports every spool the filters match – by a one-time link the browser saves', async () => {
    let linkBody: Record<string, unknown> | null = null;
    server.use(
      http.post('/api/v1/inventory/spools/export/link', async ({ request }) => {
        linkBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ url: '/api/v1/inventory/spools/export/dl/g/inv.csv?usage=used', expires_in: 120 });
      }),
    );
    render(<InventoryPageRouter />);
    await waitFor(() => expect(pageRequests().length).toBeGreaterThan(0));
    fireEvent.click(screen.getByRole('button', { name: /^Used$/ }));
    await waitFor(() => expect(pageRequests().some((u) => u.searchParams.get('usage') === 'used')).toBe(true));

    fireEvent.click(screen.getByRole('button', { name: /^Export$/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Export' }));

    await waitFor(() =>
      expect(startNativeDownload).toHaveBeenCalledWith('/api/v1/inventory/spools/export/dl/g/inv.csv?usage=used'),
    );
    expect(linkBody).toMatchObject({ archived: 'active', usage: 'used', format: 'csv' });
    expect(linkBody).not.toHaveProperty('page');
    expect(linkBody).not.toHaveProperty('sort_by');
  });

  it('"Select all N matching" rides the ids endpoint under the same filters and materializes the selection', async () => {
    render(<InventoryPageRouter />);
    // Wait for rows.
    await waitFor(() => expect(screen.getAllByLabelText('Select this spool').length).toBe(2));

    // Tick one row — the bulk bar appears with the explicit select-all action.
    fireEvent.click(screen.getAllByLabelText('Select this spool')[0]);
    const selectAll = await screen.findByRole('button', { name: /Select all 2 matching the filter/ });
    fireEvent.click(selectAll);

    await waitFor(() => expect(idsRequests.length).toBeGreaterThan(0));
    const u = idsRequests[0];
    // Same tab scoping as the list — and never any paging/sort params.
    expect(u.searchParams.get('archived')).toBe('active');
    expect(u.searchParams.has('page')).toBe(false);
    expect(u.searchParams.has('sort_by')).toBe(false);

    // The answer became an explicit id set: the toolbar now counts ALL of it.
    await waitFor(() => expect(screen.getByText('2 selected')).toBeInTheDocument());
  });

  it('the selection bar\'s print button counts what it will print', async () => {
    // It said "Print label for this spool" over any number of ticked rows.
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getAllByLabelText('Select this spool').length).toBe(2));

    fireEvent.click(screen.getAllByLabelText('Select this spool')[0]);
    expect(await screen.findByRole('button', { name: 'Print label for the selected spool' })).toBeInTheDocument();

    fireEvent.click(screen.getAllByLabelText('Select this spool')[1]);
    expect(await screen.findByRole('button', { name: 'Print labels for the selected spools' })).toBeInTheDocument();
  });

  it('the cards view opts into include_k_profiles (per-profile chips need the array – T1 projection gap)', async () => {
    localStorage.setItem(
      'bamdude-inventory-filters',
      JSON.stringify({ viewMode: 'cards' }),
    );
    render(<InventoryPageRouter />);
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('include_k_profiles') === 'true')).toBe(true)
    );
  });
});

describe('InventoryPage – the «Last dried» column', () => {
  const DRIED = {
    ...baseSpool, id: 1, material: 'PLA', brand: 'eSun',
    last_dried_at: '2026-10-06T11:05:01', last_dried_temp: 55, last_dried_hours: 8,
  };
  const BY_HAND = { ...baseSpool, id: 2, material: 'PETG', brand: 'SUNLU', last_dried_at: '2026-09-01T08:00:00' };
  const NEVER = { ...baseSpool, id: 3, material: 'ABS', brand: 'Other', last_dried_at: null };

  // The stored moments are UTC; the page shows them as the browser's own date.
  const shown = (stored: string) => formatDateInput(parseUTCDate(stored)!);

  const showColumn = () => localStorage.setItem(
    'bamdude-inventory-columns',
    JSON.stringify([
      { id: 'id', label: '#', visible: true },
      { id: 'material', label: 'Material', visible: true },
      { id: 'last_dried', label: 'Last dried', visible: true },
    ]),
  );

  beforeEach(() => {
    localStorage.clear();
    setupHandlers();
    server.use(
      http.get('/api/v1/inventory/spools', ({ request }) => {
        listRequests.push(new URL(request.url));
        return HttpResponse.json({
          items: [DRIED, BY_HAND, NEVER].map((s) => ({ ...s, k_profile_count: 0, k_profiles: [] })),
          meta: { total: 3, current_page: 1, per_page: 24, last_page: 1 },
        });
      }),
    );
  });

  it('is hidden until the operator switches it on', async () => {
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getAllByRole('columnheader').length).toBeGreaterThan(3));
    expect(screen.queryByRole('columnheader', { name: /Last dried/ })).toBeNull();
  });

  it('shows the date with what the cycle recorded, the date alone when set by hand, nothing when never', async () => {
    showColumn();
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getByRole('columnheader', { name: /Last dried/ })).toBeInTheDocument());
    const rows = await screen.findAllByRole('row');
    const row = (id: number) => rows.find((r) => within(r).queryByText(String(id), { selector: 'span' }))!;
    expect(within(row(1)).getByText(shown(DRIED.last_dried_at))).toBeInTheDocument();
    expect(within(row(1)).getByText('55 °C · 8 h')).toBeInTheDocument();
    expect(within(row(2)).getByText(shown(BY_HAND.last_dried_at))).toBeInTheDocument();
    expect(within(row(2)).queryByText(/°C/)).toBeNull();
    expect(within(row(3)).queryByText(/°C/)).toBeNull();
    expect(within(row(3)).queryByText(/2026/)).toBeNull();
  });

  it('sorts on the server under its own key', async () => {
    showColumn();
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'last_dried', direction: 'desc' }));
    render(<InventoryPageRouter />);
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('sort_by') === 'last_dried_desc')).toBe(true)
    );
  });

  it('a card says when its spool was last dried, and says nothing for one never dried', async () => {
    localStorage.setItem('bamdude-inventory-filters', JSON.stringify({ viewMode: 'cards' }));
    render(<InventoryPageRouter />);
    expect(await screen.findByText(`${shown(DRIED.last_dried_at)} · 55 °C · 8 h`)).toBeInTheDocument();
    expect(screen.getByText(shown(BY_HAND.last_dried_at))).toBeInTheDocument();
    expect(screen.getAllByText(/Last dried/)).toHaveLength(2);
  });
});

describe('InventoryPage – the Forecast tab renders server-computed rows', () => {
  beforeEach(() => {
    localStorage.clear();
    setupHandlers();
    // The panel's remaining side feeds — the settings CRUD surfaces and the
    // shopping list stayed client-called through the forecast-server-side
    // rewrite; answered empty so opening the tab settles cleanly. The
    // 5000-row /inventory/usage feed is deliberately NOT handled: the panel
    // must never call it again, and an unhandled request would fail loudly.
    server.use(
      http.get('/api/v1/inventory/sku-settings', () => HttpResponse.json([])),
      http.get('/api/v1/inventory/shopping-list', () => HttpResponse.json([])),
    );
  });

  it('a plain inventory visit fires ZERO all=true fetches – the cycle\'s whole point', async () => {
    render(<InventoryPageRouter />);
    // Settle: rows on screen and the stats bar rendered off the endpoint. A
    // leaked panel query would show up as a GET /inventory/forecast —
    // mount-time queries fire in the same tick as the page's own, so by the
    // time the list has settled it would already be in the count.
    await waitFor(() => expect(screen.getAllByLabelText('Select this spool').length).toBe(2));
    await waitFor(() => expect(statsRequests.length).toBe(1));
    // Task 5: the last full-table fetch is gone. The stats bar reads
    // GET /inventory/stats and the remaining full-set consumers are gated on
    // their own modal being open — nothing downloads the inventory to render
    // a page of it.
    expect(fullSetRequests()).toEqual([]);
    expect(forecastRequests.length).toBe(0);
  });

  it('the stats cards render the SERVED numbers, not a client aggregate', async () => {
    server.use(
      http.get('/api/v1/inventory/stats', () =>
        HttpResponse.json({
          ...STATS,
          total_weight_g: 4321,
          low_stock_count: 7,
          active_spools: 9,
          by_material: [{ material: 'ASA', count: 3, remaining_g: 4321 }],
        })
      )
    );
    render(<InventoryPageRouter />);

    // Numbers no client aggregate over the two mocked spools could produce.
    await waitFor(() => expect(screen.getByText('7')).toBeInTheDocument()); // low stock
    expect(screen.getByText(/9 spools/)).toBeInTheDocument(); // active count
    expect(screen.getByText('ASA')).toBeInTheDocument(); // by-material chip
    expect(fullSetRequests()).toEqual([]);
  });

  it('opening the Forecast tab fires the server forecast query – never a full-set spool feed (task 4)', async () => {
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getAllByLabelText('Select this spool').length).toBe(2));
    const fullSetBefore = fullSetRequests().length; // the stats feed

    const forecastTab = screen.getByRole('button', { name: /^Forecast$/ });
    await waitFor(() => expect(forecastTab).toBeEnabled());
    fireEvent.click(forecastTab);

    // The panel's ONE feed: server-sorted, server-paged forecast rows.
    await waitFor(() => expect(forecastRequests.length).toBeGreaterThan(0));
    const u = forecastRequests[0];
    expect(u.searchParams.get('page')).toBe('1');
    expect(u.searchParams.get('per_page')).toBe('50');
    expect(u.searchParams.get('sort_by')).toBe('material_asc');

    // And the panel renders its SKU rows off the served response.
    await waitFor(() => expect(screen.getByText('eSun PLA Blue')).toBeInTheDocument());
    expect(screen.getByText('SUNLU PETG Blue')).toBeInTheDocument();

    // The old panel-owned all=true spool feed (and the 5000-row usage feed)
    // are DEAD — no new full-set request beyond the page's own stats feed.
    expect(fullSetRequests().length).toBe(fullSetBefore);
  });

  it('Spoolman mode + a persisted forecast viewMode mounts the panel over the Spoolman doors – zero local-inventory traffic (task-6 guard, T5 review Minor 1)', async () => {
    // Until 2026-11-15 the Forecast tab did not exist in Spoolman mode and this
    // test pinned that a persisted viewMode never mounted the panel — because a
    // mounted panel would have forecast the LOCAL inventory under a Spoolman
    // UI. The tab now works there (upstream 1d86cff5a): the server's engine
    // forecasts the Spoolman spools, and the panel's own spool lookups go to
    // the Spoolman list. What the guard was FOR is unchanged and still pinned:
    // not one request reaches the local spool table.
    localStorage.setItem('bamdude-inventory-filters', JSON.stringify({ viewMode: 'forecast' }));
    server.use(
      // Spoolman mode renders OUR page with spoolmanMode=true, with or
      // without an address.
      http.get('/api/v1/settings/spoolman', () =>
        HttpResponse.json({ spoolman_enabled: 'true', spoolman_url: '' })
      ),
      http.get('/api/v1/spoolman/inventory/spools', () => HttpResponse.json(SPOOLS)),
    );
    render(<InventoryPageRouter />);

    // The panel is what renders — a PANEL-ONLY control is the marker, not the
    // joined "brand material colour" label the Spoolman table also composes.
    expect(await screen.findByText('Shopping List')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Forecast' })).toHaveAttribute('aria-pressed', 'true');
    expect(JSON.parse(localStorage.getItem('bamdude-inventory-filters') ?? '{}').viewMode).toBe('forecast');
    // Its feed is the one forecast endpoint; the server picks the inventory.
    await waitFor(() => expect(forecastRequests.length).toBeGreaterThan(0));
    // …and NOTHING asked the local spool table for spools: no list (the
    // cold-load flicker is gated on the verdict — final review F4) and no full
    // set. The local table is not the inventory in this mode. (The page's own
    // filter-options query fires once before the mode is known; the PANEL's
    // lookups are pinned in ForecastPanelSpoolman.test.tsx.)
    expect(fullSetRequests()).toEqual([]);
    expect(listRequests).toEqual([]);
  });
});

describe('InventoryPage – page mutations drop the selection (review round 2, finding 1)', () => {
  beforeEach(() => {
    localStorage.clear();
    setupHandlers();
  });

  // The clamp test drives a background refetch through TanStack's public
  // focusManager; restore its automatic behaviour so no state leaks into
  // the other tests in this file.
  afterEach(() => {
    focusManager.setFocused(undefined);
  });

  /**
   * Shadows the default spools handler with a MULTI-PAGE, mutable-meta pool:
   * the pager renders its arrows only when last_page > 1, and shrinking
   * `state.lastPage` between requests reproduces the background-shrink race
   * the out-of-range clamp exists for.
   */
  function useMultiPagePool(state: { lastPage: number; total: number }) {
    server.use(
      http.get('/api/v1/inventory/spools', ({ request }) => {
        const url = new URL(request.url);
        listRequests.push(url);
        if (!url.searchParams.has('page')) return HttpResponse.json(SPOOLS);
        if (url.searchParams.get('all') === 'true') {
          return HttpResponse.json({
            items: SPOOLS.map((s) => ({ ...s, k_profile_count: 0, k_profiles: null })),
            meta: { total: SPOOLS.length, current_page: 1, per_page: SPOOLS.length, last_page: 1 },
          });
        }
        return HttpResponse.json({
          items: SPOOLS.map((s) => ({ ...s, k_profile_count: 0, k_profiles: null })),
          meta: {
            total: state.total,
            current_page: Number(url.searchParams.get('page') ?? '1'),
            per_page: 24,
            last_page: state.lastPage,
          },
        });
      }),
    );
  }

  it('a pager click clears the selection – the bulk bar never stays armed over swapped-out rows', async () => {
    useMultiPagePool({ lastPage: 2, total: 30 });
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getAllByLabelText('Select this spool').length).toBe(2));

    fireEvent.click(screen.getAllByLabelText('Select this spool')[0]);
    expect(await screen.findByText('1 selected')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Next page' }));

    // The handler serves the SAME rows on page 2, so if the clear were
    // removed the still-selected id would keep the bar reading "1 selected"
    // — this waitFor would time out (verified red under exactly that
    // mutation).
    await waitFor(() => expect(screen.queryByText('1 selected')).not.toBeInTheDocument());
  });

  it('an out-of-range clamp drops the selection with the page – the twice-shipped library bug', async () => {
    const state = { lastPage: 2, total: 30 };
    useMultiPagePool(state);
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getAllByLabelText('Select this spool').length).toBe(2));

    // Land on page 2 while it legitimately exists.
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('page') === '2')).toBe(true)
    );

    // Arm a selection on the later page.
    fireEvent.click(screen.getAllByLabelText('Select this spool')[0]);
    expect(await screen.findByText('1 selected')).toBeInTheDocument();

    // The inventory shrinks under us; the next background refetch (driven
    // deterministically through the same focusManager transition a real
    // window refocus produces) answers page 2 with last_page=1 → the
    // render-phase clamp must reset the page AND drop the selection.
    state.lastPage = 1;
    state.total = 2;
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });

    await waitFor(() => expect(screen.queryByText('1 selected')).not.toBeInTheDocument());
    // And the clamp corrected the page — the follow-up request asks page 1.
    await waitFor(() => {
      const reqs = pageRequests();
      expect(reqs[reqs.length - 1].searchParams.get('page')).toBe('1');
    });
  });
});

// ── Final review wave ─────────────────────────────────────────────────────────

describe('InventoryPage – the Forecast tab is not a second list (final review, F3/F4/F9)', () => {
  beforeEach(() => {
    localStorage.clear();
    setupHandlers();
    // The panel's remaining client-called side feeds.
    server.use(
      http.get('/api/v1/inventory/sku-settings', () => HttpResponse.json([])),
      http.get('/api/v1/inventory/shopping-list', () => HttpResponse.json([])),
    );
  });

  /** Land straight on the Forecast tab, the way a returning operator does. */
  const onForecastTab = () =>
    localStorage.setItem('bamdude-inventory-filters', JSON.stringify({ viewMode: 'forecast' }));
  const onHistoryTab = () =>
    localStorage.setItem('bamdude-inventory-filters', JSON.stringify({ viewMode: 'history' }));

  it('fetches NO page of spool rows under the Forecast tab – and a persisted "All" cannot resurrect a full-table fetch there (F4)', async () => {
    // The sharp half of the finding: `pageSize` persists and accepts -1 →
    // `{all: true}`. Before the viewMode gate, a user who had once picked
    // "All" in the spools pager was firing a FULL-TABLE download every 30
    // seconds while sitting on the Forecast tab — the precise fetch this
    // cycle exists to have deleted, back through a stored preference. The
    // older "zero all=true on a plain visit" pins missed it because they run
    // at the default page size.
    onForecastTab();
    localStorage.setItem('bamdude-inventory-pageSize', '-1');
    render(<InventoryPageRouter />);

    // The panel paints its served rows…
    await waitFor(() => expect(screen.getByText('eSun PLA Blue')).toBeInTheDocument());
    // …and the list feed never ran, in either shape.
    expect(fullSetRequests()).toEqual([]);
    expect(pageRequests()).toEqual([]);
  });

  it('paints the panel without waiting on the spools list feed (F4)', async () => {
    // The panel used to render BEHIND `listLoading` — a LoadingBlock stood in
    // its place until a page of rows nobody displays had resolved. Here that
    // feed would never resolve at all; the panel must not care.
    onForecastTab();
    server.use(
      http.get('/api/v1/inventory/spools', async ({ request }) => {
        listRequests.push(new URL(request.url));
        await delay('infinite');
      }),
    );
    render(<InventoryPageRouter />);

    expect(await screen.findByText('eSun PLA Blue')).toBeInTheDocument();
    expect(screen.getByText('SUNLU PETG Blue')).toBeInTheDocument();
    // The caption still counts, off the served stats rather than list meta —
    // a bare `serverMeta?.total ?? 0` would read 0 here and disable the header
    // actions over a full inventory.
    expect(screen.getAllByText(/2 spools/).length).toBeGreaterThan(0);
  });

  it('hides parent spool filters and bulk actions on the Forecast tab', async () => {
    // Forecast rows are SKU projections, deliberately retaining recent
    // archived history. The parent controls filter an Active/Archived spool
    // list, so showing them here claims an effect they do not have.
    onForecastTab();
    render(<InventoryPageRouter />);

    await waitFor(() => expect(screen.getByText('eSun PLA Blue')).toBeInTheDocument());
    expect(screen.queryByPlaceholderText('Search spools...')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Active' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Archived' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Bulk edit' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Print labels/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Import CSV/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Export CSV/ })).toBeNull();
  });

  it('hides spool bulk actions on the History tab while keeping its ledger search', async () => {
    onHistoryTab();
    server.use(
      http.get('/api/v1/inventory/usage/facets', () =>
        HttpResponse.json({ statuses: [], printers: [], materials: [], brands: [] })
      ),
      http.get('/api/v1/inventory/usage', () =>
        HttpResponse.json({
          items: [],
          meta: { total: 0, current_page: 1, per_page: 50, last_page: 1 },
          totals: { weight_used: 0, cost: null },
        })
      ),
    );
    render(<InventoryPageRouter />);

    await waitFor(() => expect(screen.getByText('No usage recorded yet')).toBeInTheDocument());
    expect(screen.getByPlaceholderText('Search by print, spool or printer…')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Bulk edit' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Print labels/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Import CSV/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Export CSV/ })).toBeNull();
  });

  it('neither a visit nor the spool form downloads a page-less full array', async () => {
    // The category datalist now uses the active facets already shared with
    // the page. Opening the form must not revive the legacy full spool array.
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getAllByLabelText('Select this spool').length).toBe(2));
    expect(legacyArrayRequests()).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: /Add Spool/ }));
    await waitFor(() => expect(screen.getByRole('heading', { name: /Add Spool/ })).toBeInTheDocument());
    expect(facetsRequests.some((url) => url.searchParams.get('archived') === 'active')).toBe(true);
    expect(legacyArrayRequests()).toEqual([]);
  });
});

describe('InventoryPage – the material number', () => {
  const NUMBERED = { ...baseSpool, id: 1, material: 'PLA', brand: 'eSun', material_number: '15' };
  const PLAIN = { ...baseSpool, id: 2, material: 'PETG', brand: 'SUNLU', material_number: null };

  beforeEach(() => {
    localStorage.clear();
    setupHandlers();
    server.use(
      http.get('/api/v1/inventory/spools/facets', () =>
        HttpResponse.json({
          materials: ['PLA', 'PETG'], brands: ['eSun', 'SUNLU'], categories: [],
          material_numbers: ['15', 'A-7'], catalog_ids: [], colors: [],
        })
      ),
      http.get('/api/v1/inventory/spools', ({ request }) => {
        listRequests.push(new URL(request.url));
        return HttpResponse.json({
          items: [NUMBERED, PLAIN].map((s) => ({ ...s, k_profile_count: 0, k_profiles: [] })),
          meta: { total: 2, current_page: 1, per_page: 24, last_page: 1 },
        });
      }),
    );
  });

  it('its column is hidden until the operator switches it on', async () => {
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getAllByRole('columnheader').length).toBeGreaterThan(3));
    expect(screen.queryByRole('columnheader', { name: /Material number/ })).toBeNull();
  });

  it('the shown column carries the number and its server sort key', async () => {
    localStorage.setItem('bamdude-inventory-columns', JSON.stringify([
      { id: 'id', label: '#', visible: true },
      { id: 'material', label: 'Material', visible: true },
      { id: 'material_number', label: 'Material number', visible: true },
    ]));
    localStorage.setItem('bamdude-inventory-sort', JSON.stringify({ column: 'material_number', direction: 'asc' }));
    render(<InventoryPageRouter />);
    await waitFor(() => expect(screen.getByRole('columnheader', { name: /Material number/ })).toBeInTheDocument());
    expect(await screen.findByText('15', { selector: 'span' })).toBeInTheDocument();
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('sort_by') === 'material_number_asc')).toBe(true)
    );
  });

  it('its filter offers the served numbers and becomes the material_number param', async () => {
    render(<InventoryPageRouter />);
    const chip = await screen.findByRole('combobox', { name: 'Material number' });
    expect(within(chip).getByRole('option', { name: 'A-7' })).toBeInTheDocument();

    fireEvent.change(chip, { target: { value: 'A-7' } });
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('material_number') === 'A-7')).toBe(true)
    );

    fireEvent.change(chip, { target: { value: '__none__' } });
    await waitFor(() =>
      expect(pageRequests().some((u) => u.searchParams.get('material_number') === '__none__')).toBe(true)
    );
  });
});
