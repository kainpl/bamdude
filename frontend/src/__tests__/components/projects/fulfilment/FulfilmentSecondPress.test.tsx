/**
 * «Stock & issue» pressed again after its answer was lost (spec drukarmy-shipping, §4): the window
 * names the newest documents it was opened over, and once the order has a newer one it says which
 * and sends nothing more.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { useEffect, useState, type ReactNode } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { render } from '../../../utils';
import { api, ApiError } from '../../../../api/client';
import type { FulfilmentState } from '../../../../api/client';
import { FulfilmentDialog } from '../../../../components/projects/fulfilment/FulfilmentDialog';
import { useFulfilment } from '../../../../hooks/useFulfilment';
import type { OrderRef } from '../../../../components/projects/orderActions/orderRef';
import { NOTHING_SEEN } from '../../../fixtures/fulfilment';

const REF: OrderRef = {
  id: 5,
  code: 'OR-0005',
  name: 'Pipes',
  status: 'active',
  customer_name: 'ACME',
  bankable_surplus: 0,
  due_date: null,
};

const ONE_BEFORE: FulfilmentState['seen'] = { ...NOTHING_SEEN, issue_id: 12, issue_code: 'DN-0012', issue_units: 3 };
const STATE: FulfilmentState = {
  lines: [
    {
      line_id: 7,
      product_id: 1,
      product_name: 'Pipe',
      over: 0,
      mode: 'product',
      ordered: 40,
      from_finished: 0,
      kits_reserved: 0,
      can_assemble: 0,
      can_receive: 20,
      held: 0,
      issued: 3,
      written_off: 0,
      parts: [],
      configuration: null,
      stock_position: null,
    },
  ],
  ordered: 40,
  issued: 3,
  held: 0,
  fully_issued: false,
  can_assemble: 0,
  can_receive: 20,
  can_issue: 20,
  closes_to_stock: false,
  can_complete: false,
  recipient: { name: 'Ivan', phone: '+380501112233', delivery_method: 'Nova Poshta', delivery_details: 'Branch 5' },
  seen: ONE_BEFORE,
};
/** The order after the batch went through and its answer was lost. */
const ISSUED: FulfilmentState = {
  ...STATE,
  lines: [{ ...STATE.lines[0], can_receive: 0, issued: 23 }],
  issued: 23,
  can_receive: 0,
  can_issue: 0,
  seen: { ...NOTHING_SEEN, issue_id: 41, issue_code: 'DN-0041', issue_units: 20 },
};
const NOTICE = 'Dispatch note DN-0041 for 20 pcs was made after this window was opened. To issue more, open the window again.';

const opened = vi.hoisted(() => ({ client: null as QueryClient | null }));
function Grab({ children }: { children?: ReactNode }) {
  const client = useQueryClient();
  useEffect(() => {
    opened.client = client;
  }, [client]);
  return <>{children}</>;
}
/** The order page: it reads the state itself, and opens the window over it. */
function Page() {
  const { data } = useFulfilment(5);
  const [open, setOpen] = useState(false);
  return (
    <Grab>
      {data && <button onClick={() => setOpen(true)}>Open it</button>}
      {open && <FulfilmentDialog order={REF} onClose={() => {}} />}
    </Grab>
  );
}

const submitButton = () => screen.getByRole('button', { name: 'Execute' });
const lost = () => new TypeError('Failed to fetch');

beforeEach(() => {
  vi.restoreAllMocks();
  opened.client = null;
  vi.spyOn(api, 'getDeliveryMethods').mockResolvedValue([]);
});

