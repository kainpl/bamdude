/** The DrukArmy block of an order: the request, how far its files are, and what a person should know. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { focusManager } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';

import { api, type DrukArmyNote, type DrukArmyOrder, type Order } from '../../api/client';
import { OrderDrukarmy } from '../../components/drukarmy/OrderDrukarmy';
import { ORDER } from '../fixtures/drukarmy';
import { makeLine, makeOrder } from '../fixtures/orderDetail';
import { server } from '../mocks/server';
import { render } from '../utils';

const auth = vi.hoisted(() => ({ granted: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => auth.granted.has(right) }) };
});

let asked = 0;
let read = 0;
let loads = 0;
const onOrderAction = vi.fn();
/** What the order answers, one read after another; the last one stays. */
function serve(...answers: (DrukArmyOrder | null)[]) {
  server.use(
    http.get('/api/v1/drukarmy/orders/12', () => {
      asked += 1;
      return HttpResponse.json(answers.length > 1 ? answers.shift() : answers[0]);
    }),
  );
}
const stands = (over: Partial<DrukArmyOrder['take']>, more: Partial<DrukArmyOrder> = {}): DrukArmyOrder => ({
  ...ORDER,
  ...more,
  take: { ...ORDER.take, ...over },
});
/** What PrintArmy says when the taker's own page asks it. */
const live = (answer: DrukArmyOrder | [number, string]) =>
  server.use(
    http.post('/api/v1/drukarmy/orders/12/read', () => {
      read += 1;
      return Array.isArray(answer)
        ? HttpResponse.json({ detail: { error: 'x', message: answer[1] } }, { status: answer[0] })
        : HttpResponse.json(answer);
    }),
  );
/** The block on the page of an order whose line asks for 20. */
const show = (over: Partial<Order> = {}, canEdit = true) =>
  render(
    <OrderDrukarmy
      order={makeOrder({ id: 12, lines: [makeLine({ id: 10, quantity: 20 })], ...over })}
      canEdit={canEdit}
      onOrderAction={onOrderAction}
    />,
  );
const files = (...states: Partial<DrukArmyOrder['files'][number]>[]) => ({
  ...ORDER,
  files: states.map((file, index) => ({ ...ORDER.files[0], name: `part ${index}.stl`, library_file_id: null, ...file })),
});
const block = () => screen.findByTestId('order-drukarmy');

