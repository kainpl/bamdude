/**
 * The window that merges two products (spec workshop-product-merge): what BamDude knows is filled in with why,
 * what it does not know is asked, everything that will change is said before the one press, and nothing is
 * merged that a person has not seen.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../../i18n';
import { api, ApiError, type ProductListItem, type ProductMergePreview } from '../../../../api/client';
import { MergeProductDialog } from '../../../../components/products/merge/MergeProductDialog';
import { PRODUCT_ROW_DEFAULTS } from '../../../wireDefaults';
import { render } from '../../../utils';
import { FIRST, preview, SECOND, unanswered } from './preview';

const row = (id: number, name: string) =>
  ({ ...PRODUCT_ROW_DEFAULTS, id, code: `PR-00${id}`, name, is_active: true, origin: 'catalog' }) as unknown as ProductListItem;

const asked = vi.spyOn(api, 'previewProductMerge');
const merged = vi.spyOn(api, 'mergeProducts');
const onMerged = vi.fn();
const onClose = vi.fn();

const kept = { id: 18, name: FIRST } as never;

beforeEach(() => {
  vi.spyOn(api, 'getProducts').mockResolvedValue([row(18, FIRST), row(19, SECOND), row(20, 'Ще один')] as never);
  asked.mockReset().mockResolvedValue(preview());
  merged.mockReset().mockResolvedValue(kept);
  onMerged.mockReset();
  onClose.mockReset();
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

async function openOn(first: ProductMergePreview = preview()) {
  asked.mockResolvedValue(first);
  render(<MergeProductDialog product={{ id: 19, code: 'PR-0019', name: SECOND }} onMerged={onMerged} onClose={onClose} />);
  fireEvent.click(await screen.findByRole('button', { name: `PR-0018 · ${FIRST}` }));
  await screen.findByRole('heading', { name: i18n.t('products.mergeProduct.parts') });
  return screen.getByRole('dialog');
}
const mergeButton = () => screen.getByRole('button', { name: 'Merge' });
const chosen = (name: string) => (screen.getByLabelText(name) as HTMLSelectElement).selectedOptions[0].textContent;
const choose = (name: string, option: string) => {
  const select = screen.getByLabelText(name) as HTMLSelectElement;
  fireEvent.change(select, { target: { value: within(select).getByRole<HTMLOptionElement>('option', { name: option }).value } });
};

describe('choosing the other product', () => {
  it('offers every product of the catalog but this one, and asks nothing yet', async () => {
    render(<MergeProductDialog product={{ id: 19, code: 'PR-0019', name: SECOND }} onMerged={onMerged} onClose={onClose} />);
    expect(await screen.findByRole('button', { name: 'PR-0020 · Ще один' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: `PR-0019 · ${SECOND}` })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Merge' })).not.toBeInTheDocument();
    expect(asked).not.toHaveBeenCalled();
  });

  it('this product goes into the chosen one', async () => {
    const dialog = await openOn();
    expect(asked).toHaveBeenCalledExactlyOnceWith(18, 19, {});
    expect(dialog).toHaveTextContent(`“${FIRST}” stays`);
    expect(dialog).toHaveTextContent(`“${SECOND}” goes into it and is gone for good`);
  });

  it('swapped, everything is asked anew the other way round', async () => {
    await openOn();
    choose('flask_1000', 'колба 600');
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith(18, 19, { parts: { 336: 335 } }));
    const back = preview();
    asked.mockResolvedValue({ ...back, first: back.second, second: back.first, answers: { ...back.answers, groups: {}, options: {}, parts: {} } });
    fireEvent.click(screen.getByRole('button', { name: 'Swap them' }));
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith(19, 18, {}));
    expect(await screen.findByText(new RegExp(`“${SECOND}” stays`))).toBeInTheDocument();
  });

  it('another product can be chosen instead', async () => {
    await openOn();
    fireEvent.click(screen.getByRole('button', { name: 'Choose another product' }));
    fireEvent.click(await screen.findByRole('button', { name: 'PR-0020 · Ще один' }));
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith(20, 19, {}));
  });
});

describe('the owner’s case', () => {
  it('is filled in, with why', async () => {
    const dialog = await openOn();
    expect(chosen('Variant')).toBe('Вага');
    expect(chosen('1000')).toBe('+ new');
    expect(screen.getByLabelText('Name of the new one for “1000”')).toHaveValue('1000');
    expect(chosen('Тип')).toBe('Уламковий');
    expect(within(dialog).getByText('its SKU stands on this one')).toBeInTheDocument();
    expect(chosen('flask_1000')).toBe('+ new');
    expect(chosen('lid_top')).toBe('кришка');
    expect(within(dialog).getByText('the same file name')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Гвинт М3 ×4' })).toBeChecked();
    expect(within(dialog).getByText('Ticked ones go into what is new too: 1000')).toBeInTheDocument();
  });

  it('a part is offered only parts of its kind, and a pair of one name is locked with its reason', async () => {
    const dialog = await openOn();
    const offered = within(screen.getByLabelText('flask_1000')).getAllByRole('option').map((one) => one.textContent);
    expect(offered).toEqual(['+ new', 'дно', 'кришка', 'колба 600']);
    expect(screen.getByLabelText('lid_bottom')).toBeDisabled();
    expect(within(dialog).getByText('Both have a part of this name, so it is one part')).toBeInTheDocument();
  });

  it('says what will change', async () => {
    const dialog = await openOn();
    expect(dialog).toHaveTextContent('OR-0024 Запит 57474');
    expect(dialog).toHaveTextContent('Variant: 1000 → Тип: Уламковий, Вага: 1000 · 17 pcs');
    expect(dialog).toHaveTextContent('Nothing of it is in stock');
    expect(dialog).toHaveTextContent('Variants without a SKU of their own will read W57872');
    expect(dialog).toHaveTextContent('New: 3 · Folders: 1');
    expect(dialog).toHaveTextContent('Gone for good: description');
    expect(dialog).toHaveTextContent('кришка – taken from “КАБУМ 1000”: price, picture');
    expect(dialog).toHaveTextContent('кришка – gone for good from “КАБУМ 1000”: remarks');
    expect(dialog).toHaveTextContent('Вага: 1000 – Гвинт М3 ×4 is added');
  });

  it('two quick presses merge once, with what was seen', async () => {
    let done: (product: never) => void = () => {};
    merged.mockReturnValue(new Promise((resolve) => (done = resolve)));
    await openOn();
    fireEvent.click(mergeButton());
    fireEvent.click(mergeButton());
    await waitFor(() => expect(merged).toHaveBeenCalledWith(18, { source_id: 19, answers: {}, revision: 'r1' }));
    expect(onMerged).not.toHaveBeenCalled();
    act(() => done(kept));
    await waitFor(() => expect(onMerged).toHaveBeenCalledExactlyOnceWith(kept, 19));
    expect(onClose).toHaveBeenCalledOnce();
    expect(merged).toHaveBeenCalledOnce();
  });
});

describe('answers', () => {
  it('what nobody knows is asked: nothing is said of the changes and nothing can be merged before', async () => {
    const dialog = await openOn(unanswered());
    expect(within(dialog).getByText('Choose what it is')).toBeInTheDocument();
    expect(mergeButton()).toBeDisabled();
    expect(within(dialog).queryByRole('heading', { name: 'What will change' })).not.toBeInTheDocument();

    asked.mockResolvedValue(preview());
    choose('Тип', 'Фугасний');
    expect(mergeButton()).toBeDisabled();
    await waitFor(() => expect(mergeButton()).toBeEnabled());
    expect(within(dialog).getByRole('heading', { name: 'What will change' })).toBeInTheDocument();
    fireEvent.click(mergeButton());
    await waitFor(() =>
      expect(merged).toHaveBeenCalledWith(18, { source_id: 19, answers: { standing: { 11: { to: 20 } } }, revision: 'r1' }),
    );
  });

  it('while the answer is on its way the window keeps its picture, and «Merge» waits', async () => {
    await openOn();
    let come: (shown: ProductMergePreview) => void = () => {};
    asked.mockReturnValue(new Promise((resolve) => (come = resolve)));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Гвинт М3 ×4' }));
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith(18, 19, { first_only: { 339: false } }));
    expect(screen.getByRole('checkbox', { name: 'Гвинт М3 ×4' })).not.toBeChecked();
    expect(chosen('lid_top')).toBe('кришка');
    expect(mergeButton()).toBeDisabled();
    const now = preview();
    await act(async () => come({ ...now, answers: { ...now.answers, first_only: { 339: false } } }));
    await waitFor(() => expect(mergeButton()).toBeEnabled());
  });

  it('a name is asked about once it is typed, and stays as it is typed', async () => {
    await openOn();
    const name = screen.getByLabelText('Name of the new one for “1000”');
    fireEvent.change(name, { target: { value: '1 к' } });
    fireEvent.change(name, { target: { value: '1 кг ' } });
    expect(asked).toHaveBeenCalledTimes(1);
    expect(mergeButton()).toBeDisabled();
    await waitFor(() => expect(mergeButton()).toBeEnabled());
    expect(asked.mock.calls.slice(1)).toEqual([[18, 19, { options: { 23: { to: null, name: '1 кг ' } } }]]);
    expect(name).toHaveValue('1 кг ');
  });

  it('another group forgets what was said of its variants', async () => {
    await openOn();
    choose('1000', '600');
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith(18, 19, { options: { 23: { to: 21 } } }));
    choose('Variant', 'Тип');
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith(18, 19, { groups: { 13: { to: 11 } }, options: {}, first_as: {} }));
  });

  it('a group that comes whole asks what the first is in it', async () => {
    const shown = preview();
    await openOn({
      ...shown,
      answers: { ...shown.answers, groups: { 13: { to: null, name: 'Variant' } }, first_as: { 13: { to: null, name: '600' } }, standing: {} },
      asked: { ...shown.asked, first_as: [13], standing: [] },
    });
    expect(screen.getByLabelText('Name of the new one for “Variant”')).toHaveValue('Variant');
    expect(chosen(`Which of them is “${FIRST}”?`)).toBe('+ new');
    expect(screen.getByLabelText(`Name of the new one for “Which of them is “${FIRST}”?”`)).toHaveValue('600');
    expect(screen.getByLabelText('1000')).toHaveValue('1000');
  });

  it.each([
    ['en', ['Choose what it is', 'Give it a name', 'There is one of this name already', 'Something else already becomes this']],
    ['uk', ['Оберіть, чим він є', 'Впишіть назву', 'Така назва вже є', 'Цим уже стає інше']],
  ])('every problem stands beside its field (%s)', async (language, words) => {
    await i18n.changeLanguage(language);
    const dialog = await openOn({
      ...unanswered(),
      problems: [
        { code: 'unanswered', field: 'standing:11' },
        { code: 'name_empty', field: 'group:13' },
        { code: 'name_taken', field: 'option:23' },
        { code: 'two_into_one', field: 'part:336' },
      ],
    });
    for (const [name, text] of [['Тип', words[0]], ['Variant', words[1]], ['1000', words[2]], ['flask_1000', words[3]]]) {
      const control = screen.getByLabelText(name);
      expect(control).toHaveAccessibleDescription(expect.stringContaining(text));
      expect(control).toBeInvalid();
    }
    expect(dialog).toBeInTheDocument();
  });
});

describe('what stops it', () => {
  it('a refusal is said above the buttons, in the server’s words', async () => {
    await openOn({ ...unanswered(), problems: [], refusals: [{ code: 'recounted', message: 'OR-0024 has both products.' }] });
    expect(screen.getByRole('alert')).toHaveTextContent('OR-0024 has both products.');
    expect(mergeButton()).toBeDisabled();
  });

  it('a right that is missing is named beside «Merge»', async () => {
    await openOn(preview({ needs: ['orders:update', 'stock:move'], can_merge: false }));
    expect(screen.getByText('It is in orders, and you may not change orders. It has stock, and you may not move stock.')).toBeInTheDocument();
    expect(mergeButton()).toBeDisabled();
  });

  it('changed since: it is read again, said so, and nothing is sent by itself', async () => {
    merged.mockRejectedValueOnce(new ApiError('The products have changed since. Look at the merge again.', 409, 'merge_changed'));
    await openOn();
    asked.mockResolvedValue(preview({ revision: 'r2' }));
    fireEvent.click(mergeButton());
    expect(await screen.findByRole('alert')).toHaveTextContent('The products have changed since.');
    await waitFor(() => expect(mergeButton()).toBeEnabled());
    expect(merged).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert')).toHaveTextContent('The products have changed since.');
    fireEvent.click(mergeButton());
    await waitFor(() => expect(merged).toHaveBeenLastCalledWith(18, { source_id: 19, answers: {}, revision: 'r2' }));
  });

  it('no answer to the merge: it may have happened, and that is said', async () => {
    merged.mockRejectedValueOnce(new Error('Failed to fetch'));
    await openOn();
    fireEvent.click(mergeButton());
    expect(await screen.findByRole('alert')).toHaveTextContent(`The merge may have happened. Look at “${FIRST}”`);
    expect(onMerged).not.toHaveBeenCalled();
  });

  it('a preview that cannot be read says why and can be asked again', async () => {
    asked.mockRejectedValue(new ApiError('Product not found', 404, 'product_not_found'));
    render(<MergeProductDialog product={{ id: 19, code: 'PR-0019', name: SECOND }} onMerged={onMerged} onClose={onClose} />);
    fireEvent.click(await screen.findByRole('button', { name: `PR-0018 · ${FIRST}` }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Product not found');
    asked.mockResolvedValue(preview());
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('heading', { name: 'Parts' })).toBeInTheDocument();
  });
});

describe('what will change', () => {
  const [order] = preview().orders!;

  it('an order whose take PrintArmy counts by one of them: the number, the prints and the way back', async () => {
    const dialog = await openOn(preview({ orders: [{ ...order, asks_taken: { taken: 17, ordered: 27, lines: 2 }, plan_review: true }] }));
    expect(dialog).toHaveTextContent('PrintArmy has 17, and the order will ask for 27: BamDude will ask you which is right.');
    expect(dialog).toHaveTextContent('Prints of both lines will count.');
    expect(dialog).toHaveTextContent('To leave 17 there, lower one of the lines.');
    expect(dialog).toHaveTextContent('Its plan will ask to look at the plates again.');
  });

  it('an order that has only the one that stays, and a take of the one that goes', async () => {
    const take = { project_id: 25, code: 'OR-0025', name: 'Запит 57475', asks_taken: { taken: 17, ordered: 20, lines: 1 } };
    const dialog = await openOn(preview({ orders: [], orders_count: 0, takes: [take] }));
    expect(dialog).toHaveTextContent('No order has it');
    expect(within(dialog).getByRole('link', { name: 'OR-0025 Запит 57475' })).toHaveAttribute('href', '/projects/25');
    expect(dialog).toHaveTextContent('PrintArmy has 17, and the order will ask for 20: BamDude will ask you which is right.');
    expect(dialog).not.toHaveTextContent('both lines');
  });

  it('files that are not on the disk', async () => {
    const card = { ...preview().card, attachments: 1, missing: 2 };
    const dialog = await openOn(preview({ card }));
    expect(dialog).toHaveTextContent('Files not found on the disk, so they will not come along: 2');
  });

  it('orders and stock nobody may see are only counted', async () => {
    const dialog = await openOn(preview({ orders: null, orders_count: 3, stock: null, stock_count: 2, parts_stock: null }));
    expect(dialog).toHaveTextContent('Orders with it: 3. You may not see them.');
    expect(dialog).toHaveTextContent('Positions of it: 2. You may not see the stock.');
  });

  it('a line of single parts, a shelf, a balance of both and a SKU that goes', async () => {
    const dialog = await openOn(
      preview({
        orders: [{ ...order, mode: 'parts', before: [], after: [] }],
        stock_count: 1,
        stock: [{ id: 4, code: 'FG-0004', on_hand: 6, before: [{ group: 'Variant', option: '1000' }], after: [{ group: 'Вага', option: '1000' }] }],
        parts_stock: [{ part_id: 334, name: 'кришка', first: 5, second: 3 }],
        skus: [
          { sku: 'K-1', before: [{ group: 'Variant', option: '1000' }], after: null, reason: 'place_taken' },
          { sku: 'K-2', before: [], after: [], reason: null },
        ],
      }),
    );
    expect(dialog).toHaveTextContent('OR-0024 Запит 57474 – single parts');
    expect(dialog).toHaveTextContent('FG-0004: Variant: 1000 → Вага: 1000 · 6 pcs');
    expect(dialog).toHaveTextContent('кришка: 5 + 3 pcs');
    expect(dialog).toHaveTextContent('K-1 goes: its place has a SKU');
    expect(dialog).toHaveTextContent('K-2: the product’s own → the product’s own');
  });

  it('every way a new order can differ', async () => {
    const one = preview().differences[0];
    const dialog = await openOn(
      preview({
        differences: [
          { ...one, was: 1, will: 4 },
          { ...one, was: 4, will: 0 },
          { ...one, kind: 'enters_first', part: 'flask_1000', will: 1, where: [] },
          { ...one, kind: 'extra', was: 5, will: 0, where: [] },
          { ...one, kind: 'closed', reason: 'part_not_sliced' },
          { ...one, kind: 'unmarked', part: null, group: 'Вага', where: [] },
        ],
      }),
    );
    expect(dialog).toHaveTextContent('Вага: 1000 – Гвинт М3 ×4 instead of ×1');
    expect(dialog).toHaveTextContent('Вага: 1000 – no Гвинт М3, it was ×4');
    expect(dialog).toHaveTextContent(`flask_1000 ×1 enters what “${FIRST}” sells already`);
    expect(dialog).toHaveTextContent('Гвинт М3: 0% spare instead of 5%');
    expect(dialog).toHaveTextContent('Вага: 1000 – cannot be ordered: «Гвинт М3» is not sliced');
    expect(dialog).toHaveTextContent('“Вага” no longer needs a part of its own for each variant');
  });

  it('a long list is cut, and can be read whole', async () => {
    const orders = Array.from({ length: 30 }, (_, n) => ({ ...order, line_id: n, code: `OR-${1000 + n}` }));
    const dialog = await openOn(preview({ orders, orders_count: 30 }));
    expect(dialog).toHaveTextContent('OR-1009');
    expect(dialog).not.toHaveTextContent('OR-1010');
    fireEvent.click(screen.getByRole('button', { name: 'Show all: 30' }));
    expect(dialog).toHaveTextContent('OR-1029');
  });
});
