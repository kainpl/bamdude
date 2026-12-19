/**
 * Where a person decides what counts a life (spec equipment-wear §1): a group's kind and the basis
 * its life is counted in («no life» sends null), an item's life in that basis and whether it is
 * depreciated separately. A group with no basis asks no life of its items.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { GroupEditor } from '../../../components/spare-parts/GroupEditor';
import { ItemForm } from '../../../components/spare-parts/ItemForm';
import type { SparePartGroup, SparePartItem } from '../../../api/client';

const group: SparePartGroup = {
  id: 2, name: 'Filter', unit: 'pcs', installable: true, is_archived: false, item_count: 1, characteristics: [],
  kind: 'accessory', wear_basis: 'prints',
};

const filter: SparePartItem = {
  id: 6, group_id: 2, group_name: 'Filter', unit: 'pcs', installable: true, name: 'Filter Bambu', manufacturer: 'Bambu',
  values: [], models: [], universal: true, compatible: true, part_number: null, purchase_url: null, shelf_location: null,
  min_quantity: null, note: null, is_archived: false, kind: 'accessory', wear_basis: 'prints', life_units: null,
  depreciate_separately: false,
};

let groupCalls: { method: string; body: Record<string, unknown> }[];
let itemUpdates: Record<string, unknown>[];

beforeEach(() => {
  groupCalls = [];
  itemUpdates = [];
  server.use(
    http.post('/api/v1/spare-parts/groups', async ({ request }) => {
      groupCalls.push({ method: 'POST', body: (await request.json()) as Record<string, unknown> });
      return HttpResponse.json({ ...group, id: 9 });
    }),
    http.patch('/api/v1/spare-parts/groups/2', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      groupCalls.push({ method: 'PATCH', body });
      return HttpResponse.json({ ...group, ...body });
    }),
    http.patch('/api/v1/spare-parts/items/6', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      itemUpdates.push(body);
      return HttpResponse.json({ ...filter, ...body });
    }),
  );
});

describe('GroupEditor – life', () => {
  it('creates an accessory group whose life is counted in prints', async () => {
    const user = userEvent.setup();
    render(<GroupEditor onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Name'), 'Filter');
    await user.selectOptions(within(dialog).getByLabelText('Kind'), 'accessory');
    await user.selectOptions(within(dialog).getByLabelText('Life counted in'), 'prints');
    await user.click(within(dialog).getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(groupCalls).toHaveLength(1));
    expect(groupCalls[0].body).toMatchObject({ name: 'Filter', kind: 'accessory', wear_basis: 'prints' });
  });

  it('takes a group’s life away with «No life»', async () => {
    const user = userEvent.setup();
    render(<GroupEditor group={group} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByLabelText('Life counted in'), 'No life');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(groupCalls).toHaveLength(1));
    expect(groupCalls[0].body).toMatchObject({ wear_basis: null });
  });
});

describe('ItemForm – life', () => {
  it('sets an item’s life in its group’s basis and depreciates it separately', async () => {
    const user = userEvent.setup();
    render(<ItemForm groups={[group]} item={filter} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Life of a new one, prints'), '300');
    await user.click(within(dialog).getByRole('checkbox', { name: 'Depreciated separately' }));
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(itemUpdates).toHaveLength(1));
    expect(itemUpdates[0]).toEqual({ life_units: 300, depreciate_separately: true });
  });

  it('asks no life of an item whose group counts none', async () => {
    render(<ItemForm groups={[{ ...group, wear_basis: null }]} item={{ ...filter, wear_basis: null }} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');

    expect(within(dialog).queryByLabelText(/Life of a new one/)).toBeNull();
    expect(within(dialog).queryByRole('checkbox', { name: 'Depreciated separately' })).toBeNull();
  });
});
