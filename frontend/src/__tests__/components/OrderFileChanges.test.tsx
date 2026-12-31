/**
 * PrintArmy changed the files of a request (spec drukarmy-files §3): the block says how the list differs, and the
 * window makes what is ticked. Every figure and every tick to begin with is the server's.
 */
import { beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';

import {
  api, ApiError, type DrukArmyChangesLine, type DrukArmyFileChange, type DrukArmyFileChanges, type DrukArmyFileResult, type DrukArmyOrder,
} from '../../api/client';
import { OrderDrukarmy } from '../../components/drukarmy/OrderDrukarmy';
import i18n from '../../i18n';
import { ORDER } from '../fixtures/drukarmy';
import { makeLine, makeOrder } from '../fixtures/orderDetail';
import { params } from '../fixtures/printGroups';
import { render } from '../utils';

const auth = vi.hoisted(() => ({ refused: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => !auth.refused.has(right) }) };
});

const line = (over: Partial<DrukArmyChangesLine> = {}): DrukArmyChangesLine => ({
  added: 0, removed: 0, count: 0, params: 0, contents: 0, files: 1, settled: false, can_open: true, ...over,
});
const change = (id: string, kind: DrukArmyFileChange['kind'], name: string, over: Partial<DrukArmyFileChange> = {}): DrukArmyFileChange => ({
  id, kind, name, was: null, now: null, params: null, contents: null, ours: null, ticked: true, locked: null, ...over,
});
const result = (over: Partial<DrukArmyFileResult> = {}): DrukArmyFileResult => ({
  before: 12, after: 12, printed: null, missing: [], surplus: [], ...over,
});
const LID = change('a1', 'added', 'lid_v2.stl', {
  now: 1, params: { was: null, now: params({ layer_height: 0.2, wall_loops: 4, materials: ['PETG'] }) },
});
const OLD = change('r1', 'removed', 'lid_v1.stl', { was: 1 });
const BUSH = change('c1', 'count', 'bush.stl', { was: 4, now: 6, ours: 5, ticked: false });
const RESULT = result({ after: 0, printed: 0, missing: ['lid_v2'], surplus: [{ name: 'lid_v1', count: 12 }] });
const said = (changes: DrukArmyFileChange[], over: Partial<DrukArmyFileChanges> = {}): DrukArmyFileChanges => ({
  digest: 'd1', base: 'b1', changes, moved: null, result: RESULT, ...over,
});

const refusal = (code: string, message: string) => new ApiError(message, 409, code);
let read: MockInstance<typeof api.drukarmyReadFileChanges>;
let preview: MockInstance<typeof api.drukarmyPreviewFileChanges>;
let apply: MockInstance<typeof api.drukarmyApplyFileChanges>;
beforeEach(async () => {
  vi.restoreAllMocks();
  auth.refused.clear();
  await i18n.changeLanguage('en');
  vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ currency: 'UAH', use_slicer_api: true, date_format: 'iso' } as never);
  vi.spyOn(api, 'drukarmyStatus').mockResolvedValue({ connected: false } as never);
  vi.spyOn(api, 'getOrderPrintGroups').mockResolvedValue({ order_code: 'OR-0012', active: true, lines: [] });
  read = vi.spyOn(api, 'drukarmyReadFileChanges').mockImplementation(async () => said([LID, OLD, BUSH]));
  preview = vi.spyOn(api, 'drukarmyPreviewFileChanges').mockResolvedValue(result());
  apply = vi.spyOn(api, 'drukarmyApplyFileChanges').mockResolvedValue({ ...ORDER, changes: null });
});

