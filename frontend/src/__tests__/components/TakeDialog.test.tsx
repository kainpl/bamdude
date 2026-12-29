/**
 * Taking a DrukArmy request. What is taken there is a promise to people, so it is sent once, and a
 * take that did not become an order, or whose answer was lost, says so in words.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { TakeDialog } from '../../components/drukarmy/TakeDialog';
import en from '../../i18n/locales/en';
import uk from '../../i18n/locales/uk';
import { REQUEST, TAKE } from '../fixtures/drukarmy';
import { server } from '../mocks/server';
import { render } from '../utils';

let sent: { to: string; body: Record<string, unknown> }[] = [];
type Own = { take_id: number; reserved: number; shipped: number; project_id: number | null };
type Answer = { state: string; take_id?: number; project_id?: number; reason?: string; own?: Own[] } | [number, string, string] | Response;

const spool = (material: string, remaining_g: number) => ({
  material, remaining_g, rgba: '000000FF', subtype: null, brand: null, color_name: null, extra_colors: null, effect_type: null, count: 1,
});
const reply = (answer: Answer) =>
  answer instanceof Response ? answer
  : Array.isArray(answer)
    ? HttpResponse.json({ detail: { error: answer[1], message: answer[2] } }, { status: answer[0] })
    : HttpResponse.json({ take_id: null, project_id: null, reason: null, own: [], ...answer });

/** The server's answers, one after another; the last one stays. */
function serve(answers: Answer[], {
  path = 'Libra / PrintArmy' as string | null,
  spools = [spool('PETG', 2400), spool('PLA', 300)],
  product = null as { id: number; name: string; linked: boolean } | null,
} = {}) {
  const next = () => reply(answers.length > 1 ? (answers.shift() as Answer) : answers[0]);
  const door = (to: string) => async ({ request }: { request: Request }) => {
    sent.push({ to, body: (await request.json()) as Record<string, unknown> });
    return next();
  };
  server.use(
    http.get('/api/v1/drukarmy/settings', () => HttpResponse.json({ kind: 'own', folder_id: 5, path })),
    // The farm's language is not the reader's: folders are named in it.
    http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ language: 'uk' })),
    http.get('/api/v1/drukarmy/product', ({ request }) =>
      HttpResponse.json(new URL(request.url).searchParams.get('code') === 'W12345' ? product : null)),
    http.get('/api/v1/spoolman/status', () => HttpResponse.json({ enabled: false, connected: false })),
    http.get('/api/v1/inventory/stats/by-color', () => HttpResponse.json(spools)),
    http.post('/api/v1/drukarmy/requests/48213/take', door('take')),
    http.post('/api/v1/drukarmy/takes/900/order', door('order')),
  );
}

const quantity = () => screen.findByRole('spinbutton', { name: 'Quantity' });
const button = (name: string) => screen.findByRole('button', { name });
/** Pressed once it may be: until then the dialog is finding out which product the take goes into. */
const press = async (name: string) => {
  await waitFor(async () => expect(await button(name)).toBeEnabled());
  fireEvent.click(await button(name));
};
const materials = () => screen.findByRole('combobox', { name: 'Material' });

beforeEach(() => {
  sent = [];
  window.history.pushState({}, '', '/projects?tab=drukarmy');
});
afterEach(() => window.history.pushState({}, '', '/'));