describe('FulfilmentDialog · pressed again after a lost answer', () => {
  it('names the documents it was opened over', async () => {
    vi.spyOn(api, 'getFulfilment').mockResolvedValue(STATE);
    const post = vi.spyOn(api, 'fulfilOrder').mockRejectedValue(lost());
    render(<FulfilmentDialog order={REF} onClose={() => {}} />);
    await screen.findByTestId('fulfil-line-7');
    fireEvent.click(submitButton());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1].seen).toEqual({ issue_id: 12, write_off_id: 0 });
    // Nothing came of it: the same press again is the same question.
    await waitFor(() => expect(submitButton()).toBeEnabled());
    fireEvent.click(submitButton());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[1][1].seen).toEqual({ issue_id: 12, write_off_id: 0 });
  });

  it('shows the note the lost press made, and sends nothing more', async () => {
    vi.spyOn(api, 'getFulfilment').mockResolvedValueOnce(STATE).mockResolvedValue(ISSUED);
    const post = vi.spyOn(api, 'fulfilOrder').mockRejectedValue(lost());
    render(
      <Grab>
        <FulfilmentDialog order={REF} onClose={() => {}} />
      </Grab>,
    );
    await screen.findByTestId('fulfil-line-7');
    const stale = vi.spyOn(opened.client as QueryClient, 'invalidateQueries');
    fireEvent.click(submitButton());
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
    expect(screen.getByRole('alert')).not.toHaveTextContent('Failed to fetch');
    expect(submitButton()).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
    // The pages behind the window learn what the lost answer would have told them.
    expect(stale).toHaveBeenCalledWith({ queryKey: ['projects'] });

    const show = screen.getByRole('button', { name: 'Show the dispatch note' });
    await waitFor(() => expect(show).toHaveFocus());
    fireEvent.click(show);
    expect(await screen.findByRole('dialog', { name: 'Dispatch note issued' })).toHaveTextContent('DN-0041 · 20 pcs');
  });

  it('says it once when the server is the one that found the newer note', async () => {
    vi.spyOn(api, 'getFulfilment').mockResolvedValueOnce(STATE).mockResolvedValue(ISSUED);
    const refused = new ApiError('Made for this order after this window was opened: DN-0041. Open it again to do more.', 409);
    refused.code = 'order_document_since';
    vi.spyOn(api, 'fulfilOrder').mockRejectedValue(refused);
    render(<FulfilmentDialog order={REF} onClose={() => {}} />);
    await screen.findByTestId('fulfil-line-7');
    fireEvent.click(submitButton());
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
    expect(screen.queryByText(/Made for this order after/)).not.toBeInTheDocument();
  });

  it('names a write-off the same way, and leaves the way out in focus', async () => {
    const act_ = { ...STATE, seen: { ...ONE_BEFORE, write_off_id: 7, write_off_code: 'WO-0007' } };
    vi.spyOn(api, 'getFulfilment').mockResolvedValueOnce(STATE).mockResolvedValue(act_);
    vi.spyOn(api, 'fulfilOrder').mockRejectedValue(lost());
    render(<FulfilmentDialog order={REF} onClose={() => {}} />);
    await screen.findByTestId('fulfil-line-7');
    fireEvent.click(submitButton());
    expect(
      await screen.findByText('Write-off WO-0007 was made after this window was opened. To do more, open the window again.'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Show the dispatch note' })).not.toBeInTheDocument();
    expect(submitButton()).toBeDisabled();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus());
  });

  it('notices a note somebody else made while the window is open', async () => {
    vi.spyOn(api, 'getFulfilment').mockResolvedValueOnce(STATE).mockResolvedValue(ISSUED);
    render(
      <Grab>
        <FulfilmentDialog order={REF} onClose={() => {}} />
      </Grab>,
    );
    const waybill = await screen.findByLabelText('Waybill no.');
    act(() => waybill.focus());
    act(() => void opened.client?.invalidateQueries({ queryKey: ['project-fulfilment', 5] }));
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
    expect(submitButton()).toBeDisabled();
  });
});

describe('FulfilmentDialog · opened over a page that read the state before', () => {
  /** The page read STATE; the window's own first reading is under the test's hand. */
  async function openOver() {
    let answer: (s: FulfilmentState) => void = () => {};
    const get = vi
      .spyOn(api, 'getFulfilment')
      .mockResolvedValueOnce(STATE)
      .mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    render(<Page />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open it' }));
    await screen.findByTestId('fulfil-line-7');
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    // The client tells its observers on a timer of its own: wait for that too.
    return (s: FulfilmentState) =>
      act(async () => {
        answer(s);
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
  }

  it('takes the first reading of its own for what it was opened over', async () => {
    const answer = await openOver();
    const post = vi.spyOn(api, 'fulfilOrder').mockRejectedValue(lost());
    await answer({ ...STATE, seen: ISSUED.seen });
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument();
    fireEvent.click(submitButton());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1].seen).toEqual({ issue_id: 41, write_off_id: 0 });
  });

  it('keeps the older one once a press has been sent with it', async () => {
    await openOver();
    vi.spyOn(api, 'fulfilOrder').mockRejectedValue(lost());
    vi.spyOn(api, 'getFulfilment').mockResolvedValue(ISSUED);
    fireEvent.click(submitButton());
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
    expect(submitButton()).toBeDisabled();
  });

  it('is not fooled by a first reading that says the same', async () => {
    const answer = await openOver();
    await answer({ ...STATE });
    vi.spyOn(api, 'getFulfilment').mockResolvedValue(ISSUED);
    act(() => void opened.client?.invalidateQueries({ queryKey: ['project-fulfilment', 5] }));
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
  });
});