async function show(over: Partial<DrukArmyOrder> = {}, status: 'active' | 'completed' = 'active') {
  const block = { ...ORDER, ...over };
  vi.spyOn(api, 'drukarmyOrder').mockResolvedValue(block);
  vi.spyOn(api, 'drukarmyReadOrder').mockResolvedValue(block);
  render(
    <OrderDrukarmy
      order={makeOrder({ id: 12, code: 'OR-0012', status, lines: [makeLine({ id: 10, product_id: 7, quantity: 20 })] })}
      canEdit
      onOrderAction={vi.fn()}
    />,
  );
  return screen.findByTestId('order-drukarmy');
}
const open = async (over: Partial<DrukArmyOrder> = {}) => {
  const block = await show({ changes: line({ added: 1, removed: 1, count: 1, files: 3 }), ...over });
  fireEvent.click(within(block).getByRole('button', { name: 'Review' }));
  const shown = await screen.findByRole('dialog', { name: 'File changes' });
  await waitFor(() => expect(within(shown).queryByRole('status', { name: 'Reading PrintArmy’s list' })).toBeNull());
  return shown;
};
const ticks = (shown: HTMLElement) => within(shown).getAllByRole<HTMLInputElement>('checkbox');
const tick = (shown: HTMLElement, name: RegExp) => within(shown).getByRole<HTMLInputElement>('checkbox', { name });

