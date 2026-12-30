/**
 * Cancelling an order asks what to do with what it printed (spec drukarmy-shipping, §6): the parts
 * by name and count, ticked at first. The choice is offered only where there is something printed,
 * and never stands in the way of the cancel itself.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../../../utils';
import { api, ApiError } from '../../../../api/client';
import type { CancelPreview } from '../../../../api/client';
import { CancelOrderDialog } from '../../../../components/projects/orderActions/CancelOrderDialog';
import type { OrderRef } from '../../../../components/projects/orderActions/orderRef';
import { makeOrder } from '../../../fixtures/orderDetail';

const ORDER = { id: 1, code: 'OR-0001', name: 'Ten flasks', status: 'active', bankable_surplus: 0 } as OrderRef;
const PRINTED: CancelPreview = {
  parts: [
    { name: 'body', count: 8 },
    { name: 'lid', count: 6 },
  ],
  uncounted_prints: 0,
  can_move: true,
};

const onClose = vi.fn();
const update = () => vi.spyOn(api, 'updateOrder').mockResolvedValue(makeOrder({ id: 1, status: 'cancelled' }));
const shows = (answer: Partial<CancelPreview> = {}) =>
  vi.spyOn(api, 'getOrderCancelPreview').mockResolvedValue({ ...PRINTED, ...answer });
const open = (order: Partial<OrderRef> = {}) =>
  render(<CancelOrderDialog order={{ ...ORDER, ...order }} onClose={onClose} />);
const give = () => screen.findByRole('checkbox', { name: 'Give what is printed to the stock' });
const primary = () => screen.getByRole('button', { name: /^Cancel order/ });
/** The preview has answered, one way or the other. */
const ready = () => waitFor(() => expect(primary()).toBeEnabled());

