/** The section «Print parameters» of a printed part's window (spec drukarmy-files §1). */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../../utils';
import { api } from '../../../api/client';
import type { PartPrintParams, Product, ProductPart } from '../../../api/client';
import { ProductPartDialog } from '../../../components/products/ProductPartDialog';

const params = (over: Partial<PartPrintParams>): PartPrintParams => ({
  layer_height: null, wall_loops: null, top_layers: null, bottom_layers: null, infill_percent: null, infill_type: null,
  supports: null, materials: null, nozzles: null, color: null, print_minutes: null, weight_g: null, supports_g: null,
  notes: null, unread: {}, source: { from: 'drukarmy', updated_at: null }, ...over,
});

const part = (id: number, name: string, over: Partial<ProductPart> = {}): ProductPart => ({
  id, name, kind: 'printed', name_key: `${name.toLowerCase()}.stl`, qty_per_unit: 1, aliases: [], auto: false,
  unit_price: null, sourcing_url: null, remarks: null, sort_order: id, ignored: false, stock_balance: 0,
  variant_option_ids: [], ...over,
});

const THEIRS = params({
  layer_height: 0.2, materials: ['PETG'], nozzles: ['0.4'], infill_type: 'gyroid', print_minutes: 130, weight_g: 35,
  unread: { wall_loops: '2-3' },
});
const body = part(1, 'Body', { print_params: THEIRS });
const lid = part(2, 'Lid');
const hook = part(3, 'Hook', { print_params: THEIRS });
const magnet = part(4, 'Magnet', { kind: 'purchased' });
const product = { id: 7, code: 'PR-0007', name: 'Flask', parts: [body, lid, hook, magnet], variant_groups: [] } as unknown as Product;

const user = userEvent.setup();
const open = async (edited: ProductPart | null = body) => {
  render(<ProductPartDialog product={product} part={edited} onClose={() => {}} />);
  await user.click(screen.getByRole('button', { name: /^Print parameters/ }));
};
const save = () => user.click(screen.getByRole('button', { name: 'Save part' }));
const sent = () => vi.mocked(api.updateProductPart).mock.calls[0][2];

