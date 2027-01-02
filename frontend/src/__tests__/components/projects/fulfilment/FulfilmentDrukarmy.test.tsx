/**
 * «Stock & issue» of an order made of a PrintArmy request (spec drukarmy-shipping, §1): the goods are issued
 * and reported in one press. The numbers and what may be done are the server's.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useEffect, useState } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';

import { api, ApiError, type DrukArmyOrder, type DrukArmyRecipient, type DrukArmyShipping } from '../../../../api/client';
import type { FulfilmentLineState, FulfilmentResult, FulfilmentState } from '../../../../api/client';
import { FulfilmentDialog } from '../../../../components/projects/fulfilment/FulfilmentDialog';
import type { OrderRef } from '../../../../components/projects/orderActions/orderRef';
import { ORDER, photo, SHIPMENT, SHIPPING } from '../../../fixtures/drukarmy';
import { NOTHING_SEEN } from '../../../fixtures/fulfilment';
import { render } from '../../../utils';

const auth = vi.hoisted(() => ({ denied: new Set<string>() }));
vi.mock('../../../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => !auth.denied.has(right) }) };
});

const REF: OrderRef = {
  id: 12,
  code: 'OR-0012',
  name: 'W12345 Case',
  status: 'active',
  customer_name: 'PrintArmy',
  bankable_surplus: 0,
  due_date: null,
  drukarmy_request_id: 48213,
};
const line = (over: Partial<FulfilmentLineState> = {}): FulfilmentLineState => ({
  line_id: 7,
  product_id: 70,
  product_name: 'Case',
  mode: 'product',
  ordered: 20,
  from_finished: 0,
  kits_reserved: 0,
  can_assemble: 0,
  can_receive: 20,
  held: 0,
  issued: 0,
  written_off: 0,
  over: 0,
  parts: [],
  configuration: null,
  stock_position: null,
  ...over,
});
const state = (lines = [line()], over: Partial<FulfilmentState> = {}): FulfilmentState => ({
  lines,
  ordered: 20,
  issued: 0,
  held: 0,
  fully_issued: false,
  can_assemble: 0,
  can_receive: 20,
  can_issue: 20,
  closes_to_stock: false,
  can_complete: false,
  customer_id: 3,
  recipient: { name: null, phone: null, delivery_method: null, delivery_details: null, contact_id: null },
  seen: NOTHING_SEEN,
  ...over,
});
const block = (over: Partial<DrukArmyOrder> = {}, shipping: Partial<DrukArmyShipping> = {}): DrukArmyOrder => ({
  ...ORDER,
  photos: [photo(1), photo(2)],
  shipping: { ...SHIPPING, ...shipping },
  ...over,
});
const WHO: DrukArmyRecipient = {
  name: 'Olena',
  phone: '+380671112233',
  delivery_method: 'Nova Poshta',
  delivery_details: 'Lviv, branch 12',
  rest: null,
};
const issued = (over: Partial<FulfilmentResult> = {}) =>
  ({ order: {}, issue_id: 41, issue_code: 'DN-0041', issue_units: 20, report_id: 6, ...over }) as FulfilmentResult;

let reads: ReturnType<typeof vi.spyOn>;
let recipient: ReturnType<typeof vi.spyOn>;
let post: ReturnType<typeof vi.spyOn>;
/** What the order's block answers, one reading after another; the last one stays. */
function serve(...answers: (DrukArmyOrder | null)[]) {
  reads.mockImplementation(async () => (answers.length > 1 ? answers.shift()! : answers[0]));
}
const grabbed = vi.hoisted(() => ({ client: null as QueryClient | null }));
function Grab() {
  const client = useQueryClient();
  useEffect(() => {
    grabbed.client = client;
  }, [client]);
  return null;
}
const open = (order: Partial<OrderRef> = {}) =>
  render(
    <>
      <Grab />
      <FulfilmentDialog order={{ ...REF, ...order }} onClose={() => {}} />
    </>,
  );
