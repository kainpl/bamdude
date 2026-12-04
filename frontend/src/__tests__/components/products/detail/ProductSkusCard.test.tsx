/**
 * «SKUs» on the composition tab (spec workshop-variant-skus, rules 13 and 15): a row per SKU
 * of a combination with the options it names, «Add SKU» and a row's «Edit» open the dialog —
 * the SKU and one choice per group, «Any» first — and «Delete» confirms. A refusal is read by
 * its code (`sku_ambiguous`, `sku_set_taken`), never by its sentence.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { render } from '../../../utils';
import { api, ApiError } from '../../../../api/client';
import type { Permission, Product } from '../../../../api/client';
import { ProductSkusCard } from '../../../../components/products/detail/ProductSkusCard';

const auth = vi.hoisted(() => ({ granted: null as Set<string> | null }));
vi.mock('../../../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../../contexts/AuthContext')>();
  return {
    ...actual,
    useAuth: () => {
      const real = actual.useAuth();
      return { ...real, hasPermission: (p: Permission) => auth.granted?.has(p) ?? real.hasPermission(p) };
    },
  };
});

const zero = { lines_count: 0, stock_count: 0, parts_count: 0 };
const product = {
  id: 7,
  code: 'PR-0007',
  name: 'Lamp',
  sku: 'LMP',
  parts: [],
  variant_groups: [
    {
      id: 1,
      name: 'Colour',
      position: 0,
      default_option_id: 10,
      ...zero,
      options: [
        { id: 10, name: 'White', position: 0, ...zero },
        { id: 11, name: 'Black', position: 1, ...zero },
      ],
    },
    {
      id: 2,
      name: 'Shade',
      position: 1,
      default_option_id: 20,
      ...zero,
      options: [
        { id: 20, name: 'Round', position: 0, ...zero },
        { id: 21, name: 'Square', position: 1, ...zero },
      ],
    },
  ],
  skus: [{ id: 5, sku: 'LMP-B', options: [{ group_id: 1, group: 'Colour', option_id: 11, option: 'Black' }] }],
} as unknown as Product;

function refused(message: string, code: string, extra: Partial<ApiError>) {
  return Object.assign(new ApiError(message, 409, code), extra);
}

describe('ProductSkusCard', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    auth.granted = new Set(['products:update']);
  });

  it('lists each SKU with the options it names', () => {
    render(<ProductSkusCard product={product} />);
    const row = screen.getByTestId('sku-row-5');
    expect(within(row).getByText('LMP-B')).toBeInTheDocument();
    expect(within(row).getByText('Colour: Black')).toBeInTheDocument();
  });

  it('says that every configuration takes the product’s SKU while there are none', () => {
    render(<ProductSkusCard product={{ ...product, skus: [] }} />);
    expect(screen.getByText(/every configuration takes the product’s SKU/)).toBeInTheDocument();
  });

  it('offers no doors without products:update', () => {
    auth.granted = new Set();
    render(<ProductSkusCard product={product} />);
    expect(screen.queryByRole('button', { name: /add sku/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /actions/i })).toBeNull();
  });

  it('creates a SKU of the options chosen; a group left at «Any» is not sent', async () => {
    const create = vi.spyOn(api, 'createProductSku').mockResolvedValue(product);
    render(<ProductSkusCard product={product} />);
    fireEvent.click(screen.getByRole('button', { name: /add sku/i }));
    const dialog = screen.getByRole('dialog', { name: 'New SKU' });
    fireEvent.change(within(dialog).getByLabelText('SKU'), { target: { value: ' LMP-SQ ' } });
    fireEvent.change(within(dialog).getByLabelText('Shade'), { target: { value: '21' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(7, { sku: 'LMP-SQ', option_ids: [21] }));
  });

  it('refuses a SKU of no options before any request', () => {
    const create = vi.spyOn(api, 'createProductSku');
    render(<ProductSkusCard product={product} />);
    fireEvent.click(screen.getByRole('button', { name: /add sku/i }));
    const dialog = screen.getByRole('dialog', { name: 'New SKU' });
    fireEvent.change(within(dialog).getByLabelText('SKU'), { target: { value: 'LMP-X' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(within(dialog).getByRole('alert')).toHaveTextContent(/Choose at least one option/);
    expect(create).not.toHaveBeenCalled();
  });

  it('names the SKU an ambiguous one overlaps, by the code', async () => {
    vi.spyOn(api, 'createProductSku').mockRejectedValue(
      refused('This SKU overlaps another one', 'sku_ambiguous', { skuWith: { id: 5, sku: 'LMP-B' } }),
    );
    render(<ProductSkusCard product={product} />);
    fireEvent.click(screen.getByRole('button', { name: /add sku/i }));
    const dialog = screen.getByRole('dialog', { name: 'New SKU' });
    fireEvent.change(within(dialog).getByLabelText('SKU'), { target: { value: 'LMP-SQ' } });
    fireEvent.change(within(dialog).getByLabelText('Shade'), { target: { value: '21' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/and “LMP-B” equally specific/);
    expect(within(dialog).getByLabelText('SKU')).toHaveAttribute('aria-invalid', 'true');
  });

  it('edits a SKU with its options chosen, and sends what changed', async () => {
    const update = vi.spyOn(api, 'updateProductSku').mockResolvedValue(product);
    render(<ProductSkusCard product={product} />);
    fireEvent.click(within(screen.getByTestId('sku-row-5')).getByRole('button', { name: /actions/i }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Edit' }));
    const dialog = screen.getByRole('dialog', { name: 'SKU “LMP-B”' });
    expect((within(dialog).getByLabelText('Colour') as HTMLSelectElement).value).toBe('11');
    expect((within(dialog).getByLabelText('Shade') as HTMLSelectElement).value).toBe('');
    fireEvent.change(within(dialog).getByLabelText('SKU'), { target: { value: 'LMP-BLACK' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith(7, 5, { sku: 'LMP-BLACK', option_ids: [11] }));
  });

  it('a refused delete names the SKU it would leave equally specific', async () => {
    vi.spyOn(api, 'deleteProductSku').mockRejectedValue(
      refused('This SKU overlaps another one', 'sku_ambiguous', { skuWith: { id: 6, sku: 'LMP-SQ' } }),
    );
    render(<ProductSkusCard product={product} />);
    fireEvent.click(within(screen.getByTestId('sku-row-5')).getByRole('button', { name: /actions/i }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }));
    const dialog = screen.getByRole('dialog', { name: 'Delete SKU “LMP-B”?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
    expect(await within(dialog).findByText(/“LMP-SQ” and another SKU equally specific/)).toBeInTheDocument();
  });

  it('deletes a SKU after the confirmation', async () => {
    const remove = vi.spyOn(api, 'deleteProductSku').mockResolvedValue({ ...product, skus: [] });
    render(<ProductSkusCard product={product} />);
    fireEvent.click(within(screen.getByTestId('sku-row-5')).getByRole('button', { name: /actions/i }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }));
    const dialog = screen.getByRole('dialog', { name: 'Delete SKU “LMP-B”?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(7, 5));
  });
});
