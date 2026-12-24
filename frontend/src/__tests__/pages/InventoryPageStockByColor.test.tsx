/**
 * Stock by color on the Inventory page (upstream #3284): what is left of each
 * material, subtype and color, opened from the By Material card. The local
 * inventory is summed by the server; a Spoolman one from the list the page holds.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render, getByHint } from '../utils';
import { server } from '../mocks/server';
import InventoryPageRouter from '../../pages/InventoryPage';

const STATS = {
  total_spools: 5, active_spools: 4, total_weight_g: 3200, total_consumed_g: 800, low_stock_count: 0,
  by_material: [{ material: 'PLA', count: 3, remaining_g: 2200 }, { material: 'PETG', count: 1, remaining_g: 1000 }],
};
const BY_COLOR = [
  { material: 'PLA', subtype: 'Basic', brand: 'Polymaker', color_name: 'Black', rgba: '101010FF', extra_colors: null, effect_type: null, count: 1, remaining_g: 1000 },
  { material: 'PETG', subtype: null, brand: 'eSun', color_name: 'Blue', rgba: '0000FFFF', extra_colors: null, effect_type: null, count: 1, remaining_g: 1000 },
  { material: 'PLA', subtype: 'Basic', brand: 'Bambu Lab', color_name: 'black', rgba: '000000FF', extra_colors: null, effect_type: null, count: 1, remaining_g: 800 },
  { material: 'PLA', subtype: 'Matte', brand: 'Bambu Lab', color_name: 'White', rgba: 'FFFFFFFF', extra_colors: null, effect_type: null, count: 1, remaining_g: 400 },
];
const spool = (over: Record<string, unknown>) => ({
  id: 1, material: 'PLA', subtype: 'Basic', brand: 'Acme', color_name: 'Black', rgba: '000000FF', label_weight: 1000, core_weight: 250,
  weight_used: 0, weight_used_baseline: 0, archived_at: null, k_profiles: [], created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
  ...over,
});

const tableRows = (panel: HTMLElement) =>
  within(panel).getAllByRole('row').slice(1).map((row) => within(row).getAllByRole('cell').map((cell) => cell.textContent?.trim()));

let asked = 0;
let spoolman = 'false';
beforeEach(() => {
  asked = 0;
  spoolman = 'false';
  localStorage.clear();
  server.use(
    http.get('/api/v1/settings/spoolman', () => HttpResponse.json({ spoolman_enabled: spoolman, spoolman_url: '' })),
    http.get('/api/v1/inventory/stats', () => HttpResponse.json(STATS)),
    http.get('/api/v1/inventory/stats/by-color', () => { asked += 1; return HttpResponse.json(BY_COLOR); }),
    http.get('/api/v1/inventory/spools', () =>
      HttpResponse.json({ items: [], meta: { total: 0, current_page: 1, per_page: 25, last_page: 1 } })),
    http.get('/api/v1/inventory/assignments', () => HttpResponse.json([])),
    http.get('/api/v1/spoolman/inventory/spools', () => HttpResponse.json([
      spool({ id: 1, weight_used: 300 }),
      spool({ id: 2, brand: 'eSun', weight_used: 1200 }),
      spool({ id: 3, archived_at: '2026-02-01T00:00:00Z' }),
    ])),
  );
});

async function openPanel() {
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: 'By color' }));
  return { user, panel: await screen.findByRole('region', { name: 'Stock by color' }) };
}

describe('InventoryPage – stock by color', () => {
  it('asks the server only when opened, and adds up the brands of one color', async () => {
    render(<InventoryPageRouter />);
    await screen.findByRole('button', { name: 'By color' });
    expect(asked).toBe(0);
    const { user, panel } = await openPanel();
    await waitFor(() => expect(tableRows(panel)).toEqual([
      ['PLA Basic', 'Black', '2', '1.8kg'],
      ['PLA Matte', 'White', '1', '400g'],
      ['PETG', 'Blue', '1', '1.0kg'],
    ]));
    expect(getByHint('Brands: Bambu Lab, Polymaker', panel)).toBeInTheDocument();
    await user.click(within(panel).getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('region', { name: 'Stock by color' })).toBeNull();
  });

  it('says so when the server does not answer', async () => {
    server.use(http.get('/api/v1/inventory/stats/by-color', () => HttpResponse.json({ detail: 'no' }, { status: 500 })));
    render(<InventoryPageRouter />);
    const { panel } = await openPanel();
    expect(await within(panel).findByRole('alert')).toHaveTextContent('Could not load the stock by color');
  });

  it('counts a Spoolman inventory from its own list', async () => {
    spoolman = 'true';
    render(<InventoryPageRouter />);
    // The page starts on the built-in cards until it knows the mode.
    expect((await screen.findAllByText('700g')).length).toBeGreaterThan(0);
    const { panel } = await openPanel();
    await waitFor(() => expect(tableRows(panel)).toEqual([['PLA Basic', 'Black', '2', '700g']]));
    expect(asked).toBe(0);
  });

  it('keeps Spoolman colors without a name apart, not under their subtype', async () => {
    spoolman = 'true';
    // Spoolman has no color name: the subtype arrives in its place, marked.
    const unnamed = { subtype: 'Matte', color_name: 'Matte', color_name_is_synthesized: true };
    server.use(http.get('/api/v1/spoolman/inventory/spools', () => HttpResponse.json([
      spool({ id: 1, ...unnamed, rgba: 'A1B2C3FF', weight_used: 300 }),
      spool({ id: 2, ...unnamed, rgba: '3C2B1AFF', weight_used: 600 }),
    ])));
    render(<InventoryPageRouter />);
    expect((await screen.findAllByText('700g')).length).toBeGreaterThan(0);
    const { panel } = await openPanel();
    await waitFor(() => expect(tableRows(panel)).toEqual([
      ['PLA Matte', '#A1B2C3', '1', '700g'],
      ['PLA Matte', '#3C2B1A', '1', '400g'],
    ]));
  });
});
