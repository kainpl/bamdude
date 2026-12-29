/** The preview of the farm that asked for the merge: №19 «КАБУМ 1000» goes into №18. */
import type { ProductMergePreview } from '../../../../api/client';

const TYPE = 11;
const GRAMS = 12;
const VARIANT = 13;
const FRAG = 19;

export const FIRST = 'Камікадзе';
export const SECOND = 'КАБУМ 1000';

const part = (id: number, name: string, over: object = {}) => ({
  id, name, kind: 'printed' as const, qty_per_unit: 1, ignored: false, image: null, ...over,
});

export function preview(over: Partial<ProductMergePreview> = {}): ProductMergePreview {
  return {
    first: {
      id: 18, code: 'PR-0018', name: FIRST, status: 'ready', catalogue: true,
      groups: [
        { id: TYPE, name: 'Тип', options: [{ id: FRAG, name: 'Уламковий' }, { id: 20, name: 'Фугасний' }] },
        { id: GRAMS, name: 'Вага', options: [{ id: 21, name: '600' }] },
      ],
      parts: [
        part(333, 'дно'), part(334, 'кришка'), part(335, 'колба 600'),
        part(339, 'Гвинт М3', { kind: 'purchased', qty_per_unit: 4 }),
      ],
    },
    second: {
      id: 19, code: 'PR-0019', name: SECOND, status: 'draft', catalogue: true,
      groups: [{ id: VARIANT, name: 'Variant', options: [{ id: 23, name: '1000' }] }],
      parts: [part(336, 'flask_1000'), part(337, 'lid_top', { qty_per_unit: 2 }), part(338, 'lid_bottom')],
    },
    answers: {
      groups: { [VARIANT]: { to: GRAMS, name: null } },
      options: { 23: { to: null, name: '1000' } },
      standing: { [TYPE]: { to: FRAG, name: null } },
      first_as: {},
      parts: { 336: null, 337: 334, 338: 333 },
      first_only: { 339: true },
    },
    because: { 'standing:11': 'sku', 'part:337': 'file_name', 'part:338': 'same_name', 'first_only:339': 'purchased' },
    asked: { groups: [VARIANT], options: [23], standing: [TYPE], first_as: [], parts: [336, 337, 338], first_only: [339] },
    forced: { 338: 333 },
    problems: [],
    refusals: [],
    orders_count: 1,
    orders: [
      {
        project_id: 24, code: 'OR-0024', name: 'Запит 57474', line_id: 90, mode: 'product', quantity: 17,
        before: [{ group: 'Variant', option: '1000' }],
        after: [{ group: 'Тип', option: 'Уламковий' }, { group: 'Вага', option: '1000' }],
        plan_review: false, asks_taken: null,
      },
    ],
    takes: [],
    stock_count: 0,
    stock: [],
    parts_stock: [],
    skus: [],
    reads_as: 'W57872',
    files: { added: 3, shared: 0, folders: 1 },
    card: { filled: [], dropped: ['description'], notes_added: true, attachments: 0, missing: 0 },
    pairs: [{ part_id: 334, part: 'кришка', filled: ['unit_price', 'picture'], dropped: ['remarks'] }],
    differences: [
      {
        kind: 'count', part_id: 339, part: 'Гвинт М3', group: null, option: null,
        where: [{ group: 'Вага', options: ['1000'] }], was: 0, will: 4, reason: null,
      },
    ],
    needs: [],
    can_merge: true,
    revision: 'r1',
    ...over,
  };
}

/** The same with nobody knowing what «Тип» all of №19 is. */
export function unanswered(): ProductMergePreview {
  const shown = preview();
  return {
    ...shown,
    answers: { ...shown.answers, standing: {} },
    because: {},
    problems: [{ code: 'unanswered', field: 'standing:11' }],
    orders: shown.orders!.map((order) => ({ ...order, after: null })),
    differences: [],
    can_merge: false,
    revision: 'r0',
  };
}
