/**
 * «Edit line» works on the line AS THE ORDER HOLDS IT NOW — not the snapshot taken when
 * «Edit line…» was clicked (WS-13 E4 final review M2). The configuration inside it seeds
 * its choices and counts from the line it is given and PUTs the whole body, so a stale
 * line would write back a configuration somebody else has changed meanwhile. Since the
 * configuration moved into «Edit line» (spec order-line-edit-one-dialog) the table hands
 * the dialog the current line on every render.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent, within, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { api } from '../../../api/client';
import type { Product, ProjectLine } from '../../../api/client';
import { OrderLinesTable } from '../../../components/projects/OrderLinesTable';
import { makeLine, makeOrder } from '../../fixtures/orderDetail';

const product = {
  id: 1,
  name: 'Flask',
  materials: [],
  colors: [],
  parts: [{ id: 1, kind: 'printed', name: 'body', qty_per_unit: 1, sort_order: 0, variant_option_ids: [] }],
  variant_groups: [],
} as unknown as Product;

function partsLine(qty: number): ProjectLine {
  return makeLine({
    id: 20,
    mode: 'parts',
    product_id: 1,
    product_name: 'Flask',
    quantity: 1,
    configuration: { choices: [], changed_parts: [{ part_id: 1, name: 'body', qty, standard_qty: 1 }] },
  });
}

describe('OrderLinesTable · «Edit line» follows the current line (final review M2)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getProduct').mockResolvedValue(product as never);
    vi.spyOn(api, 'getProductStock').mockResolvedValue({ kits_available: 0, balances: [], movements: [] } as never);
    vi.spyOn(api, 'suggestStock').mockResolvedValue({ items: [] });
  });

  it('shows the kit as the order holds it now', async () => {
    const view = render(<OrderLinesTable order={makeOrder({ id: 1, status: 'active', lines: [partsLine(3)] })} canEdit />);
    fireEvent.click(screen.getByRole('button', { name: 'Line actions: Flask' }));
    fireEvent.click(within(await screen.findByRole('menu')).getByRole('menuitem', { name: 'Edit line…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Edit line' });
    await waitFor(() => expect(within(dialog).getByRole('spinbutton', { name: /body/ })).toHaveValue(3));

    // Another session changed the part count while «Edit line» was open.
    view.rerender(<OrderLinesTable order={makeOrder({ id: 1, status: 'active', lines: [partsLine(5)] })} canEdit />);

    await waitFor(() => expect(within(dialog).getByRole('spinbutton', { name: /body/ })).toHaveValue(5));
  });
});
