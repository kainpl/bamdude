// @vitest-environment node
/**
 * The Settings tree is a hand-written map of a page written elsewhere. Nothing
 * ties the two together at compile time, so this does:
 *
 * - every place the tree names is drawn by the settings sources (an anchor
 *   nobody renders is a tree entry that leads nowhere);
 * - every card the sources give an anchor is in the tree, or listed below with
 *   the reason it is not (a card left out cannot be found by the search);
 * - every label exists in both locales;
 * - the search index is current with the sources (`npm run settings:index`).
 */

import { execFileSync } from 'node:child_process';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/locales/en';
import uk from '../../../i18n/locales/uk';
import { SETTINGS_TREE, walkTree, type SettingsTreeNode } from '../../../components/settings/tree/settingsTree';

const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), '../../../..');
const script = resolve(frontendDir, 'scripts/settings-search-index.mjs');

/** Cards with an anchor that the tree leaves out on purpose. */
const UNLISTED: Record<string, string> = {
  'card-camera-tokens-pointer': 'a pointer on API Keys to the Camera page, where the tokens are',
  'card-oidc': 'the only card of the SSO / OIDC sub-page, which the tree names',
  'card-oidc-empty': 'the empty state of the same card',
  'card-mfa-encryption': 'the only card of the Security sub-page, which the tree names',
  'card-wled': 'the WLED page is one leaf in the tree',
};

function nodes(): SettingsTreeNode[] {
  const all: SettingsTreeNode[] = [];
  walkTree(SETTINGS_TREE, (node) => all.push(node));
  return all;
}

function lookup(locale: unknown, key: string): unknown {
  return key.split('.').reduce<unknown>((value, part) => (value as Record<string, unknown> | undefined)?.[part], locale);
}

describe('settings tree', () => {
  const drawn: string[] = JSON.parse(execFileSync(process.execPath, [script, '--anchors'], { encoding: 'utf8' }));

  it('names only places the settings sources draw', () => {
    const missing = nodes()
      .map((node) => node.anchor)
      .filter((anchor) => !drawn.includes(anchor));
    expect(missing, 'tree anchors with no element carrying that id').toEqual([]);
  });

  it('names every card the sources give an anchor', () => {
    const named = new Set(nodes().map((node) => node.anchor));
    const left = drawn.filter((anchor) => anchor.startsWith('card-') && !named.has(anchor) && !(anchor in UNLISTED));
    expect(left, 'cards missing from SETTINGS_TREE (add them, or to UNLISTED with a reason)').toEqual([]);
  });

  it('has one node per key and per anchor', () => {
    const all = nodes();
    expect(new Set(all.map((node) => node.key)).size).toBe(all.length);
    expect(new Set(all.map((node) => node.anchor)).size).toBe(all.length);
  });

  it('labels every node in both locales', () => {
    for (const node of nodes()) {
      expect(typeof lookup(en, node.labelKey), `${node.labelKey} in en`).toBe('string');
      expect(typeof lookup(uk, node.labelKey), `${node.labelKey} in uk`).toBe('string');
    }
  });

  it('ships a search index current with the sources', () => {
    let failure = '';
    try {
      execFileSync(process.execPath, [script, '--check'], { encoding: 'utf8', stdio: 'pipe' });
    } catch (error) {
      failure = String((error as { stderr?: string }).stderr ?? error);
    }
    expect(failure).toBe('');
  });
});
