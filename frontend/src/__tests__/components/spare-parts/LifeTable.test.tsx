/**
 * The service-life tab: the installable items in the server's order (the longest-lived first),
 * how many wore out, their mean hours and how many are on printers now; the group filter offers
 * installable groups only, and a row opens the item.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { screen, waitFor, within, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { LifeTable } from '../../../components/spare-parts/LifeTable';
import type { SparePartGroup, SparePartItem, SparePartLifeRow } from '../../../api/client';

const base: SparePartItem = {
  id: 0, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: '', manufacturer: 'Bambu',
  values: [], models: [], universal: true, compatible: true, part_number: null, purchase_url: null,
  shelf_location: null, min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};

function life(id: number, name: string, extra: Partial<SparePartLifeRow>): SparePartLifeRow {
  return { ...base, id, name, retired: 0, mean_hours: null, on_printers: 0, ...extra };
}

function group(id: number, name: string, installable: boolean): SparePartGroup {
  return { id, name, unit: 'pcs', installable, is_archived: false, kind: 'part', wear_basis: null, item_count: 1, characteristics: [] };
}

let urls: URL[];

beforeEach(() => {
  urls = [];
  server.use(
    http.get('/api/v1/spare-parts/life', ({ request }) => {
      urls.push(new URL(request.url));
      return HttpResponse.json({
        items: [
          life(7, 'Nozzle Bambu 0.4', { retired: 3, mean_hours: 812.5, on_printers: 2 }),
          life(9, 'Nozzle Trianglelab 0.4', { retired: 1, mean_hours: 240, on_printers: 0 }),
          life(4, 'Hotend Bambu', {}),
        ],
        total: 3,
      });
    }),
  );
});

afterEach(() => {
  window.history.pushState({}, '', '/');
});

describe('LifeTable', () => {
  it('lists the server’s rows in its order with their figures', async () => {
    render(<LifeTable groups={[group(1, 'Nozzle', true), group(2, 'Belt', false)]} />);
    await screen.findByTestId('spare-part-life-7');
    const rows = screen.getAllByTestId(/^spare-part-life-/);
    expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual(['spare-part-life-7', 'spare-part-life-9', 'spare-part-life-4']);
    const first = rows[0];
    expect(within(first).getByText('3')).toBeInTheDocument();
    expect(within(first).getByText('812.5')).toBeInTheDocument();
    expect(within(first).getByText('2')).toBeInTheDocument();
    // A never-worn item: no mean.
    expect(within(rows[2]).getByText('–')).toBeInTheDocument();
  });

  it('offers installable groups only and sends the filter and the search', async () => {
    render(<LifeTable groups={[group(1, 'Nozzle', true), group(2, 'Belt', false)]} />);
    await screen.findByTestId('spare-part-life-7');
    const select = screen.getByLabelText('Group');
    expect(within(select).queryByRole('option', { name: 'Belt' })).not.toBeInTheDocument();
    fireEvent.change(select, { target: { value: '1' } });
    await userEvent.type(screen.getByLabelText('Search the items'), 'tri');
    await waitFor(() => {
      const last = urls[urls.length - 1];
      expect(last.searchParams.get('group_id')).toBe('1');
      expect(last.searchParams.get('q')).toBe('tri');
      expect(last.searchParams.get('offset')).toBe('0');
    });
  });

  it('opens the item from its row', async () => {
    render(<LifeTable groups={[group(1, 'Nozzle', true)]} />);
    await userEvent.click(await screen.findByRole('link', { name: 'Nozzle Trianglelab 0.4' }));
    expect(window.location.pathname).toBe('/maintenance/spare-parts/items/9');
  });
});
