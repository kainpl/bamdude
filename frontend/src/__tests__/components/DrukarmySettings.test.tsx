/**
 * The DrukArmy card: every state comes from the stored status, so the running
 * code survives a reload; a failed poll keeps the code on screen; the card says
 * when the connection ended, when it is about to, and when DrukArmy did not
 * confirm closing it.
 */
import { describe, it, expect } from 'vitest';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { server } from '../mocks/server';
import { render } from '../utils';
import { DrukarmySettings } from '../../components/DrukarmySettings';

const NONE = {
  connected: false,
  ended: false,
  name: null,
  code: null,
  connected_at: null,
  valid_until: null,
  pairing: null,
};
const PAIRING = {
  ...NONE,
  pairing: {
    user_code: 'WXYZ-1234',
    verification_uri: 'https://app.drukarmy.org.ua/device?user_code=WXYZ-1234',
    expires_in: 900,
  },
};
const inDays = (days: number) => new Date(Date.now() + days * 86_400_000).toISOString();
const CONNECTED = {
  ...NONE,
  connected: true,
  name: 'Maker',
  code: 'ab12',
  connected_at: inDays(-10),
  valid_until: inDays(80),
};
const ENDED = { ...NONE, ended: true, name: 'Maker', code: 'ab12', connected_at: inDays(-90) };

const base = '/api/v1/drukarmy';
const refuse = (status: number, error: string, message: string) =>
  HttpResponse.json({ detail: { error, message } }, { status });

/** A server whose stored status the test changes. */
function serve(first: object) {
  const state = { status: first };
  server.use(
    http.get(`${base}/status`, () => HttpResponse.json(state.status)),
    http.get(`${base}/account`, () => HttpResponse.json(state.status)),
    http.post(`${base}/device/poll`, () => HttpResponse.json({ status: 'authorization_pending' })),
  );
  return state;
}

