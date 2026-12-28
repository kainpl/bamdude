/**
 * The DrukArmy card: every state comes from the stored status, so the running
 * code survives a reload; a failed poll keeps the code on screen; the card says
 * when the connection ended, when it is about to, and when DrukArmy did not
 * confirm closing it.
 */
import { useState } from 'react';
import { describe, it, expect } from 'vitest';
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { focusManager } from '@tanstack/react-query';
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
  pairing_expired: false,
  sync_held: false,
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
    fireEvent.click(await screen.findByRole('button', { name: 'Connect PrintArmy' }));
    expect(await screen.findByText('WXYZ-1234')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open PrintArmy' })).toHaveAttribute('href', PAIRING.pairing.verification_uri);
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
    ['access_denied', 'The connection was declined at PrintArmy.'],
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
    expect(await screen.findByRole('button', { name: 'Connect PrintArmy' })).toBeInTheDocument();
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
    expect(await screen.findByRole('button', { name: 'Connect PrintArmy' })).toBeInTheDocument();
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
    expect(await screen.findByRole('button', { name: 'Connect PrintArmy' })).toBeInTheDocument();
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
    expect(await screen.findByRole('button', { name: 'Connect PrintArmy' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const link = screen.queryByRole('link', { name: /security settings/ });
    if (says) expect(link).toHaveAttribute('href', 'https://app.drukarmy.org.ua/profile/security');
    else expect(link).toBeNull();
  });

  it('asks again when the person comes back to the page, and when the card opens again', async () => {
    const state = serve(CONNECTED);
    let asked = 0;
    server.use(
      http.get(`${base}/account`, () => {
        asked += 1;
        return HttpResponse.json(state.status);
      }),
    );
    function Page() {
      const [open, setOpen] = useState(true);
      return (
        <>
          <button onClick={() => setOpen(!open)}>toggle</button>
          {open && <DrukarmySettings />}
        </>
      );
    }
    render(<Page />);
    await waitFor(() => expect(asked).toBe(1));
    await screen.findByText('Connected as Maker');
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await waitFor(() => expect(asked).toBe(2));
    fireEvent.click(screen.getByText('toggle'));
    // Revoked at DrukArmy while the card was closed.
    server.use(
      http.get(`${base}/account`, () => {
        state.status = ENDED;
        return refuse(409, 'drukarmy_ended', 'It ended.');
      }),
    );
    fireEvent.click(screen.getByText('toggle'));
    expect(await screen.findByText('The connection of Maker ended or was revoked.')).toBeInTheDocument();
    act(() => focusManager.setFocused(undefined));
  });

  it('says that a code ran out while nobody looked', async () => {
    const state = serve({ ...NONE, pairing_expired: true });
    server.use(
      http.post(`${base}/device/poll`, () => {
        state.status = NONE;
        return HttpResponse.json({ status: 'expired_token' });
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText(/^The code has expired\./)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect PrintArmy' })).toBeInTheDocument();
  });

  it('does not complain that another page connected first', async () => {
    const state = serve(NONE);
    server.use(
      http.post(`${base}/device/start`, () => {
        state.status = CONNECTED;
        return refuse(409, 'drukarmy_already_connected', 'Already there.');
      }),
    );
    render(<DrukarmySettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Connect PrintArmy' }));
    expect(await screen.findByText('Connected as Maker')).toBeInTheDocument();
    expect(screen.queryByText('Already there.')).not.toBeInTheDocument();
  });

  it('drops the error of an earlier attempt once there is a new code, and says when a cancel failed', async () => {
    const state = serve(NONE);
    server.use(
      http.post(`${base}/device/start`, () => refuse(502, 'drukarmy_unreachable', 'No answer from there.')),
      http.post(`${base}/device/cancel`, () => refuse(500, 'x', 'Not cancelled.')),
    );
    render(<DrukarmySettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Connect PrintArmy' }));
    expect(await screen.findByText('No answer from there.')).toBeInTheDocument();
    // Another page gets a code; this one learns it from the status when it is looked at again.
    state.status = PAIRING;
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    expect(await screen.findByText('WXYZ-1234')).toBeInTheDocument();
    expect(screen.queryByText('No answer from there.')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByText('Not cancelled.')).toBeInTheDocument();
    act(() => focusManager.setFocused(undefined));
  });

  it('leaves the code once the status can be read again after the approval', async () => {
    const state = serve(PAIRING);
    let reads = 0;
    server.use(
      http.get(`${base}/status`, () => {
        reads += 1;
        // The reads right after the approval fail.
        if (state.status === CONNECTED && reads < 5) return refuse(503, 'x', 'Not now.');
        return HttpResponse.json(state.status);
      }),
      http.post(`${base}/device/poll`, () => {
        state.status = CONNECTED;
        return HttpResponse.json({ status: 'complete' });
      }),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText('Connected as Maker', {}, { timeout: 14_000 })).toBeInTheDocument();
    expect(screen.queryByText('WXYZ-1234')).not.toBeInTheDocument();
  }, 16_000);

  it('names what the connection lets BamDude do, taking requests included', async () => {
    serve(NONE);
    render(<DrukarmySettings />);
    expect(await screen.findByText(/shows the print requests open to it and takes one when you press "Take to print"/)).toBeInTheDocument();
  });

  it('saves the folder choice with its hint', async () => {
    serve(CONNECTED);
    const folder = (id: number, name: string, children: object[] = []) => ({
      id, name, parent_id: null, products: [], is_external: false, external_path: null, external_readonly: false, file_count: 0,
      latest_activity_at: null, created_by_id: 1, shared: false, can_write: true, can_rename: true, can_share: true, can_delete: true, children,
    });
    let setting: { kind: string; folder_id: number | null; path: string | null } = { kind: 'own', folder_id: null, path: 'PrintArmy' };
    const saved: object[] = [];
    server.use(
      http.get(`${base}/settings`, () => HttpResponse.json(setting)),
      http.put(`${base}/settings`, async ({ request }) => {
        const choice = (await request.json()) as { kind: string; folder_id: number | null };
        saved.push(choice);
        setting = { ...choice, path: choice.kind === 'picked' ? 'Volunteers' : 'PrintArmy' };
        return HttpResponse.json(setting);
      }),
      http.get('/api/v1/library/folders', () => HttpResponse.json([folder(5, 'Volunteers')])),
    );
    render(<DrukarmySettings />);
    const place = await screen.findByRole('combobox', { name: 'Where the files go' });
    expect(place).toHaveValue('own');
    expect(screen.getByText(/A colleague who may not see the whole library cannot assemble/)).toBeInTheDocument();

    fireEvent.change(place, { target: { value: 'shared' } });
    expect(await screen.findByText(/Everyone on the farm will see the files\. PrintArmy forbids/)).toBeInTheDocument();
    await waitFor(() => expect(saved).toEqual([{ kind: 'shared', folder_id: null }]));

    // «Another folder» says nothing until there is one.
    fireEvent.change(place, { target: { value: 'picked' } });
    expect(await screen.findByText(/Everyone who reaches this folder will see the files/)).toBeInTheDocument();
    expect(saved).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Choose a folder' }));
    fireEvent.click(await screen.findByRole('button', { name: /Volunteers/ }));
    await waitFor(() => expect(saved.at(-1)).toEqual({ kind: 'picked', folder_id: 5 }));
    expect(await screen.findByRole('button', { name: 'Volunteers' })).toBeInTheDocument();
  });

  it('says when the chosen folder is gone, and when a choice was not saved', async () => {
    serve(CONNECTED);
    server.use(
      http.get(`${base}/settings`, () => HttpResponse.json({ kind: 'picked', folder_id: 77, path: null })),
      http.put(`${base}/settings`, () => refuse(409, 'x', 'BamDude cannot write there.')),
      http.get('/api/v1/library/folders', () => HttpResponse.json([])),
    );
    render(<DrukarmySettings />);
    expect(await screen.findByText(/The folder you chose is not there any more/)).toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox', { name: 'Where the files go' }), { target: { value: 'shared' } });
    expect(await screen.findByText('BamDude cannot write there.')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Where the files go' })).toHaveValue('picked'));
  });

  describe('while the sync is paused after a restore', () => {
    const PAUSED = /^The PrintArmy sync is paused after a restore/;
    const may = (...permissions: string[]) =>
      server.use(
        http.get('/api/v1/auth/me', () =>
          HttpResponse.json({ id: 2, username: 'maker', role: 'user', is_admin: false, is_active: true, groups: [], permissions: ['settings:read', 'drukarmy:auth', ...permissions] }),
        ),
      );

    it('asks PrintArmy nothing until it is resumed', async () => {
      const state = serve({ ...CONNECTED, sync_held: true });
      let [asked, resumed] = [0, 0];
      server.use(
        http.get(`${base}/account`, () => {
          asked += 1;
          return HttpResponse.json(state.status);
        }),
        http.post(`${base}/sync/resume`, () => {
          resumed += 1;
          if (resumed === 1) return refuse(500, 'x', 'The database is busy.');
          state.status = CONNECTED;
          return new HttpResponse(null, { status: 204 });
        }),
      );
      render(<DrukarmySettings />);
      expect(await screen.findByText(PAUSED)).toBeInTheDocument();
      expect(screen.getByText('Connected as Maker')).toBeInTheDocument();
      act(() => { focusManager.setFocused(false); focusManager.setFocused(true); });
      fireEvent.click(screen.getByRole('button', { name: 'Resume the sync' }));
      expect(await screen.findByText('The database is busy.')).toBeInTheDocument();
      expect(asked).toBe(0);
      fireEvent.click(screen.getByRole('button', { name: 'Resume the sync' }));
      await waitFor(() => expect(screen.queryByText(PAUSED)).toBeNull());
      expect(screen.queryByText('The database is busy.')).toBeNull();
      await waitFor(() => expect(asked).toBe(1));
      focusManager.setFocused(undefined);
    });

    it('says so without a connection of one\'s own too', async () => {
      serve({ ...NONE, sync_held: true });
      render(<DrukarmySettings />);
      expect(await screen.findByText(PAUSED)).toHaveTextContent('If the old farm no longer runs, resume the sync.');
      expect(screen.getByRole('button', { name: 'Connect PrintArmy' })).toBeInTheDocument();
    });

    it('leaves the decision to who may change the settings', async () => {
      may();
      serve({ ...CONNECTED, sync_held: true });
      render(<DrukarmySettings />);
      expect(await screen.findByText(PAUSED)).toHaveTextContent('An administrator can resume it.');
      expect(screen.queryByRole('button', { name: 'Resume the sync' })).toBeNull();
    });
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
    expect(screen.queryByText('PrintArmy')).not.toBeInTheDocument();
    expect(asked).toBe(false);
  });
});