beforeEach(() => {
  asked = 0;
  read = 0;
  loads = 0;
  onOrderAction.mockReset();
  // Without `drukarmy:auth` nothing is asked of PrintArmy: the tests of the state grant it.
  auth.granted = new Set(['orders:read', 'library:upload', 'library:read_all']);
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('OrderDrukarmy', () => {
  it('names the request, its variant and its files', async () => {
    serve({
      ...ORDER,
      files: [{ ...ORDER.files[0], params: { layer_height: 0.2, materials: ['PETG'], unread: {}, source: null } as never }, ORDER.files[1]],
    });
    show();
    const shown = await block();
    expect(within(shown).getByRole('heading')).toHaveTextContent('PrintArmy · request 48213 · 600, black');
    expect(within(shown).getByRole('link', { name: 'Open the request on the PrintArmy site' })).toHaveAttribute('href', ORDER.url);
    expect(shown).toHaveTextContent('Files: 2 of 2 loaded');
    const [first, second] = within(shown).getAllByRole('listitem');
    expect(first).toHaveTextContent('case.stl ×1');
    expect(first).toHaveTextContent('0.2 mm · PETG');
    expect(within(first).getByRole('link', { name: 'case.stl' })).toHaveAttribute('href', '/files?selected=71');
    // A file the reader may not see is named and leads nowhere.
    expect(second).toHaveTextContent('bush.stl ×4');
    expect(within(second).queryByRole('link')).toBeNull();
    expect(shown).not.toHaveTextContent('Taken by');
    expect(within(shown).queryByRole('button')).toBeNull();
  });

  it('says who took it when that is somebody else', async () => {
    serve({ ...ORDER, mine: false });
    show();
    expect(await block()).toHaveTextContent('Taken by ira');
  });

  it('says nothing of the files of somebody whose account is deleted', async () => {
    serve({ ...files({ state: 'unknown' }, { state: 'unknown' }), mine: false, taken_by: null });
    show();
    const shown = await block();
    expect(shown).toHaveTextContent('The person who took this request was deleted from BamDude, so it is not known where its files are in the library.');
    expect(shown).toHaveTextContent('part 1.stl');
    expect(shown).not.toHaveTextContent(/loaded|drukarmyOrder/);
  });

  it('is not there for an order from elsewhere', async () => {
    serve(null);
    show();
    await waitFor(() => expect(asked).toBe(1));
    expect(screen.queryByTestId('order-drukarmy')).toBeNull();
  });

  it('asks for the files again until none is waiting or loading', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve(files({ state: 'loading' }, { state: 'waiting' }), files({ state: 'ready' }, { state: 'loading' }), files({ state: 'ready' }, { state: 'withheld' }));
    show();
    expect(await block()).toHaveTextContent('Files: 0 of 2 loaded');
    expect(await block()).toHaveTextContent('waiting to load');
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(await block()).toHaveTextContent('Files: 1 of 2 loaded');
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(await block()).toHaveTextContent('PrintArmy does not give this file any more');
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(asked).toBe(3);
  });

  it('names every way a file did not come, and loads what is missing', async () => {
    const codes = {
      unreachable: 'PrintArmy did not give the file',
      damaged: 'the file came incomplete or damaged',
      too_large: 'the file is too large',
      storage_full: 'there is no room on the disk',
      name_taken: 'the folder already has another file of this name',
      refused: 'BamDude cannot write to this folder',
      busy: 'the library was busy',
      unsupported: 'this is no model file',
      failed: 'BamDude could not store it',
      interrupted: 'the loading was interrupted',
      deleted: 'the file was deleted from the library',
    };
    auth.granted.add('drukarmy:auth');
    live([502, 'PrintArmy did not answer.']);
    serve({ ...files(...Object.keys(codes).map((error) => ({ state: 'failed' as const, error }))), can_retry: true });
    server.use(
      http.post('/api/v1/drukarmy/orders/12/files', () => {
        loads += 1;
        return HttpResponse.json(files({ state: 'ready' }));
      }),
    );
    show();
    const rows = within(await block()).getAllByRole('listitem');
    Object.values(codes).forEach((words, index) => expect(rows[index]).toHaveTextContent(`not loaded: ${words}`));
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(async () => expect(await block()).toHaveTextContent('Files: 1 of 1 loaded'));
    expect(loads).toBe(1);
  });

  it('says why they were not loaded again, and hides the button from who may not', async () => {
    auth.granted.add('drukarmy:auth');
    live([502, 'PrintArmy did not answer.']);
    serve({ ...files({ state: 'failed', error: 'unreachable' }), can_retry: true });
    server.use(
      http.post('/api/v1/drukarmy/orders/12/files', () =>
        HttpResponse.json({ detail: { error: 'drukarmy_another_account', message: 'Another account.' } }, { status: 409 }),
      ),
    );
    const { unmount } = show();
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Another account.');
    unmount();
    auth.granted.delete('library:upload');
    show();
    await block();
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  });

  it.each<[DrukArmyNote, string]>([
    [{ code: 'files_closed' }, 'PrintArmy no longer gives the files of this take, so the order was made without them.'],
    [{ code: 'file_not_printable', file: 'a.pdf' }, '"a.pdf" is no model. If there are parts in it, add them to the product yourself.'],
    [{ code: 'file_withheld', file: 'a.stl' }, 'PrintArmy does not give the file "a.stl".'],
    [{ code: 'file_new', file: 'a.stl' }, 'PrintArmy added the file "a.stl".'],
    [{ code: 'file_left', file: 'a.stl' }, 'PrintArmy does not need the file "a.stl" any more: its count in the line is 0.'],
    [{ code: 'file_changed', file: 'a.stl' }, 'The file "a.stl" was changed at PrintArmy after it was loaded. The library has the earlier version.'],
    [{ code: 'count_kept', file: 'a.stl', ours: 0, theirs: 3 }, 'PrintArmy asks for 3 of "a.stl" per unit, and the product says 0. BamDude did not change the product.'],
    [
      { code: 'params_kept', file: 'a.stl', ours: { layer_height: 0.2, materials: ['PLA'], supports: true }, theirs: { layer_height: 0.3, materials: null, supports: false } },
      'PrintArmy changed the print parameters of "a.stl", and the product kept yours. Layer height: 0.2 → 0.3; Supports: Yes → No; Material: PLA → –',
    ],
    [{ code: 'sku_taken', theirs: 'W1' }, 'The SKU W1 is taken already, so the product was left without it.'],
    [{ code: 'materials_differ', ours: 'PETG' }, 'Not every file may be printed in PETG, so the line has no material.'],
    [{ code: 'something_new', file: 'a.stl' }, 'something_new: a.stl'],
  ])('puts the note %o into words', async (note, words) => {
    serve({ ...ORDER, notes: [note] });
    show();
    const notes = within(await block()).getByRole('list', { name: 'Please note' });
    expect(within(notes).getByRole('listitem').textContent).toBe(words);
  });
});

describe('OrderDrukarmy: how the take stands', () => {
  const REFUSE = 'Give the request back';
  beforeEach(() => auth.granted.add('drukarmy:auth').add('orders:update'));

  it('asks PrintArmy on the page of who took it, and shows its answer', async () => {
    serve(ORDER);
    live(stands({ printed: 12, shipped: 9 }));
    show();
    expect(await screen.findByText('In work · 20 taken · 12 printed · 9 shipped')).toBeInTheDocument();
    expect(read).toBe(1);
    // It is of this moment, and the order asks for as many.
    expect(await block()).not.toHaveTextContent(/read |By PrintArmy/);
  });

  it.each<[string, Partial<DrukArmyOrder>, string | null]>([
    ['somebody else took it', { mine: false }, null],
    ['the reader has no PrintArmy of their own', {}, 'drukarmy:auth'],
  ])('shows the last reading and asks nothing when %s', async (_why, over, missing) => {
    if (missing) auth.granted.delete(missing);
    serve(stands({ can_refuse: false }, over));
    show();
    const shown = await block();
    expect(shown).toHaveTextContent('In work · 20 taken · 7 printed · 5 shipped');
    expect(shown).toHaveTextContent(/read .*2026/);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(read).toBe(0);
    expect(within(shown).queryByRole('button', { name: REFUSE })).toBeNull();
  });

  it('keeps the last reading and says why there is no newer one', async () => {
    serve(ORDER);
    live([502, 'PrintArmy did not answer.']);
    show();
    expect(await screen.findByText(/PrintArmy did not answer\./)).toBeInTheDocument();
    expect(await block()).toHaveTextContent(/20 taken.*read .*2026/);
  });

  it.each([
    ['application', 'Quality check needed'],
    ['accepted', 'In work'],
    ['rejected', 'Another quality check needed'],
    ['fulfilled', 'Done'],
    ['cancelled', 'Cancelled'],
    ['something_new', 'something new'],
  ])('calls the state %s in words', async (state, words) => {
    serve(ORDER);
    live(stands({ state }));
    show();
    expect(await screen.findByText(`${words} · 20 taken · 7 printed · 5 shipped`)).toBeInTheDocument();
  });

  it('offers the quantity PrintArmy has now, and writes it only on the press', async () => {
    serve(ORDER);
    live(stands({ reserved: 10, printed: 0, shipped: 0, wanted: 10 }));
    const update = vi.spyOn(api, 'updateOrderLine').mockResolvedValue(makeOrder({ id: 12 }));
    show();
    const change = await screen.findByRole('button', { name: 'Change to 10' });
    const shown = await block();
    expect(shown).toHaveTextContent('By PrintArmy this order needs 10, and it asks for 20.');
    expect(update).not.toHaveBeenCalled();
    fireEvent.click(change);
    await waitFor(() => expect(update).toHaveBeenCalledWith(12, 10, { quantity: 10 }));
  });

  it('says why the quantity was not changed', async () => {
    serve(ORDER);
    live(stands({ wanted: 10 }));
    vi.spyOn(api, 'updateOrderLine').mockRejectedValue(new Error('The quantity cannot go below what is issued (12)'));
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Change to 10' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('cannot go below what is issued (12)');
  });

  // PrintArmy takes defects off its own numbers; whoever shipped has done their part.
  it.each<[string, Partial<DrukArmyOrder['take']>]>([
    ['a part of it', { state: 'fulfilled', reserved: 17, printed: 17, shipped: 17, wanted: 17 }],
    ['all of it', { state: 'fulfilled', reserved: 0, printed: 0, shipped: 0, wanted: 0 }],
    ['a part of the first lot', { reserved: 18, printed: 8, shipped: 8, wanted: 18 }],
    ['the whole first lot', { reserved: 10, printed: 0, shipped: 0, wanted: 10 }],
  ])('asks nothing of the order when the recipient found %s defective', async (_what, take) => {
    const rated = stands({ ...take, rated: true });
    serve(rated);
    live(rated);
    show();
    await waitFor(() => expect(read).toBe(1));
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(await block()).toHaveTextContent(`${take.reserved} taken · ${take.printed} printed · ${take.shipped} shipped`);
    expect(await block()).not.toHaveTextContent(/By PrintArmy|PrintArmy expects/);
    expect(screen.queryByRole('button', { name: /^Change to|^Cancel order/ })).toBeNull();
  });

  it('still says when more was taken after a shipment was rated', async () => {
    serve(ORDER);
    live(stands({ reserved: 30, printed: 20, shipped: 20, wanted: 30, rated: true }));
    show();
    expect(await screen.findByRole('button', { name: 'Change to 30' })).toBeInTheDocument();
  });

  it('offers to cancel the order when nothing is left of the take', async () => {
    serve(ORDER);
    live(stands({ state: 'cancelled', reserved: 0, printed: 0, shipped: 0, wanted: 0, can_refuse: false }));
    show();
    expect(await screen.findByText('PrintArmy expects nothing more from this order.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: REFUSE })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel order' }));
    expect(onOrderAction.mock.calls).toEqual([['cancel']]);
  });

  it('says that nothing is left when the line is gone too', async () => {
    serve(ORDER);
    live(stands({ state: 'cancelled', reserved: 0, printed: 0, shipped: 0, wanted: 0, line_id: null, can_refuse: false }));
    show({ lines: [] });
    expect(await screen.findByText('PrintArmy expects nothing more from this order.')).toBeInTheDocument();
  });

  it.each([false, true])('offers what was shipped before the refusal, rated: %s', async (rated) => {
    serve(ORDER);
    live(stands({ state: 'cancelled', reserved: 5, printed: 5, shipped: 5, wanted: 5, rated, can_refuse: false }));
    show();
    expect(await screen.findByRole('button', { name: 'Change to 5' })).toBeInTheDocument();
  });

  it('never offers less than was issued of the order after a refusal', async () => {
    serve(ORDER);
    // 10 of 30 went out before the order was made; 5 of its own were issued and found defective.
    live(stands({ state: 'cancelled', reserved: 10, printed: 10, shipped: 10, wanted: 0, rated: true, can_refuse: false }));
    show({ lines: [makeLine({ id: 10, quantity: 20, issued: 5 })] });
    expect(await screen.findByRole('button', { name: 'Change to 5' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel order' })).toBeNull();
  });

  it('counts every line of the same thing, and leaves a split quantity to its person', async () => {
    serve(ORDER);
    live(stands({ wanted: 20 }));
    const other = [makeLine({ id: 12, product_id: 2, quantity: 50 }), makeLine({ id: 13, config_key: 'big', quantity: 50 })];
    const { unmount } = show({ lines: [makeLine({ id: 10, quantity: 12 }), makeLine({ id: 11, quantity: 8 }), ...other] });
    expect(await screen.findByText(/^In work/)).toBeInTheDocument();
    await waitFor(() => expect(read).toBe(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(await block()).not.toHaveTextContent('By PrintArmy');
    unmount();
    show({ lines: [makeLine({ id: 10, quantity: 12 }), makeLine({ id: 11, quantity: 6 }), ...other] });
    expect(await screen.findByText('By PrintArmy this order needs 20, and it asks for 18.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Change to/ })).toBeNull();
  });

  it('offers to reopen a completed order when more was taken on the site', async () => {
    serve(ORDER);
    live(stands({ reserved: 30, printed: 20, shipped: 20, wanted: 30 }));
    const { unmount } = show({ status: 'completed' });
    expect(await screen.findByText('By PrintArmy this order needs 30, and it asks for 20.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Change to/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Reopen the order' }));
    expect(onOrderAction.mock.calls).toEqual([['reopen']]);
    unmount();
    // Less than was made is what a recipient's defects look like: the order stays closed.
    live(stands({ state: 'fulfilled', reserved: 17, shipped: 17, wanted: 17 }));
    show({ status: 'completed' });
    expect(await screen.findByText(/^Done · 17 taken/)).toBeInTheDocument();
    expect(await block()).not.toHaveTextContent('By PrintArmy');
  });

  it.each<[string, Partial<DrukArmyOrder['take']>]>([
    ['shipped whole', { state: 'fulfilled', reserved: 20, printed: 20, shipped: 20, wanted: 20 }],
    ['given back', { state: 'cancelled', reserved: 20, printed: 20, shipped: 20, wanted: 20, can_refuse: false }],
  ])('leaves a completed order of fewer alone when its take was %s', async (_what, take) => {
    serve(stands(take));
    live(stands(take));
    show({ status: 'completed', lines: [makeLine({ id: 10, quantity: 15 })] });
    await waitFor(() => expect(read).toBe(1));
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(await block()).toHaveTextContent('20 shipped');
    expect(await block()).not.toHaveTextContent('By PrintArmy');
  });

  it('asks again when a person comes back from another window', async () => {
    serve(stands({ wanted: 10 }));
    live(stands({ wanted: 10 }));
    show();
    expect(await screen.findByRole('button', { name: 'Change to 10' })).toBeEnabled();
    live(stands({ wanted: 16 }));
    act(() => { window.dispatchEvent(new Event('focus')); });
    expect(await screen.findByRole('button', { name: 'Change to 16' })).toBeEnabled();
    expect(read).toBe(2);
    // A tab that comes to the front tells both, and is one return.
    act(() => {
      window.dispatchEvent(new Event('visibilitychange'));
      window.dispatchEvent(new Event('focus'));
    });
    await act(() => new Promise((resolve) => setTimeout(resolve, 100)));
    expect(read).toBe(3);
  });

  it('asks nothing for a reader when they come back', async () => {
    serve({ ...ORDER, mine: false });
    live(ORDER);
    show();
    await block();
    act(() => { window.dispatchEvent(new Event('focus')); });
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(read).toBe(0);
  });

  it('asks again at every return to the page, and offers nothing until the answer is there', async () => {
    serve(stands({ wanted: 10 }));
    live(stands({ wanted: 10 }));
    show();
    expect(await screen.findByRole('button', { name: 'Change to 10' })).toBeEnabled();
    let answer: () => void = () => {};
    server.use(
      http.post('/api/v1/drukarmy/orders/12/read', async () => {
        await new Promise<void>((resolve) => { answer = resolve; });
        return HttpResponse.json(stands({ wanted: 16 }));
      }),
    );
    act(() => { focusManager.setFocused(false); focusManager.setFocused(true); });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Change to 10' })).toBeDisabled());
    answer();
    expect(await screen.findByRole('button', { name: 'Change to 16' })).toBeEnabled();
    focusManager.setFocused(undefined);
  });

  it('does not let what was kept before come over what was just read', async () => {
    serve(stands({ wanted: 10 }));
    live(stands({ wanted: 10 }));
    show();
    expect(await screen.findByRole('button', { name: 'Change to 10' })).toBeEnabled();
    let answer: () => void = () => {};
    let slow = 0;
    server.use(
      http.get('/api/v1/drukarmy/orders/12', async () => {
        slow += 1;
        await new Promise<void>((resolve) => { answer = resolve; });
        return HttpResponse.json(stands({ wanted: 10 }));
      }),
    );
    live(stands({ wanted: 16 }));
    act(() => { focusManager.setFocused(false); focusManager.setFocused(true); });
    expect(await screen.findByRole('button', { name: 'Change to 16' })).toBeInTheDocument();
    expect(slow).toBe(1);
    answer();
    await act(() => new Promise((resolve) => setTimeout(resolve, 100)));
    expect(screen.getByRole('button', { name: 'Change to 16' })).toBeInTheDocument();
    focusManager.setFocused(undefined);
  });

  it.each<[string, Partial<Order>, boolean]>([
    ['the order is completed', { status: 'completed' }, true],
    ['the order is cancelled', { status: 'cancelled' }, true],
    ['the reader may not change orders', {}, false],
  ])('leaves the order alone when %s', async (_why, over, canEdit) => {
    serve(ORDER);
    live(stands({ state: 'cancelled', reserved: 0, wanted: 0, can_refuse: false }));
    show(over, canEdit);
    expect(await screen.findByText(/^Cancelled · /)).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('gives the request back after a confirmation and leaves the order to its person', async () => {
    serve(ORDER);
    live(ORDER);
    let refused = 0;
    server.use(
      http.post('/api/v1/drukarmy/takes/900/refuse', () => {
        refused += 1;
        const over = stands({ state: 'cancelled', reserved: 5, printed: 5, wanted: 5, can_refuse: false });
        serve(over);
        live(over);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const update = vi.spyOn(api, 'updateOrderLine');
    show();
    fireEvent.click(await screen.findByRole('button', { name: REFUSE }));
    const dialog = await screen.findByRole('dialog', { name: 'Give the request back?' });
    expect(dialog).toHaveTextContent('15 not shipped yet go back to the request');
    expect(dialog).toHaveTextContent('The order in BamDude stays');
    expect(refused).toBe(0);
    fireEvent.click(within(dialog).getByRole('button', { name: REFUSE }));
    expect(await screen.findByText('Cancelled · 5 taken · 5 printed · 5 shipped')).toBeInTheDocument();
    expect(refused).toBe(1);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(update).not.toHaveBeenCalled();
    expect(onOrderAction).not.toHaveBeenCalled();
  });
});