describe('the block', () => {
  it('says how the list differs and opens the window', async () => {
    const block = await show({ changes: line({ added: 1, removed: 2, contents: 1, files: 4 }) });
    expect(block).toHaveTextContent('PrintArmy’s list of files is different: added 1, removed 2, other contents of 1');
    expect(read).not.toHaveBeenCalled();
    fireEvent.click(within(block).getByRole('button', { name: 'Review' }));
    expect(await screen.findByRole('dialog', { name: 'File changes' })).toBeInTheDocument();
    expect(read).toHaveBeenCalledExactlyOnceWith(12);
  });

  it.each([
    [1, 'Відрізняється від ДрукАрмії: 1 файл'],
    [3, 'Відрізняється від ДрукАрмії: 3 файли'],
    [5, 'Відрізняється від ДрукАрмії: 5 файлів'],
  ])('greys what was declined and still opens: %i', async (files, words) => {
    await i18n.changeLanguage('uk');
    const block = await show({ changes: line({ added: files, files, settled: true }) });
    expect(within(block).getByText(words)).toHaveClass('text-bambu-gray');
    fireEvent.click(within(block).getByRole('button', { name: 'Переглянути' }));
    expect(await screen.findByRole('dialog', { name: 'Зміни у файлах' })).toBeInTheDocument();
  });

  it('has no button for a person who did not take the request', async () => {
    const block = await show({ mine: false, changes: line({ added: 1, can_open: false }) });
    expect(block).toHaveTextContent('PrintArmy’s list of files is different: added 1');
    expect(within(block).queryByRole('button', { name: /Review|Check/ })).toBeNull();
  });

  it.each(['drukarmy:auth', 'orders:update', 'products:create', 'products:update', 'library:upload'])(
    'nor for who took it without %s', async (right) => {
      auth.refused.add(right);
      const block = await show({ changes: line({ added: 1 }) });
      expect(block).toHaveTextContent('is different');
      expect(within(block).queryByRole('button', { name: /Review|Check/ })).toBeNull();
    });

  it('lets who took it check without waiting for the day', async () => {
    const block = await show();
    expect(block).not.toHaveTextContent('different');
    read.mockResolvedValue(said([], { result: null }));
    fireEvent.click(within(block).getByRole('button', { name: 'Check the list' }));
    const shown = await screen.findByRole('dialog', { name: 'File changes' });
    expect(await within(shown).findByText('PrintArmy’s list of files is the same as the order’s.')).toBeInTheDocument();
    fireEvent.click(within(shown).getByRole('button', { name: 'Got it' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(apply).not.toHaveBeenCalled();
  });

  it.each([
    ['the take is over', { take: { ...ORDER.take, state: 'fulfilled' } }, 'active'],
    ['its person is not connected', { take: { ...ORDER.take, connected: false } }, 'active'],
    ['the line it made is gone', { line_id: null }, 'active'],
    ['it has no files', { files: [] }, 'active'],
    ['the order is completed', {}, 'completed'],
  ] as const)('there is nothing to check when %s', async (_, over, status) => {
    const block = await show(over as Partial<DrukArmyOrder>, status);
    expect(within(block).queryByRole('button', { name: 'Check the list' })).toBeNull();
  });
});

describe('the window', () => {
  it('ticks what the server ticked, and says each change in words', async () => {
    const shown = await open();
    expect(shown).toHaveTextContent('OR-0012 · request 48213');
    expect(ticks(shown).map((box) => box.checked)).toEqual([true, true, false]);
    expect(within(shown).getAllByRole('listitem').map((row) => row.textContent)).toEqual([
      'addedlid_v2.stl ×10.2 mm · 4 walls · PETG',
      'removedlid_v1.stl',
      'countbush.stl ×4 → ×6×5 in the order, changed by hand',
    ]);
    expect(shown).toHaveTextContent('Complete kits: 12 now, 0 then – no lid_v2 yet.');
    expect(shown).toHaveTextContent('The number of printed units at PrintArmy becomes 0.');
    expect(shown).toHaveTextContent('Printed and left over in the order: lid_v1 × 12.');
    expect(preview).not.toHaveBeenCalled(); // the server has worked out the offered ticks already
  });

  it('says other parameters and other contents by what is another', async () => {
    read.mockResolvedValue(said([
      change('p1', 'params', 'case.stl', {
        params: { was: params({ layer_height: 0.3, unread: { infill_type: '№7' } }), now: params({ layer_height: 0.2, wall_loops: 4 }) },
      }),
      change('h1', 'contents', 'set.3mf', { contents: { was: [['lid', 4], ['case', 1], ['hook', 2]], now: [['lid', 6], ['case', 1], ['bush', 2]] } }),
    ], { result: result() }));
    const shown = await open();
    const [first, second] = within(shown).getAllByRole('listitem');
    expect(first).toHaveTextContent('Layer height: 0.3 → 0.2 · Walls: – → 4 · Infill type: №7 → –');
    expect(second).toHaveTextContent('lid ×4 → ×6, + bush ×2, − hook ×2');
    expect(second).not.toHaveTextContent('case');
    expect(shown).toHaveTextContent('Complete kits: 12, as now.');
  });

  it('asks for the result again with every tick, and the last answer wins', async () => {
    const answers: ((said: DrukArmyFileResult) => void)[] = [];
    preview.mockImplementation(() => new Promise<DrukArmyFileResult>((resolve) => { answers.push(resolve); }));
    const shown = await open();
    fireEvent.click(tick(shown, /bush/));
    fireEvent.click(tick(shown, /lid_v1/));
    await waitFor(() => expect(answers).toHaveLength(2));
    expect(preview.mock.calls.map(([, choice]) => choice)).toEqual([
      { digest: 'd1', base: 'b1', ticked: ['a1', 'r1', 'c1'] },
      { digest: 'd1', base: 'b1', ticked: ['a1', 'c1'] },
    ]);
    // Until it is known what the ticks do, nothing is made by them.
    expect(within(shown).getByRole('button', { name: 'Apply' })).toBeDisabled();
    await act(async () => { answers[1](result({ after: 3 })); });
    await waitFor(() => expect(shown).toHaveTextContent('Complete kits: 12 now, 3 then.'));
    await act(async () => { answers[0](result({ after: 9 })); });
    await act(() => new Promise((done) => setTimeout(done, 20)));
    expect(shown).toHaveTextContent('Complete kits: 12 now, 3 then.');
    fireEvent.click(within(shown).getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(apply).toHaveBeenCalledWith(12, { digest: 'd1', base: 'b1', ticked: ['a1', 'c1'] }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('without a tick the order stays as it is, and the button says so', async () => {
    read.mockResolvedValue(said([LID]));
    const shown = await open();
    fireEvent.click(tick(shown, /lid_v2/));
    const leave = await within(shown).findByRole('button', { name: 'Leave as it is' });
    await waitFor(() => expect(leave).toBeEnabled());
    fireEvent.click(leave);
    await waitFor(() => expect(apply).toHaveBeenCalledWith(12, { digest: 'd1', base: 'b1', ticked: [] }));
  });

  it('shows the locked tick with its reason, and lets it go when another file stays', async () => {
    read.mockResolvedValue(said([OLD, change('r2', 'removed', 'case.stl', { was: 1, ticked: false, locked: 'last_part' })]));
    const shown = await open();
    expect(tick(shown, /case\.stl/)).toBeDisabled();
    expect(within(shown).getAllByRole('listitem')[1]).toHaveTextContent('Without it the order would have nothing to print.');
    fireEvent.click(tick(shown, /lid_v1/));
    expect(tick(shown, /case\.stl/)).toBeEnabled();
    expect(shown).not.toHaveTextContent('Without it the order');
  });

  it('what the server refuses is said, and cannot be applied', async () => {
    preview.mockRejectedValue(refusal('drukarmy_last_part', 'Nothing to print would be left in this order.'));
    const shown = await open();
    fireEvent.click(tick(shown, /bush/));
    expect(await within(shown).findByRole('alert')).toHaveTextContent('Nothing to print would be left in this order.');
    expect(within(shown).getByRole('button', { name: 'Apply' })).toBeDisabled();
    expect(shown).not.toHaveTextContent('Complete kits');
  });

  it.each(['drukarmy_files_changed', 'drukarmy_line_moved'])(
    'shows the new list after a 409, with a word that nothing was written: %s', async (code) => {
      apply.mockRejectedValueOnce(refusal(code, 'no'));
      const shown = await open();
      read.mockResolvedValue(said([change('a9', 'added', 'hook.stl', { now: 2 })], { digest: 'd2', result: result() }));
      fireEvent.click(within(shown).getByRole('button', { name: 'Apply' }));
      expect(await within(shown).findByText(/hook\.stl/)).toBeInTheDocument();
      expect(shown).toHaveTextContent('Nothing was written: the list or the order has changed since. This is how it is now.');
      expect(within(shown).queryByText(/lid_v1/)).toBeNull();
      fireEvent.click(within(shown).getByRole('button', { name: 'Apply' }));
      await waitFor(() => expect(apply).toHaveBeenLastCalledWith(12, { digest: 'd2', base: 'b1', ticked: ['a9'] }));
    });

  it('a line that takes nothing now is said, and the order can be left as it is', async () => {
    const why = 'Reverse this product’s recount corrections first';
    read.mockResolvedValue(said([LID], { result: null }));
    preview.mockImplementation(async (_, { ticked }) => {
      if (ticked.length > 0) throw new ApiError(why, 409);
      return result();
    });
    const shown = await open();
    expect(await within(shown).findByText(why)).toBeInTheDocument();
    expect(preview).toHaveBeenLastCalledWith(12, { digest: 'd1', base: 'b1', ticked: ['a1'] });
    expect(within(shown).getByRole('button', { name: 'Apply' })).toBeDisabled();
    fireEvent.click(tick(shown, /lid_v2/));
    const leave = within(shown).getByRole('button', { name: 'Leave as it is' });
    await waitFor(() => expect(leave).toBeEnabled());
    expect(within(shown).queryByText(why)).toBeNull();
    fireEvent.click(leave);
    await waitFor(() => expect(apply).toHaveBeenCalledWith(12, { digest: 'd1', base: 'b1', ticked: [] }));
  });

  it('a preview that came too late reads the list anew too', async () => {
    preview.mockRejectedValueOnce(refusal('drukarmy_files_changed', 'no'));
    const shown = await open();
    fireEvent.click(tick(shown, /bush/));
    expect(await within(shown).findByText(/Nothing was written/)).toBeInTheDocument();
    expect(read).toHaveBeenCalledTimes(2);
    expect(ticks(shown).map((box) => box.checked)).toEqual([true, true, false]);
  });

  it('any other refusal stands beside the buttons, and the ticks stay', async () => {
    apply.mockRejectedValueOnce(refusal('x', 'Missing required permissions: stock:move'));
    const shown = await open();
    fireEvent.click(tick(shown, /bush/));
    await waitFor(() => expect(within(shown).getByRole('button', { name: 'Apply' })).toBeEnabled());
    fireEvent.click(within(shown).getByRole('button', { name: 'Apply' }));
    expect(await within(shown).findByRole('alert')).toHaveTextContent('Missing required permissions');
    expect(ticks(shown).every((box) => box.checked)).toBe(true);
  });

  it('a list that cannot be read says why, and is asked again', async () => {
    read.mockRejectedValueOnce(refusal('drukarmy_files_closed', 'PrintArmy no longer shows the files.'));
    const shown = await open();
    expect(within(shown).getByRole('alert')).toHaveTextContent('PrintArmy no longer shows the files.');
    fireEvent.click(within(shown).getByRole('button', { name: 'Retry' }));
    expect(await within(shown).findByText(/^lid_v2\.stl/)).toBeInTheDocument();
  });

  it('explains a line with issued units and offers one button', async () => {
    const unticked = [LID, OLD].map((one) => ({ ...one, ticked: false }));
    read.mockResolvedValue(said(unticked, { moved: { issued: 3, ready: 0, left: 7, open: true }, result: null }));
    const shown = await open();
    expect(within(shown).queryAllByRole('checkbox')).toEqual([]);
    expect(within(shown).getAllByRole('listitem')).toHaveLength(2);
    expect(shown).toHaveTextContent('Already issued with the old parts: 3. This order stays with them.');
    expect(shown).toHaveTextContent('To print the rest, 7, by the new list: lower the taken quantity to what was shipped and take the request once more.');
    const buttons = within(shown).getAllByRole('button').filter((one) => one.getAttribute('aria-label') !== 'Close');
    expect(buttons.map((one) => one.textContent)).toEqual(['Got it']);
    fireEvent.click(buttons[0]);
    await waitFor(() => expect(apply).toHaveBeenCalledWith(12, { digest: 'd1', base: 'b1', ticked: [] }));
  });

  it.each([
    ['units are ready', { issued: 3, ready: 2, left: 5, open: true }, 'Already issued with the old parts: 3, assembled: 2.', 'Ship what is ready first: 2.'],
    ['the request is full', { issued: 3, ready: 0, left: 7, open: false }, 'Already issued with the old parts: 3.', 'The request takes nobody any more, so the rest, 7, cannot be taken once more by the new list.'],
    ['units are only assembled', { issued: 0, ready: 2, left: 8, open: true }, 'Already assembled with the old parts: 2.', 'Ship what is ready first: 2.'],
    ['only parts have moved', { issued: 0, ready: 0, left: 10, open: true }, 'Something of this order is made with the old parts already, so it stays with them.', 'To print the rest, 10,'],
  ])('a line that has moved: %s', async (_, moved, first, second) => {
    read.mockResolvedValue(said([{ ...LID, ticked: false }], { moved, result: null }));
    const shown = await open();
    expect(shown).toHaveTextContent(first);
    expect(shown).toHaveTextContent(second);
  });

  it('a moved line with nothing left says only that', async () => {
    read.mockResolvedValue(said([{ ...LID, ticked: false }], { moved: { issued: 10, ready: 0, left: 0, open: true }, result: null }));
    const shown = await open();
    expect(shown).toHaveTextContent('Already issued with the old parts: 10.');
    expect(shown).not.toHaveTextContent('once more');
  });
});
