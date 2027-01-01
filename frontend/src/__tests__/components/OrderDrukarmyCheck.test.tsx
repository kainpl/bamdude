/**
 * The quality check of a PrintArmy order (spec drukarmy-quality, §1, §3, §5): the test print that goes to the
 * curator, how far it is, what they said of it and the earlier tries. Whose turn it is and what may be done is the
 * server's word.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';

import {
  api,
  ApiError,
  type DrukArmyCheck,
  type DrukArmyOrder,
  type DrukArmyPhoto,
  type DrukArmySample,
  type DrukArmySampleKit,
  type DrukArmySampleWindow,
} from '../../api/client';
import { OrderDrukarmy } from '../../components/drukarmy/OrderDrukarmy';
import { CHECK, ORDER, photo, SAMPLE, SHIPMENT, SHIPPING, text, video } from '../fixtures/drukarmy';
import { makeLine, makeOrder } from '../fixtures/orderDetail';
import { formatDateOnly } from '../../utils/date';
import { render } from '../utils';

const auth = vi.hoisted(() => ({ granted: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => auth.granted.has(right) }) };
});

let reads: ReturnType<typeof vi.spyOn>;
let opened: ReturnType<typeof vi.spyOn>;
let sent: ReturnType<typeof vi.spyOn>;
const WINDOW: DrukArmySampleWindow = { not_read: null, comment: '', minutes: null, passed: false, at_least: 2, printer: 'Bambu Lab P1S' };
const KIT: DrukArmySampleKit = { line_id: 10, others: [], rows: [], minutes: 95, busy: false };
/** What the order's block answers, one reading after another; the last one stays. */
function serve(...answers: DrukArmyOrder[]) {
  reads.mockImplementation(async () => (answers.length > 1 ? answers.shift()! : answers[0]));
}
/** What the window opens with. */
const opens = (over: Partial<DrukArmySampleWindow>) => opened.mockResolvedValue({ ...WINDOW, ...over });
/** An order whose take waits for its check. */
const checked = (check: Partial<DrukArmyCheck> = {}, over: Partial<DrukArmyOrder> = {}): DrukArmyOrder => ({
  ...ORDER,
  files: [],
  take: { ...ORDER.take, state: check.state === 'rejected' ? 'rejected' : check.state === 'accepted' ? 'accepted' : 'application' },
  check: { ...CHECK, ...check },
  ...over,
});
const going = (sample: Partial<DrukArmySample>, over: Partial<DrukArmyOrder> = {}) =>
  checked({ state: 'going', actions: [], sample: { ...SAMPLE, ...sample } }, over);
const show = (canEdit = true) =>
  render(
    <OrderDrukarmy
      order={makeOrder({ id: 12, code: 'OR-0031', lines: [makeLine({ id: 10, quantity: 20, product_name: 'Handle' })] })}
      canEdit={canEdit}
      onOrderAction={vi.fn()}
    />,
  );
const section = () => screen.findByRole('region', { name: 'Quality check' });
const press = async (name: string) => fireEvent.click(within(await section()).getByRole('button', { name }));
const names = (shown: HTMLElement) => within(shown).queryAllByRole('button').map((button) => button.getAttribute('aria-label') ?? button.textContent);
/** The window, once PrintArmy's take was read. */
const sample = async () => {
  const shown = await screen.findByRole('dialog', { name: 'Test print for the check' });
  await within(shown).findByLabelText('Comment for the curator');
  return shown;
};
const ticked = (shown: HTMLElement) =>
  within(shown).getAllByRole('checkbox').filter((box) => (box as HTMLInputElement).checked).map((box) => box.getAttribute('aria-label'));
const box = (shown: HTMLElement, name: string) => within(shown).getByRole('checkbox', { name });
const field = (shown: HTMLElement, label: string) => within(shown).getByLabelText(label) as HTMLInputElement;
const submit = (shown: HTMLElement) => within(shown).getByRole('button', { name: /^Send/ });

beforeEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  auth.granted = new Set(['orders:read', 'orders:update']);
  reads = vi.spyOn(api, 'drukarmyOrder');
  opened = vi.spyOn(api, 'drukarmySampleWindow').mockResolvedValue(WINDOW);
  vi.spyOn(api, 'drukarmySampleKit').mockResolvedValue(KIT);
  sent = vi.spyOn(api, 'drukarmySample').mockResolvedValue({ sample_id: 3 });
  serve(checked());
});

describe('the window of a test print', () => {
  it('asks for a test print and sends it', async () => {
    serve(checked({}, { photos: [photo(1), photo(2), video(3), video(4)] }));
    show();
    expect(await section()).toHaveTextContent('PrintArmy asks for a test print first: one kit, at least two photos.');
    await press('Send a test print…');
    const shown = await sample();
    expect(shown).toHaveTextContent('OR-0031 · Handle · 600, black');
    // Every photo of no parcel, and the video that was added last.
    expect(ticked(shown)).toEqual(['batch 1.jpg', 'batch 2.jpg', 'kit 4.mov']);
    expect(field(shown, 'Print time of one kit, min').value).toBe('95');
    expect(field(shown, 'Comment for the curator').value).toBe('Printer: Bambu Lab P1S');
    expect(shown).toHaveTextContent('The curator may show it to other makers on the product’s page.');
    fireEvent.click(submit(shown));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(sent.mock.calls).toEqual([[12, { photos: [1, 2, 4], minutes: 95, comment: 'Printer: Bambu Lab P1S' }]]);
  });

  it('sends what a person chose and wrote, one video at a time', async () => {
    serve(checked({}, { photos: [photo(1), photo(2), photo(5), video(3), video(4)] }));
    show();
    await press('Send a test print…');
    const shown = await sample();
    fireEvent.click(box(shown, 'batch 2.jpg'));
    fireEvent.click(box(shown, 'kit 3.mov'));
    expect(ticked(shown)).toEqual(['batch 1.jpg', 'batch 5.jpg', 'kit 3.mov']);
    fireEvent.click(box(shown, 'kit 3.mov'));
    expect(ticked(shown)).toEqual(['batch 1.jpg', 'batch 5.jpg']);
    fireEvent.change(field(shown, 'Print time of one kit, min'), { target: { value: '' } });
    fireEvent.change(field(shown, 'Comment for the curator'), { target: { value: ' PETG ' } });
    expect(shown).toHaveTextContent('6 / 2000');
    fireEvent.click(submit(shown));
    await waitFor(() => expect(sent.mock.calls).toEqual([[12, { photos: [1, 5], minutes: null, comment: 'PETG' }]]));
  });

  it('keeps what was written on the site', async () => {
    opens({ comment: 'Two walls more.', minutes: 120 });
    vi.mocked(api.drukarmySampleKit).mockResolvedValue({ ...KIT, minutes: null });
    show();
    await press('Send a test print…');
    const shown = await sample();
    expect(field(shown, 'Comment for the curator').value).toBe('Two walls more.');
    // The slice does not say how long a kit prints: what stands there is not lost.
    expect(field(shown, 'Print time of one kit, min').value).toBe('120');
    expect(shown).not.toHaveTextContent('will be replaced');
  });

  it('says that what is on the site was not read, and writes over nothing typed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    opens({ not_read: 'no_answer' });
    serve(checked({}, { photos: [photo(1), photo(2), video(3, { state: 'processing', percent: 1 })] }));
    show();
    await press('Send a test print…');
    const shown = await sample();
    expect(shown).toHaveTextContent('PrintArmy did not answer, so what is written on its site was not read and will be replaced.');
    fireEvent.change(field(shown, 'Comment for the curator'), { target: { value: 'mine' } });
    await act(() => vi.advanceTimersByTimeAsync(7000));
    expect(reads.mock.calls.length).toBeGreaterThan(2);
    expect(field(shown, 'Comment for the curator').value).toBe('mine');
    expect(opened).toHaveBeenCalledTimes(1);
  });

  it('says so after a restore, when nothing is asked by itself', async () => {
    opens({ not_read: 'held' });
    show();
    await press('Send a test print…');
    expect(await sample()).toHaveTextContent('The sync with PrintArmy is paused after a restore, so what is written on its site was not read and will be replaced.');
  });

  it('says so when the connection of who took it ended', async () => {
    opens({ not_read: 'disconnected' });
    show();
    await press('Send a test print…');
    const shown = await sample();
    expect(shown).toHaveTextContent('The PrintArmy connection of whoever took the request has ended, so what is written on its site was not read and will be replaced. The test print goes once they connect again.');
    expect(shown).not.toHaveTextContent('did not answer');
  });

  it('is not sent without two photos', async () => {
    serve(checked({}, { photos: [photo(1), video(3)] }));
    show();
    await press('Send a test print…');
    const shown = await sample();
    expect(shown).toHaveTextContent('At least 2 photos are needed: a video does not count.');
    expect(submit(shown)).toBeDisabled();
  });

  it('takes one file when the product is passed already, and asks for a good kit', async () => {
    opens({ at_least: 1, passed: true });
    serve(checked({ state: 'rejected' }, { photos: [photo(1)] }));
    show();
    await press('Send a new test print…');
    const shown = await sample();
    expect(shown).toHaveTextContent('This product is passed already, and one photo opens the request again. Take it of a good kit: another refusal would take the passed check away.');
    expect(submit(shown)).toBeEnabled();
    fireEvent.click(box(shown, 'batch 1.jpg'));
    expect(shown).toHaveTextContent('Choose a photo or a video.');
    expect(submit(shown)).toBeDisabled();
  });

  it('sends no more than ten photos at a time', async () => {
    serve(checked({}, { photos: Array.from({ length: 11 }, (_, index) => photo(index + 1)) }));
    show();
    await press('Send a test print…');
    const shown = await sample();
    expect(ticked(shown)).toHaveLength(10);
    expect(box(shown, 'batch 11.jpg')).toBeDisabled();
    expect(shown).toHaveTextContent('Up to 10 photos go at a time.');
    fireEvent.click(box(shown, 'batch 1.jpg'));
    fireEvent.click(box(shown, 'batch 11.jpg'));
    expect(ticked(shown)).not.toContain('batch 1.jpg');
    expect(box(shown, 'batch 11.jpg')).toBeChecked();
  });

  it('takes along what was added meanwhile, from a telephone too', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve(
      checked({}, { photos: [photo(1), video(3, { state: 'processing', percent: 1 })] }),
      checked({}, { photos: [photo(1), video(3, { state: 'processing', percent: 1 })] }),
      checked({}, { photos: [photo(1), photo(6), video(3), video(7)] }),
    );
    show();
    await press('Send a test print…');
    const shown = await sample();
    expect(ticked(shown)).toEqual(['batch 1.jpg', 'kit 3.mov']);
    await act(() => vi.advanceTimersByTimeAsync(7000));
    expect(ticked(shown)).toEqual(['batch 1.jpg', 'batch 6.jpg', 'kit 7.mov']);
  });

  it('warns of a video sent after the photos', async () => {
    const WARNING = 'If the curator accepts the test print while the video is still on its way, the video sends it back for a check.';
    opens({ at_least: 1 });
    serve(checked({ state: 'curator', photos_there: 2, actions: ['more'] }, { photos: [video(3)] }));
    show();
    await press('Send more…');
    const shown = await sample();
    expect(shown).toHaveTextContent(WARNING);
    fireEvent.click(box(shown, 'kit 3.mov'));
    expect(shown).not.toHaveTextContent(WARNING);
  });

  it('shows what to look at, when the curator has shown it', async () => {
    serve(checked({ has_video: true }));
    show();
    await press('Send a test print…');
    expect(within(await sample()).getByRole('link', { name: 'The curator’s video of the check' })).toHaveAttribute('href', ORDER.take_url);
  });

  it('says in whose name it goes', async () => {
    serve(checked({}, { mine: false, take_url: null }));
    show();
    await press('Send a test print…');
    expect(await sample()).toHaveTextContent('It goes in the name of ira.');
  });

  it('opens with nothing to send when nobody waits for it any more', async () => {
    opened.mockRejectedValue(new ApiError('PrintArmy does not wait for a test print of this order.', 409, 'drukarmy_sample_not_needed'));
    show();
    await press('Send a test print…');
    const shown = await screen.findByRole('dialog');
    expect(await within(shown).findByRole('alert')).toHaveTextContent('PrintArmy does not wait for a test print of this order.');
    expect(submit(shown)).toBeDisabled();
    expect(within(shown).queryByLabelText('Comment for the curator')).toBeNull();
  });

  it('says why it was not taken, and keeps what was typed', async () => {
    sent.mockRejectedValueOnce(new ApiError('A test print of this order is already on its way to PrintArmy.', 409));
    serve(checked({}, { photos: [photo(1), photo(2)] }));
    show();
    await press('Send a test print…');
    const shown = await sample();
    fireEvent.change(field(shown, 'Comment for the curator'), { target: { value: 'mine' } });
    fireEvent.click(submit(shown));
    expect(await within(shown).findByRole('alert')).toHaveTextContent('already on its way');
    expect(field(shown, 'Comment for the curator').value).toBe('mine');
  });
});

