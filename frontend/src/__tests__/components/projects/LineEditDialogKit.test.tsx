/**
 * «Edit line» holds the line's configuration as well as its fields (spec
 * order-line-edit-one-dialog): one Save, the configuration first and then the line's PATCH.
 * While one part is changed the other waits — the dry run counts from the SAVED quantity and
 * reservation, and a new kit recounts the reservation — material, colour and note go with
 * either. A PATCH refused after the configuration landed says so, and a second Save sends
 * only the PATCH.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';
import { render } from '../../utils';
import { api } from '../../../api/client';
import type { Order, Product } from '../../../api/client';
import { LineEditDialog } from '../../../components/projects/LineEditDialog';
import { makeLine, makeOrder } from '../../fixtures/orderDetail';

const product = {
  id: 7,
  name: 'Pipe',
  materials: ['PLA'],
  colors: [],
  parts: [
    { id: 5, kind: 'printed', name: 'Колба', qty_per_unit: 1, sort_order: 0, variant_option_ids: [] },
    { id: 6, kind: 'printed', name: 'straight tail', qty_per_unit: 1, sort_order: 1, variant_option_ids: [11] },
    { id: 8, kind: 'printed', name: 'angled tail', qty_per_unit: 1, sort_order: 2, variant_option_ids: [12] },
  ],
  variant_groups: [
    {
      id: 3,
      name: 'Хвіст',
      position: 0,
      default_option_id: 11,
      options: [
        { id: 11, name: 'прямий', position: 0, lines_count: 1, parts_count: 1 },
        { id: 12, name: 'кутовий', position: 1, lines_count: 0, parts_count: 1 },
      ],
    },
  ],
} as unknown as Product;

const line = makeLine({
  id: 21,
  product_id: 7,
  product_name: 'Pipe',
  quantity: 4,
  mode: 'product',
  config_key: '3=11',
  configuration: {
    choices: [{ group_id: 3, group_name: 'Хвіст', option_id: 11, option_name: 'прямий', is_default: true }],
    changed_parts: [],
  },
  material: null,
  color: null,
  note: null,
  from_stock_units: 0,
  from_finished: 0,
  from_kit_units: 0,
});
const order: Order = makeOrder({ id: 9, code: 'OR-0009', status: 'active', lines: [line] });
const noImpact = { reserved_before: 0, reserved_after: 0, finished_before: 0, finished_after: 0, dropping: [] };

const LOCKED_BY_KIT = 'The variants or the kit are changed – save them first: the reserve is recounted for the new kit';
const LOCKED_BY_QUANTITY =
  'The quantity or the stock is changed – save it first: the impact is counted from the saved line';

const radio = async (name: RegExp | string) =>
  within(await screen.findByRole('group', { name: 'Хвіст' })).getByRole('radio', { name });
const saveButton = () => screen.getByRole('button', { name: 'Save' });

describe('«Edit line» · the configuration beside the line’s fields', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getProduct').mockResolvedValue(product);
    vi.spyOn(api, 'getProductSources').mockResolvedValue({ parts: [] } as never);
    vi.spyOn(api, 'getProductStock').mockResolvedValue({ kits_available: 2, balances: [], movements: [] } as never);
    vi.spyOn(api, 'suggestStock').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'previewLineConfiguration').mockResolvedValue(noImpact);
  });

  it('shows the variants first, the kit folded, and the line’s fields below', async () => {
    render(<LineEditDialog order={order} line={line} onClose={() => {}} />);
    const dialog = await screen.findByRole('dialog', { name: 'Edit line' });
    expect(dialog).toHaveAccessibleDescription('Pipe · Хвіст: прямий');
    expect(await radio(/прямий/)).toBeChecked();
    const toggle = within(dialog).getByRole('button', { name: 'Kit composition · parts: 3' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(dialog).queryByRole('table')).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(within(dialog).getByRole('table')).toBeInTheDocument();
    expect(screen.getByLabelText('Quantity, pcs')).toBeEnabled();
  });

  it('a changed kit holds the quantity and the stock until it is saved; material, colour and note stay open', async () => {
    render(<LineEditDialog order={order} line={line} onClose={() => {}} />);
    fireEvent.click(await radio('кутовий'));
    expect(screen.getByLabelText('Quantity, pcs')).toBeDisabled();
    expect(screen.getByLabelText('From stock – part kits')).toBeDisabled();
    expect(screen.getByLabelText('From stock – ready')).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Pick from stock' })).toBeDisabled();
    expect(screen.getByText(LOCKED_BY_KIT)).toBeInTheDocument();
    expect(screen.getByLabelText('Material')).toBeEnabled();
    expect(screen.getByLabelText('Colour')).toBeEnabled();
    expect(screen.getByLabelText('Note')).toBeEnabled();
  });

  it('a changed quantity holds the variants and the kit until it is saved; the note stays open', async () => {
    render(<LineEditDialog order={order} line={line} onClose={() => {}} />);
    await radio(/прямий/);
    fireEvent.change(screen.getByLabelText('Quantity, pcs'), { target: { value: '5' } });
    expect(await screen.findByTestId('line-kit-locked')).toHaveTextContent(LOCKED_BY_QUANTITY);
    expect(await radio('кутовий')).toBeDisabled();
    // The kit can still be looked at, read-only.
    fireEvent.click(screen.getByRole('button', { name: 'Kit composition · parts: 3' }));
    expect(screen.getByLabelText('Колба – per unit')).toBeDisabled();
    expect(screen.getByLabelText('Note')).toBeEnabled();
  });

  it('saves the configuration first, then the line’s other fields, and closes', async () => {
    const put = vi.spyOn(api, 'setLineConfiguration').mockResolvedValue(order);
    const patch = vi.spyOn(api, 'updateOrderLine').mockResolvedValue(order);
    const onClose = vi.fn();
    render(<LineEditDialog order={order} line={line} onClose={onClose} />);
    fireEvent.click(await radio('кутовий'));
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'gift' } });
    await screen.findByText('The reserve will not change; there will be no extra surplus.');
    await waitFor(() => expect(saveButton()).toBeEnabled());
    fireEvent.click(saveButton());
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(put).toHaveBeenCalledWith(9, 21, { choices: { 3: 12 }, part_counts: {} });
    expect(patch).toHaveBeenCalledWith(9, 21, { note: 'gift' });
    expect(put.mock.invocationCallOrder[0]).toBeLessThan(patch.mock.invocationCallOrder[0]);
  });

  it('a line refused after its configuration landed says so; the next Save sends only the line', async () => {
    const put = vi.spyOn(api, 'setLineConfiguration').mockResolvedValue(order);
    const patch = vi.spyOn(api, 'updateOrderLine').mockRejectedValueOnce(new Error('Line is busy')).mockResolvedValue(order);
    const onClose = vi.fn();
    render(<LineEditDialog order={order} line={line} onClose={onClose} />);
    fireEvent.click(await radio('кутовий'));
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'gift' } });
    await screen.findByText('The reserve will not change; there will be no extra surplus.');
    await waitFor(() => expect(saveButton()).toBeEnabled());
    fireEvent.click(saveButton());

    expect(
      await screen.findByText('The configuration is saved; the rest of the line is not: Line is busy'),
    ).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByTestId('line-kit-locked')).toHaveTextContent(
      'The configuration is saved – close the dialog to change it again',
    );

    await waitFor(() => expect(saveButton()).toBeEnabled());
    fireEvent.click(saveButton());
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(put).toHaveBeenCalledTimes(1);
    expect(patch).toHaveBeenCalledTimes(2);
    expect(patch).toHaveBeenLastCalledWith(9, 21, { note: 'gift' });
  });
});