describe('TakeDialog', () => {
  it('starts from the minimum batch and allows more than is left', async () => {
    serve([{ state: 'ordered', take_id: 900, project_id: 12 }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    expect(await quantity()).toHaveValue(4);
    expect(screen.getByText('minimum batch 4 · 36 left')).toBeInTheDocument();
    fireEvent.change(await quantity(), { target: { value: '50' } });
    await press('Take to print');
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toMatchObject({ to: 'take', body: { quantity: 50 } });
  });

  it('takes less than the minimum batch, and says that it is less', async () => {
    serve([{ state: 'ordered', take_id: 900, project_id: 12 }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    fireEvent.change(await quantity(), { target: { value: '3' } });
    expect(screen.getByText('less than the minimum batch of 4 · 36 left')).toBeInTheDocument();
    await press('Take to print');
    await waitFor(() => expect(sent[0]?.body).toMatchObject({ quantity: 3 }));
  });

  it.each(['0', '', '4.5', '100001'])('takes nothing for a quantity of «%s»', async (typed) => {
    serve([{ state: 'ordered', take_id: 900, project_id: 12 }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await waitFor(async () => expect(await button('Take to print')).toBeEnabled());
    fireEvent.change(await quantity(), { target: { value: typed } });
    expect(await button('Take to print')).toBeDisabled();
    expect(screen.getByText('Enter a whole number from 1 to 100000')).toBeInTheDocument();
  });

  it('offers first the allowed material the farm has most of', async () => {
    serve([{ state: 'ordered', take_id: 900, project_id: 12 }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await waitFor(async () =>
      expect(within(await materials()).getAllByRole('option').map((option) => option.textContent)).toEqual(['PETG – 2.4kg', 'PLA – 300g']),
    );
    expect(await materials()).toHaveDisplayValue('PETG – 2.4kg');
    expect(screen.getByRole('textbox', { name: 'Colour' })).toHaveValue('Black');
    await press('Take to print');
    await waitFor(() => expect(sent[0]?.body).toEqual({ quantity: 4, material: 'PETG', material_name: 'PETG', color: 'Black', known: [] }));
  });

  it('sends our word for a material beside theirs, and none for a request without any', async () => {
    serve([{ state: 'lost' }], { spools: [] });
    const { unmount } = render(<TakeDialog of={{ ...REQUEST, materials: ['PETG Carbon'], colors: ['any'] }} onClose={vi.fn()} />);
    await press('Take to print');
    await waitFor(() => expect(sent[0]?.body).toMatchObject({ quantity: 4, material: 'PETG-CF', material_name: 'PETG Carbon', color: null }));
    unmount();
    render(<TakeDialog of={{ ...REQUEST, materials: [], colors: [], minimum: null }} onClose={vi.fn()} />);
    expect(await quantity()).toHaveValue(1);
    expect(screen.queryByRole('combobox')).toBeNull();
    await press('Take to print');
    await waitFor(() => expect(sent[1]?.body).toMatchObject({ quantity: 1, material: null, material_name: null, color: null }));
  });

  it('opens the order after a take', async () => {
    serve([{ state: 'ordered', take_id: 900, project_id: 12 }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
  });

  it('says what happened when the take was made and the order was not', async () => {
    serve([
      { state: 'taken', take_id: 900, reason: 'The product is busy.' },
      [409, 'x', 'Still busy.'],
      { state: 'ordered', take_id: 900, project_id: 12 },
    ]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The request is yours at PrintArmy, but no order was made. The product is busy.',
    );
    // Nothing is taken again from here on, and how many were taken stands.
    expect(await quantity()).toBeDisabled();
    await press('Create an order');
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Still busy.'));
    await press('Create an order');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
    expect(sent.map(({ to }) => to)).toEqual(['take', 'order', 'order']);
    expect(sent[1].body).toEqual({ material: 'PETG', material_name: 'PETG', color: 'Black' });
  });

  it('says a lost answer is being checked and never sends by itself', async () => {
    serve([{ state: 'lost' }, { state: 'ordered', take_id: 900, project_id: 12 }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    expect(await screen.findByRole('alert')).toHaveTextContent(/^No answer came, so .* "Retry" checks that first/);
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(sent).toHaveLength(1);
    await press('Retry');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
  });

  it.each([
    ['a broken connection', () => HttpResponse.error()],
    ["a proxy's page", () => new HttpResponse('<html>504 Gateway Time-out</html>', { status: 504, headers: { 'Content-Type': 'text/html' } })],
  ])('opens the order that was made behind %s', async (_what, broken) => {
    serve([broken(), { state: 'already', own: [{ take_id: 900, reserved: 20, shipped: 0, project_id: 12 }] }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    expect(await screen.findByRole('alert')).toHaveTextContent(/^No answer came/);
    await press('Retry');
    await press('Open order');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
    expect(sent.map(({ to }) => to)).toEqual(['take', 'take']);
  });

  it('offers the order of a take that has none before it takes more', async () => {
    serve([
      { state: 'already', own: [{ take_id: 900, reserved: 20, shipped: 0, project_id: null }, { take_id: 899, reserved: 9, shipped: 4, project_id: 11 }] },
      [409, 'x', 'Still busy.'],
      { state: 'ordered', take_id: 900, project_id: 12 },
    ]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    expect(await screen.findByRole('alert')).toHaveTextContent('This request is yours at PrintArmy already, with 25 still to ship, so nothing was taken now.');
    await press('Create an order');
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Still busy.'));
    // From here on it is that take's window: how many it holds stands, and nothing is taken.
    expect(await quantity()).toHaveValue(20);
    expect(await quantity()).toBeDisabled();
    expect(screen.queryByRole('button', { name: /more/ })).toBeNull();
    await press('Create an order');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
    expect(sent.map(({ to }) => to)).toEqual(['take', 'order', 'order']);
  });

  it('takes more only beside the takes it has named', async () => {
    const own = [{ take_id: 900, reserved: 20, shipped: 0, project_id: 12 }];
    serve([
      { state: 'already', own },
      HttpResponse.error(),
      { state: 'already', own: [{ take_id: 901, reserved: 7, shipped: 0, project_id: 13 }, ...own] },
    ]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    // Apart from the others, on the left: on a phone a second tap of the pressed button must not find it.
    const more = await button('Take 4 more');
    const names = within(more.closest('[data-workshop-dialog-footer]') as HTMLElement).getAllByRole('button');
    expect(names.map(({ textContent }) => textContent)).toEqual(['Take 4 more', 'Cancel', 'Open order']);
    fireEvent.change(await quantity(), { target: { value: '0' } });
    expect(await button('Take 0 more')).toBeDisabled();
    fireEvent.change(await quantity(), { target: { value: '7' } });
    await press('Take 7 more');
    await waitFor(() => expect(sent).toHaveLength(2));
    await press('Retry');
    expect(await screen.findByText(/with 27 still to ship/)).toBeInTheDocument();
    expect(sent.map(({ body }) => [body.quantity, body.known])).toEqual([[4, []], [7, [900]], [7, [900]]]);
    await press('Open order');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/13'));
  });

  it('does not say a known take is unknown when its order got no answer', async () => {
    serve([{ state: 'taken', take_id: 900, reason: 'The product is busy.' }, HttpResponse.error()]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    await press('Create an order');
    await waitFor(() => expect(sent).toHaveLength(2));
    await waitFor(() => expect(screen.getByRole('alert')).not.toHaveTextContent('The product is busy.'));
    expect(screen.getByRole('alert')).not.toHaveTextContent('No answer came');
    expect(await button('Create an order')).toBeEnabled();
  });

  it.each([['en', en], ['uk', uk]])('calls the button by the name on it (%s)', (_language, words) => {
    expect(words.drukarmyTake.lost.replace('{{retry}}', words.common.retry)).toContain(words.common.retry);
  });

  it('sends one request however often the button is pressed', async () => {
    let answer = (_: Response) => {};
    serve([{ state: 'lost' }]);
    server.use(
      http.post('/api/v1/drukarmy/requests/48213/take', () => {
        sent.push({ to: 'take', body: {} });
        return new Promise<Response>((resolve) => { answer = resolve; });
      }),
    );
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    const take = await button('Take to print');
    await waitFor(() => expect(take).toBeEnabled());
    for (let press = 0; press < 5; press += 1) fireEvent.click(take);
    await waitFor(() => expect(sent).toHaveLength(1));
    fireEvent.click(take);
    expect(screen.getByRole('button', { name: 'Close' })).toBeDisabled();
    answer(reply({ state: 'ordered', take_id: 900, project_id: 12 }));
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
    expect(sent).toHaveLength(1);
  });

  it('points at Settings when the connection lacks the right', async () => {
    serve([[409, 'drukarmy_take_scope_missing', 'Connect the account again.'], [409, 'drukarmy_request_full', 'All taken.']]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    expect(await screen.findByText('Connect the account again.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open connection settings' })).toHaveAttribute('href', '/settings?tab=network#card-drukarmy');
    await press('Take to print');
    expect(await screen.findByText('All taken.')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Open connection settings' })).toBeNull();
  });

  it('says where the files go, or that the folder is gone', async () => {
    serve([{ state: 'lost' }]);
    const { unmount } = render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    expect(await screen.findByText('Files go to "Libra / PrintArmy / W12345 Корпус"')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Change' })).toHaveAttribute('href', '/settings?tab=network#card-drukarmy');
    unmount();
    serve([{ state: 'lost' }], { path: null });
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    expect(await screen.findByText(/The folder you chose is not there any more/)).toBeInTheDocument();
  });

  it('says that a product here has the SKU, and makes a separate one only when asked', async () => {
    serve([{ state: 'lost' }], { product: { id: 18, name: 'My case', linked: false } });
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    expect(await screen.findByText(
      /^The Workshop has the product "My case" with the SKU W12345 already\. The order will be for it, and it gets the variant "600, black" if it has none yet\./,
    )).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open the product' })).toHaveAttribute('href', '/products/18');
    await press('Take to print');
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].body).not.toHaveProperty('separate_product');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Create a separate product' }));
    await press('Retry');
    await waitFor(() => expect(sent[1]?.body).toMatchObject({ separate_product: true }));
  });

  it('takes nothing before it is known which product the take goes into', async () => {
    let answer = (_: Response) => {};
    serve([{ state: 'lost' }]);
    server.use(http.get('/api/v1/drukarmy/product', () => new Promise<Response>((resolve) => { answer = resolve; })));
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    expect(await screen.findByText(/^Files go to/)).toBeInTheDocument();
    expect(await button('Take to print')).toBeDisabled();
    answer(HttpResponse.json({ id: 18, name: 'My case', linked: false }));
    expect(await screen.findByRole('checkbox', { name: 'Create a separate product' })).toBeInTheDocument();
    expect(await button('Take to print')).toBeEnabled();
  });

  it('takes all the same when BamDude does not say', async () => {
    serve([{ state: 'ordered', take_id: 900, project_id: 12 }]);
    server.use(http.get('/api/v1/drukarmy/product', () => new HttpResponse(null, { status: 500 })));
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    await press('Take to print');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
  });

  it('speaks of no variant for a request without one', async () => {
    serve([{ state: 'lost' }], { product: { id: 18, name: 'My case', linked: false } });
    render(<TakeDialog of={{ ...TAKE, options: [] }} onClose={vi.fn()} />);
    expect(await screen.findByText(/^The Workshop has the product "My case" with the SKU W12345 already\. The order will be for it\.$/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Create a separate product' }));
    await press('Create an order');
    await waitFor(() => expect(sent[0]).toMatchObject({ to: 'order', body: { separate_product: true } }));
  });

  it('asks nothing about a product an earlier take went into, or when there is none', async () => {
    serve([{ state: 'lost' }], { product: { id: 18, name: 'My case', linked: true } });
    const { unmount } = render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    expect(await screen.findByText(/^The order will be for the product "My case"\./)).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).toBeNull();
    unmount();
    serve([{ state: 'lost' }]);
    render(<TakeDialog of={REQUEST} onClose={vi.fn()} />);
    expect(await screen.findByText(/^Files go to/)).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByRole('link', { name: 'Open the product' })).toBeNull();
  });

  it('makes the order of a take, and sends nothing to DrukArmy', async () => {
    serve([{ state: 'ordered', take_id: 900, project_id: 12 }]);
    render(<TakeDialog of={TAKE} onClose={vi.fn()} />);
    expect(await screen.findByText('20 taken · 5 shipped')).toBeInTheDocument();
    expect(screen.queryByRole('spinbutton')).toBeNull();
    await press('Create an order');
    await waitFor(() => expect(window.location.pathname).toBe('/projects/12'));
    expect(sent.map(({ to }) => to)).toEqual(['order']);
  });
});
