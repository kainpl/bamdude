/**
 * DrukArmy's print requests: the place lives in the address, the server is asked under the
 * same names, and nothing DrukArmy wrote runs here.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { focusManager } from '@tanstack/react-query';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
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
  options: [
    { name: text('Колір', 'Colour'), value: text('Чорний', 'Black') },
    { name: text('Кришка', 'Lid'), value: text('true') },
  ],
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
  deadline: '2020-01-05',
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
  infill_type: text('Гіроїд', 'Gyroid'),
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

const TAKING = ['drukarmy:auth', 'orders:create', 'products:create', 'products:update', 'library:upload'];
const person = (permissions: string[]) =>
  http.get('/api/v1/auth/me', () =>
    HttpResponse.json({ id: 2, username: 'maker', role: 'user', is_admin: false, is_active: true, groups: [], permissions }),
  );
const TAKEN = {
  take_id: 900, request_id: 61719, code: 'W02453', name: text('Корпус', 'Case'), options: [], reserved: 20, shipped: 0,
  minimum: null, deadline: null, materials: [], can_order: true, can_refuse: true, shipments: [],
};

let asked: URLSearchParams[] = [];
const lastList = () => asked.filter((search) => search.get('for_me') !== 'true').at(-1);

function drukarmy({
  status = CONNECTED as object,
  forMe = [] as object[],
  forMeTotal = 0,
  refusal = null as null | [number, string, string],
  takes = [] as object[],
} = {}) {
  server.use(
    http.get('/api/v1/drukarmy/status', () => HttpResponse.json(status)),
    http.get('/api/v1/drukarmy/requests', ({ request }) => {
      const search = new URL(request.url).searchParams;
      asked.push(search);
      if (refusal) return HttpResponse.json({ detail: { error: refusal[1], message: refusal[2] } }, { status: refusal[0] });
      const page = Number(search.get('page'));
      if (search.get('for_me') === 'true') return HttpResponse.json({ items: forMe, total: Math.max(forMeTotal, forMe.length), page, pages: 1 });
      return HttpResponse.json({ items: [REQUEST], total: 250, page, pages: 11 });
    }),
    http.get('/api/v1/drukarmy/requests/filters', () =>
      HttpResponse.json({
        materials: [{ id: 3, name: 'ABS', count: 157 }],
        regions: ['Донецька область'],
        counts: { engineering: 250, mockups: 9 },
      }),
    ),
    http.get('/api/v1/drukarmy/requests/61719', () => HttpResponse.json(DETAIL)),
    http.get('/api/v1/drukarmy/takes', () => HttpResponse.json(takes)),
    http.get('/api/v1/drukarmy/settings', () => HttpResponse.json({ kind: 'own', folder_id: null, path: 'PrintArmy' })),
  );
}

/** The end of the list, near the screen or far below it; the test DOM has no observer of its own. */
let endInSight = false;
const watching = new Set<() => void>();
class ListEnd {
  private readonly report: () => void;
  constructor(callback: IntersectionObserverCallback) {
    this.report = () => callback([{ isIntersecting: endInSight } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
  observe() {
    watching.add(this.report);
    queueMicrotask(() => watching.has(this.report) && this.report());
  }
  disconnect() {
    watching.delete(this.report);
  }
}
const scrollToEnd = () =>
  act(() => {
    endInSight = true;
    [...watching].forEach((report) => report());
  });
const listPages = () => asked.filter((search) => search.get('for_me') !== 'true').map((search) => search.get('page'));
/** Every page brings one request of its own, and `REQUEST` over again. */
const pagesOfTheirOwn = (pages: number) =>
  http.get('/api/v1/drukarmy/requests', ({ request }) => {
    const search = new URL(request.url).searchParams;
    if (search.get('for_me') === 'true') return undefined;
    asked.push(search);
    const page = Number(search.get('page'));
    return HttpResponse.json({ items: [REQUEST, { ...REQUEST, id: page, name: text('Інше', `Other ${page}`) }], total: 250, page, pages });
  });

beforeEach(() => {
  asked = [];
  endInSight = false;
  watching.clear();
  vi.stubGlobal('IntersectionObserver', ListEnd);
  window.history.replaceState({}, '', '/model-sources?tab=drukarmy');
});

afterEach(() => vi.unstubAllGlobals());

describe('DrukarmyTab', () => {
  it('shows a request with what a maker decides by', async () => {
    drukarmy();
    render(<DrukarmyTab />);

    const card = (await screen.findByRole('button', { name: 'Case' })).closest('article') as HTMLElement;
    for (const shown of ['W02453', '#61719', 'Colour: Black · Lid: Yes', 'УФ 1800', 'Urgent', 'High priority', 'PLA, PETG', '0.4, 0.6 mm', '78×75×146 mm', 'Any']) {
      expect(within(card).getByText(shown)).toBeInTheDocument();
    }
    expect(within(card).getByText('Билбасівка, Донецька область')).toBeInTheDocument();
    // A guide, not a limit: a day long gone looks like any other.
    expect(within(card).getByText(/^Needed around .*2020/)).not.toHaveAttribute('class');
    // 130 of them weigh 130 × 99 g.
    expect(within(card).getByText(/^Minimum batch: 130 pcs · 12\.9/)).toBeInTheDocument();
    // Nothing shipped is no part of the bar; 85 printed, 45 taken, 260 left.
    expect(within(within(card).getByRole('list')).getAllByRole('listitem').map((part) => part.textContent)).toEqual(['85', '45', '260']);
    expect(screen.getByText('Requests found: 250')).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /^Mock-ups\s*9$/ })).toBeInTheDocument();
  });

  it('asks the server for the place in the address', async () => {
    window.history.replaceState(
      {},
      '',
      '/model-sources?tab=drukarmy&section=mockups&q=mine&sort=deadline_date&descending=false&material=3&material=5&region=X',
    );
    drukarmy();
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Case' });

    expect(asked).toHaveLength(2); // the list and "for you", narrowed alike
    expect(asked.map((search) => search.get('for_me')).sort()).toEqual(['true', null].sort());
    for (const search of asked) expect(search.getAll('material')).toEqual(['3', '5']);
    const search = lastList() as URLSearchParams;
    expect(Object.fromEntries(search)).toMatchObject({ section: 'mockups', q: 'mine', sort: 'deadline_date', descending: 'false', page: '1' });
    expect(search.has('tab')).toBe(false);
    // What the address asks for can be switched off even when the section no longer offers it.
    expect(await screen.findByRole('checkbox', { name: '5' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'X' })).toBeChecked();
  });

  it('a search, a filter and a section start at the first page', async () => {
    drukarmy();
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Case' });
    scrollToEnd();
    await waitFor(() => expect(lastList()?.get('page')).toBe('2'));
    endInSight = false;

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

  it('an emptied search box shows the whole list again without Search', async () => {
    drukarmy();
    window.history.replaceState(null, '', '/model-sources?tab=drukarmy&q=case&material=3');
    render(<DrukarmyTab />);
    const box = await screen.findByRole('searchbox');
    expect(box).toHaveValue('case');
    await waitFor(() => expect(lastList()?.get('q')).toBe('case'));

    fireEvent.change(box, { target: { value: 'cas' } });
    expect(new URLSearchParams(window.location.search).get('q')).toBe('case');
    fireEvent.change(box, { target: { value: '' } });
    await waitFor(() => expect(lastList()?.has('q')).toBe(false));
    expect(lastList()?.getAll('material')).toEqual(['3']); // the filters stay
    expect(new URLSearchParams(window.location.search).has('q')).toBe(false);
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

  it('the weight of the minimum batch goes to the address, and nought is no weight', async () => {
    drukarmy();
    render(<DrukarmyTab />);
    const box = within(await screen.findByRole('group', { name: 'Minimum batch, g' })).getByRole('textbox');
    fireEvent.change(box, { target: { value: '0' } });
    fireEvent.blur(box);
    expect(box).toHaveValue('');
    fireEvent.change(box, { target: { value: '700' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    await waitFor(() => expect(lastList()?.get('batch_weight_max')).toBe('700'));
    expect(asked.filter((search) => search.get('batch_weight_max') === '700').map((search) => search.get('for_me')).sort()).toEqual(['true', null].sort());
  });

  describe('the filament left on the farm', () => {
    const left = (material: string, rgba: string, remaining_g: number) => ({
      material, rgba, remaining_g, subtype: null, brand: null, color_name: null, extra_colors: null, effect_type: null, count: 1,
    });
    const picker = () => screen.findByRole('combobox', { name: 'What my filament is enough for' });

    it('fills in the material, the colour and the weight in one step, and takes them back', async () => {
      drukarmy();
      server.use(
        http.get('/api/v1/spoolman/status', () => HttpResponse.json({ enabled: false, connected: false })),
        http.get('/api/v1/inventory/stats/by-color', () =>
          HttpResponse.json([left('ABS', '000000FF', 700.6), left('ABS', 'FFFFFFFF', 1700), left('PLA', '000000FF', 900)]),
        ),
      );
      render(<DrukarmyTab />);
      const pick = await picker();
      // The section asks for no PLA.
      expect(within(pick).getAllByRole('option').map((option) => option.textContent)).toEqual([
        'By the filament I have…', 'ABS – 2.4kg', 'ABS, white – 1.7kg', 'ABS, black – 700g',
      ]);

      asked = [];
      fireEvent.change(pick, { target: { value: 'ABS black' } });
      await waitFor(() => expect(lastList()?.get('batch_weight_max')).toBe('700'));
      expect(lastList()?.getAll('material')).toEqual(['3']);
      expect(lastList()?.getAll('color')).toEqual(['black', 'dark', 'any']);
      expect(asked).toHaveLength(2); // one place, not three: the list and "for you"
      expect(pick).toHaveDisplayValue('ABS, black – 700g');

      // All of it together: whatever the colour.
      fireEvent.change(pick, { target: { value: 'ABS ' } });
      await waitFor(() => expect(lastList()?.get('batch_weight_max')).toBe('2400'));
      expect(lastList()?.has('color')).toBe(false);

      fireEvent.change(pick, { target: { value: '' } });
      await waitFor(() => expect(lastList()?.has('batch_weight_max')).toBe(false));
      expect(lastList()?.has('material')).toBe(false);
    });

    it('counts the live spools of Spoolman when that is the inventory', async () => {
      drukarmy();
      const spool = { ...left('ABS', '000000FF', 0), label_weight: 1000, weight_used: 400, archived_at: null };
      server.use(
        http.get('/api/v1/spoolman/status', () => HttpResponse.json({ enabled: true, connected: true })),
        http.get('/api/v1/spoolman/inventory/spools', () =>
          HttpResponse.json([{ ...spool, id: 1 }, { ...spool, id: 2, archived_at: '2026-12-01T00:00:00Z' }]),
        ),
      );
      render(<DrukarmyTab />);
      expect(within(await picker()).getAllByRole('option').map((option) => option.textContent)).toEqual([
        'By the filament I have…', 'ABS – 600g', 'ABS, black – 600g',
      ]);
    });
  });

  it('offers each model of the farm once, and asks for what fits it', async () => {
    drukarmy();
    const printer = { is_active: true, archived: false };
    server.use(
      http.get('/api/v1/printers/', () =>
        HttpResponse.json([
          { ...printer, id: 1, model: 'P1S' },
          { ...printer, id: 2, model: 'A1 Mini' },
          { ...printer, id: 3, model: 'P1S' },
          { ...printer, id: 4, model: null },
          { ...printer, id: 5, model: 'H2D', archived: true },
          { ...printer, id: 6, model: 'X1C', is_active: false },
        ]),
      ),
    );
    render(<DrukarmyTab />);
    const group = await screen.findByRole('group', { name: 'Fits a printer' });
    expect(within(group).getAllByRole('checkbox').map((box) => box.closest('label')?.textContent)).toEqual(['A1 Mini', 'P1S']);
    fireEvent.click(within(group).getByRole('checkbox', { name: 'P1S' }));
    await waitFor(() => expect(lastList()?.getAll('printer_model')).toEqual(['P1S']));
  });

  it('puts the requests for this person above the list', async () => {
    drukarmy({ forMe: [{ ...REQUEST, id: 7, name: text('Моє', 'Mine') }] });
    render(<DrukarmyTab />);
    const block = (await screen.findByRole('heading', { name: 'Requests for you' })).closest('section') as HTMLElement;
    expect(within(block).getByRole('button', { name: 'Mine' })).toBeInTheDocument();
  });

  it('does not repeat them in the list, however far it is scrolled, and asks for them once', async () => {
    drukarmy({ forMe: [REQUEST] });
    server.use(pagesOfTheirOwn(3));
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Other 1' });
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Case' })).toHaveLength(1));
    scrollToEnd();
    await screen.findByRole('button', { name: 'Other 3' });
    const block = screen.getByRole('heading', { name: 'Requests for you' }).closest('section') as HTMLElement;
    expect(screen.getAllByRole('button', { name: 'Case' })).toEqual([within(block).getByRole('button', { name: 'Case' })]);
    expect(asked.filter((search) => search.get('for_me') === 'true')).toHaveLength(1);
  });

  it('grows while its end is near the screen, up to the last page, every request once', async () => {
    drukarmy();
    server.use(pagesOfTheirOwn(3));
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Other 1' });
    await waitFor(() => expect(watching.size).toBe(1));
    expect(listPages()).toEqual(['1']); // the end is far below

    scrollToEnd();
    await screen.findByRole('button', { name: 'Other 3' });
    await waitFor(() => expect(watching.size).toBe(0));
    expect(listPages()).toEqual(['1', '2', '3']);
    for (const name of ['Case', 'Other 1', 'Other 2', 'Other 3']) expect(screen.getAllByRole('button', { name })).toHaveLength(1);
  });

  it('a next page that did not arrive is asked for again only by Retry', async () => {
    drukarmy();
    server.use(pagesOfTheirOwn(2));
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Other 1' });
    server.use(
      http.get('/api/v1/drukarmy/requests', ({ request }) => {
        asked.push(new URL(request.url).searchParams);
        return HttpResponse.json({ detail: { error: 'drukarmy_unreachable', message: 'No answer.' } }, { status: 502 });
      }),
    );
    scrollToEnd();
    expect(await screen.findByRole('alert')).toHaveTextContent('No answer.');
    expect(screen.getByRole('button', { name: 'Other 1' })).toBeInTheDocument();
    expect(watching.size).toBe(0);
    expect(listPages()).toEqual(['1', '2']);

    server.use(pagesOfTheirOwn(2));
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Other 2' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(listPages()).toEqual(['1', '2', '2']); // what is on screen is not read again
  });

  it('says when there are more of them than DrukArmy gives at once', async () => {
    drukarmy({ forMe: [{ ...REQUEST, id: 7 }], forMeTotal: 60 });
    render(<DrukarmyTab />);
    expect(await screen.findByText('1 of 60 shown, the rest are in the list below')).toBeInTheDocument();
  });

  it('an address typed by hand asks for nothing the server refuses', async () => {
    window.history.replaceState(
      {},
      '',
      '/model-sources?tab=drukarmy&section=x&sort=y&color=pink&color=black&nozzle=9&material=a&size_min=1e9&region=a,b',
    );
    drukarmy();
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Case' });
    expect(lastList()?.toString()).toBe('section=engineering&sort=priority&descending=true&color=black&page=1');
  });

  it('a search that finds nothing says so', async () => {
    drukarmy();
    server.use(http.get('/api/v1/drukarmy/requests', () => HttpResponse.json({ items: [], total: 0, page: 1, pages: 1 })));
    render(<DrukarmyTab />);
    expect(await screen.findByText(/No requests match/)).toBeInTheDocument();
  });

  it('says that more filters are coming while DrukArmy counts them', async () => {
    drukarmy();
    let arrive = () => {};
    const counted = new Promise<void>((resolve) => (arrive = resolve));
    server.use(
      http.get('/api/v1/drukarmy/requests/filters', async () => {
        await counted;
        return undefined;
      }),
    );
    render(<DrukarmyTab />);
    const panel = await screen.findByRole('complementary', { name: 'Filters' });
    expect(await within(panel).findByText('Loading...')).toBeInTheDocument();
    arrive();
    expect(await within(panel).findByRole('checkbox', { name: /ABS/ })).toBeInTheDocument();
    expect(within(panel).queryByText('Loading...')).toBeNull();
  });

  it('filters and requests for you that did not arrive say so, and one Retry brings both', async () => {
    drukarmy();
    const down = () => HttpResponse.json({ detail: { error: 'drukarmy_unreachable', message: 'No answer.' } }, { status: 502 });
    server.use(
      http.get('/api/v1/drukarmy/requests/filters', down),
      http.get('/api/v1/drukarmy/requests', ({ request }) =>
        new URL(request.url).searchParams.get('for_me') === 'true' ? down() : undefined,
      ),
    );
    window.history.replaceState({}, '', '/model-sources?tab=drukarmy&material=3');
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Case' });
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2));
    // What narrows the list stays in sight, under its number.
    expect(screen.getByRole('checkbox', { name: '3' })).toBeChecked();

    drukarmy();
    fireEvent.click(screen.getAllByRole('button', { name: 'Retry' })[0]);
    expect(await screen.findByRole('checkbox', { name: /ABS/ })).toBeChecked();
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  it('a list on screen outlives a read that failed', async () => {
    drukarmy();
    render(<DrukarmyTab />);
    await screen.findByRole('button', { name: 'Case' });
    const picture = document.querySelector('article img') as HTMLImageElement;
    fireEvent.error(picture);
    expect(document.querySelector('article img')).toBeNull();

    drukarmy({ refusal: [502, 'drukarmy_unreachable', 'No answer.'] });
    fireEvent.submit(screen.getByRole('search')); // the same words: ask again
    expect(await screen.findByRole('alert')).toHaveTextContent('No answer.');
    expect(screen.getByRole('button', { name: 'Case' })).toBeInTheDocument();

    drukarmy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    // An answer read anew gives a picture that failed another try.
    await waitFor(() => expect(document.querySelector('article img')).not.toBeNull());
  });

  it('an open request that is gone is not shown as current', async () => {
    drukarmy();
    render(<DrukarmyTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Case' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('20%, Gyroid');
    server.use(
      http.get('/api/v1/drukarmy/requests/61719', () =>
        HttpResponse.json({ detail: { error: 'drukarmy_request_gone', message: 'Closed.' } }, { status: 404 }),
      ),
    );
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Closed.');
    expect(within(dialog).queryByText('20%, Gyroid')).toBeNull();
    focusManager.setFocused(undefined);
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

    expect(within(dialog).getByText('20%, Gyroid')).toBeInTheDocument();
    expect(within(dialog).getByRole('link', { name: /how\.pdf/ })).toHaveAttribute('href', 'https://api.drukarmy.org.ua/rails/how.pdf');
    expect(within(dialog).getByRole('link', { name: 'Open on PrintArmy' })).toHaveAttribute('href', 'https://app.drukarmy.org.ua/print-tasks/61719');

    const main = within(dialog).getByRole('img', { name: 'Case' });
    expect(main).toHaveAttribute('src', expect.stringContaining(`/drukarmy/pictures/${'a'.repeat(64)}`));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Show picture 2' }));
    expect(within(dialog).getByRole('img', { name: 'Case' })).toHaveAttribute('src', expect.stringContaining('d'.repeat(64)));
  });

  it('offers to take an open request, and shows what was taken and not ordered', async () => {
    server.use(person(TAKING));
    drukarmy({ takes: [TAKEN] });
    render(<DrukarmyTab />);
    expect(await screen.findByRole('region', { name: 'Taken by you: 1 without an order' })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Case' }));
    const request = await screen.findByRole('dialog', { name: 'Case' });
    fireEvent.click(await within(request).findByRole('button', { name: 'Take to print' }));
    expect(await screen.findByRole('dialog', { name: 'Take to print' })).toHaveTextContent('W02453 Case · Black, Lid: Yes');
    // The site keeps its place beside it.
    expect(within(request).getByRole('link', { name: 'Open on PrintArmy' })).toBeInTheDocument();
  });

  it.each([
    ['in the international section', 'international', TAKING],
    ...TAKING.slice(1).map((right): [string, string, string[]] => [`without ${right}`, 'engineering', TAKING.filter((other) => other !== right)]),
  ])('does not offer it %s', async (_case, section, rights) => {
    server.use(person(rights));
    drukarmy();
    window.history.replaceState({}, '', `/model-sources?tab=drukarmy&section=${section}&request=61719`);
    render(<DrukarmyTab />);
    const request = await screen.findByRole('dialog', { name: 'Case' });
    expect(within(request).getByRole('link', { name: 'Open on PrintArmy' })).toBeInTheDocument();
    expect(within(request).queryByRole('button', { name: 'Take to print' })).toBeNull();
  });

  it('does not say twice that DrukArmy cannot be reached', async () => {
    drukarmy({ refusal: [502, 'drukarmy_unreachable', 'No answer.'] });
    server.use(
      http.get('/api/v1/drukarmy/takes', () => {
        return HttpResponse.json({ detail: { error: 'drukarmy_unreachable', message: 'No answer.' } }, { status: 502 });
      }),
    );
    render(<DrukarmyTab />);
    await screen.findByRole('alert');
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.getAllByRole('alert')).toHaveLength(1);
  });

  it.each([
    ['never connected', { ...CONNECTED, connected: false, connected_at: null }, /Connect your PrintArmy account/],
    ['ended', { ...CONNECTED, connected: false, ended: true }, /ended or was revoked/],
  ])('says where to connect: %s', async (_case, status, sentence) => {
    drukarmy({ status });
    render(<DrukarmyTab />);
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open connection settings' })).toHaveAttribute('href', '/settings?tab=network#card-drukarmy');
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
