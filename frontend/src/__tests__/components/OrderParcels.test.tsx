/**
 * The parcels of a PrintArmy order (spec drukarmy-shipping, §2–§8, §10): each with its state, its reason and what
 * this reader may do about it; the photos of the batch; the take closed and brought back. What stands and what
 * may be done is the server's word.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';

import { api, ApiError, type DrukArmyAsk, type DrukArmyOrder, type DrukArmyShipment, type Order } from '../../api/client';
import { OrderDrukarmy } from '../../components/drukarmy/OrderDrukarmy';
import { ASK, ORDER, photo, SHIPMENT, SHIPPING } from '../fixtures/drukarmy';
import { makeLine, makeOrder } from '../fixtures/orderDetail';
import { formatDateTime } from '../../utils/date';
import { render } from '../utils';

const auth = vi.hoisted(() => ({ granted: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => auth.granted.has(right) }) };
});

const onOrderAction = vi.fn();
let reads: ReturnType<typeof vi.spyOn>;
/** What the order's block answers, one reading after another; the last one stays. */
function serve(...answers: DrukArmyOrder[]) {
  reads.mockImplementation(async () => (answers.length > 1 ? answers.shift()! : answers[0]));
}
const block = (over: Partial<DrukArmyOrder> = {}): DrukArmyOrder => ({ ...ORDER, files: [], shipping: SHIPPING, ...over });
const parcels = (...shipments: Partial<DrukArmyShipment>[]) => block({ shipments: shipments.map((one) => ({ ...SHIPMENT, ...one })) });
const REFUSED = { state: 'refused', code: null, reason: 'PrintArmy already has this waybill.', actions: ['change', 'retry', 'without_waybill', 'drop'] } as const;
const refusedParcel = { ...REFUSED, actions: [...REFUSED.actions] };
const show = (over: Partial<Order> = {}, canEdit = true) =>
  render(
    <OrderDrukarmy
      order={makeOrder({ id: 12, lines: [makeLine({ id: 10, quantity: 20 })], ...over })}
      canEdit={canEdit}
      onOrderAction={onOrderAction}
    />,
  );
const list = () => screen.findByRole('list', { name: 'Parcels' });
const rows = async () => within(await list()).getAllByTestId('parcel');
const row = async () => (await rows())[0];

it('saves a sticker only on request and keeps superseded versions distinct', async () => {
  const old = { kind: 'drukarmy', id: 8, version: 1, place: null, created_at: '2026-01-02T10:00:00Z', current: false };
  const listDocs = vi.spyOn(api, 'parcelDocuments').mockResolvedValueOnce([old])
    .mockResolvedValue([{ ...old, id: 9, version: 2, current: true }, old]);
  const save = vi.spyOn(api, 'saveParcelSticker').mockResolvedValue({ id: 9 });
  serve(parcels({ waybill: '20 4500 1234 5678' }));
  show();
  await press('Saved documents');
  expect(await screen.findByText(/Outdated/)).toBeInTheDocument();
  expect(listDocs).toHaveBeenCalledWith(6);
  expect(save).not.toHaveBeenCalled();
  await press('Save sticker with this dispatch note');
  expect(await screen.findByText(/Sticker PDF · v2/)).toBeInTheDocument();
  expect(save).toHaveBeenCalledWith(6, '20450012345678');
  expect(screen.queryByText('Save sticker with this dispatch note')).not.toBeInTheDocument();
});