const section = () => screen.findByRole('region', { name: 'PrintArmy' });
const report = () => screen.findByRole('checkbox', { name: 'Report to PrintArmy' });
const execute = () => screen.getByRole('button', { name: 'Execute' });
const field = (name: string) => screen.getByLabelText<HTMLInputElement>(name);

beforeEach(() => {
  vi.restoreAllMocks();
  auth.denied = new Set();
  grabbed.client = null;
  vi.spyOn(api, 'getDeliveryMethods').mockResolvedValue([{ id: 1, name: 'Nova Poshta', position: 0, contacts_count: 1 }]);
  vi.spyOn(api, 'getContactPlan').mockResolvedValue({ action: 'create', has_contacts: false, contact_name: null } as never);
  vi.spyOn(api, 'getFulfilment').mockResolvedValue(state());
  reads = vi.spyOn(api, 'drukarmyOrder');
  recipient = vi.spyOn(api, 'drukarmyRecipient').mockResolvedValue(null);
  post = vi.spyOn(api, 'fulfilOrder').mockResolvedValue(issued());
  serve(block());
});

describe('the report', () => {
  it('is asked for with the first unit of the product taken and is of all of them', async () => {
    vi.mocked(api.getFulfilment).mockResolvedValue(
      state([
        line({ line_id: 7, can_receive: 12 }),
        line({ line_id: 8, can_receive: 3, configuration: { choices: [], changed_parts: [] } as never }),
        line({ line_id: 9, product_id: 71, product_name: 'Stand', can_receive: 4 }),
        line({
          line_id: 10,
          mode: 'parts',
          can_receive: 0,
          parts: [{ part_id: 31, name: 'lid', wanted: 5, can_receive: 5, held: 0, issued: 0, written_off: 0 }] as never,
        }),
      ]),
    );
    open();
    expect(await section()).toHaveTextContent('15 pcs');
    expect(await report()).toBeChecked();
    const issue = within(screen.getByTestId('fulfil-line-7')).getByRole('spinbutton', { name: /Issue now/ });
    fireEvent.change(issue, { target: { value: '0' } });
    await waitFor(() => expect(screen.getByRole('region', { name: 'PrintArmy' })).toHaveTextContent('3 pcs'));
    fireEvent.change(within(screen.getByTestId('fulfil-line-8')).getByRole('spinbutton', { name: /Issue now/ }), { target: { value: '0' } });
    // Another product and loose parts go with the same note, and are not reported.
    await waitFor(() => expect(screen.queryByRole('region', { name: 'PrintArmy' })).toBeNull());
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).not.toHaveProperty('report');
  });

  it('goes with the dispatch note: the way, the photos and the words for the curator', async () => {
    serve(block({}, { method: 'datn' }));
    open();
    const shown = await section();
    expect(within(shown).getByRole('radio', { name: 'Another way' })).toBeChecked();
    expect(shown).toHaveTextContent("Without a waybill the number will be PrintArmy's own code: put a slip with it into the box.");
    fireEvent.click(within(shown).getByRole('radio', { name: 'Nova Post' }));
    expect(shown).not.toHaveTextContent('put a slip');
    fireEvent.click(within(shown).getByRole('checkbox', { name: 'batch 1.jpg' }));
    fireEvent.change(within(shown).getByLabelText('Comment for the curator'), { target: { value: ' two boxes ' } });
    expect(shown).toHaveTextContent('Plastic products 48213 W12345 20 pcs');
    expect(within(shown).getByRole('link', { name: 'How to pack' })).toHaveAttribute(
      'href',
      'https://app.drukarmy.org.ua/school/pakuvannia-nadrukovanykh-vyrobiv',
    );
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1].report).toEqual({ method: 'np', photos: [2], comment: 'two boxes' });
  });

  it('is left out by a press', async () => {
    open();
    fireEvent.click(await report());
    expect(screen.queryByRole('radio', { name: 'Nova Post' })).toBeNull();
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).not.toHaveProperty('report');
  });

  it('is off at first for a cancelled take, and can be sent all the same', async () => {
    serve(
      block({ take: { ...ORDER.take, state: 'cancelled', restore: { quantity: 20, then: 'work' } } }, { cancelled: true }),
      block(),
    );
    const back = vi.spyOn(api, 'drukarmyRestore').mockResolvedValue(block());
    open();
    expect(await report()).not.toBeChecked();
    expect(await section()).toHaveTextContent('The take is cancelled. PrintArmy accepts a report of it all the same.');
    fireEvent.click(screen.getByRole('button', { name: 'Restore at PrintArmy with 20' }));
    await waitFor(async () => expect(await report()).toBeChecked());
    expect(back).toHaveBeenCalledWith(12, 20);
  });

  it.each([
    [{ why_not: 'not_accepted' as const }, {}, 'The quality check is not passed yet'],
    [{ why_not: 'not_connected' as const }, {}, 'Connect PrintArmy again in Settings'],
    [{ why_not: 'not_connected' as const }, { mine: false }, 'ira has to connect PrintArmy again'],
  ])('says why it cannot be sent: %o %o', async (shipping, over, words) => {
    serve(block(over, shipping));
    open();
    expect(await section()).toHaveTextContent(words);
    expect(screen.queryByRole('checkbox', { name: 'Report to PrintArmy' })).toBeNull();
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).not.toHaveProperty('report');
  });

  it('says in whose name it goes when somebody else took the request', async () => {
    serve(block({ mine: false }));
    open();
    expect(await section()).toHaveTextContent('The report goes in the name of ira.');
  });

  it('waits for the block, and lets the goods go without it when it cannot be read', async () => {
    let fail: (reason: Error) => void = () => {};
    reads.mockImplementation(() => new Promise((_, reject) => { fail = reject; }));
    open();
    await screen.findByTestId('fulfil-line-7');
    expect(execute()).toBeDisabled();
    await act(async () => fail(new ApiError('Something broke', 500)));
    await waitFor(() => expect(execute()).toBeEnabled());
    expect(screen.getByText(/PrintArmy could not be read, so the dispatch note goes without a report\. Something broke/)).toBeInTheDocument();
    serve(block());
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await report()).toBeChecked();
  });

  it.each(['orders:update', 'stock:move'])('is not there without %s', async (right) => {
    auth.denied = new Set([right]);
    open();
    await screen.findByTestId('fulfil-line-7');
    expect(reads).not.toHaveBeenCalled();
    expect(recipient).not.toHaveBeenCalled();
  });

  it('leaves an order from elsewhere as it was', async () => {
    open({ drukarmy_request_id: null });
    await screen.findByTestId('fulfil-line-7');
    expect(await screen.findByRole('checkbox', { name: 'Save as the customer’s contact' })).toBeInTheDocument();
    expect(reads).not.toHaveBeenCalled();
    expect(recipient).not.toHaveBeenCalled();
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).not.toHaveProperty('report');
  });
});