describe('DrukarmySettings', () => {
  it('shows the code and the link after Connect', async () => {
    const state = serve(NONE);
    server.use(
      http.post(`${base}/device/start`, () => {
        state.status = PAIRING;
        return HttpResponse.json(PAIRING);
      }),
    );
    render(<DrukarmySettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Connect DrukArmy' }));
    expect(await screen.findByText('WXYZ-1234')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open DrukArmy' })).toHaveAttribute('href', PAIRING.pairing.verification_uri);
    expect(screen.getByText(/valid for (15:00|14:5\d)/)).toBeInTheDocument();
  });

  it('shows a running code when the page opens, and the account once it is approved', async () => {
    const state = serve(PAIRING);
    server.use(
      http.post(`${base}/device/poll`, () => {
        state.status = CONNECTED;
        return HttpResponse.json({ status: 'complete' });
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText('Connected as Maker')).toBeInTheDocument();
    expect(screen.getByText('Account code: ab12')).toBeInTheDocument();
    expect(screen.getByText(/^Valid until /)).toBeInTheDocument();
    expect(screen.queryByText('WXYZ-1234')).not.toBeInTheDocument();
  });

  it.each([
    ['access_denied', 'The connection was declined at DrukArmy.'],
    ['expired_token', /^The code has expired\./],
    ['invalid_scope', /does not give BamDude the access/],
  ])('says why the attempt ended: %s', async (poll, text) => {
    const state = serve(PAIRING);
    server.use(
      http.post(`${base}/device/poll`, () => {
        state.status = NONE;
        return HttpResponse.json({ status: poll });
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Connect DrukArmy' })).toBeInTheDocument();
  });

  it('keeps the code on screen when a poll fails, and goes on asking', async () => {
    let polls = 0;
    const state = serve(PAIRING);
    server.use(
      http.post(`${base}/device/poll`, () => {
        polls += 1;
        if (polls === 1) return refuse(502, 'drukarmy_unreachable', 'No answer from there.');
        state.status = CONNECTED;
        return HttpResponse.json({ status: 'complete' });
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText('No answer from there.')).toBeInTheDocument();
    expect(screen.getByText('WXYZ-1234')).toBeInTheDocument();
    expect(await screen.findByText('Connected as Maker', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.queryByText('No answer from there.')).not.toBeInTheDocument();
  }, 10_000);

  it('reads the status again when the attempt was cancelled in another page', async () => {
    const state = serve(PAIRING);
    server.use(
      http.post(`${base}/device/poll`, () => {
        state.status = NONE;
        return refuse(409, 'drukarmy_no_pairing', 'Nothing is being set up.');
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByRole('button', { name: 'Connect DrukArmy' })).toBeInTheDocument();
    expect(screen.queryByText('Nothing is being set up.')).not.toBeInTheDocument();
  });

  it('cancels the attempt', async () => {
    const state = serve(PAIRING);
    server.use(
      http.post(`${base}/device/cancel`, () => {
        state.status = NONE;
        return HttpResponse.json(NONE);
      }),
    );
    render(<DrukarmySettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    expect(await screen.findByRole('button', { name: 'Connect DrukArmy' })).toBeInTheDocument();
  });

  it('is plainly connected until the name was read, and does not say the code twice', async () => {
    const state = serve({ ...CONNECTED, name: null, code: null });
    server.use(
      http.get(`${base}/account`, () => {
        state.status = { ...CONNECTED, name: 'ab12' };
        return HttpResponse.json(state.status);
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(await screen.findByText('Connected as ab12')).toBeInTheDocument();
    expect(screen.queryByText(/Account code/)).not.toBeInTheDocument();
  });

  it('warns two weeks before the end', async () => {
    serve({ ...CONNECTED, valid_until: inDays(13) });
    render(<DrukarmySettings />);
    expect(await screen.findByText(/^The connection ends on .*disconnect and connect again\.$/)).toBeInTheDocument();
    expect(screen.queryByText(/^Valid until /)).not.toBeInTheDocument();
  });

  it('says that the connection ended, and offers to connect again', async () => {
    const state = serve(CONNECTED);
    server.use(
      http.get(`${base}/account`, () => {
        state.status = ENDED;
        return refuse(409, 'drukarmy_ended', 'It ended.');
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText('The connection of Maker ended or was revoked.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect again' })).toBeInTheDocument();
    expect(screen.queryByText('It ended.')).not.toBeInTheDocument();
  });

  it('stays connected when DrukArmy does not answer', async () => {
    serve(CONNECTED);
    server.use(http.get(`${base}/account`, () => refuse(502, 'drukarmy_unreachable', 'No answer from there.')));
    render(<DrukarmySettings />);
    expect(await screen.findByText('No answer from there.')).toBeInTheDocument();
    expect(screen.getByText('Connected as Maker')).toBeInTheDocument();
  });

  it.each([
    [true, false],
    [false, true],
  ])('disconnects after a confirmation; revoked: %s', async (revoked, says) => {
    const state = serve(CONNECTED);
    server.use(
      http.post(`${base}/disconnect`, () => {
        state.status = NONE;
        return HttpResponse.json({ success: true, revoked });
      }),
    );
    render(<DrukarmySettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Disconnect' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Other BamDude installations/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Disconnect' }));
    expect(await screen.findByRole('button', { name: 'Connect DrukArmy' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const link = screen.queryByRole('link', { name: /security settings/ });
    if (says) expect(link).toHaveAttribute('href', 'https://app.drukarmy.org.ua/profile/security');
    else expect(link).toBeNull();
  });

  it('is not there without the right', async () => {
    let asked = false;
    server.use(
      http.get('/api/v1/auth/me', () =>
        HttpResponse.json({ id: 2, username: 'viewer', role: 'user', is_admin: false, is_active: true, groups: [], permissions: ['settings:read'] }),
      ),
      http.get(`${base}/status`, () => {
        asked = true;
        return HttpResponse.json(CONNECTED);
      }),
    );
    render(<DrukarmySettings />);
    await new Promise((resolve) => setTimeout(resolve, 200));
    expect(screen.queryByText('DrukArmy')).not.toBeInTheDocument();
    expect(asked).toBe(false);
  });
});