it('reads one sticker only on demand and never offers the old PDF for a new waybill', async () => {
  const get = vi.spyOn(api, 'drukarmySticker').mockResolvedValue(new Blob(['pdf'], { type: 'application/pdf' }));
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:sticker');
  const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  serve(parcels({}));
  const page = show();
  const action = await screen.findByRole('button', { name: /Parcel sticker/ });
  expect(get).not.toHaveBeenCalled();
  fireEvent.click(action);
  const file = await screen.findByRole('link', { name: 'Download' });
  expect(get).toHaveBeenCalledWith(6);
  expect(file).toHaveAttribute('download', 'parcel-6.pdf');
  expect(create).toHaveBeenCalledTimes(1);
  page.unmount();
  expect(revoke).toHaveBeenCalledWith('blob:sticker');
});
it.each(['20 4500 1234 5678', '20-4500-1234-5678'])('offers the sticker for a waybill typed as %s', async (waybill) => {
  serve(parcels({ waybill }));
  show();
  expect(await screen.findByRole('button', { name: /Parcel sticker/ })).toBeVisible();
});
const press = async (name: string) => fireEvent.click(within(await row()).getByRole('button', { name }));
const names = (shown: HTMLElement) => within(shown).queryAllByRole('button').map((button) => button.getAttribute('aria-label') ?? button.textContent);

beforeEach(() => {
  vi.restoreAllMocks();
  onOrderAction.mockReset();
  auth.granted = new Set(['orders:read', 'orders:update', 'stock:move']);
  reads = vi.spyOn(api, 'drukarmyOrder');
  serve(block());
});