describe('the photos of the batch', () => {
  const pick = (...names: string[]) =>
    fireEvent.change(screen.getByLabelText('Add a photo', { selector: 'input' }), {
      target: { files: names.map((name) => new File(['x'], name, { type: 'image/jpeg' })) },
    });

  it('are required: without one nothing is executed', async () => {
    serve(block({ photos: [] }));
    open();
    expect(await section()).toHaveTextContent('PrintArmy asks for at least one photo.');
    expect(execute()).toBeDisabled();
    fireEvent.click(await report());
    expect(execute()).toBeEnabled();
  });

  it('are those of no parcel yet, ten at most', async () => {
    serve(block({ photos: Array.from({ length: 12 }, (_, i) => photo(i + 1)) }));
    open();
    const shown = await section();
    const boxes = within(shown).getAllByRole('checkbox', { name: /batch/ });
    expect(boxes.filter((box) => (box as HTMLInputElement).checked)).toHaveLength(10);
    expect(boxes[10]).toBeDisabled();
    fireEvent.click(boxes[0]);
    expect(boxes[10]).not.toBeChecked();
    fireEvent.click(boxes[10]);
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1].report.photos).toEqual([2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
  });

  it("are those there are now, not the ones the order's page has read", async () => {
    // Taken with a phone since. In the app what was read stands for a minute.
    function Page() {
      const client = useQueryClient();
      const [opened, setOpened] = useState(false);
      const press = () => {
        client.setDefaultOptions({ queries: { ...client.getDefaultOptions().queries, staleTime: 60_000, gcTime: 60_000 } });
        client.setQueryData(['drukarmyOrder', REF.id], block({ photos: [photo(1)] }));
        setOpened(true);
      };
      return opened ? <FulfilmentDialog order={REF} onClose={() => {}} /> : <button onClick={press}>open</button>;
    }
    render(<Page />);
    fireEvent.click(screen.getByRole('button', { name: 'open' }));
    expect(await screen.findByRole('checkbox', { name: 'batch 2.jpg' })).toBeChecked();
  });

  it('are uploaded one by one and ticked; one that failed is named and can be sent again', async () => {
    serve(block({ photos: [] }), block({ photos: [photo(5)] }), block({ photos: [photo(5), photo(6)] }));
    const add = vi
      .spyOn(api, 'drukarmyAddPhoto')
      .mockResolvedValueOnce(photo(5))
      .mockRejectedValueOnce(new ApiError('The photo is too large', 413))
      .mockResolvedValueOnce(photo(6));
    open();
    await section();
    pick('one.jpg', 'two.jpg');
    expect(await screen.findByText(/two\.jpg/)).toHaveTextContent('The photo is too large');
    expect(add).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(execute()).toBeEnabled());
    fireEvent.click(within(await section()).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByText(/two\.jpg/)).toBeNull());
    expect(await screen.findByRole('checkbox', { name: 'batch 6.jpg' })).toBeChecked();
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1].report.photos).toEqual([5, 6]);
  });

  it('are waited for', async () => {
    let done: (value: never) => void = () => {};
    vi.spyOn(api, 'drukarmyAddPhoto').mockImplementation(() => new Promise((resolve) => { done = resolve; }));
    open();
    await section();
    pick('one.jpg');
    await screen.findByText('Uploading 1 of 1…');
    expect(execute()).toBeDisabled();
    await act(async () => done(photo(3) as never));
    await waitFor(() => expect(execute()).toBeEnabled());
  });

  it('open on the whole screen', async () => {
    open();
    fireEvent.click(within(await section()).getByRole('button', { name: 'Open batch 2.jpg' }));
    expect(await screen.findByRole('dialog', { name: /batch 2\.jpg/ })).toBeInTheDocument();
  });
});