describe('the print parameters of a part', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ currency: 'EUR', preferred_slicer: 'orcaslicer' } as never);
    vi.spyOn(api, 'updateProductPart').mockResolvedValue(body);
    vi.spyOn(api, 'createProductPart').mockResolvedValue(part(9, 'New'));
  });

  it('is closed at first, and says in a line what there is', () => {
    render(<ProductPartDialog product={product} part={body} onClose={() => {}} />);
    expect(screen.getByRole('button', { name: /^Print parameters/ })).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('part-print-params')).toHaveTextContent('0.2 mm · Walls: 2-3 · PETG');
    expect(screen.queryByLabelText('Layer height, mm')).toBeNull();
  });

  it('says whose the values are', async () => {
    const { unmount } = render(<ProductPartDialog product={product} part={body} onClose={() => {}} />);
    expect(screen.getByText('from PrintArmy')).toBeInTheDocument();
    unmount();
    const mine = { ...body, print_params: params({ layer_height: 0.1, source: { from: 'person', updated_at: null } }) };
    render(<ProductPartDialog product={product} part={mine} onClose={() => {}} />);
    expect(screen.getByText('typed by hand')).toBeInTheDocument();
  });

  it('is not there for a bought part', () => {
    render(<ProductPartDialog product={product} part={magnet} onClose={() => {}} />);
    expect(screen.queryByRole('button', { name: /^Print parameters/ })).toBeNull();
  });

  it('shows weight and time as words, never as a field', async () => {
    await open();
    expect(screen.getByText(/2h 10m.*35.*PrintArmy’s estimate/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/weight/i)).toBeNull();
  });

  it('an unread word gives way to a typed value, and is back when that is taken away', async () => {
    await open();
    expect(screen.getByText('2-3')).toBeInTheDocument();
    await user.type(screen.getByLabelText('Walls'), '3');
    expect(screen.queryByText('2-3')).toBeNull();
    await user.clear(screen.getByLabelText('Walls'));
    expect(screen.getByText('2-3')).toBeInTheDocument();
  });

  it('an unread word goes with its cross', async () => {
    await open();
    await user.click(screen.getByRole('button', { name: 'Remove 2-3' }));
    expect(screen.queryByText('2-3')).toBeNull();
    await save();
    await waitFor(() => expect(sent().print_params).toMatchObject({ wall_loops: null, keep_unread: [], layer_height: 0.2 }));
    expect(sent()).not.toHaveProperty('same_params_for');
  });

  it('offers the slicer’s infills and takes a word the slicer does not know', async () => {
    await open();
    const infill = screen.getByLabelText('Infill type');
    const list = document.getElementById(infill.getAttribute('list')!)!;
    await waitFor(() => expect(list.querySelector('option[value="gyroid"]')).not.toBeNull());
    await user.clear(infill);
    await user.type(infill, 'соти');
    await save();
    await waitFor(() => expect(sent().print_params).toMatchObject({ infill_type: 'соти' }));
  });

  it('takes what is still in a list’s field, and drops one by its cross', async () => {
    await open();
    await user.click(screen.getByRole('button', { name: 'Remove PETG' }));
    await user.type(screen.getByLabelText('Material'), 'PLA{Enter}');
    await user.type(screen.getByLabelText('Nozzles, mm'), '0,6');
    await save();
    await waitFor(() => expect(sent().print_params).toMatchObject({ materials: ['PLA'], nozzles: [0.4, 0.6] }));
  });

  it('Escape empties a list’s field and leaves the window open', async () => {
    await open();
    await user.type(screen.getByLabelText('Material'), 'PL{Escape}');
    expect(screen.getByLabelText('Material')).toHaveValue('');
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('refuses a number that cannot be, at its field, also in a closed section', async () => {
    await open();
    const infill = screen.getByLabelText('Infill, %');
    await user.type(infill, '150');
    await user.click(screen.getByRole('button', { name: /^Print parameters/ }));
    await save();
    expect(await screen.findByText('Infill, %: a number from 0 to 100.')).toBeInTheDocument();
    expect(screen.getByLabelText('Infill, %')).toHaveFocus();
    expect(api.updateProductPart).not.toHaveBeenCalled();
  });

  it('lists the other printed parts and says which are the same already', async () => {
    await open();
    const others = within(screen.getByRole('group', { name: 'The same in' }));
    expect(others.getAllByRole('checkbox')).toHaveLength(2);
    expect(others.getByLabelText('Lid')).toBeEnabled();
    expect(others.getByLabelText(/^Hook.*the same already/)).toBeDisabled();
  });

  it('ticking after editing sends the ids', async () => {
    await open();
    await user.click(screen.getByLabelText('Lid'));
    await user.type(screen.getByLabelText('Walls'), '3');
    await user.click(screen.getByLabelText('Hook'));
    await save();
    await waitFor(() => expect(sent().same_params_for).toEqual([2, 3]));
    expect(sent().print_params).toMatchObject({ wall_loops: 3 });
  });

  it('a tick alone is a change too, and sends no parameters', async () => {
    await open();
    await user.click(screen.getByLabelText('Lid'));
    await save();
    await waitFor(() => expect(sent()).toEqual({ same_params_for: [2] }));
  });

  it('a new part takes them at once', async () => {
    await open(null);
    expect(screen.queryByRole('group', { name: 'The same in' })).toBeNull(); // nothing to be the same as
    await user.type(screen.getByLabelText('Name'), 'New');
    await user.type(screen.getByLabelText('Layer height, mm'), '0.16');
    await user.selectOptions(screen.getByLabelText('Supports'), 'No');
    await save();
    await waitFor(() => expect(api.createProductPart).toHaveBeenCalled());
    expect(vi.mocked(api.createProductPart).mock.calls[0][1].print_params).toMatchObject({ layer_height: 0.16, supports: false });
  });
});