describe('the parcels', () => {
  it('name the note without a link for a reader who may not open it', async () => {
    auth.granted = new Set();
    serve(parcels({}));
    show({}, false);
    const shown = await row();
    expect(within(shown).getByText('DN-0041')).toBeInTheDocument();
    expect(within(shown).queryByRole('link')).toBeNull();
  });

  it('stand with their notes, what became of them and what to do', async () => {
    serve(
      parcels(
        { waybill: '20450012345678', parcel: 'received', quality: 'good', rejected: 2, photos: [photo(1, { report_id: 6 }), photo(2, { report_id: 6 })] },
        { report_id: 7, issue_id: 43, issue_code: 'DN-0043', quantity: 4, waybill: null, code: 'DA5007', actions: ['waybill'] },
        { ...refusedParcel, report_id: 8, issue_id: 44, issue_code: 'DN-0044', quantity: 4 },
        { report_id: null, issue_id: 45, issue_code: 'DN-0045', quantity: 1, state: 'none', code: null, method: null, actions: ['report'] },
        { report_id: 9, issue_id: null, issue_code: null, quantity: 4, waybill: null, waybill_there: '59001234567890', actions: ['issue', 'note'], may_be: [{ issue_id: 45, issue_code: 'DN-0045' }] },
      ),
    );
    show();
    const [first, second, third, fourth, site] = await rows();
    expect(within(first).getByRole('link', { name: 'DN-0041' })).toHaveAttribute('href', '/stock/dispatch-notes/41');
    for (const words of ['8 pcs', 'Waybill 20450012345678', 'received', 'good quality', '2 rejected', 'DA5006']) expect(first).toHaveTextContent(words);
    expect(within(first).getAllByRole('button', { name: /^Open batch/ })).toHaveLength(2);
    expect(second).toHaveTextContent('No waybill');
    expect(within(second).getByRole('button', { name: 'Add the waybill' })).toBeInTheDocument();
    expect(third).toHaveTextContent('The report was not accepted. PrintArmy already has this waybill.');
    expect(names(third)).toEqual(['Copy the description', 'Change…', 'Retry', 'Send without the waybill', 'Do not report']);
    expect(fourth).toHaveTextContent('Not reported to PrintArmy.');
    expect(names(fourth)).toEqual(['Copy the description', 'Send a report…']);
    expect(site).toHaveTextContent('On the PrintArmy site');
    expect(site).toHaveTextContent('Waybill 59001234567890');
    expect(site).toHaveTextContent('There is no dispatch note of it here yet.');
    expect(within(site).getByRole('button', { name: 'Write the dispatch note' })).toBeInTheDocument();
    expect(within(site).getByRole('button', { name: 'This is DN-0045' })).toBeInTheDocument();
  });

  it('show both numbers where the two sides differ, and why a waybill was not taken', async () => {
    serve(parcels({ quantity_there: 6, waybill: '1', waybill_there: '2', reason: 'The waybill is not valid.', actions: ['waybill'] }));
    show();
    const shown = await row();
    expect(shown).toHaveTextContent('at PrintArmy 6 pcs');
    expect(shown).toHaveTextContent('waybill at PrintArmy: 2');
    expect(shown).toHaveTextContent('PrintArmy did not accept the waybill. The waybill is not valid.');
  });

  it('name a state this build does not know as it came', async () => {
    serve(parcels({ parcel: 'lost_in_space', quality: 'odd_one' }));
    show();
    expect(await row()).toHaveTextContent('lost in space');
    expect(await row()).toHaveTextContent('odd one');
  });

  it('are not there before the first one', async () => {
    show();
    await screen.findByTestId('order-drukarmy');
    expect(screen.queryByRole('list', { name: 'Parcels' })).toBeNull();
  });

  it('have their photos added and taken away by who may change the order, without the right to ship', async () => {
    auth.granted = new Set(['orders:read', 'orders:update']);
    serve(block({ shipping: null, photos: [photo(2)] }));
    show();
    const next = await screen.findByRole('group', { name: 'Photos for the next parcel' });
    expect(within(next).getByRole('button', { name: 'Add a photo' })).toBeInTheDocument();
    expect(within(next).getByRole('button', { name: 'Delete batch 2.jpg' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Send…' })).toBeNull();
  });

  it('are only read by who may not change the order', async () => {
    auth.granted = new Set(['orders:read']);
    serve({ ...parcels({ ...REFUSED, actions: [], photos: [photo(1)] }), shipping: null, photos: [photo(2)] });
    show({}, false);
    const shown = await row();
    expect(shown).toHaveTextContent('The report was not accepted.');
    expect(names(shown)).toEqual(['Open batch 1.jpg']);
    const next = screen.getByRole('group', { name: 'Photos for the next parcel' });
    expect(names(next)).toEqual(['Open batch 2.jpg']);
    expect(screen.queryByRole('button', { name: 'Send…' })).toBeNull();
  });

  it('open a photo on the whole screen', async () => {
    serve(parcels({ photos: [photo(1)] }));
    show();
    await press('Open batch 1.jpg');
    expect(await screen.findByRole('dialog', { name: /batch 1\.jpg/ })).toBeInTheDocument();
  });

  it('give their number and the words for the box by one press', async () => {
    const copied: string[] = [];
    document.execCommand = vi.fn(() => {
      copied.push(document.querySelector<HTMLTextAreaElement>('body > textarea')?.value ?? '');
      return true;
    });
    serve(parcels({}));
    show();
    await press('Copy the number');
    await press('Copy the description');
    expect(copied).toEqual(['DA5006', 'Plastic products 48213 W12345 8 pcs']);
  });

  it('are asked for again until the report is there', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve(parcels({ state: 'waiting', code: null, actions: ['change', 'drop'] }), parcels({}));
    show();
    expect(await row()).toHaveTextContent('The report is on its way to PrintArmy.');
    await act(async () => vi.advanceTimersByTimeAsync(3500));
    await waitFor(async () => expect(await row()).toHaveTextContent('DA5006'));
    const asked = reads.mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    expect(reads.mock.calls.length).toBe(asked);
    vi.useRealTimers();
  });

  it.each<[string, Partial<DrukArmyShipment>, boolean, string]>([
    ['waits for PrintArmy', { reason: 'PrintArmy did not answer.' }, false, 'PrintArmy did not answer. The report goes by itself later.'],
    ['is held after a restore', { reason: null }, true, 'The report is not sent yet.'],
    ['is held with a reason', { reason: 'PrintArmy did not answer.' }, true, 'The report is not sent yet. PrintArmy did not answer.'],
  ])('say why a report %s', async (_when, over, sync_held, words) => {
    serve({ ...parcels({ state: 'waiting', code: null, ...over }), sync_held });
    show();
    expect(within(await row()).getByText(words)).toBeInTheDocument();
  });
});

/** The report a question is about. */
const ASKED = { number: 88, code: 'DA7001', waybill: '20450012345678', made_at: '2026-12-28T10:00:00' };

describe('what is done about a parcel', () => {
  it.each([
    [{ ...ASKED, waybill: null }, `site: DA7001, ${formatDateTime(ASKED.made_at)}. Is`],
    // Another way: their code stands where the waybill would be.
    [{ ...ASKED, waybill: 'DA7001' }, `site: DA7001, ${formatDateTime(ASKED.made_at)}. Is`],
    [{ number: 88, code: null, waybill: null, made_at: null }, 'There is a report of 8 pcs on the PrintArmy site. Is it this parcel?'],
  ])('is asked with what is known of the report: %o', async (asks, words) => {
    serve(parcels({ state: 'asking', asks, actions: ['answer', 'drop'] }));
    show();
    expect(await row()).toHaveTextContent(words);
  });

  it.each<[string, Partial<DrukArmyShipment>, 'drukarmyReportRetry' | 'drukarmyReportWithoutWaybill' | 'drukarmyReportDrop' | 'drukarmyReportAnswer' | 'drukarmyReportNote', unknown[]]>([
    ['Retry', refusedParcel, 'drukarmyReportRetry', [6]],
    ['Send without the waybill', refusedParcel, 'drukarmyReportWithoutWaybill', [6]],
    ['Do not report', refusedParcel, 'drukarmyReportDrop', [6]],
    ['Yes, it is this one', { state: 'asking', asks: ASKED, actions: ['answer', 'drop'] }, 'drukarmyReportAnswer', [6, { site_report: 88, same: true }]],
    ['No, send this one', { state: 'asking', asks: ASKED, actions: ['answer', 'drop'] }, 'drukarmyReportAnswer', [6, { site_report: 88, same: false }]],
    ['This is DN-0045', { issue_id: null, issue_code: null, actions: ['note'], may_be: [{ issue_id: 45, issue_code: 'DN-0045' }] }, 'drukarmyReportNote', [6, 45]],
  ])('«%s» is one press, and the block is read again', async (name, over, call, sent) => {
    const done = vi.spyOn(api, call).mockResolvedValue(undefined);
    serve(parcels(over), parcels({ parcel: 'headed' }));
    show();
    if (over.state === 'asking') expect(await row()).toHaveTextContent(`There is a report of 8 pcs on the PrintArmy site: DA7001, waybill 20450012345678, ${formatDateTime(ASKED.made_at)}. Is it this parcel?`);
    await press(name);
    await waitFor(async () => expect(await row()).toHaveTextContent('on the way'));
    expect(done.mock.calls).toEqual([sent]);
    // The order is there: the report can be made again.
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('says why it was not done, by the parcel it is about', async () => {
    vi.spyOn(api, 'drukarmyReportRetry').mockRejectedValue(new ApiError('This report has changed since. Look at it again.', 409));
    serve(parcels({ issue_id: 40, issue_code: 'DN-0040' }, refusedParcel));
    show();
    const [first, second] = await rows();
    fireEvent.click(within(second).getByRole('button', { name: 'Retry' }));
    expect(await within(second).findByRole('alert')).toHaveTextContent('This report has changed since. Look at it again.');
    expect(within(first).queryByRole('alert')).toBeNull();
    expect(reads.mock.calls.length).toBeGreaterThan(1);
  });

  it('adds the waybill to the dispatch note', async () => {
    const saved = vi.spyOn(api, 'updateStockIssue').mockResolvedValue({} as never);
    serve(parcels({ waybill: null, actions: ['waybill'] }), parcels({ waybill: '20450012345678', actions: [] }));
    show();
    await press('Add the waybill');
    const field = within(await row()).getByLabelText('Waybill no.');
    fireEvent.change(field, { target: { value: '20450012345678' } });
    fireEvent.click(within(await row()).getByRole('button', { name: 'Save' }));
    await waitFor(async () => expect(await row()).toHaveTextContent('Waybill 20450012345678'));
    expect(saved).toHaveBeenCalledWith(41, { waybill: '20450012345678' });
    await waitFor(async () => expect(names(await row())).not.toContain('Add the waybill'));
  });

  it('writes the dispatch note of a parcel reported on the site in the window that issues goods', async () => {
    serve(parcels({ report_id: 9, issue_id: null, issue_code: null, quantity: 4, waybill: null, waybill_there: '5900', actions: ['issue'] }));
    show();
    await press('Write the dispatch note');
    expect(onOrderAction.mock.calls).toEqual([['fulfil', { report_id: 9, quantity: 4, waybill_there: '5900' }]]);
  });

  it('opens that window for the next parcel, while the order is in work', async () => {
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Send…' }));
    expect(onOrderAction.mock.calls).toEqual([['fulfil']]);
  });

  it('has nothing more to send of an order that is over', async () => {
    show({ status: 'completed' });
    await screen.findByTestId('order-drukarmy');
    expect(screen.queryByRole('button', { name: 'Send…' })).toBeNull();
  });
});

describe('the window of a report', () => {
  const dialog = (name: string) => screen.findByRole('dialog', { name });

  it('sends one of a dispatch note that has none, with the photos of no parcel', async () => {
    const sent = vi.spyOn(api, 'drukarmyReport').mockResolvedValue({ report_id: 6 });
    serve({ ...parcels({ report_id: null, state: 'none', code: null, method: null, waybill: '204', actions: ['report'] }), photos: [photo(3), photo(4)] });
    show({ status: 'completed' });
    await press('Send a report…');
    const shown = await dialog('Send a report to PrintArmy');
    expect(shown).toHaveTextContent('DN-0041 · 8 pcs · Waybill 204');
    expect(within(shown).getByRole('radio', { name: 'Nova Post' })).toBeChecked();
    fireEvent.click(within(shown).getByRole('checkbox', { name: 'batch 3.jpg' }));
    fireEvent.click(within(shown).getByRole('button', { name: 'Send the report' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(sent.mock.calls).toEqual([[12, { issue_id: 41, method: 'np', photos: [4], comment: null }]]);
  });

  it('changes one that did not go: what it said stands there, and the waybill goes only when it is another', async () => {
    const sent = vi.spyOn(api, 'drukarmyReportChange').mockResolvedValue(undefined);
    serve({ ...parcels({ ...refusedParcel, method: 'datn', comment: 'two boxes', waybill: 'AB 1', photos: [photo(1)] }), photos: [photo(2)] });
    show();
    await press('Change…');
    const shown = await dialog('Change the report to PrintArmy');
    expect(within(shown).getByRole('radio', { name: 'Another way' })).toBeChecked();
    expect(within(shown).getByLabelText('Comment for the curator')).toHaveValue('two boxes');
    expect(within(shown).getByRole('checkbox', { name: 'batch 1.jpg' })).toBeChecked();
    expect(within(shown).getByRole('checkbox', { name: 'batch 2.jpg' })).not.toBeChecked();
    expect(within(shown).getByLabelText('Waybill no.')).toHaveValue('AB 1');
    fireEvent.click(within(shown).getByRole('button', { name: 'Send the report' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(sent.mock.calls).toEqual([[6, { method: 'datn', photos: [1], comment: 'two boxes' }]]);

    await press('Change…');
    fireEvent.change(within(await dialog('Change the report to PrintArmy')).getByLabelText('Waybill no.'), { target: { value: ' AB 2 ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send the report' }));
    await waitFor(() => expect(sent).toHaveBeenLastCalledWith(6, { method: 'datn', photos: [1], comment: 'two boxes', waybill: 'AB 2' }));
  });

  it('is not sent without a photo', async () => {
    serve(parcels({ report_id: null, state: 'none', actions: ['report'] }));
    show();
    await press('Send a report…');
    const shown = await dialog('Send a report to PrintArmy');
    expect(within(shown).getByRole('button', { name: 'Send the report' })).toBeDisabled();
    expect(shown).toHaveTextContent('PrintArmy asks for at least one photo.');
  });

  it('keeps what was typed when it was not taken, and stays though the parcel went meanwhile', async () => {
    vi.spyOn(api, 'drukarmyReportChange').mockRejectedValue(new ApiError('This report has changed since. Look at it again.', 409));
    serve(parcels({ ...refusedParcel, photos: [photo(1)] }), parcels({ photos: [photo(1)] }));
    show();
    await press('Change…');
    const shown = await dialog('Change the report to PrintArmy');
    fireEvent.change(within(shown).getByLabelText('Comment for the curator'), { target: { value: 'third floor' } });
    fireEvent.click(within(shown).getByRole('button', { name: 'Send the report' }));
    expect(await within(shown).findByText('This report has changed since. Look at it again.')).toBeInTheDocument();
    await waitFor(() => expect(reads.mock.calls.length).toBeGreaterThan(1));
    expect(within(shown).getByLabelText('Comment for the curator')).toHaveValue('third floor');
  });

  it('says in whose name it goes', async () => {
    serve({ ...parcels({ report_id: null, state: 'none', actions: ['report'] }), mine: false });
    show();
    await press('Send a report…');
    expect(await dialog('Send a report to PrintArmy')).toHaveTextContent('The report goes in the name of ira.');
  });
});

describe('the photos of no parcel', () => {
  const next = () => screen.findByRole('group', { name: 'Photos for the next parcel' });

  it('are added from the page of the order', async () => {
    const add = vi.spyOn(api, 'drukarmyAddPhoto').mockResolvedValue(photo(5));
    serve(block(), block({ photos: [photo(5)] }));
    show();
    const file = new File(['x'], 'box.jpg', { type: 'image/jpeg' });
    fireEvent.change(within(await next()).getByLabelText('Add a photo', { selector: 'input' }), { target: { files: [file] } });
    expect(await within(await next()).findByRole('button', { name: 'Open batch 5.jpg' })).toBeInTheDocument();
    expect(add.mock.calls).toEqual([[12, file]]);
  });

  it('are deleted after a confirmation, as are those of a parcel that is there', async () => {
    const remove = vi.spyOn(api, 'drukarmyDeletePhoto').mockResolvedValue(undefined);
    const there = { photos: [photo(1, { report_id: 6 }), photo(2, { report_id: 6, removable: false })] };
    serve({ ...parcels(there), photos: [photo(5)] }, parcels(there));
    show();
    expect(names(await row()).filter((name) => name?.startsWith('Delete'))).toEqual(['Delete batch 1.jpg']);
    fireEvent.click(within(await next()).getByRole('button', { name: 'Delete batch 5.jpg' }));
    const asks = await screen.findByRole('dialog', { name: 'Delete the photo?' });
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(within(asks).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Open batch 5.jpg' })).toBeNull());
    expect(remove.mock.calls).toEqual([[5]]);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('are not asked for once the order is over', async () => {
    show({ status: 'completed' });
    await screen.findByTestId('order-drukarmy');
    expect(screen.queryByRole('group', { name: 'Photos for the next parcel' })).toBeNull();
  });
});

describe('the take', () => {
  const asks = (ask: Partial<DrukArmyAsk>, take: Partial<DrukArmyOrder['take']> = {}, over: Partial<DrukArmyOrder> = {}) =>
    block({ ...over, take: { ...ORDER.take, shipped: 12, can_refuse: false, ask: { ...ASK, why: 'left', keep: false, adopt: null, close: 'now', ...ask }, ...take } });
  const CLOSE = 'Close the take: the other 8 go back to the request';

  it('of a completed order is closed at what was shipped, with the numbers shown', async () => {
    const closed = vi.spyOn(api, 'drukarmyClose').mockResolvedValue(block({ take: { ...ORDER.take, state: 'fulfilled', reserved: 12, shipped: 12 } }));
    serve(asks({}), block({ take: { ...ORDER.take, state: 'fulfilled', reserved: 12, shipped: 12 } }));
    show({ status: 'completed' });
    expect(await screen.findByText('The order is completed, and PrintArmy has 20 taken and 12 shipped.')).toBeInTheDocument();
    expect(screen.queryByText(/By PrintArmy this order needs/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: CLOSE }));
    expect(await screen.findByText(/^Done · 12 taken/)).toBeInTheDocument();
    expect(closed.mock.calls).toEqual([[12, { reserved: 20, shipped: 12 }]]);
  });

  it('waits for the report on its way', async () => {
    serve(asks({ close: 'waits' }));
    show({ status: 'completed' });
    expect(await screen.findByRole('button', { name: CLOSE })).toBeDisabled();
    expect(screen.getByText('The take can be closed once the report on its way is at PrintArmy.')).toBeInTheDocument();
  });

  it('can only be given back when nothing was shipped of it', async () => {
    serve(asks({ close: null }, {}, { mine: false }));
    show({ status: 'completed' });
    expect(await screen.findByText('A number does not close this take, and only ira can give it back.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Close the take/ })).toBeNull();
  });

  it('says why it was not closed', async () => {
    vi.spyOn(api, 'drukarmyClose').mockRejectedValue(new ApiError('The numbers have changed.', 409));
    serve(asks({}));
    show({ status: 'completed' });
    fireEvent.click(await screen.findByRole('button', { name: CLOSE }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The numbers have changed.');
  });

  it('is closed by nobody who may not change orders', async () => {
    auth.granted = new Set(['orders:read']);
    serve(asks({}, {}, { shipping: null }));
    show({ status: 'completed' }, false);
    await screen.findByText(/^The order is completed/);
    expect(screen.queryByRole('button', { name: CLOSE })).toBeNull();
  });

  it('offers both when more was taken since: the order in work again, or the take closed', async () => {
    serve(asks({ why: 'reopen', theirs: 25 }));
    show({ status: 'completed' });
    expect(await screen.findByRole('button', { name: 'Reopen the order' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: CLOSE })).toBeInTheDocument();
  });

  it.each(['work', 'closed'] as const)('that was cancelled is brought back, and what comes of it is said before: %s', async (then) => {
    const back = vi.spyOn(api, 'drukarmyRestore').mockResolvedValue(block());
    serve(
      asks({ why: 'cancelled', theirs: 12, adopt: 12, close: null }, { state: 'cancelled', restore: { quantity: 18, then } }),
      block(),
    );
    show();
    const button = await screen.findByRole('button', { name: 'Restore at PrintArmy with 18' });
    const words = screen.queryByText(/The request has its makers already, so the take will stay done/);
    if (then === 'closed') expect(words).toBeInTheDocument();
    else expect(words).toBeNull();
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Restore/ })).toBeNull());
    expect(back.mock.calls).toEqual([[12, 20]]);
  });

  it('is open on the PrintArmy site to its maker alone', async () => {
    serve(block());
    const { unmount } = show();
    expect(await screen.findByRole('link', { name: 'Open the take on the PrintArmy site' })).toHaveAttribute('href', ORDER.take_url);
    unmount();
    serve(block({ mine: false, take_url: null }));
    show();
    await screen.findByText('Taken by ira');
    expect(screen.queryByRole('link', { name: 'Open the take on the PrintArmy site' })).toBeNull();
  });

  it('is given back with a parcel on its way, and the window says how much of it that is', async () => {
    auth.granted.add('drukarmy:auth');
    const answer = parcels({ state: 'waiting', code: null, quantity: 4, reason: 'PrintArmy did not answer.' }, { quantity: 5 });
    vi.spyOn(api, 'drukarmyReadOrder').mockResolvedValue(answer);
    serve(answer);
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Give the request back' }));
    const dialog = await screen.findByRole('dialog', { name: 'Give the request back?' });
    expect(dialog).toHaveTextContent('11 not shipped yet go back to the request');
    expect(dialog).toHaveTextContent('A report of 4 pcs is still on its way: PrintArmy counts it all the same.');
  });
});