describe('a test print on its way', () => {
  it.each<[string, Partial<DrukArmySample>, string]>([
    ['the time and the comment', { going: 'fields', number: null, of: null }, 'Sending: the time and the comment'],
    ['the video', { going: 'video', number: null, of: null }, 'Sending: the video'],
    ['a photo', { number: 1, of: 3 }, 'Sending: photo 1 of 3'],
    ['a file nobody answered about', { going: 'answer', number: null, of: null }, 'Checking whether the last file arrived'],
    ['a video still processed', { going: null, number: null, of: null, waits_for_video: true }, 'The test print goes as soon as its video is ready.'],
    ['a better time', { going: null, reason: 'PrintArmy did not answer.' }, 'PrintArmy did not answer. The test print goes by itself a little later.'],
    ['nothing we look after', { going: null, files: [photo(1, { sample_id: 3 })] }, 'The test print has not been sent yet.'],
    ['a person', { going: null, state: 'refused', reason: 'PrintArmy did not accept the comment.' }, 'The test print was not sent. PrintArmy did not accept the comment.'],
  ])('shows how far it is: %s', async (_what, over, words) => {
    serve(going(over));
    show();
    expect(await section()).toHaveTextContent(words);
  });

  it('says how much of its video is processed', async () => {
    const files = [photo(1, { sample_id: 3 }), video(2, { state: 'processing', percent: 40 }, { sample_id: 3, removable: false })];
    serve(going({ going: null, waits_for_video: true, files }));
    show();
    expect(await section()).toHaveTextContent('Processing the video: 40%');
  });

  it('does not promise to go by itself while the sync is paused', async () => {
    serve(going({ going: null, reason: 'PrintArmy did not answer.', actions: ['retry', 'change', 'drop'] }, { sync_held: true }));
    show();
    const shown = await section();
    expect(shown).toHaveTextContent('The test print has not been sent yet. PrintArmy did not answer.');
    expect(shown).not.toHaveTextContent('by itself');
  });

  it('reads on until it is there', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve(
      going({ number: 1 }),
      going({ going: null, number: null, of: null }), // the last one is there, and nobody has said so yet
      checked({ state: 'curator', photos_there: 3, actions: ['more'], sample: { ...SAMPLE, state: 'there', going: null, actions: [] } }),
    );
    show();
    expect(await section()).toHaveTextContent('Sending: photo 1 of 3');
    await act(() => vi.advanceTimersByTimeAsync(3000));
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(await section()).toHaveTextContent('The curator has the test print: 3 photos');
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(reads).toHaveBeenCalledTimes(3);
  });

  it('has three buttons once PrintArmy refused it', async () => {
    const retry = vi.spyOn(api, 'drukarmySampleRetry').mockResolvedValue(undefined);
    const drop = vi.spyOn(api, 'drukarmySampleDrop').mockRejectedValue(new ApiError('This test print has changed since. Look at it again.', 409));
    serve(going({ going: null, state: 'refused', reason: 'No.', actions: ['retry', 'change', 'drop'] }));
    show();
    expect(names(await section())).toEqual(['Retry', 'Change…', 'Do not send']);
    await press('Retry');
    await waitFor(() => expect(retry.mock.calls).toEqual([[3]]));
    await waitFor(() => expect(reads.mock.calls.length).toBeGreaterThan(1));
    await press('Do not send');
    expect(await within(await section()).findByRole('alert')).toHaveTextContent('This test print has changed since.');
    expect(drop.mock.calls).toEqual([[3]]);
  });

  it('is sent with what is said now, and keeps what is there', async () => {
    const change = vi.spyOn(api, 'drukarmySampleChange').mockResolvedValue(undefined);
    const files = [photo(1, { sample_id: 3, arrived: true, removable: false }), photo(2, { sample_id: 3, removable: false }), video(3, { state: 'failed', failure: 'Damaged.' }, { sample_id: 3 })];
    opens({ comment: 'what stands there', minutes: 7 });
    serve(going({ going: null, state: 'refused', reason: 'Damaged.', files, actions: ['retry', 'change', 'drop'] }, { photos: [photo(5), video(6)] }));
    show();
    await press('Change…');
    const shown = await sample();
    // Its own words, not the site's: those are of this very test print or older.
    expect(field(shown, 'Comment for the curator').value).toBe(SAMPLE.comment);
    expect(field(shown, 'Print time of one kit, min').value).toBe('95');
    // What is there cannot be taken back, what is of no test print is the person's to add, and a failed video goes nowhere.
    expect(box(shown, 'batch 1.jpg')).toBeDisabled();
    expect(box(shown, 'kit 3.mov')).toBeDisabled();
    expect(shown).toHaveTextContent('Damaged.');
    expect(ticked(shown)).toEqual(['batch 1.jpg', 'batch 2.jpg']);
    fireEvent.click(box(shown, 'batch 5.jpg'));
    fireEvent.click(box(shown, 'kit 6.mov'));
    fireEvent.change(field(shown, 'Print time of one kit, min'), { target: { value: '110' } });
    fireEvent.click(submit(shown));
    await waitFor(() => expect(change.mock.calls).toEqual([[3, { photos: [2, 5, 6], minutes: 110, comment: SAMPLE.comment }]]));
    expect(sent).not.toHaveBeenCalled();
  });

  it('counts what is there already when it is changed', async () => {
    const files = [photo(1, { sample_id: 3, arrived: true }), photo(2, { sample_id: 3 })];
    serve(going({ files }));
    show();
    await press('Change…');
    const shown = await sample();
    expect(submit(shown)).toBeEnabled();
    fireEvent.click(box(shown, 'batch 2.jpg'));
    expect(shown).toHaveTextContent('At least 2 photos are needed');
  });
});

