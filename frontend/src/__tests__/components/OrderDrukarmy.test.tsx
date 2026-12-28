/** The DrukArmy block of an order: the request, how far its files are, and what a person should know. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import type { DrukArmyNote, DrukArmyOrder } from '../../api/client';
import { OrderDrukarmy } from '../../components/drukarmy/OrderDrukarmy';
import { ORDER } from '../fixtures/drukarmy';
import { server } from '../mocks/server';
import { render } from '../utils';

const auth = vi.hoisted(() => ({ granted: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => auth.granted.has(right) }) };
});

let asked = 0;
let loads = 0;
/** What the order answers, one read after another; the last one stays. */
function serve(...answers: (DrukArmyOrder | null)[]) {
  server.use(
    http.get('/api/v1/drukarmy/orders/12', () => {
      asked += 1;
      return HttpResponse.json(answers.length > 1 ? answers.shift() : answers[0]);
    }),
  );
}
const files = (...states: Partial<DrukArmyOrder['files'][number]>[]) => ({
  ...ORDER,
  files: states.map((file, index) => ({ ...ORDER.files[0], name: `part ${index}.stl`, library_file_id: null, ...file })),
});
const block = () => screen.findByTestId('order-drukarmy');

beforeEach(() => {
  asked = 0;
  loads = 0;
  auth.granted = new Set(['orders:read', 'drukarmy:auth', 'library:upload', 'library:read_all']);
});
afterEach(() => vi.useRealTimers());

describe('OrderDrukarmy', () => {
  it('names the request, its variant and its files', async () => {
    serve({
      ...ORDER,
      files: [{ ...ORDER.files[0], params: { layer_height: 0.2, materials: ['PETG'], unread: {}, source: null } as never }, ORDER.files[1]],
    });
    render(<OrderDrukarmy orderId={12} />);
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
    render(<OrderDrukarmy orderId={12} />);
    expect(await block()).toHaveTextContent('Taken by ira');
  });

  it('says nothing of the files of somebody whose account is deleted', async () => {
    serve({ ...files({ state: 'unknown' }, { state: 'unknown' }), mine: false, taken_by: null });
    render(<OrderDrukarmy orderId={12} />);
    const shown = await block();
    expect(shown).toHaveTextContent('The person who took this request was deleted from BamDude, so it is not known where its files are in the library.');
    expect(shown).toHaveTextContent('part 1.stl');
    expect(shown).not.toHaveTextContent(/loaded|drukarmyOrder/);
  });

  it('is not there for an order from elsewhere', async () => {
    serve(null);
    render(<OrderDrukarmy orderId={12} />);
    await waitFor(() => expect(asked).toBe(1));
    expect(screen.queryByTestId('order-drukarmy')).toBeNull();
  });

  it('asks for the files again until none is waiting or loading', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve(files({ state: 'loading' }, { state: 'waiting' }), files({ state: 'ready' }, { state: 'loading' }), files({ state: 'ready' }, { state: 'withheld' }));
    render(<OrderDrukarmy orderId={12} />);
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
    serve({ ...files(...Object.keys(codes).map((error) => ({ state: 'failed' as const, error }))), can_retry: true });
    server.use(
      http.post('/api/v1/drukarmy/orders/12/files', () => {
        loads += 1;
        return HttpResponse.json(files({ state: 'ready' }));
      }),
    );
    render(<OrderDrukarmy orderId={12} />);
    const rows = within(await block()).getAllByRole('listitem');
    Object.values(codes).forEach((words, index) => expect(rows[index]).toHaveTextContent(`not loaded: ${words}`));
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(async () => expect(await block()).toHaveTextContent('Files: 1 of 1 loaded'));
    expect(loads).toBe(1);
  });

  it('says why they were not loaded again, and hides the button from who may not', async () => {
    serve({ ...files({ state: 'failed', error: 'unreachable' }), can_retry: true });
    server.use(
      http.post('/api/v1/drukarmy/orders/12/files', () =>
        HttpResponse.json({ detail: { error: 'drukarmy_another_account', message: 'Another account.' } }, { status: 409 }),
      ),
    );
    const { unmount } = render(<OrderDrukarmy orderId={12} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Another account.');
    unmount();
    auth.granted.delete('library:upload');
    render(<OrderDrukarmy orderId={12} />);
    await block();
    expect(screen.queryByRole('button')).toBeNull();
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
    render(<OrderDrukarmy orderId={12} />);
    const notes = within(await block()).getByRole('list', { name: 'Please note' });
    expect(within(notes).getByRole('listitem').textContent).toBe(words);
  });
});
