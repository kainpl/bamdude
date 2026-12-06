import { describe, expect, it } from 'vitest';
import type { SettingsTreeNode } from '../../../components/settings/tree/settingsTree';
import {
  displayText,
  firstHit,
  MAX_TEXT_HITS,
  queryWords,
  searchTree,
  splitByWords,
} from '../../../components/settings/tree/settingsTreeSearch';

const section = (anchor: string, labelKey: string, keywords?: string): SettingsTreeNode => ({
  key: anchor,
  kind: 'section',
  page: 'printing',
  anchor,
  labelKey,
  keywords,
});

const tree: SettingsTreeNode[] = [
  {
    key: 'printing',
    kind: 'page',
    page: 'printing',
    anchor: 'page-printing',
    labelKey: 'Printing',
    children: [section('card-queue', 'Queue & Scheduling', 'staggered'), section('card-macros', 'Macros')],
  },
  { key: 'network', kind: 'page', page: 'network', anchor: 'page-network', labelKey: 'Network' },
];

const texts: Record<string, string[]> = {
  'card-queue': ['Account for operator absence in forecasts', 'Staggered start', 'Delay between starts'],
  'card-macros': ['Swap macro on print end'],
  'page-network': ['External URL'],
};

const run = (query: string) => searchTree(tree, queryWords(query), (node) => node.labelKey, (anchor) => texts[anchor] ?? []);

describe('settings tree search', () => {
  it('finds a section by its name and keeps its page', () => {
    const hits = run('macros');
    expect(hits).toHaveLength(1);
    expect(hits[0].node.key).toBe('printing');
    expect(hits[0].self).toBe(false);
    expect(hits[0].children.map((hit) => hit.node.key)).toEqual(['card-macros']);
    expect(hits[0].children[0].self).toBe(true);
  });

  it('finds a setting by the text drawn inside a section', () => {
    const [page] = run('operator absence');
    const queue = page.children.find((hit) => hit.node.key === 'card-queue')!;
    expect(queue.self).toBe(false);
    expect(queue.texts).toEqual(['Account for operator absence in forecasts']);
  });

  it('needs every word, in one place', () => {
    expect(run('operator macro')).toEqual([]);
    expect(run('swap end').flatMap((hit) => hit.children).map((hit) => hit.node.key)).toEqual(['card-macros']);
  });

  it('searches by the extra words of a node', () => {
    const [page] = run('staggered');
    expect(page.children[0].self).toBe(true);
    expect(page.children[0].texts).toEqual(['Staggered start']);
  });

  it('ignores case and one-letter words', () => {
    expect(queryWords('  The A  QUEUE ')).toEqual(['the', 'queue']);
    expect(run('NETWORK')[0].node.key).toBe('network');
  });

  it('counts what it does not show', () => {
    const many = Array.from({ length: MAX_TEXT_HITS + 3 }, (_, index) => `Delay ${index}`);
    const hits = searchTree(tree, ['delay'], (node) => node.labelKey, (anchor) => (anchor === 'card-queue' ? many : []));
    const queue = hits[0].children[0];
    expect(queue.texts).toHaveLength(MAX_TEXT_HITS);
    expect(queue.moreTexts).toBe(3);
  });

  it('leads Enter to the first place, a node before its texts', () => {
    expect(firstHit(run('queue'))).toEqual({ node: tree[0].children![0] });
    expect(firstHit(run('absence'))).toEqual({ node: tree[0].children![0], text: 'Account for operator absence in forecasts' });
    expect(firstHit([])).toBeNull();
  });

  it('marks the words found', () => {
    expect(splitByWords('Staggered start', ['start'])).toEqual([
      { text: 'Staggered ', match: false },
      { text: 'start', match: true },
    ]);
  });

  it('reads a translation as it shows on screen', () => {
    expect(displayText('Repeat every {{hours}} <b>hours</b>\n now')).toBe('Repeat every … hours now');
  });
});