describe('the answer of the curator', () => {
  const reasons = [
    { text: text('Волосіння', 'Stringing'), article: text('https://app.drukarmy.org.ua/school/uk', 'https://app.drukarmy.org.ua/school/en') },
    { text: text('Погано прибрані підтримки'), article: text(null) },
  ];
  const answered: Partial<DrukArmySample> = { state: 'there', going: null, number: null, of: null, actions: [], answered_at: '2026-12-27T18:00:00' };

  it('shows what the curator said', async () => {
    const files = [photo(1, { sample_id: 3, arrived: true }), photo(2, { sample_id: 3, arrived: true })];
    serve(checked({ state: 'rejected', photos_there: 2, reasons, words: 'dry the filament', sample: { ...SAMPLE, ...answered, verdict: 'rejected', reasons, words: 'dry the filament', files } }));
    show();
    const shown = await section();
    expect(shown).toHaveTextContent(`Returned ${formatDateOnly('2026-12-27T18:00:00')}`);
    const [first, second] = within(within(shown).getByRole('list', { name: 'Why it was returned' })).getAllByRole('listitem');
    expect(first).toHaveTextContent('Stringing');
    expect(within(first).getByRole('link', { name: 'How to fix it' })).toHaveAttribute('href', 'https://app.drukarmy.org.ua/school/en');
    // Without a translation the reason is still worth reading, and there is no article to open.
    expect(second).toHaveTextContent('Погано прибрані підтримки');
    expect(within(second).queryByRole('link')).toBeNull();
    expect(shown).toHaveTextContent('The curator: “dry the filament”');
    expect(shown).toHaveTextContent('The returned kit still counts as good: record the defects in its print.');
    expect(within(shown).getAllByRole('button', { name: /^Open batch/ })).toHaveLength(2);
    expect(within(shown).getByRole('button', { name: 'Send a new test print…' })).toBeInTheDocument();
    expect(await screen.findByTestId('order-drukarmy')).toHaveTextContent('Returned for improvement · 20 taken');
  });

  it('shows one handed in on the site', async () => {
    serve(checked({ state: 'curator', photos_there: 3, videos_there: 1, actions: ['more'] }));
    show();
    expect(await section()).toHaveTextContent('The curator has the test print: 3 photos, 1 video');
    expect(await screen.findByTestId('order-drukarmy')).toHaveTextContent('Test print with the curator · 20 taken');
  });

  it('shows the accepted one with its date, its words and its files', async () => {
    const files = [photo(1, { sample_id: 3, arrived: true })];
    serve(checked({ state: 'accepted', actions: [], sample: { ...SAMPLE, ...answered, verdict: 'accepted', words: 'well done', files } }));
    show();
    const shown = await section();
    expect(shown).toHaveTextContent(`Test print accepted ${formatDateOnly('2026-12-27T18:00:00')}`);
    expect(shown).toHaveTextContent('The curator: “well done”');
    expect(within(shown).queryByRole('button', { name: /^Open batch/ })).toBeNull();
    fireEvent.click(within(shown).getByRole('button', { name: /Test print accepted/ }));
    expect(within(shown).getByRole('button', { name: 'Open batch 1.jpg' })).toBeInTheDocument();
    expect(shown).toHaveTextContent('Kit time: 95 min');
    expect(shown).toHaveTextContent(SAMPLE.comment);
  });

  it('keeps the earlier tries', async () => {
    const drop = vi.spyOn(api, 'drukarmySampleDrop').mockResolvedValue(undefined);
    const returned: DrukArmySample = {
      ...SAMPLE, ...answered, id: 1, verdict: 'rejected', reasons, words: 'dry it', minutes: 80, comment: 'the first one',
      state: 'ended', files: [photo(1, { sample_id: 1, arrived: true }), photo(2, { sample_id: 1 })],
    };
    const stopped: DrukArmySample = { ...SAMPLE, ...answered, id: 2, answered_at: null, state: 'ended', actions: ['drop'], files: [photo(4, { sample_id: 2 })] };
    serve(checked({ earlier: [returned, stopped] }));
    show();
    const shown = await section();
    expect(shown).not.toHaveTextContent('the first one');
    await press('Earlier tries: 2');
    const [first, second] = within(within(shown).getByRole('list', { name: 'Earlier tries' })).getAllByTestId('sample');
    for (const words of ['Returned', 'Stringing', 'dry it', 'Kit time: 80 min', 'the first one']) expect(first).toHaveTextContent(words);
    // What did not go says so: it is in no parcel and in no other test print.
    expect(within(first).getAllByText('not sent')).toHaveLength(1);
    expect(second).toHaveTextContent('Stopped before it was sent');
    fireEvent.click(within(second).getByRole('button', { name: 'Do not send' }));
    await waitFor(() => expect(drop.mock.calls).toEqual([[2]]));
  });

  it('sends more to the same test print', async () => {
    opens({ at_least: 1, comment: 'from the site', minutes: 120 });
    serve(checked({ state: 'curator', photos_there: 2, actions: ['more'], sample: { ...SAMPLE, ...answered, answered_at: null } }, { photos: [photo(8)] }));
    show();
    await press('Send more…');
    const shown = await sample();
    // It is the kit the curator looks at already: its time is what was said of it, not the slice's.
    expect(field(shown, 'Print time of one kit, min').value).toBe('120');
    fireEvent.click(submit(shown));
    await waitFor(() => expect(sent.mock.calls).toEqual([[12, { photos: [8], minutes: 120, comment: 'from the site' }]]));
  });

  it('offers nothing to who may not change orders', async () => {
    serve(checked({ actions: [] }, { photos: [photo(1)] }));
    show(false);
    expect(names(await section())).toEqual([]);
    const shown = await screen.findByRole('group', { name: 'Photos and a video of the test print' });
    expect(names(shown)).toEqual(['Open batch 1.jpg']);
  });

  it('shows nothing of it without a check', async () => {
    serve({ ...ORDER, photos: [photo(1)] });
    show();
    const shown = await screen.findByRole('group', { name: 'Photos for the next parcel' });
    expect(within(shown).queryByText('Add a video')).toBeNull();
    expect(screen.queryByRole('region', { name: 'Quality check' })).toBeNull();
    expect(opened).not.toHaveBeenCalled();
    expect(api.drukarmySampleKit).not.toHaveBeenCalled();
  });
});

