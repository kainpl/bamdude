/**
 * A model's link handed over in the address (upstream #3517): by a deep link, a bookmark or the phone's
 * share sheet. It opens the MakerWorld tab and is resolved there, once; importing stays a person's.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { render as renderBare } from '../utils';
import { ManyfoldImportProvider } from '../../contexts/ManyfoldImportContext';
import { ModelSourcesPage } from '../../pages/ModelSourcesPage';
import { sharedLinkFrom } from '../../utils/sharedLink';

const render = (ui: ReactNode) => renderBare(<ManyfoldImportProvider>{ui}</ManyfoldImportProvider>);
const LINK = 'https://makerworld.com/en/models/1400373';

let resolvedUrls: string[];
let imports: number;

function asUser(permissions: string[]) {
  server.use(
    http.get('/api/v1/auth/me', () =>
      HttpResponse.json({
        id: 2, username: 'operator', role: 'user', is_active: true, is_admin: false, groups: [], permissions,
        created_at: '2024-01-01T00:00:00Z',
      }),
    ),
  );
}

beforeEach(() => {
  resolvedUrls = [];
  imports = 0;
  localStorage.removeItem('makerworldActiveTab');
  server.use(
    http.get('/api/v1/model-sources/manyfold/status', () =>
      HttpResponse.json({
        source: 'manyfold', name: 'Manyfold', configured: true, usable: true, base_url: null,
        imports: { active: 0, waiting: 0, limit: 2 },
      }),
    ),
    http.get('/api/v1/model-sources/manyfold/models', () =>
      HttpResponse.json({ total: 0, page: 1, pages: 1, has_next: false, has_previous: false, models: [] }),
    ),
    http.get('/api/v1/makerworld/status', () =>
      HttpResponse.json({ has_cloud_token: true, can_download: true, sign_in_expired: false }),
    ),
    http.get('/api/v1/library/folders', () => HttpResponse.json([])),
    http.post('/api/v1/makerworld/resolve', async ({ request }) => {
      resolvedUrls.push(((await request.json()) as { url: string }).url);
      return HttpResponse.json({
        model_id: 1400373,
        profile_id: null,
        design: { id: 1400373, title: 'Seed Starter', summary: '' },
        instances: [],
        already_imported_library_ids: [],
        already_imported_by_profile_id: {},
      });
    }),
    http.post('/api/v1/makerworld/import', () => {
      imports += 1;
      return HttpResponse.json({});
    }),
  );
});

const open = (query: string) => {
  window.history.replaceState({}, '', `/model-sources?${query}`);
  render(<ModelSourcesPage />);
};

describe('ModelSourcesPage: a shared link', () => {
  it('resolves the link, imports nothing and leaves a clean address', async () => {
    open(`url=${encodeURIComponent(LINK)}`);

    expect(await screen.findByText('Seed Starter')).toBeInTheDocument();
    expect(screen.getByDisplayValue(LINK)).toBeInTheDocument();
    expect(window.location.search).toBe('?tab=makerworld');
    expect(resolvedUrls).toEqual([LINK]);
    expect(imports).toBe(0);
  });

  it('opens MakerWorld over another tab, and over its own import history', async () => {
    localStorage.setItem('makerworldActiveTab', 'history');
    open(`tab=manyfold&text=${encodeURIComponent(`Check out this model on MakerWorld! ${LINK}.`)}`);

    expect(await screen.findByText('Seed Starter')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'MakerWorld' })).toHaveAttribute('aria-selected', 'true');
    expect(resolvedUrls).toEqual([LINK]);
  });

  it('is not resolved again when the person comes back to the tab', async () => {
    open(`url=${encodeURIComponent(LINK)}`);
    await screen.findByText('Seed Starter');

    fireEvent.click(await screen.findByRole('tab', { name: 'Manyfold' }));
    await screen.findByText('No models found.');
    fireEvent.click(screen.getByRole('tab', { name: 'MakerWorld' }));

    expect(await screen.findByText('Import from MakerWorld')).toBeInTheDocument();
    await new Promise((done) => setTimeout(done, 50));
    expect(resolvedUrls).toEqual([LINK]);
  });

  it('says that nothing shared is a link and stays where it was', async () => {
    open('tab=manyfold&text=nothing%20here');

    expect(await screen.findByText('What was shared has no link in it.')).toBeInTheDocument();
    await waitFor(() => expect(window.location.search).toBe('?tab=manyfold'));
    expect(resolvedUrls).toEqual([]);
  });

  it('says so to a person who may not open MakerWorld links', async () => {
    asUser(['manyfold:view']);
    open(`url=${encodeURIComponent(LINK)}`);

    expect(await screen.findByText('You do not have permission to open MakerWorld links.')).toBeInTheDocument();
    await waitFor(() => expect(window.location.search).toBe(''));
    expect(resolvedUrls).toEqual([]);
  });
});

describe('sharedLinkFrom', () => {
  const from = (values: Record<string, string>) => sharedLinkFrom(new URLSearchParams(values));

  it.each([
    ['the url before the text', { text: 'see https://a.example/1', url: LINK }, LINK],
    ['a title when nothing else has one', { title: LINK, text: 'hello' }, LINK],
    ['the link without the punctuation after it', { text: `(${LINK}).` }, LINK],
    ['a plate named in the link', { url: `${LINK}#profileId-1452154` }, `${LINK}#profileId-1452154`],
    ['nothing that is not http', { url: 'javascript:alert(1)', text: 'hello' }, null],
  ])('takes %s', (_name, values, expected) => {
    expect(from(values as unknown as Record<string, string>)).toBe(expected);
  });
});

it('the installed app is offered in the share sheet and hands the share to Model libraries', () => {
  const manifest = JSON.parse(readFileSync(resolve(__dirname, '../../../public/manifest.json'), 'utf8'));
  expect(manifest.share_target).toEqual({
    action: '/model-sources',
    method: 'GET',
    params: { title: 'title', text: 'text', url: 'url' },
  });
});