describe('the recipient', () => {
  it('comes from PrintArmy into the fields nobody has typed in, and never becomes a contact', async () => {
    let answer: (who: DrukArmyRecipient) => void = () => {};
    recipient.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
    open();
    await section();
    expect(screen.getByText('Reading the recipient from PrintArmy…')).toBeInTheDocument();
    fireEvent.change(field('Phone'), { target: { value: '+380990000000' } });
    await act(async () => answer({ ...WHO, rest: 'Lviv, branch 12, call before' }));
    await waitFor(() => expect(field('Recipient name')).toHaveValue('Olena'));
    expect(field('Phone')).toHaveValue('+380990000000');
    expect(field('Delivery details')).toHaveValue('Lviv, branch 12');
    expect(screen.getByText('Lviv, branch 12, call before')).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /contact/i })).toBeNull();
    expect(api.getContactPlan).not.toHaveBeenCalled();
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1].recipient).toMatchObject({ name: 'Olena', phone: '+380990000000', delivery_method: 'Nova Poshta' });
    expect(post.mock.calls[0][1].recipient.save_as_contact ?? false).toBe(false);
  });

  it('is a line of text for some: it goes into the delivery, and the rest stays empty', async () => {
    vi.mocked(api.getFulfilment).mockResolvedValue(
      state([line()], { recipient: { name: 'The curator', phone: '1', delivery_method: null, delivery_details: null, contact_id: 9 } }),
    );
    recipient.mockResolvedValue({ name: null, phone: null, delivery_method: null, delivery_details: 'Kharkiv, by hand', rest: null });
    open();
    await waitFor(() => expect(field('Delivery details')).toHaveValue('Kharkiv, by hand'));
    // Whoever the order's customer has is not who this parcel goes to.
    expect(field('Recipient name')).toHaveValue('');
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1].recipient).toMatchObject({ name: null, phone: null, contact_id: null });
  });

  it('is typed by hand when it cannot be read, and the report goes all the same', async () => {
    recipient.mockRejectedValue(new ApiError('PrintArmy did not answer. Try again later.', 502, 'drukarmy_unreachable'));
    open();
    expect(await screen.findByText(/The recipient was not read\. PrintArmy did not answer/)).toBeInTheDocument();
    expect(await section()).toHaveTextContent('The report is kept with the dispatch note and goes by itself once PrintArmy answers.');
    expect(await report()).toBeChecked();
    expect(execute()).toBeEnabled();
    recipient.mockResolvedValue(WHO);
    fireEvent.click(screen.getByRole('button', { name: 'Fill in from PrintArmy' }));
    await waitFor(() => expect(field('Recipient name')).toHaveValue('Olena'));
  });

  it('is asked for only by a press after a restore', async () => {
    serve(block({ sync_held: true }));
    recipient.mockResolvedValue(WHO);
    open();
    const fill = await screen.findByRole('button', { name: 'Fill in from PrintArmy' });
    expect(recipient).not.toHaveBeenCalled();
    fireEvent.click(fill);
    await waitFor(() => expect(field('Recipient name')).toHaveValue('Olena'));
    expect(recipient).toHaveBeenCalledWith(12, true);
  });

  it('is not asked for where nobody can: the reason is there already', async () => {
    serve(block({}, { why_not: 'not_connected' }));
    open();
    await section();
    expect(recipient).not.toHaveBeenCalled();
  });
});