describe('a video of the kit', () => {
  const files = (name = 'Photos and a video of the test print') => screen.findByRole('group', { name });
  const choose = (shown: HTMLElement, size = 1000) => {
    const file = new File(['x'], 'kit.mov', { type: 'video/quicktime' });
    Object.defineProperty(file, 'size', { value: size });
    fireEvent.change(within(shown).getByLabelText('Add a video', { selector: 'input' }), { target: { files: [file] } });
    return file;
  };
  /** The upload as it is asked for, answered by the test. */
  function uploads() {
    const calls: { file: File; on: Parameters<typeof api.drukarmyAddVideo>[2]; answer: (photo: DrukArmyPhoto) => void; fail: (error: Error) => void }[] = [];
    vi.spyOn(api, 'drukarmyAddVideo').mockImplementation(
      (_order, file, on) => new Promise<DrukArmyPhoto>((answer, fail) => {
        calls.push({ file, on, answer, fail });
        on.signal.addEventListener('abort', () => fail(new DOMException('stopped', 'AbortError')));
      }),
    );
    return calls;
  }

  it('plays, and is never offered to a parcel', async () => {
    serve({ ...checked({ state: 'accepted', actions: [] }), shipping: SHIPPING, photos: [photo(1), video(2)], shipments: [{ ...SHIPMENT, report_id: null, state: 'none', actions: ['report'] }] });
    show();
    const shown = await files('Photos for the next parcel');
    expect(within(shown).getByText('0:42')).toBeInTheDocument();
    expect(within(shown).queryByLabelText('Add a video')).toBeNull();
    fireEvent.click(within(shown).getByRole('button', { name: 'Open kit 2.mov' }));
    const player = (await screen.findByRole('dialog', { name: 'kit 2.mov' })).querySelector('video')!;
    expect(player.getAttribute('src')).toContain('/drukarmy/photos/2');
    expect(player).toHaveAttribute('controls');
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send a report…' }));
    const report = await screen.findByRole('dialog', { name: 'Send a report to PrintArmy' });
    expect(within(report).getAllByRole('checkbox').map((one) => one.getAttribute('aria-label'))).toEqual(['batch 1.jpg']);
  });

  it('says how far its processing is, and why it was not made', async () => {
    serve(checked({}, { photos: [video(1, { state: 'processing', percent: null }), video(2, { state: 'processing', percent: 40 }), video(3, { state: 'failed', failure: 'This video could not be read to its end.' })] }));
    show();
    const shown = await files();
    expect(shown).toHaveTextContent('The video waits for its turn to be processed.');
    expect(shown).toHaveTextContent('Processing the video: 40%');
    expect(shown).toHaveTextContent('kit 3.mov: This video could not be read to its end.');
    // There is nothing to play yet.
    expect(names(shown)).not.toContain('Open kit 2.mov');
    expect(names(shown)).toEqual(expect.arrayContaining(['Delete kit 1.mov', 'Delete kit 2.mov', 'Delete kit 3.mov']));
  });

  it('says no more of a refused one once the test print has gone without it', async () => {
    serve(checked({}, { photos: [photo(1), photo(2)] }));
    show();
    await press('Send a test print…');
    const shown = await sample();
    choose(shown, 500 * 1024 * 1024 + 1);
    expect(await within(shown).findByRole('alert')).toHaveTextContent('kit.mov: A video may be at most 500 MB.');
    fireEvent.click(submit(shown));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.queryByText(/^kit\.mov: /)).toBeNull();
  });

  it('refuses a large video before it goes', async () => {
    const calls = uploads();
    show();
    const shown = await files();
    choose(shown, 500 * 1024 * 1024 + 1);
    expect(await within(shown).findByRole('alert')).toHaveTextContent('kit.mov: A video may be at most 500 MB.');
    expect(calls).toHaveLength(0);
    choose(shown, 500 * 1024 * 1024);
    await waitFor(() => expect(calls).toHaveLength(1));
  });

  it('shows the percent and can be stopped', async () => {
    const calls = uploads();
    show();
    const shown = await files();
    const file = choose(shown);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].file).toBe(file);
    act(() => calls[0].on.onProgress(37));
    expect(within(shown).getByRole('status')).toHaveTextContent('Uploading the video: 37%');
    fireEvent.click(within(shown).getByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(within(shown).queryByRole('status')).toBeNull());
    expect(calls[0].on.signal.aborted).toBe(true);
    // A person stopped it: that is no failure.
    expect(within(shown).queryByRole('alert')).toBeNull();
  });

  it('can be sent again when it did not get through', async () => {
    const calls = uploads();
    show();
    const shown = await files();
    const file = choose(shown);
    await waitFor(() => expect(calls).toHaveLength(1));
    act(() => calls[0].fail(new TypeError('Failed to fetch')));
    expect(await within(shown).findByRole('alert')).toHaveTextContent('kit.mov: the connection broke before the video got here.');
    fireEvent.click(within(shown).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].file).toBe(file);
    act(() => calls[1].fail(new ApiError('A video may be at most 3 minutes long', 422)));
    expect(await within(shown).findByRole('alert')).toHaveTextContent('A video may be at most 3 minutes long');
  });

  it('goes on in the window it was not started in, which waits for it', async () => {
    const calls = uploads();
    serve(checked({}, { photos: [photo(1), photo(2)] }));
    show();
    choose(await files());
    await waitFor(() => expect(calls).toHaveLength(1));
    act(() => calls[0].on.onProgress(50));
    await press('Send a test print…');
    const shown = await sample();
    expect(shown).toHaveTextContent('Uploading the video: 50%');
    expect(submit(shown)).toBeDisabled();
    serve(checked({}, { photos: [photo(1), photo(2), video(9, { state: 'processing', percent: null })] }));
    await act(async () => calls[0].answer(video(9, { state: 'processing', percent: null })));
    await waitFor(() => expect(ticked(shown)).toEqual(['batch 1.jpg', 'batch 2.jpg', 'kit 9.mov']));
    expect(shown).toHaveTextContent('The test print goes as soon as its video is ready.');
    fireEvent.click(submit(shown));
    await waitFor(() => expect(sent.mock.calls[0][1]).toMatchObject({ photos: [1, 2, 9] }));
  });

  it('cannot be added where the server makes none, or three wait already', async () => {
    serve(checked({ videos: 'unavailable' }));
    const { unmount } = show();
    expect(await files()).toHaveTextContent('Videos need ffmpeg on the BamDude server. Photos can be added without it.');
    expect(screen.queryByRole('button', { name: 'Add a video' })).toBeNull();
    unmount();
    serve(checked({ videos: 'full' }, { photos: [video(1), video(2), video(3)] }));
    show();
    expect(await files()).toHaveTextContent('Three videos are waiting already. Delete one to add another.');
    expect(screen.queryByRole('button', { name: 'Add a video' })).toBeNull();
  });

  it('asks before it deletes one', async () => {
    const remove = vi.spyOn(api, 'drukarmyDeletePhoto').mockResolvedValue(undefined);
    serve(checked({}, { photos: [video(1)] }));
    show();
    fireEvent.click(within(await files()).getByRole('button', { name: 'Delete kit 1.mov' }));
    const asks = await screen.findByRole('dialog', { name: 'Delete the video?' });
    fireEvent.click(within(asks).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(remove.mock.calls).toEqual([[1]]));
  });
});
