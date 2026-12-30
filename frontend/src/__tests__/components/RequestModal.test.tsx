/** The window of one PrintArmy request, opened from an order: the same card, read by the order, with nothing to take. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { RequestModal } from '../../components/drukarmy/RequestModal';
import { DETAIL } from '../fixtures/drukarmyRequest';
import { server } from '../mocks/server';
import { render } from '../utils';

// Everything a person needs to take a request: what is missing in the window is missing for another reason.
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: () => true }) };
});

const TAKE = 'Take to print';
const SITE = 'Open on PrintArmy';
let asked: string[] = [];
function answers(path: string, answer: object | [number, string, string]) {
  server.use(
    http.get(`/api/v1/drukarmy/${path}`, () => {
      asked.push(path);
      return Array.isArray(answer)
        ? HttpResponse.json({ detail: { error: answer[1], message: answer[2] } }, { status: answer[0] })
        : HttpResponse.json(answer);
    }),
  );
}
const show = (order?: { projectId: number }) =>
  render(<RequestModal id={61719} connection="ab12" order={order} dateFormat="iso" onClose={() => {}} />);

beforeEach(() => {
  asked = [];
});

describe('RequestModal', () => {
  it('offers to take a request opened from the list', async () => {
    answers('requests/61719', DETAIL);
    show();
    expect(await screen.findByRole('button', { name: TAKE })).toBeInTheDocument();
  });

  it('the card of an order has no Take', async () => {
    answers('orders/12/request', DETAIL);
    show({ projectId: 12 });
    expect(await screen.findByText('PLA, PETG')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Case' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: TAKE })).toBeNull();
    expect(asked).toEqual(['orders/12/request']);
  });

  it.each([
    [409, 'drukarmy_not_connected', 'Connect your PrintArmy account first.'],
    [404, 'drukarmy_request_gone', 'PrintArmy no longer shows this request.'],
    [502, 'drukarmy_unreachable', 'PrintArmy did not answer. Try again later.'],
  ])('no answer (%i): the site is a link away', async (status, code, message) => {
    answers('orders/12/request', [status, code, message]);
    show({ projectId: 12 });
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: SITE })).toHaveAttribute('href', 'https://app.drukarmy.org.ua/print-tasks/61719');
    expect(screen.queryByRole('button', { name: TAKE })).toBeNull();
    expect(asked).toHaveLength(1);
  });
});
