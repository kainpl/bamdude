/**
 * The spare-parts catalog: groups with their characteristics, the items of
 * one, and a new item that is found, not doubled, when the catalog already
 * has its spelling.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { SparePartsPage } from '../../pages/SparePartsPage';

const groups = [
  {
    id: 1, name: 'Nozzle', unit: 'pcs', installable: true, is_archived: false, item_count: 1,
    characteristics: [
      { id: 10, group_id: 1, name: 'Diameter', numeric: true, position: 0 },
      { id: 11, group_id: 1, name: 'Material', numeric: false, position: 1 },
    ],
  },
  { id: 2, name: 'Lubricant', unit: 'ml', installable: false, is_archived: false, item_count: 1, characteristics: [] },
];

const nozzle = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4 hardened steel',
  manufacturer: 'Bambu', values: [
    { characteristic_id: 10, characteristic_name: 'Diameter', value: '0.4' },
    { characteristic_id: 11, characteristic_name: 'Material', value: 'hardened steel' },
  ],
  models: ['P1S', 'X1C'], universal: false, compatible: null, part_number: 'FAP014', purchase_url: null,
  shelf_location: 'B2', min_quantity: 2, note: null, is_archived: false,
};
const grease = {
  id: 6, group_id: 2, group_name: 'Lubricant', unit: 'ml', installable: false, name: 'Lubricant Super Lube',
  manufacturer: 'Super Lube', values: [], models: [], universal: true, compatible: null, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false,
};

let itemUrls: URL[];
let creates: Record<string, unknown>[];

beforeEach(() => {
  itemUrls = [];
  creates = [];
  window.history.pushState({}, '', '/maintenance/spare-parts');
  server.use(
    http.get('/api/v1/spare-parts/groups', () => HttpResponse.json(groups)),
    http.get('/api/v1/spare-parts/items', ({ request }) => {
      const url = new URL(request.url);
      itemUrls.push(url);
      const group = url.searchParams.get('group_id');
      return HttpResponse.json(group === '1' ? [nozzle] : group === '2' ? [grease] : [nozzle, grease]);
    }),
    http.get('/api/v1/spare-parts/suggestions/values', () => HttpResponse.json(['0.4', '0.6'])),
    http.get('/api/v1/spare-parts/suggestions/manufacturers', () => HttpResponse.json(['Bambu'])),
    http.get('/api/v1/printers/', () => HttpResponse.json([{ id: 1, name: 'Alpha', model: 'P1S', is_active: true, archived: false }])),
    http.post('/api/v1/spare-parts/items', async ({ request }) => {
      creates.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ item: nozzle, created: false });
    }),
  );
});

describe('SparePartsPage', () => {
  it('lists the groups and the items, universal ones said so', async () => {
    render(<SparePartsPage />);
    const groupCard = await screen.findByTestId('spare-part-group-1');
    expect(within(groupCard).getByText('Diameter')).toBeInTheDocument();
    expect(within(groupCard).getByText('numeric')).toBeInTheDocument();
    const nozzleRow = await screen.findByTestId('spare-part-item-5');
    expect(within(nozzleRow).getByText('P1S, X1C')).toBeInTheDocument();
    expect(within(nozzleRow).getByText('FAP014')).toBeInTheDocument();
    expect(within(screen.getByTestId('spare-part-item-6')).getByText('universal')).toBeInTheDocument();
  });

  it('narrows the items to a group and to a search', async () => {
    const user = userEvent.setup();
    render(<SparePartsPage />);
    await user.click(await screen.findByRole('button', { name: 'Lubricant' }));
    await waitFor(() => expect(itemUrls.at(-1)?.searchParams.get('group_id')).toBe('2'));
    await user.type(screen.getByLabelText('Search the catalog'), 'lube');
    await waitFor(() => expect(itemUrls.at(-1)?.searchParams.get('q')).toBe('lube'));
  });

  it('opens the item the catalog already has for that spelling', async () => {
    const user = userEvent.setup();
    render(<SparePartsPage />);
    await user.click(await screen.findByRole('button', { name: 'New item' }));
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByLabelText('Group'), '1');
    await user.type(within(dialog).getByLabelText('Manufacturer'), 'bambu');
    await user.type(within(dialog).getByLabelText('Diameter'), '0,4');
    await user.type(within(dialog).getByLabelText('Material'), 'Hardened  steel');
    await user.click(within(dialog).getByRole('button', { name: 'Find or add' }));

    await waitFor(() => expect(creates).toHaveLength(1));
    expect(creates[0]).toEqual({ group_id: 1, manufacturer: 'bambu', values: { 10: '0,4', 11: 'Hardened  steel' }, models: [] });
    const notice = await within(dialog).findByRole('status');
    expect(notice).toHaveTextContent('Already in the catalog');
    expect(notice).toHaveTextContent('Nozzle Bambu 0.4 hardened steel');
  });

  it('says when the item found for that spelling is archived', async () => {
    server.use(
      http.post('/api/v1/spare-parts/items', () => HttpResponse.json({ item: { ...nozzle, is_archived: true }, created: false })),
    );
    const user = userEvent.setup();
    render(<SparePartsPage />);
    await user.click(await screen.findByRole('button', { name: 'New item' }));
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByLabelText('Group'), '1');
    await user.type(within(dialog).getByLabelText('Manufacturer'), 'bambu');
    await user.click(within(dialog).getByRole('button', { name: 'Find or add' }));

    const notice = await within(dialog).findByRole('status');
    expect(notice).toHaveTextContent('Already in the catalog, archived: Nozzle Bambu 0.4 hardened steel');
    expect(within(dialog).getByRole('button', { name: 'Restore item' })).toBeInTheDocument();
  });
});
