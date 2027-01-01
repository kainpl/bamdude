/** The DrukArmy block of an order: the request, how far its files are, and what a person should know. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { focusManager, QueryClient, useQuery } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';

import type { DrukArmyAsk, DrukArmyNote, DrukArmyOrder, Order } from '../../api/client';
import { OrderDrukarmy } from '../../components/drukarmy/OrderDrukarmy';
import { ASK, ORDER } from '../fixtures/drukarmy';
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
/** Two quantities, and what a person may do about them. */
const asks = (ask: Partial<DrukArmyAsk> = {}, take: Partial<DrukArmyOrder['take']> = {}, more: Partial<DrukArmyOrder> = {}) =>
  stands({ ask: { ...ASK, ...ask }, ...take }, more);
/** Answers the button that decides, and keeps what it sent. */
function decides(answer: DrukArmyOrder | [number, string]) {
  const posted: unknown[] = [];
  server.use(
    http.post('/api/v1/drukarmy/orders/12/quantity', async ({ request }) => {
      posted.push(await request.json());
      return Array.isArray(answer)
        ? HttpResponse.json({ detail: { error: 'x', message: answer[1] } }, { status: answer[0] })
        : HttpResponse.json(answer);
    }),
  );
  return posted;
}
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
  files: states.map((file, index) => ({ ...ORDER.files[0], id: index + 1, name: `part ${index}.stl`, library_file_id: null, ...file })),
});
const block = () => screen.findByTestId('order-drukarmy');
/** Without the one of the photos, which whoever may change the order always has. */
const buttons = (shown: HTMLElement) =>
  within(shown).queryAllByRole('button').map((button) => button.textContent).filter((words) => words !== 'Add a photo');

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
    expect(buttons(shown)).toEqual([]);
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
      other_type: 'PrintArmy has a file of another type in its place now: get it on their site',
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

  const NEWER = 'PrintArmy has another version';
  it('marks a file PrintArmy has changed, and says why it is still the old one', async () => {
    const codes = {
      no_right: 'you may not change this file in the library',
      share_changed: 'the file in the folder was changed outside BamDude: scan the folder first',
      other_type: 'PrintArmy has a file of another type in its place now: get it on their site',
      withheld: 'PrintArmy does not give the file',
      unlisted: 'PrintArmy does not list it any more',
      unreachable: 'PrintArmy did not give the file',
      something_new: 'something_new',
    };
    serve(
      files(
        { state: 'ready' },
        { state: 'ready', newer: true },
        { state: 'ready', newer: true, updating: true, error: 'unreachable' },
        { state: 'ready', error: 'unlisted' },
        { state: 'ready', error: 'unreachable' },
        ...Object.keys(codes).map((error) => ({ state: 'ready' as const, newer: true, error })),
      ),
    );
    show();
    const shown = await block();
    const [plain, marked, updating, unlisted, over, ...failed] = within(shown).getAllByRole('listitem').map((row) => row.textContent);
    expect(plain).toBe('part 0.stl ×1');
    expect(marked).toBe(`part 1.stl ×1${NEWER}`);
    expect(updating).toBe('part 2.stl ×1loading the new version');
    expect(unlisted).toBe('part 3.stl ×1PrintArmy does not list it any more');
    expect(over).toBe('part 4.stl ×1'); // a new version that did not come, and is not there any more
    expect(failed).toEqual(Object.values(codes).map((words, index) => `part ${index + 5}.stl ×1${NEWER}, not loaded: ${words}`));
    // The old file is in the library all the same.
    expect(shown).toHaveTextContent('Files: 12 of 12 loaded');
  });

  it('loads the new version for who took it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    auth.granted.add('drukarmy:auth');
    live([502, 'PrintArmy did not answer.']);
    const stale: string[] = [];
    vi.spyOn(QueryClient.prototype, 'invalidateQueries').mockImplementation(async (filters) => {
      stale.push(String(filters?.queryKey?.[0]));
    });
    const marked = { ...files({ state: 'ready', newer: true }, { state: 'failed', error: 'unreachable' }), can_update: true, can_retry: true };
    serve(marked);
    const posted: string[] = [];
    server.use(
      http.post('/api/v1/drukarmy/orders/12/files', ({ request }) => {
        posted.push(new URL(request.url).search);
        return HttpResponse.json(files({ state: 'ready', newer: true, updating: true }, { state: 'failed', error: 'unreachable' }));
      }),
    );
    show();
    const button = await screen.findByRole('button', { name: 'Load the new version' });
    expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled();
    fireEvent.click(button);
    await waitFor(async () => expect(await block()).toHaveTextContent('loading the new version'));
    expect(posted).toEqual(['?newer=true']);
    expect(screen.queryByRole('button', { name: 'Load the new version' })).toBeNull();
    expect(stale).not.toContain('library-files');
    serve(files({ state: 'ready' }, { state: 'failed', error: 'unreachable' }));
    await act(() => vi.advanceTimersByTimeAsync(3000));
    await waitFor(async () => expect(await block()).not.toHaveTextContent(/new version|another version/));
    expect(stale).toEqual(expect.arrayContaining(['library-files', 'library-file', 'library-version', 'product']));
    const read = asked;
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(asked).toBe(read);
  });

  it.each(['drukarmy:auth', 'library:upload'])('offers no new version without %s', async (missing) => {
    auth.granted.add('drukarmy:auth').delete(missing);
    live([502, 'PrintArmy did not answer.']);
    serve({ ...files({ state: 'ready', newer: true }), can_update: true });
    show();
    expect(await block()).toHaveTextContent(NEWER);
    expect(screen.queryByRole('button', { name: 'Load the new version' })).toBeNull();
  });

  it.each<[DrukArmyNote, string]>([
    [{ code: 'files_closed' }, 'PrintArmy no longer gives the files of this take, so the order was made without them.'],
    [{ code: 'file_not_printable', file: 'a.pdf' }, '"a.pdf" is no model. If there are parts in it, add them to the product yourself.'],
    [{ code: 'file_withheld', file: 'a.stl' }, 'PrintArmy does not give the file "a.stl".'],
    [{ code: 'file_new', file: 'a.stl' }, 'PrintArmy added the file "a.stl".'],
    [{ code: 'file_left', file: 'a.stl' }, 'PrintArmy does not need the file "a.stl" any more: its count in the line is 0.'],
    [{ code: 'count_kept', file: 'a.stl', ours: 0, theirs: 3 }, 'PrintArmy asks for 3 of "a.stl" per unit, and the product says 0. BamDude did not change the product.'],
    [
      { code: 'params_kept', file: 'a.stl', ours: { layer_height: 0.2, materials: ['PLA'], supports: true }, theirs: { layer_height: 0.3, materials: null, supports: false } },
      'PrintArmy changed the print parameters of "a.stl", and the product kept yours. Layer height: 0.2 → 0.3; Supports: Yes → No; Material: PLA → –',
    ],
    [{ code: 'product_joined', theirs: 'W1' }, 'The Workshop had a product with the SKU W1 already, so the order is for it.'],
    [{ code: 'part_new', file: 'a.stl' }, 'The product had no part for "a.stl", so BamDude added it. If it is one of the parts that were there, merge the two.'],
    [
      { code: 'part_new_zero', file: 'a.stl', theirs: 2 },
      'The product had no part for "a.stl". BamDude added it with 0 per unit, so that your variant stays as it was, and this order counts 2. If it is one of the parts that were there, merge the two.',
    ],
    [{ code: 'part_joined', file: 'a.stl' }, 'The product had a part named "a.stl" in its other variants, and now this variant takes it too. If the model is another one, give this variant a part of its own.'],
    [{ code: 'part_unlisted', file: 'Lid' }, 'PrintArmy has no part "Lid" in its list: its count in the line is 0.'],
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
    expect(await block()).not.toHaveTextContent(/last read|By PrintArmy/);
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
    expect(shown).toHaveTextContent(/last read: .*2026/);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(read).toBe(0);
    expect(within(shown).queryByRole('button', { name: REFUSE })).toBeNull();
  });

  it('keeps the last reading and says why there is no newer one', async () => {
    serve(ORDER);
    live([502, 'PrintArmy did not answer.']);
    show();
    expect(await screen.findByText(/PrintArmy did not answer\./)).toBeInTheDocument();
    expect(await block()).toHaveTextContent(/20 taken.*last read: .*2026/);
  });

  it.each([
    ['application', 'Quality check needed'],
    ['accepted', 'In work'],
    ['rejected', 'Returned for improvement'],
    ['fulfilled', 'Done'],
    ['cancelled', 'Cancelled'],
    ['something_new', 'something new'],
  ])('calls the state %s in words', async (state, words) => {
    serve(ORDER);
    live(stands({ state }));
    show();
    expect(await screen.findByText(`${words} · 20 taken · 7 printed · 5 shipped`)).toBeInTheDocument();
  });

  it('says nothing of a quantity both sides agree on', async () => {
    serve(ORDER);
    live(ORDER);
    show();
    await waitFor(() => expect(read).toBe(1));
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(await block()).not.toHaveTextContent(/By PrintArmy|expects nothing|defective|before the order|Sending|cancels/);
    expect(buttons(await block())).toEqual([REFUSE]);
  });

  it.each([
    ['Keep 20 as here', 'here'],
    ['Use 16 as at PrintArmy', 'there'],
  ])('answers "%s" with the two numbers it shows', async (label, side) => {
    serve(asks());
    live(asks());
    const posted = decides(ORDER);
    show();
    const button = await screen.findByRole('button', { name: label });
    expect(await block()).toHaveTextContent('By PrintArmy this order needs 16, and it asks for 20.');
    expect(posted).toEqual([]);
    serve(ORDER);
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByText(/^By PrintArmy/)).toBeNull());
    expect(posted).toEqual([{ side, ours: 20, theirs: 16 }]);
  });

  it('says why nothing was done, and shows the numbers as they are now', async () => {
    serve(asks());
    live(asks());
    decides([409, 'The numbers have changed since.']);
    show();
    const button = await screen.findByRole('button', { name: 'Use 16 as at PrintArmy' });
    serve(asks({ theirs: 18, adopt: 18 }));
    fireEvent.click(button);
    expect(await screen.findByRole('alert')).toHaveTextContent('The numbers have changed since.');
    expect(await screen.findByRole('button', { name: 'Use 18 as at PrintArmy' })).toBeEnabled();
  });

  const NEEDS = 'By PrintArmy this order needs 16, and it asks for 20.';
  const SEVERAL = 'The order has several lines of this product: change the quantity in one of them.';
  it.each<[string, Partial<DrukArmyAsk>, Partial<DrukArmyOrder['take']>, string[], string[]]>([
    ['our number would close the take', { why: 'closes' }, {}, [NEEDS], ['Close the take at what was shipped', 'Use 16 as at PrintArmy']],
    ['the take is finished', { why: 'finished' }, {}, [NEEDS], ['Raise the take to 20', 'Use 16 as at PrintArmy']],
    [
      'the take stays finished',
      { why: 'finished', stays_closed: true },
      {},
      [NEEDS, 'The request has its makers already, so PrintArmy takes the number and leaves the take done. The rest can be shipped with this same take all the same.'],
      ['Raise the take to 20', 'Use 16 as at PrintArmy'],
    ],
    ['the order has several lines', { why: 'lines', adopt: null }, {}, [NEEDS, SEVERAL], ['Keep 20 as here']],
    ['a finished take has several lines', { why: 'finished', adopt: null }, {}, [NEEDS, SEVERAL], ['Raise the take to 20']],
    [
      'nothing is left for the order',
      { why: 'zero', theirs: 0, adopt: null },
      {},
      ['By PrintArmy this order needs 0, and it asks for 20.'],
      ['Keep 20 as here', 'Cancel order'],
    ],
    [
      'the line refused the number',
      { why: 'trouble' },
      { trouble: 'The quantity cannot go below what is issued (18)' },
      [NEEDS, 'The quantity cannot go below what is issued (18)'],
      ['Keep 20 as here', 'Use 16 as at PrintArmy'],
    ],
    ['the take was given back', { why: 'cancelled', keep: false }, { state: 'cancelled' }, [NEEDS], ['Change to 16']],
    ['the take of several lines was given back', { why: 'cancelled', keep: false, adopt: null }, { state: 'cancelled' }, [NEEDS, SEVERAL], []],
    [
      'nothing is left of the take',
      { why: 'nothing_left', theirs: 0, keep: false, adopt: null },
      { state: 'cancelled', ours: null },
      ['PrintArmy expects nothing more from this order.'],
      ['Cancel order'],
    ],
    ['more was taken after the order was completed', { why: 'reopen', keep: false, adopt: null }, {}, [NEEDS], ['Reopen the order']],
  ])('when %s, says so and offers what can be done', async (_when, ask, take, words, offered) => {
    const answer = asks(ask, { can_refuse: false, ...take });
    serve(answer);
    live(answer);
    show();
    for (const said of words) expect(await screen.findByText(said)).toBeInTheDocument();
    const shown = await block();
    await waitFor(() => expect(buttons(shown)).toEqual(offered));
    if (!words.includes(SEVERAL)) expect(shown).not.toHaveTextContent('several lines');
    if (!ask.stays_closed) expect(shown).not.toHaveTextContent('has its makers');
  });

  it.each([true, false])('says that the take can only be given back, to who took it: %s', async (mine) => {
    const answer = asks({ why: 'closes', keep: false }, { can_refuse: mine }, { mine });
    serve(answer);
    live(answer);
    show();
    expect(
      await screen.findByText(
        mine ? 'A number does not close this take, it can only be given back.' : 'A number does not close this take, and only ira can give it back.',
      ),
    ).toBeInTheDocument();
    const adopt = 'Use 16 as at PrintArmy';
    await waitFor(async () => expect(buttons(await block())).toEqual(mine ? [REFUSE, adopt] : [adopt]));
  });

  it.each<[string, Partial<DrukArmyAsk>, 'cancel' | 'reopen']>([
    ['Cancel order', { why: 'nothing_left', keep: false, adopt: null }, 'cancel'],
    ['Cancel order', { why: 'zero', adopt: null }, 'cancel'],
    ['Reopen the order', { why: 'reopen', keep: false, adopt: null }, 'reopen'],
  ])('leaves "%s" to the page of the order', async (label, ask, action) => {
    serve(asks(ask));
    live(asks(ask));
    show();
    fireEvent.click(await screen.findByRole('button', { name: label }));
    expect(onOrderAction.mock.calls).toEqual([[action]]);
  });

  it('offers nothing to who may not change orders', async () => {
    const answer = asks({ why: 'lines', adopt: null }, { can_refuse: false, cancels_on: '2026-12-30' });
    serve(answer);
    live(answer);
    show({}, false);
    expect(await screen.findByText(NEEDS)).toBeInTheDocument();
    await waitFor(() => expect(read).toBe(1));
    expect(await block()).toHaveTextContent('PrintArmy cancels the take');
    expect(buttons(await block())).toEqual([]);
    expect(await block()).not.toHaveTextContent('several lines');
  });

  it.each<[string, Partial<DrukArmyOrder>, string]>([
    ['who took it', {}, 'BamDude no longer follows this take: connect PrintArmy again in Settings.'],
    ['a colleague', { mine: false, taken_by: 'ira' }, 'BamDude no longer follows this take: ira has no working PrintArmy connection.'],
    ['anybody, when the taker is deleted', { mine: false, taken_by: null }, 'BamDude no longer follows this take: whoever took it is gone.'],
  ])('names who has to connect to %s, and offers what needs no connection', async (_who, over, words) => {
    const answer = asks({ why: 'zero', adopt: null }, { connected: false, cancels_on: '2026-12-30' }, over);
    serve(answer);
    show();
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(buttons(await block())).toEqual(['Cancel order']);
    expect(read).toBe(0);
  });

  it('does not send to Settings who has no right to PrintArmy any more', async () => {
    auth.granted.delete('drukarmy:auth');
    serve(stands({ connected: false }));
    show();
    expect(await screen.findByText('BamDude no longer follows this take: you may not use PrintArmy here any more. An administrator can give the right back.')).toBeInTheDocument();
    expect(await block()).not.toHaveTextContent('Settings');
  });

  it.each<[string, Partial<Order>, Partial<DrukArmyOrder['take']>]>([
    ['the order is completed', { status: 'completed' }, {}],
    ['the take is over', {}, { state: 'cancelled', can_refuse: false }],
  ])('does not call for a connection when %s', async (_why, order, take) => {
    serve(stands({ connected: false, ...take }));
    show(order);
    expect(await block()).not.toHaveTextContent('no longer follows');
  });

  it.each([
    [2, '2 defective'],
    [-5, '5 shipped before the order'],
  ])('says why the numbers differ by %i', async (correction, words) => {
    serve(stands({ correction }));
    live(stands({ correction }));
    show();
    expect(await screen.findByText(`In work · 20 taken · 7 printed · 5 shipped · ${words}`)).toBeInTheDocument();
  });

  it('says that our number is on its way until it has arrived', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    auth.granted.delete('drukarmy:auth');
    serve(stands({ ours: 25, sending: 25 }), stands({ ours: 25, sending: 25 }), stands({ ours: 25, reserved: 25 }));
    show();
    expect(await screen.findByText('Sending to PrintArmy: 25')).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(await block()).toHaveTextContent('Sending to PrintArmy: 25');
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(await block()).toHaveTextContent('25 taken');
    expect(await block()).not.toHaveTextContent('Sending');
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(asked).toBe(3);
  });

  it('says that our number waits when PrintArmy does not answer', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    auth.granted.delete('drukarmy:auth');
    serve(stands({ ours: 25, sending: 25, no_answer: true }), stands({ ours: 25, reserved: 25 }));
    show();
    expect(await screen.findByText('Not sent yet: 25 goes to PrintArmy as soon as it answers.')).toBeInTheDocument();
    expect(await block()).not.toHaveTextContent('Sending');
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(asked).toBe(1);
    await act(() => vi.advanceTimersByTimeAsync(15_000));
    expect(await block()).toHaveTextContent('25 taken');
    expect(await block()).not.toHaveTextContent('Not sent yet');
  });

  it('says why PrintArmy did not take our number', async () => {
    const answer = stands({ ours: 25, trouble: 'PrintArmy did not accept this change.' });
    serve(answer);
    live(answer);
    show();
    expect(await screen.findByText('PrintArmy did not accept this change.')).toBeInTheDocument();
  });

  it('warns that the take will be cancelled, and keeps it on the press', async () => {
    const warned = stands({ cancels_on: '2026-12-30' });
    serve(warned);
    live(warned);
    let kept = 0;
    server.use(
      http.post('/api/v1/drukarmy/orders/12/prolong', () => {
        kept += 1;
        return kept === 1
          ? HttpResponse.json({ detail: { error: 'drukarmy_unreachable', message: 'PrintArmy did not answer.' } }, { status: 502 })
          : HttpResponse.json(ORDER);
      }),
    );
    show();
    expect(await screen.findByText(/^PrintArmy cancels the take on .*30.* or the day after if nothing changes\.$/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Keep it' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('PrintArmy did not answer.');
    serve(ORDER);
    fireEvent.click(screen.getByRole('button', { name: 'Keep it' }));
    await waitFor(() => expect(screen.queryByText(/cancels the take/)).toBeNull());
    expect(screen.queryByRole('alert')).toBeNull();
    expect(kept).toBe(2);
  });

  it('asks nothing while the sync is paused, says so, and takes an answer', async () => {
    serve(asks({}, {}, { sync_held: true }));
    const posted = decides({ ...ORDER, sync_held: true });
    show();
    expect(await screen.findByText('The PrintArmy sync is paused after a restore, so the numbers may be old. It is resumed in Settings.')).toBeInTheDocument();
    act(() => { window.dispatchEvent(new Event('focus')); });
    expect(buttons(await block())).toEqual([REFUSE, 'Keep 20 as here', 'Use 16 as at PrintArmy']);
    fireEvent.click(screen.getByRole('button', { name: 'Keep 20 as here' }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(read).toBe(0);
  });

  it('reads the order again when its line followed PrintArmy', async () => {
    const followed = stands({ reserved: 30, ours: 30 });
    serve(ORDER, followed);
    live(followed);
    let reads = 0;
    function OrderPage() {
      useQuery({ queryKey: ['project', 12], queryFn: () => (reads += 1), staleTime: Infinity });
      return <OrderDrukarmy order={makeOrder({ id: 12 })} canEdit onOrderAction={onOrderAction} />;
    }
    render(<OrderPage />);
    expect(await screen.findByText(/30 taken/)).toBeInTheDocument();
    await waitFor(() => expect(reads).toBe(2));
  });

  it('asks again when a person comes back from another window', async () => {
    serve(asks({ theirs: 10, adopt: 10 }));
    live(asks({ theirs: 10, adopt: 10 }));
    show();
    expect(await screen.findByRole('button', { name: 'Use 10 as at PrintArmy' })).toBeEnabled();
    live(asks());
    act(() => { window.dispatchEvent(new Event('focus')); });
    expect(await screen.findByRole('button', { name: 'Use 16 as at PrintArmy' })).toBeEnabled();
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
    serve(asks({ theirs: 10, adopt: 10 }));
    live(asks({ theirs: 10, adopt: 10 }));
    show();
    expect(await screen.findByRole('button', { name: 'Use 10 as at PrintArmy' })).toBeEnabled();
    let answer: () => void = () => {};
    server.use(
      http.post('/api/v1/drukarmy/orders/12/read', async () => {
        await new Promise<void>((resolve) => { answer = resolve; });
        return HttpResponse.json(asks());
      }),
    );
    act(() => { focusManager.setFocused(false); focusManager.setFocused(true); });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Use 10 as at PrintArmy' })).toBeDisabled());
    answer();
    expect(await screen.findByRole('button', { name: 'Use 16 as at PrintArmy' })).toBeEnabled();
    focusManager.setFocused(undefined);
  });

  it('does not let what was kept before come over what was just read', async () => {
    serve(asks({ theirs: 10, adopt: 10 }));
    live(asks({ theirs: 10, adopt: 10 }));
    show();
    expect(await screen.findByRole('button', { name: 'Use 10 as at PrintArmy' })).toBeEnabled();
    let answer: () => void = () => {};
    let slow = 0;
    server.use(
      http.get('/api/v1/drukarmy/orders/12', async () => {
        slow += 1;
        await new Promise<void>((resolve) => { answer = resolve; });
        return HttpResponse.json(asks({ theirs: 10, adopt: 10 }));
      }),
    );
    live(asks());
    act(() => { focusManager.setFocused(false); focusManager.setFocused(true); });
    expect(await screen.findByRole('button', { name: 'Use 16 as at PrintArmy' })).toBeInTheDocument();
    expect(slow).toBe(1);
    answer();
    await act(() => new Promise((resolve) => setTimeout(resolve, 100)));
    expect(screen.getByRole('button', { name: 'Use 16 as at PrintArmy' })).toBeInTheDocument();
    focusManager.setFocused(undefined);
  });

  it('gives the request back after a confirmation and leaves the order to its person', async () => {
    serve(ORDER);
    live(ORDER);
    let refused = 0;
    server.use(
      http.post('/api/v1/drukarmy/takes/900/refuse', () => {
        refused += 1;
        const over = asks({ why: 'cancelled', theirs: 5, keep: false, adopt: 5 }, { state: 'cancelled', reserved: 5, printed: 5, can_refuse: false });
        serve(over);
        live(over);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const posted = decides(ORDER);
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
    expect(await screen.findByRole('button', { name: 'Change to 5' })).toBeEnabled();
    expect(posted).toEqual([]);
    expect(onOrderAction).not.toHaveBeenCalled();
  });
});