describe('printed more than ordered', () => {
  it('raises the line by them, and the window counts anew', async () => {
    vi.mocked(api.getFulfilment)
      .mockResolvedValueOnce(state([line({ over: 5 }), line({ line_id: 9, product_id: 71, product_name: 'Stand', over: 2 })]))
      .mockResolvedValue(state([line({ ordered: 25, can_receive: 25 }), line({ line_id: 9, product_id: 71, product_name: 'Stand', over: 2 })]));
    const raise = vi.spyOn(api, 'updateOrderLine').mockResolvedValue({} as never);
    open();
    await section();
    expect(screen.getByTestId('fulfil-line-7')).toHaveTextContent('Printed 5 more than ordered.');
    // PrintArmy has no say in the order's other products.
    expect(screen.getByTestId('fulfil-line-9')).not.toHaveTextContent('more than ordered');
    fireEvent.click(screen.getByRole('button', { name: 'Add 5 to the order' }));
    await waitFor(() => expect(raise).toHaveBeenCalledWith(12, 7, { quantity: 25 }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'PrintArmy' })).toHaveTextContent('25 pcs'));
    expect(screen.queryByRole('button', { name: 'Add 5 to the order' })).toBeNull();
  });

  it('says why the line did not take them', async () => {
    vi.mocked(api.getFulfilment).mockResolvedValue(state([line({ over: 5 })]));
    vi.spyOn(api, 'updateOrderLine').mockRejectedValue(new ApiError('The order is not active', 409));
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Add 5 to the order' }));
    expect(await within(screen.getByTestId('fulfil-line-7')).findByRole('alert')).toHaveTextContent('The order is not active');
  });
});

