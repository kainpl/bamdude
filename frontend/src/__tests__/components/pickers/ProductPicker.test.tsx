import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { useQueryClient } from '@tanstack/react-query';
import { render } from '../../utils';
import { api } from '../../../api/client';
import { ProductPicker } from '../../../components/pickers/ProductPicker';

const products = [
  { id: 1, code: 'PR-0001', name: 'Flask', is_active: true },
  { id: 2, code: 'PR-0002', name: 'Old lid', is_active: false },
];

/** Somebody retires a product in another tab: the catalog query is invalidated
 *  farm-wide and comes back with the row flagged inactive. */
function Retire() {
  const queryClient = useQueryClient();
  return (
    <button type="button" data-testid="retire" onClick={() => queryClient.invalidateQueries({ queryKey: ['products'] })}>
      retire
    </button>
  );
}

describe('ProductPicker', () => {
  beforeEach(() => vi.restoreAllMocks());
  it('offers catalog products and hides inactive ones unless bound', async () => {
    vi.spyOn(api, 'getProducts').mockResolvedValue(products as never);
    render(<ProductPicker value={null} onChange={() => {}} />);
    expect(await screen.findByRole('button', { name: 'PR-0001 · Flask' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'PR-0002 · Old lid' })).not.toBeInTheDocument();
  });
  it('keeps a product the picker ARRIVED bound to, retired or not', async () => {
    vi.spyOn(api, 'getProducts').mockResolvedValue(products as never);
    render(<ProductPicker value={2} onChange={() => {}} />);
    expect(await screen.findByRole('button', { name: 'PR-0002 · Old lid' })).toBeInTheDocument();
    expect(screen.getByText(/not in catalog/i)).toBeInTheDocument();
  });
  it('a product retired AFTER mount stays on offer', async () => {
    // ⚠️ The keep-set is frozen at mount, the same rule `LinkToProductsModal`
    // uses. Read live instead, the binding would vanish from the field the
    // moment somebody retired the product elsewhere — and the next save would
    // write that emptiness back.
    const get = vi
      .spyOn(api, 'getProducts')
      .mockResolvedValueOnce([{ id: 1, code: 'PR-0001', name: 'Flask', is_active: true }] as never)
      .mockResolvedValue([{ id: 1, code: 'PR-0001', name: 'Flask', is_active: false }] as never);

    render(
      <>
        <Retire />
        <ProductPicker value={1} onChange={() => {}} />
      </>,
    );

    expect(await screen.findByRole('button', { name: 'PR-0001 · Flask' })).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('retire'));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));

    expect(await screen.findByText(/not in catalog/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'PR-0001 · Flask' })).toBeInTheDocument();
  });
  it('creates a product from the typed name when nothing matches', async () => {
    vi.spyOn(api, 'getProducts').mockResolvedValue(products as never);
    const create = vi.spyOn(api, 'createProduct').mockResolvedValue({ id: 9, name: 'Cap' } as never);
    const onChange = vi.fn();
    render(<ProductPicker value={null} onChange={onChange} allowCreate />);
    fireEvent.change(await screen.findByRole('textbox'), { target: { value: 'Cap' } });
    fireEvent.click(screen.getByRole('button', { name: /create/i }));
    await waitFor(() => expect(create).toHaveBeenCalledWith({ name: 'Cap' }));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(9));
  });
  it('honours disabled while offering to create a product', async () => {
    vi.spyOn(api, 'getProducts').mockResolvedValue(products as never);
    const create = vi.spyOn(api, 'createProduct').mockResolvedValue({ id: 10, name: 'Mug' } as never);
    render(<ProductPicker value={null} onChange={() => {}} allowCreate disabled />);
    const input = await screen.findByRole('textbox');
    expect(input).toBeDisabled();
    fireEvent.change(input, { target: { value: 'Mug' } });
    const createButton = await screen.findByRole('button', { name: /create/i });
    expect(createButton).toBeDisabled();
    fireEvent.click(createButton);
    expect(create).not.toHaveBeenCalled();
  });

  it.each(['wb-500', 'WB-500', 'bottle', 'pr-0001'])('finds a stock product by SKU, name or code: %s', async (text) => {
    vi.spyOn(api, 'getStockCatalog').mockResolvedValue([
      { id: 1, code: 'PR-0001', name: 'Water bottle', sku: 'WB-500-BLU', is_active: true },
      { id: 2, code: 'PR-0002', name: 'Flask', sku: null, is_active: true },
    ] as never);
    render(<ProductPicker value={null} onChange={() => {}} source="stock" />);
    await screen.findByRole('button', { name: /Flask/ });
    fireEvent.change(screen.getByRole('textbox'), { target: { value: text } });
    expect(screen.getByRole('button', { name: 'PR-0001 · Water bottle' })).toBeInTheDocument();
    expect(screen.getByText('WB-500-BLU')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Flask/ })).not.toBeInTheDocument();
  });

  it('finds a product by the SKU of a combination, and shows the SKU it was found by', async () => {
    vi.spyOn(api, 'getStockCatalog').mockResolvedValue([
      { id: 1, code: 'PR-0001', name: 'Lamp', sku: 'LMP', combination_skus: ['LMP-B', 'LMP-BS'], is_active: true },
      { id: 2, code: 'PR-0002', name: 'Flask', sku: null, combination_skus: [], is_active: true },
    ] as never);
    render(<ProductPicker value={null} onChange={() => {}} source="stock" />);
    await screen.findByRole('button', { name: /Flask/ });
    const search = screen.getByRole('textbox');
    fireEvent.change(search, { target: { value: 'lmp-bs' } });
    expect(screen.getByRole('button', { name: 'PR-0001 · Lamp' })).toBeInTheDocument();
    expect(screen.getByText('LMP-BS')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Flask/ })).not.toBeInTheDocument();
    fireEvent.change(search, { target: { value: 'lmp' } });
    expect(screen.getByText('LMP')).toBeInTheDocument(); // its own SKU answers, so its own is shown
  });
});
