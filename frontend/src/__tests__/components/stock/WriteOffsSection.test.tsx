/**
 * The write-off acts' list (spec workshop-write-offs-and-manual-issue, item 16): the stock's
 * tab and an order's section, one table, the server's page.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import { render } from '../../utils';
import { api } from '../../../api/client';
import type { WriteOffPage, WriteOffRow } from '../../../api/client';
import { WriteOffsList, WriteOffsSection } from '../../../components/stock/WriteOffsSection';

const row: WriteOffRow = {
  id: 7,
  code: 'WO-0007',
  created_at: '2026-12-04T09:30:00',
  note: 'flooded shelf',
  units: 5,
  lines_count: 4,
  summary: [
    { product_name: 'Lamp', configuration: null, part_name: null, quantity: 3 },
    { product_name: 'Lamp', configuration: null, part_name: 'shade', quantity: 1 },
  ],
  created_by_name: 'olena',
  project_id: 5,
  order_code: 'OR-0005',
  order_name: 'Hall lights',
};

const page = (items: WriteOffRow[]): WriteOffPage => ({
  items,
  meta: { current_page: 1, last_page: 1, per_page: 24, total: items.length },
});

describe('WriteOffsList', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('lists each act with its code, reason, order, what went and who', async () => {
    vi.spyOn(api, 'getWriteOffs').mockResolvedValue(page([row, { ...row, id: 8, code: 'WO-0008', project_id: null, order_code: null, order_name: null }]));
    render(
      <WriteOffsList
        params={{ page: 1, per_page: 24, sort_by: 'created-desc' }}
        sort="created-desc"
        onSortChange={() => {}}
        perPage={24}
        onPageChange={() => {}}
        onPerPageChange={() => {}}
        empty={<p>nothing</p>}
      />,
    );
    const first = await screen.findByTestId('write-off-7');
    expect(within(first).getByRole('link', { name: 'WO-0007' })).toHaveAttribute('href', '/stock/write-offs/7');
    expect(first).toHaveTextContent('flooded shelf');
    expect(within(first).getByRole('link', { name: 'OR-0005' })).toHaveAttribute('href', '/projects/5');
    expect(first).toHaveTextContent('Lamp × 3');
    expect(first).toHaveTextContent('shade');
    expect(first).toHaveTextContent('+2 more');
    expect(first).toHaveTextContent('olena');
    expect(screen.getByTestId('write-off-8')).toHaveTextContent('stock');
  });

  it('the order carries the external ID the act recorded', async () => {
    vi.spyOn(api, 'getWriteOffs').mockResolvedValue(page([{ ...row, order_external_id: 'DA-7' }]));
    render(
      <WriteOffsList
        params={{ page: 1, per_page: 24, sort_by: 'created-desc' }}
        sort="created-desc"
        onSortChange={() => {}}
        perPage={24}
        onPageChange={() => {}}
        onPerPageChange={() => {}}
        empty={<p>nothing</p>}
      />,
    );
    const first = await screen.findByTestId('write-off-7');
    expect(within(first).getByRole('link', { name: 'OR-0005 (DA-7)' })).toHaveAttribute('href', '/projects/5');
  });

  it('an empty answer says what the place says', async () => {
    vi.spyOn(api, 'getWriteOffs').mockResolvedValue(page([]));
    render(
      <WriteOffsList
        params={{ page: 1, per_page: 24 }}
        sort="created-desc"
        onSortChange={() => {}}
        perPage={24}
        onPageChange={() => {}}
        onPerPageChange={() => {}}
        empty={<p>nothing here</p>}
      />,
    );
    expect(await screen.findByText('nothing here')).toBeInTheDocument();
  });
});

describe('WriteOffsSection (an order)', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('asks the order’s acts and shows them under a heading', async () => {
    const get = vi.spyOn(api, 'getWriteOffs').mockResolvedValue(page([row]));
    render(<WriteOffsSection projectId={5} />);
    expect(await screen.findByRole('heading', { name: 'Write-off acts' })).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith(expect.objectContaining({ project_id: 5 }));
    // The order is the page's own: its column is not repeated.
    expect(within(screen.getByTestId('write-off-7')).queryByRole('link', { name: 'OR-0005' })).toBeNull();
  });

  it('an order with no acts draws nothing', async () => {
    const get = vi.spyOn(api, 'getWriteOffs').mockResolvedValue(page([]));
    const { container } = render(<WriteOffsSection projectId={5} />);
    await waitFor(() => expect(get).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });
});