describe('after «Execute»', () => {
  const stands = (over: Partial<typeof SHIPMENT>) => block({ shipments: [{ ...SHIPMENT, quantity: 20, ...over }] });

  it('says that the report is on its way, then the number PrintArmy gave it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve(block(), stands({ state: 'waiting', code: null }), stands({ method: 'datn', waybill: 'DA5006' }));
    open();
    await section();
    fireEvent.click(execute());
    const note = await screen.findByRole('dialog', { name: 'Dispatch note issued' });
    expect(within(note).getByRole('status')).toHaveTextContent('Sending the report to PrintArmy…');
    // Nobody has to wait for it.
    for (const button of within(note).getAllByRole('button', { name: 'Close' })) expect(button).toBeEnabled();
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(within(note).getByRole('status')).toHaveTextContent('PrintArmy has the report: DA5006'));
    expect(within(note).getByRole('button', { name: 'Copy the number' })).toBeInTheDocument();
    expect(note).toHaveTextContent('Write this number on a slip and put it into the box.');
    vi.useRealTimers();
  });

  it.each([
    [{ state: 'refused' as const, reason: 'This waybill is in another report.' }, /The report was not accepted\. This waybill is in another report\. Correct it in the order\./],
    [{ state: 'waiting' as const, waiting_for_waybill: true }, /The report is waiting for the waybill number/],
    [{ state: 'waiting' as const, reason: 'PrintArmy did not answer.' }, /PrintArmy did not answer\. The report goes by itself later\./],
    [{ state: 'asking' as const, asks: { number: 88, code: 'DA7001', waybill: null, made_at: null } }, /There is a report of as many units on the PrintArmy site\. Say in the order whether it is this one\./],
  ])('says what became of it: %o', async (over, words) => {
    serve(block(), stands({ code: null, ...over }));
    open();
    await section();
    fireEvent.click(execute());
    const note = await screen.findByRole('dialog', { name: 'Dispatch note issued' });
    await waitFor(() => expect(within(note).getByRole('status')).toHaveTextContent(words));
  });

  it('says nothing of a report that was not asked for', async () => {
    post.mockResolvedValue(issued({ report_id: null }));
    open();
    fireEvent.click(await report());
    fireEvent.click(execute());
    const note = await screen.findByRole('dialog', { name: 'Dispatch note issued' });
    expect(within(note).queryByRole('status')).toBeNull();
  });
});

describe('a parcel reported on the PrintArmy site', () => {
  it('gets its dispatch note: its quantity and waybill, and no other report', async () => {
    vi.mocked(api.getFulfilment).mockResolvedValue(state([line(), line({ line_id: 9, product_id: 71, product_name: 'Stand', can_receive: 4 })]));
    const there = { report_id: 9, quantity: 4, waybill_there: '59001234567890' };
    render(<FulfilmentDialog order={REF} there={there} onClose={() => {}} />);
    const shown = await section();
    expect(shown).toHaveTextContent('This parcel is reported on the PrintArmy site already: 4 pcs.');
    expect(screen.queryByRole('checkbox', { name: 'Report to PrintArmy' })).toBeNull();
    expect(within(shown).queryByRole('checkbox')).toBeNull();
    expect(field('Waybill no.')).toHaveValue('59001234567890');
    await waitFor(() => expect(execute()).toBeEnabled());
    fireEvent.click(execute());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    const [, sent] = post.mock.calls[0];
    expect(sent).toMatchObject({ report_there: 9, waybill: '59001234567890' });
    expect(sent).not.toHaveProperty('report');
    expect(sent.lines.find((row: { line_id: number }) => row.line_id === 7)).toMatchObject({ receive: 20, issue: 4 });
    expect(sent.lines.find((row: { line_id: number }) => row.line_id === 9).issue).toBe(0);
  });

  it('is not written for another quantity', async () => {
    const there = { report_id: 9, quantity: 4, waybill_there: null };
    render(<FulfilmentDialog order={REF} there={there} onClose={() => {}} />);
    await section();
    await waitFor(() => expect(execute()).toBeEnabled());
    fireEvent.change(screen.getByRole('spinbutton', { name: /Issue now/ }), { target: { value: '5' } });
    await waitFor(() => expect(execute()).toBeDisabled());
    expect(await section()).toHaveTextContent('Issue exactly 4 pcs of its product.');
  });
});
