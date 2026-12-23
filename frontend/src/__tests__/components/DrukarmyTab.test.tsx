/**
 * DrukArmy's print requests: the place lives in the address, the server is asked under the
 * same names, and nothing DrukArmy wrote runs here.
 */

import { beforeEach, describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { server } from '../mocks/server';
import { render } from '../utils';
import { DrukarmyTab } from '../../components/drukarmy/DrukarmyTab';

const text = (uk: string | null, en: string | null = null) => ({ uk, en });

const REQUEST = {
  id: 61719,
  code: 'W02453',
  name: text('Корпус', 'Case'),
  category: null,
  picture: 'a'.repeat(64),
  options: [{ name: text('Колір', 'Colour'), value: text('Чорний', 'Black') }],
  priority: 'urgent',
  highlight: 'orange',
  difficulty: 'easy',
  for_experienced: true,
  optimized: true,
  has_check_video: false,
  post_processing: false,
  plastic_return: false,
  quantity: 390,
  minimum: 130,
  reserved: 130,
  printed: 85,
  shipped: 0,
  deadline: '2099-01-05T10:00:00Z',
  created_at: '2026-12-01T10:00:00Z',
  region: 'Донецька область',
  locality: 'Билбасівка',
  country: 'ua',
  weight: 99,
  width: 78,
  length: 75,
  height: 146,
  colors: ['any'],
  nozzles: ['0.4', '0.6'],
  materials: ['PLA', 'PETG'],
  supports: false,
  note: text('УФ 1800'),
};

const DETAIL = {
  ...REQUEST,
  pictures: [
    { small: 'b'.repeat(64), large: 'a'.repeat(64) },
    { small: 'c'.repeat(64), large: 'd'.repeat(64) },
  ],
  files: [{ name: 'how.pdf', size: 1200, url: 'https://api.drukarmy.org.ua/rails/how.pdf' }],
  description_html: text(
    '<p onclick="window.__probe=1">Kept <strong>bold</strong></p><script>window.__probe=1</script>' +
      '<img src="https://elsewhere.test/x.png" onerror="window.__probe=1"><a href="https://elsewhere.test/a">guide</a>' +
      '<a href="javascript:alert(1)">bad</a>',
  ),
  product_html: text('<div class="trix-content">\n  \n</div>'),
  contribution_html: text(null),
  post_processing_html: text(null),
  variant_html: text(null),
  supports_weight: null,
  infill: '20',
  infill_type: 'Gyroid',
  layer_height: '0.2',
  walls: '4',
  top_layers: null,
  bottom_layers: null,
};

const CONNECTED = {
  connected: true,
  ended: false,
  name: 'Maker',
  code: 'ab12',
  connected_at: '2026-12-23T10:00:00Z',
  valid_until: null,
  pairing: null,
  pairing_expired: false,
};

let asked: URLSearchParams[] = [];
const lastList = () => asked.filter((search) => search.get('for_me') !== 'true').at(-1);

function drukarmy({ status = CONNECTED as object, forMe = [] as object[], refusal = null as null | [number, string, string] } = {}) {
  server.use(
    http.get('/api/v1/drukarmy/status', () => HttpResponse.json(status)),
    http.get('/api/v1/drukarmy/requests', ({ request }) => {
      const search = new URL(request.url).searchParams;
      asked.push(search);
      if (refusal) return HttpResponse.json({ detail: { error: refusal[1], message: refusal[2] } }, { status: refusal[0] });
      const items = search.get('for_me') === 'true' ? forMe : [REQUEST];
      return HttpResponse.json({ items, total: 250, page: Number(search.get('page')), pages: 11 });
    }),
    http.get('/api/v1/drukarmy/requests/filters', () =>
      HttpResponse.json({
        materials: [{ id: 3, name: 'ABS', count: 157 }],
        printer_types: [
          { name: 'FDM', count: 200, available: true },
          { name: 'SLA', count: null, available: false },
        ],
        regions: ['Донецька область'],
        counts: { engineering: 250, mockups: 9 },
      }),
    ),
    http.get('/api/v1/drukarmy/requests/61719', () => HttpResponse.json(DETAIL)),
  );
}

beforeEach(() => {
  asked = [];
  window.history.replaceState({}, '', '/model-sources?tab=drukarmy');
});

describe('DrukarmyTab', () => {
  it('shows a request with what a maker decides by', async () => {
    drukarmy();
    render(<DrukarmyTab />);

    const card = (await screen.findByRole('button', { name: 'Case' })).closest('article') as HTMLElement;
    for (const shown of ['W02453', '#61719', 'Colour: Black', 'УФ 1800', 'Urgent', 'PLA, PETG', '0.4, 0.6 mm', '78×75×146 mm', 'Any']) {
      expect(within(card).getByText(shown)).toBeInTheDocument();
    }
    expect(within(card).getByText('Билбасівка, Донецька область')).toBeInTheDocument();
    // 130 of them weigh 130 × 99 g.
    expect(within(card).getByText(/From 130 pcs · 12\.9/)).toBeInTheDocument();
    // Nothing shipped is no part of the bar; 85 printed, 45 taken, 260 left.
    expect(within(within(card).getByRole('list')).getAllByRole('listitem').map((part) => part.textContent)).toEqual(['85', '45', '260']);
    expect(screen.getByText('Requests found: 250')).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /^Mock-ups\s*9$/ })).toBeInTheDocument();
  });

  it('asks the server for the place in the address', async () => {
    window.history.replaceState(
      {},
      '',
      '/model-sources?tab=drukarmy&section=mockups&q=mine&sort=deadline_date&descending=false&page=3&material=3&material=5&region=X',
    );
    drukarmy();
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Case' });

    expect(asked).toHaveLength(1); // "for you" belongs to the first page
    const search = asked[0];
    expect(Object.fromEntries(search)).toMatchObject({ section: 'mockups', q: 'mine', sort: 'deadline_date', descending: 'false', page: '3' });
    expect(search.getAll('material')).toEqual(['3', '5']);
    expect(search.has('tab')).toBe(false);
    // What the address asks for can be switched off even when the section no longer offers it.
    expect(await screen.findByRole('checkbox', { name: '5' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'X' })).toBeChecked();
  });

  it('a search, a filter and a section start at the first page', async () => {
    window.history.replaceState({}, '', '/model-sources?tab=drukarmy&page=4');
    drukarmy();
    render(<DrukarmyTab />);

    fireEvent.click(await screen.findByRole('checkbox', { name: /ABS/ }));
    await waitFor(() => expect(lastList()?.getAll('material')).toEqual(['3']));
    expect(lastList()?.get('page')).toBe('1');

    fireEvent.change(screen.getByRole('searchbox'), { target: { value: ' case ' } });
    expect(lastList()?.has('q')).toBe(false); // typing is not a search yet
    fireEvent.submit(screen.getByRole('search'));
    await waitFor(() => expect(lastList()?.get('q')).toBe('case'));

    // Another section keeps the search and drops the filters.
    fireEvent.click(screen.getByRole('button', { name: /^Medical/ }));
    await waitFor(() => expect(lastList()?.get('section')).toBe('medical'));
    expect(lastList()?.get('q')).toBe('case');
    expect(lastList()?.has('material')).toBe(false);
    expect(new URLSearchParams(window.location.search).get('tab')).toBe('drukarmy');
  });

  it('a size goes to the address when the field is left, and only a number does', async () => {
    drukarmy();
    render(<DrukarmyTab />);
    const from = await screen.findByRole('textbox', { name: 'From' });
    fireEvent.change(from, { target: { value: 'big' } });
    fireEvent.blur(from);
    expect(from).toHaveValue('');
    fireEvent.change(from, { target: { value: '120' } });
    fireEvent.blur(from);
    await waitFor(() => expect(lastList()?.get('size_min')).toBe('120'));
    fireEvent.click(screen.getByRole('button', { name: 'Reset filters' }));
    await waitFor(() => expect(lastList()?.has('size_min')).toBe(false));
  });

  it('a printer the DrukArmy profile does not have cannot be asked for', async () => {
    drukarmy();
    render(<DrukarmyTab />);
    expect(await screen.findByRole('checkbox', { name: /SLA/ })).toBeDisabled();
    expect(screen.getByRole('checkbox', { name: /FDM/ })).toBeEnabled();
  });

  it('puts the requests for this person above the list', async () => {
    drukarmy({ forMe: [{ ...REQUEST, id: 7, name: text('Моє', 'Mine') }] });
    render(<DrukarmyTab />);
    const block = (await screen.findByRole('heading', { name: 'Requests for you' })).closest('section') as HTMLElement;
    expect(within(block).getByRole('button', { name: 'Mine' })).toBeInTheDocument();
  });

  it('opens a request, cleans its markup and links to the DrukArmy site', async () => {
    drukarmy();
    render(<DrukarmyTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Case' }));

    const dialog = await screen.findByRole('dialog');
    expect(new URLSearchParams(window.location.search).get('request')).toBe('61719');
    const kept = (await within(dialog).findByText('bold')).closest('div') as HTMLElement;
    expect(kept.querySelector('script, img, [onclick]')).toBeNull();
    const guide = within(kept).getByRole('link', { name: 'guide' });
    expect(guide).toHaveAttribute('target', '_blank');
    expect(guide).toHaveAttribute('rel', 'noopener noreferrer');
    expect(within(kept).getByText('bad')).not.toHaveAttribute('href');
    // A text with nothing in it has no heading either.
    expect(within(dialog).queryByText('About the product')).toBeNull();

    expect(within(dialog).getByText('20, Gyroid')).toBeInTheDocument();
    expect(within(dialog).getByRole('link', { name: /how\.pdf/ })).toHaveAttribute('href', 'https://api.drukarmy.org.ua/rails/how.pdf');
    expect(within(dialog).getByRole('link', { name: 'Open on DrukArmy' })).toHaveAttribute('href', 'https://app.drukarmy.org.ua/print-tasks/61719');

    const main = within(dialog).getByRole('img', { name: 'Case' });
    expect(main).toHaveAttribute('src', expect.stringContaining(`/drukarmy/pictures/${'a'.repeat(64)}`));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Show picture 2' }));
    expect(within(dialog).getByRole('img', { name: 'Case' })).toHaveAttribute('src', expect.stringContaining('d'.repeat(64)));
  });

  it.each([
    ['never connected', { ...CONNECTED, connected: false, connected_at: null }, /Connect your DrukArmy account/],
    ['ended', { ...CONNECTED, connected: false, ended: true }, /ended or was revoked/],
  ])('says where to connect: %s', async (_case, status, sentence) => {
    drukarmy({ status });
    render(<DrukarmyTab />);
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open connection settings' })).toHaveAttribute('href', '/settings?tab=network');
    expect(asked).toHaveLength(0);
  });

  it('a connection made before the right leads to Settings, any other refusal offers a retry', async () => {
    drukarmy({ refusal: [409, 'drukarmy_scope_missing', 'Connect it again.'] });
    const { unmount } = render(<DrukarmyTab />);
    expect(await screen.findByText('Connect it again.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open connection settings' })).toBeInTheDocument();
    unmount();

    drukarmy({ refusal: [409, 'drukarmy_printer_missing', 'No printer there.'] });
    render(<DrukarmyTab />);
    expect(await screen.findByRole('alert')).toHaveTextContent('No printer there.');
    drukarmy();
    fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Case' })).toBeInTheDocument();
  });
});
