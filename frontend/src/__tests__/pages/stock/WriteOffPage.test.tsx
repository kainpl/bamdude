/**
 * `/stock/write-offs/:id` — the write-off act (spec workshop-write-offs-and-manual-issue,
 * item 17): drawn from its snapshot on the white sheet of the stock documents.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import { Route, Routes } from 'react-router';
import { render } from '../../utils';
import { ApiError, api } from '../../../api/client';
import type { WriteOff } from '../../../api/client';
import { WriteOffPage } from '../../../pages/stock/WriteOffPage';

const act: WriteOff = {
  id: 7,
  code: 'WO-0007',
  created_at: '2026-12-04T09:30:00',
  note: 'flooded shelf',
  units: 5,
  lines_count: 2,
  summary: [],
  created_by_name: 'olena',
  project_id: 5,
  order_code: 'OR-0005',
  order_name: 'Hall lights',
  supplier: { name: 'BamDude Workshop', address: 'Kyiv', phone: '', code: '1234', iban: '' },
  lines: [
    {
      position: 1,
      product_id: 1,
      product_name: 'Lamp',
      sku: 'LMP-1',
      configuration: {
        choices: [{ group_id: 1, group_name: 'Colour', option_id: 2, option_name: 'Black', is_default: false }],
        changed_parts: [],
      },
      part_name: null,
      quantity: 3,
    },
    {
      position: 2,
      product_id: 1,
      product_name: 'Lamp',
      sku: 'LMP-1',
      configuration: { choices: [], changed_parts: [] },
      part_name: 'shade',
      quantity: 2,
    },
  ],
};

const renderAt = (id = 7) => {
  window.history.pushState({}, '', `/stock/write-offs/${id}`);
  return render(
    <Routes>
      <Route path="/stock/write-offs/:id" element={<WriteOffPage />} />
    </Routes>,
  );
};

describe('WriteOffPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getWriteOff').mockResolvedValue(act);
  });

  it('the act: its heading, organisation, basis, reason, lines, total and signatures', async () => {
    renderAt();
    expect(await screen.findByRole('heading', { name: 'Write-off act WO-0007' })).toBeInTheDocument();
    const sheet = screen.getByTestId('write-off-sheet');
    expect(within(sheet).getByTestId('write-off-organisation')).toHaveTextContent('BamDude Workshop');
    expect(sheet).toHaveTextContent('Order OR-0005');
    expect(sheet).toHaveTextContent('Hall lights');
    expect(sheet).toHaveTextContent('flooded shelf');
    const rows = within(sheet).getAllByRole('row');
    expect(rows[1]).toHaveTextContent('Lamp');
    expect(rows[1]).toHaveTextContent('LMP-1');
    expect(rows[1]).toHaveTextContent('Colour: Black');
    expect(rows[2]).toHaveTextContent('shade');
    expect(within(sheet).getByTestId('write-off-total')).toHaveTextContent('5');
    expect(sheet).toHaveTextContent('Compiled by');
    expect(sheet).toHaveTextContent('olena');
    expect(sheet).toHaveTextContent('Approved by');
  });

  it('names the order with the external ID it recorded (spec workshop-variant-order-and-order-external-id, rule 10)', async () => {
    vi.spyOn(api, 'getWriteOff').mockResolvedValue({ ...act, order_external_id: '12345' });
    renderAt();
    expect(await screen.findByTestId('write-off-sheet')).toHaveTextContent('Order OR-0005 (12345)');
  });

  it('an act without an order is the stock’s', async () => {
    vi.spyOn(api, 'getWriteOff').mockResolvedValue({ ...act, project_id: null, order_code: null, order_name: null });
    renderAt();
    expect(await screen.findByTestId('write-off-sheet')).toHaveTextContent('Write-off from stock');
  });

  it('prints only when asked', async () => {
    const print = vi.spyOn(window, 'print').mockImplementation(() => {});
    renderAt();
    fireEvent.click(await screen.findByRole('button', { name: 'Print' }));
    expect(print).toHaveBeenCalledTimes(1);
  });

  it('an act out of the reader’s reach says whose it is, not «could not load»', async () => {
    vi.spyOn(api, 'getWriteOff').mockRejectedValue(
      new ApiError('Missing required permissions: stock:read', 403, 'workshop_read_required'),
    );
    renderAt();
    expect(await screen.findByText('This act is the stock’s — it opens for a stock reader')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  });

  it('an act that is gone says so', async () => {
    vi.spyOn(api, 'getWriteOff').mockRejectedValue(new ApiError('Write-off not found', 404));
    renderAt(99);
    expect(await screen.findByText('Write-off act not found')).toBeInTheDocument();
  });
});
