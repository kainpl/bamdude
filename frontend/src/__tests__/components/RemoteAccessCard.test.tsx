/** Settings → Network → Cloud Link: the farm opened from afar. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it } from 'vitest';
import type { RemoteAccessStatus } from '../../api/client';
import { CloudLinkSettings } from '../../components/settings/CloudLinkSettings';
import i18n from '../../i18n';
import { server } from '../mocks/server';
import { render } from '../utils';

const LINK = '/api/v1/cloud-link';
const remoteOff: RemoteAccessStatus = {
  enabled: false,
  offered: true,
  state: 'off',
  reason: 'switched_off',
  address: null,
  groups: [
    { key: 'print', state: 'full', default: 'full' },
    { key: 'printers', state: 'view', default: 'view' },
    { key: 'camera', state: 'hidden', default: 'full' },
  ],
  never: ['people', 'backups'],
  until: null,
  seconds_left: null,
  sessions: 0,
  password_only: [],
  oidc_return: null,
};
const remoteOpen: RemoteAccessStatus = {
  ...remoteOff,
  enabled: true,
  state: 'open',
  reason: null,
  address: 'https://abcdefghij.bamdude.farm',
  until: '2027-02-01T10:00:00Z',
  seconds_left: 86_400,
  sessions: 2,
  oidc_return: 'https://abcdefghij.bamdude.farm/api/v1/auth/oidc/callback',
};
const status = (remote: Partial<RemoteAccessStatus>, rest: object = {}) => ({
  enabled: true,
  paired: true,
  connected: true,
  portal_url: 'https://portal.example.com',
  instance_id: 'inst-abc123',
  last_connected_at: null,
  last_error: null,
  revoked: false,
  published_printer_ids: [],
  serials_agreed: true,
  places: null,
  printer_slots: {},
  remote: { ...remoteOff, ...remote },
  ...rest,
});

function serve(remote: Partial<RemoteAccessStatus>, rest: object = {}) {
  server.use(
    http.get(`${LINK}/status`, () => HttpResponse.json(status(remote, rest))),
    http.get(`${LINK}/audit`, () => HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })),
    http.get('/api/v1/printers/', () => HttpResponse.json([])),
  );
}

const section = () => screen.findByTestId('remote-access');

afterEach(() => void i18n.changeLanguage('en'));

describe('at home', () => {
  it('the switch opens the farm and shows its address', async () => {
    serve({});
    const pressed: string[] = [];
    server.use(
      http.post(`${LINK}/remote/:what`, ({ params }) => {
        pressed.push(String(params.what));
        return HttpResponse.json(status(params.what === 'enable' ? remoteOpen : {}));
      }),
    );
    render(<CloudLinkSettings />);
    const card = within(await section());
    expect(card.getByRole('status')).toHaveTextContent('The access is offThe farm opens at home only.');
    const button = card.getByRole('switch', { name: 'Open the farm from the internet' });
    expect(button).toHaveAccessibleDescription(/Cloudflare and BamDude Cloud/);
    await userEvent.click(button);
    expect(await card.findByRole('link', { name: remoteOpen.address! })).toHaveAttribute('href', remoteOpen.address);
    expect(card.getByText(/The package is paid until .*2027/)).toBeInTheDocument();
    expect(card.getByText(remoteOpen.oidc_return!)).toBeInTheDocument();
    expect(button).toBeChecked();
    await userEvent.click(button);
    await waitFor(() => expect(button).not.toBeChecked());
    expect(pressed).toEqual(['enable', 'disable']);
  });

  it('three columns say what may be done', async () => {
    serve({});
    render(<CloudLinkSettings />);
    const card = within(await section());
    const column = (title: string) =>
      within(card.getByText(title).parentElement!).getAllByRole('listitem').map((item) => item.textContent);
    expect(column('Allowed')).toEqual(['Printing and the queue']);
    expect(column('View only')).toEqual(['Printer names and settings']);
    expect(column('At home only')).toEqual(['Cameras: pictures, not live video', 'People and sign-in', 'Backups and restore']);
  });

  it.each([
    ['off', 'someone_else', /somebody else answered at this farm's address/],
    ['off', 'page_differs', /a page that is not its own/],
    ['off', 'term_ended', /The package has ended/],
    ['needs_key', 'package_ended', /The package has ended/],
    ['needs_key', 'operator', /BamDude Cloud closed the access/],
    ['unreachable', 'stuck', /Restart BamDude/],
    ['unreachable', 'not_arrived', /does not lead to this farm/],
  ] as const)('%s because of %s is told in words', async (state, reason, words) => {
    serve({ enabled: true, state, reason });
    render(<CloudLinkSettings />);
    expect(within(await section()).getByRole('status')).toHaveTextContent(words);
  });

  it('a word of the portal it does not know leaves the state alone to speak', async () => {
    serve({ enabled: true, state: 'needs_key', reason: 'some_new_word' });
    render(<CloudLinkSettings />);
    expect(within(await section()).getByRole('status').textContent).toBe('The farm is closed from afar');
  });

  it('a computer without the tunnel program says so', async () => {
    serve({});
    server.use(
      http.post(`${LINK}/remote/enable`, () =>
        HttpResponse.json({ detail: { error: 'remote_no_program', message: 'server words' } }, { status: 409 })),
    );
    render(<CloudLinkSettings />);
    await userEvent.click(within(await section()).getByRole('switch'));
    expect(await screen.findByText(/This computer has no tunnel program/)).toBeInTheDocument();
  });

  it('asks before it ends the sessions, and names who signs in with a password alone', async () => {
    serve({ ...remoteOpen, password_only: ['olena', 'taras'] });
    let ended = 0;
    server.use(
      http.post(`${LINK}/remote/end-sessions`, () => {
        ended += 1;
        return HttpResponse.json(status({ ...remoteOpen, sessions: 0 }));
      }),
    );
    render(<CloudLinkSettings />);
    const card = within(await section());
    expect(card.getByText(/olena, taras/)).toBeInTheDocument();
    expect(card.getByText('2 sessions from afar are open')).toBeInTheDocument();
    await userEvent.click(card.getByRole('button', { name: 'End every session from afar' }));
    expect(ended).toBe(0);
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'End every session from afar' }));
    expect(await card.findByText('0 sessions from afar are open')).toBeInTheDocument();
    expect(card.getByRole('button', { name: 'End every session from afar' })).toBeDisabled();
  });

  it.each([
    ['a portal that cannot open farms', { offered: false }, {}],
    ['a farm without a pairing', {}, { paired: false }],
    ['a revoked pairing', {}, { revoked: true }],
  ])('%s has nothing to turn on', async (_, remote, rest) => {
    serve(remote, rest);
    render(<CloudLinkSettings />);
    await screen.findByTestId('cloud-link-badge');
    expect(screen.queryByTestId('remote-access')).toBeNull();
  });

  it('speaks Ukrainian', async () => {
    await i18n.changeLanguage('uk');
    serve({ ...remoteOpen, sessions: 5 });
    render(<CloudLinkSettings />);
    const card = within(await section());
    expect(card.getByRole('status')).toHaveTextContent('Ферму відкрито здалеку');
    expect(card.getByText('Здалеку відкрито 5 сесій')).toBeInTheDocument();
  });
});

describe('from afar', () => {
  const comes = (may_close: boolean) =>
    server.use(
      http.get('/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 1, username: 'olena', role: 'user', is_active: true, is_admin: false, groups: [],
          permissions: ['settings:read'], created_at: '',
          remote: { groups: {}, until: null, seconds_left: null, may_close },
        })),
    );

  it('the access can be turned off, after a question, and never on', async () => {
    comes(true);
    let asked = 0;
    let closed = 0;
    server.use(
      http.get(`${LINK}/status`, () => {
        asked += 1;
        return HttpResponse.json({ detail: 'no' }, { status: 403 });
      }),
      http.post(`${LINK}/remote/disable`, () => {
        closed += 1;
        return HttpResponse.json(status({}));
      }),
    );
    render(<CloudLinkSettings />);
    await userEvent.click(await screen.findByRole('button', { name: 'Turn off the access' }));
    expect(closed).toBe(0);
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText(/turned on again only at home/)).toBeInTheDocument();
    await userEvent.click(dialog.getByRole('button', { name: 'Turn off the access' }));
    await waitFor(() => expect(closed).toBe(1));
    expect(screen.queryByRole('switch')).toBeNull();
    expect(asked).toBe(0);
  });

  it('whoever does not run the link sees no card', async () => {
    comes(false);
    const { container } = render(<CloudLinkSettings />);
    await new Promise((resolve) => setTimeout(resolve, 200));
    expect(container).toBeEmptyDOMElement();
  });
});
