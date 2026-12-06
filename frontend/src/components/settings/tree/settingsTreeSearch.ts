// Searching the Settings tree: by a node's name, its extra words, and the
// texts drawn inside it (setting names and descriptions, from the generated
// index, translated in the reader's language).

import type { SettingsTreeNode } from './settingsTree';
import searchIndex from './settingsSearchIndex.generated.json';

const INDEX = searchIndex as Record<string, string[]>;

/** Hits shown under one node before the rest are only counted. */
export const MAX_TEXT_HITS = 5;

export interface TreeHit {
  node: SettingsTreeNode;
  /** The node's own name or words matched. */
  self: boolean;
  /** Texts drawn inside this node (not inside a child node) that matched. */
  texts: string[];
  /** Matches beyond the ones in `texts`. */
  moreTexts: number;
  children: TreeHit[];
}

/** The words of a query, lower-cased; a word of one letter is ignored. */
export function queryWords(query: string): string[] {
  return query
    .toLocaleLowerCase()
    .split(/\s+/)
    .map((word) => word.trim())
    .filter((word) => word.length > 1 || /\d/.test(word));
}

export function matchesAll(text: string, words: string[]): boolean {
  if (!words.length) return false;
  const haystack = text.toLocaleLowerCase();
  return words.every((word) => haystack.includes(word));
}

/** The i18n keys of the texts inside one anchor. */
export function indexKeys(anchor: string): string[] {
  return INDEX[anchor] ?? [];
}

/** A translated text as it reads on screen: placeholders out, whitespace folded. */
export function displayText(text: string): string {
  return text
    .replace(/\{\{[^}]*\}\}/g, '…')
    .replace(/<[^>]+>/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * The tree cut down to what matches. A node stays when its name matches,
 * when a text inside it matches, or when a child stays.
 */
export function searchTree(
  nodes: SettingsTreeNode[],
  words: string[],
  label: (node: SettingsTreeNode) => string,
  texts: (anchor: string) => string[],
): TreeHit[] {
  const hits: TreeHit[] = [];
  for (const node of nodes) {
    const children = node.children ? searchTree(node.children, words, label, texts) : [];
    const self = matchesAll(`${label(node)} ${node.keywords ?? ''}`, words);
    const matched = texts(node.anchor).filter((text) => matchesAll(text, words));
    if (self || matched.length || children.length) {
      hits.push({
        node,
        self,
        texts: matched.slice(0, MAX_TEXT_HITS),
        moreTexts: Math.max(0, matched.length - MAX_TEXT_HITS),
        children,
      });
    }
  }
  return hits;
}

/** The first place a search leads to: depth first, a node before its texts. */
export function firstHit(hits: TreeHit[]): { node: SettingsTreeNode; text?: string } | null {
  for (const hit of hits) {
    if (hit.self) return { node: hit.node };
    if (hit.texts.length) return { node: hit.node, text: hit.texts[0] };
    const inner = firstHit(hit.children);
    if (inner) return inner;
  }
  return null;
}

/** Splits a text into plain and matched parts, for marking the words found. */
export function splitByWords(text: string, words: string[]): { text: string; match: boolean }[] {
  if (!words.length) return [{ text, match: false }];
  const lower = text.toLocaleLowerCase();
  const marks = new Array<boolean>(text.length).fill(false);
  for (const word of words) {
    let from = 0;
    while (from <= lower.length - word.length) {
      const at = lower.indexOf(word, from);
      if (at < 0) break;
      for (let i = at; i < at + word.length; i++) marks[i] = true;
      from = at + word.length;
    }
  }
  const parts: { text: string; match: boolean }[] = [];
  for (let i = 0; i < text.length; i++) {
    const last = parts[parts.length - 1];
    if (last && last.match === marks[i]) last.text += text[i];
    else parts.push({ text: text[i], match: marks[i] });
  }
  return parts;
}