describe('CancelOrderDialog', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    onClose.mockReset();
  });

  it('names the order, what a cancel does and what is printed', async () => {
    shows();
    open();
    expect(await screen.findByText('body ×8 · lid ×6')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: 'Cancel order?' })).toHaveTextContent('OR-0001 · Ten flasks');
    expect(screen.getByText(/The history stays/)).toBeInTheDocument();
    expect(await give()).toBeChecked();
    expect(await give()).toHaveAccessibleDescription(/body ×8 · lid ×6/);
  });

  it('gives what is printed unless told otherwise', async () => {
    const sent = update();
    shows();
    open();
    await ready();
    fireEvent.click(primary());
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(sent.mock.calls).toEqual([[1, { status: 'cancelled', prints_to_stock: true }]]);
  });

  it('leaves it with the order when the tick is taken off', async () => {
    const sent = update();
    shows();
    open();
    fireEvent.click(await give());
    fireEvent.click(primary());
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(sent.mock.calls).toEqual([[1, { status: 'cancelled', prints_to_stock: false }]]);
  });

  it('says which prints the cancel leaves behind', async () => {
    shows({ uncounted_prints: 2 });
    open();
    expect(await screen.findByText(/^Prints with parts no line of the order counts: 2\. These parts stay with the order\./)).toBeInTheDocument();
    expect(await give()).toBeChecked();
  });

  it('says it where there is nothing else to give', async () => {
    shows({ parts: [], uncounted_prints: 1 });
    open();
    expect(await screen.findByText(/^Prints with parts no line of the order counts: 1\./)).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('asks nothing when nothing is printed', async () => {
    const sent = update();
    shows({ parts: [] });
    open();
    await ready();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText(/no line of the order counts/)).toBeNull();
    fireEvent.click(primary());
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(sent.mock.calls).toEqual([[1, { status: 'cancelled', prints_to_stock: false }]]);
  });

  it('waits for the answer before the order may be cancelled', async () => {
    let answer!: (preview: CancelPreview) => void;
    vi.spyOn(api, 'getOrderCancelPreview').mockReturnValue(new Promise((resolve) => (answer = resolve)));
    open();
    expect(await screen.findByRole('status')).toHaveTextContent('Loading');
    expect(primary()).toBeDisabled();
    await act(async () => answer(PRINTED));
    await ready();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('says who may not give it, and cancels without', async () => {
    const sent = update();
    shows({ can_move: false });
    open();
    const box = await give();
    expect(box).toBeDisabled();
    expect(box).not.toBeChecked();
    expect(box).toHaveAccessibleDescription(/You may not move stock/);
    fireEvent.click(primary());
    await waitFor(() => expect(sent.mock.calls).toEqual([[1, { status: 'cancelled', prints_to_stock: false }]]));
  });

  it('says the reading failed, tries again on the press, and cancels all the same', async () => {
    const sent = update();
    const read = vi.spyOn(api, 'getOrderCancelPreview').mockRejectedValue(new ApiError('Broken', 500));
    open();
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not read what is printed');
    expect(screen.queryByRole('checkbox')).toBeNull();
    await ready();
    read.mockResolvedValue(PRINTED);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await give()).toBeChecked();
    expect(screen.queryByRole('alert')).toBeNull();
    read.mockRejectedValue(new ApiError('Broken', 500));
    expect(sent).not.toHaveBeenCalled();
  });

  it('cancels without giving when what is printed is not known', async () => {
    const sent = update();
    vi.spyOn(api, 'getOrderCancelPreview').mockRejectedValue(new ApiError('Broken', 500));
    open();
    await screen.findByRole('alert');
    fireEvent.click(primary());
    await waitFor(() => expect(sent.mock.calls).toEqual([[1, { status: 'cancelled', prints_to_stock: false }]]));
  });

  it('names ten parts and counts the rest', async () => {
    shows({ parts: Array.from({ length: 13 }, (_, i) => ({ name: `part ${i + 1}`, count: i + 1 })) });
    open();
    const listed = await screen.findByText(/^part 1 ×1 · /);
    expect(listed).toHaveTextContent('part 10 ×10 · and 3 more');
    expect(listed).not.toHaveTextContent('part 11');
  });

  it('names all of eleven: «one more» would say no less', async () => {
    shows({ parts: Array.from({ length: 11 }, (_, i) => ({ name: `part ${i + 1}`, count: 1 })) });
    open();
    expect(await screen.findByText(/^part 1 ×1 · /)).toHaveTextContent(/part 11 ×1$/);
  });

  it('sends one request for two quick presses', async () => {
    const sent = vi.spyOn(api, 'updateOrder').mockReturnValue(new Promise(() => {}));
    shows();
    open();
    await ready();
    const button = primary();
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    expect(sent).toHaveBeenCalledTimes(1);
    expect(await give()).toBeDisabled();
  });

  it('keeps a refusal in the window, reads what is printed again and may be pressed again', async () => {
    const sent = vi.spyOn(api, 'updateOrder').mockRejectedValue(new ApiError('Changed meanwhile', 409));
    const read = shows();
    open();
    await ready();
    fireEvent.click(primary());
    expect(await screen.findByRole('alert')).toHaveTextContent('Changed meanwhile');
    expect(onClose).not.toHaveBeenCalled();
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(primary()).toHaveFocus());
    fireEvent.click(primary());
    await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
  });

  it('keeps the person’s choice when what is printed is read again', async () => {
    const sent = vi.spyOn(api, 'updateOrder').mockRejectedValue(new ApiError('Changed meanwhile', 409));
    const read = shows();
    open();
    fireEvent.click(await give());
    fireEvent.click(primary());
    await screen.findByRole('alert');
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    expect(await give()).not.toBeChecked();
    fireEvent.click(primary());
    await waitFor(() => expect(sent).toHaveBeenLastCalledWith(1, { status: 'cancelled', prints_to_stock: false }));
  });

  it('reminds of the PrintArmy request the order was made for', async () => {
    shows();
    open({ drukarmy_request_id: 57474 });
    expect(await screen.findByText(/If the PrintArmy request is still yours/)).toBeInTheDocument();
  });
});
