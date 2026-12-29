import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronRight, CornerDownRight, Menu, Search, X } from 'lucide-react';
import {
  DEFAULT_SUB_PAGE,
  locationAnchor,
  visibleTree,
  type SettingsAccess,
  type SettingsPageId,
  type SettingsSubPage,
  type SettingsTreeNode,
} from './settingsTree';
import { displayText, firstHit, indexKeys, queryWords, searchTree, splitByWords, type TreeHit } from './settingsTreeSearch';
import { findTextElement, flash, flashCard, scrollAndHold, useDrawnSections, useInPageHighlight, useScrollSpy } from './useSettingsSections';

export interface SettingsLocation {
  page: SettingsPageId;
  sub?: SettingsSubPage;
}

/** Where a jump should land once the page has drawn it. */
export interface SettingsTarget {
  anchor?: string;
  text?: string;
  /** The anchor is one card of a list: ring it, for its neighbours look the same. */
  card?: boolean;
  nonce: number;
}

interface SettingsNavProps {
  access: SettingsAccess;
  location: SettingsLocation;
  /** Open a node: its page (and sub-page), then its section or text. */
  onNavigate: (node: SettingsTreeNode, text?: string) => void;
  /** The content the tree describes — read for drawn sections, scroll position and search marks. */
  contentRef: RefObject<HTMLElement | null>;
  target: SettingsTarget | null;
  onTargetReached: () => void;
  /** A count or a status dot beside a node, by node key. */
  badges?: Partial<Record<string, ReactNode>>;
}

const sameSub = (page: SettingsPageId, a: SettingsSubPage | undefined, b: SettingsSubPage | undefined) =>
  (a ?? DEFAULT_SUB_PAGE[page]) === (b ?? DEFAULT_SUB_PAGE[page]);

function Marked({ text, words }: { text: string; words: string[] }) {
  return (
    <>
      {splitByWords(text, words).map((part, index) =>
        part.match ? (
          <mark key={index} className="bg-yellow-400/30 text-inherit rounded-sm">
            {part.text}
          </mark>
        ) : (
          <span key={index}>{part.text}</span>
        ),
      )}
    </>
  );
}

export function SettingsNav({ access, location, onNavigate, contentRef, target, onTargetReached, badges }: SettingsNavProps) {
  const { t, i18n } = useTranslation();
  const [query, setQuery] = useState('');
  const [mobileOpen, setMobileOpen] = useState(false);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set([location.page]));
  const drawn = useDrawnSections(contentRef);
  const words = useMemo(() => queryWords(query), [query]);
  const searching = words.length > 0;

  // The page you are on stays open in the tree.
  useEffect(() => {
    setExpanded((previous) => {
      const keys = [location.page, ...(location.sub ? [`${location.page}/${location.sub}`] : [])];
      if (keys.every((key) => previous.has(key))) return previous;
      return new Set([...previous, ...keys]);
    });
  }, [location.page, location.sub]);

  const pageDrawn = drawn.ids.has(locationAnchor(location));
  const onCurrentPage = useCallback(
    (node: SettingsTreeNode) => node.page === location.page && sameSub(node.page, node.sub, location.sub),
    [location.page, location.sub],
  );

  // Gates first; then, on the page being shown, the sections it did not draw.
  const tree = useMemo(() => {
    const prune = (nodes: SettingsTreeNode[]): SettingsTreeNode[] =>
      nodes
        .filter((node) => node.kind !== 'section' || !pageDrawn || !onCurrentPage(node) || drawn.ids.has(node.anchor))
        .map((node) => (node.children ? { ...node, children: prune(node.children) } : node));
    return prune(visibleTree(access));
  }, [access, pageDrawn, onCurrentPage, drawn.ids]);

  const label = useCallback(
    (node: SettingsTreeNode) => t(node.labelKey, { defaultValue: node.labelFallback ?? node.labelKey }),
    [t],
  );

  // The texts inside each section, in the reader's language.
  const textsByAnchor = useMemo(() => {
    const cache = new Map<string, string[]>();
    return (anchor: string) => {
      let texts = cache.get(anchor);
      if (!texts) {
        const seen = new Set<string>();
        texts = [];
        for (const key of indexKeys(anchor)) {
          const value = t(key, { defaultValue: '' });
          if (typeof value !== 'string' || !value || value === key) continue;
          const text = displayText(value);
          const folded = text.toLocaleLowerCase();
          if (text.length < 3 || seen.has(folded)) continue;
          seen.add(folded);
          texts.push(text);
        }
        cache.set(anchor, texts);
      }
      return texts;
    };
    // The language is what changes the texts.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [t, i18n.language]);

  const hits = useMemo(
    () => (searching ? searchTree(tree, words, label, textsByAnchor) : []),
    [searching, tree, words, label, textsByAnchor],
  );

  useInPageHighlight(contentRef, words, drawn.version);

  // Sections of the page being shown, for knowing which one is on screen.
  const spyAnchors = useMemo(() => {
    const anchors: string[] = [];
    const collect = (nodes: SettingsTreeNode[]) => {
      for (const node of nodes) {
        if (node.kind === 'section' && onCurrentPage(node)) anchors.push(node.anchor);
        if (node.children) collect(node.children);
      }
    };
    collect(tree);
    return anchors;
  }, [tree, onCurrentPage]);
  const spied = useScrollSpy(spyAnchors, drawn.version);

  // A jump lands once its section (or text) is drawn — cards often wait for data.
  const endHold = useRef<() => void>(() => {});
  useEffect(() => () => endHold.current(), []);
  useEffect(() => {
    if (!target) return;
    const root = contentRef.current;
    if (!root) return;
    endHold.current();
    if (!target.anchor) {
      window.scrollTo({ top: 0 });
      onTargetReached();
      return;
    }
    const section = document.getElementById(target.anchor);
    if (!section) return;
    const exact = target.text ? findTextElement(section, target.text) : null;
    if (target.text && !exact && !drawn.ids.has(target.anchor)) return;
    const element = exact ?? section;
    endHold.current = scrollAndHold(root, element, exact ? 'center' : 'start');
    if (exact) flash(exact);
    else if (target.card) flashCard(section);
    onTargetReached();
  }, [target, drawn.version, drawn.ids, contentRef, onTargetReached]);

  const go = (node: SettingsTreeNode, text?: string) => {
    onNavigate(node, text);
    setMobileOpen(false);
  };

  const toggle = (key: string) =>
    setExpanded((previous) => {
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const isSelected = (node: SettingsTreeNode) => {
    if (node.kind === 'section') return onCurrentPage(node) && spied === node.anchor;
    return node.page === location.page && sameSub(node.page, node.sub, location.sub) && !spied;
  };
  const isCurrentPage = (node: SettingsTreeNode) =>
    node.kind === 'page' && node.page === location.page && sameSub(node.page, node.sub, location.sub);

  const rowClass = (selected: boolean, current: boolean) =>
    `flex-1 min-w-0 flex items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors ${
      selected
        ? 'bg-bambu-green/15 text-bambu-green'
        : current
          ? 'text-bambu-green hover:bg-bambu-dark-tertiary'
          : 'text-gray-700 dark:text-gray-300 hover:bg-bambu-dark-tertiary hover:text-gray-900 dark:hover:text-white'
    }`;

  const indent = (depth: number) => ({ paddingLeft: `${depth * 14}px` });

  const renderRow = (node: SettingsTreeNode, depth: number, open: boolean, hasChildren: boolean, content: ReactNode) => {
    const Icon = node.icon;
    return (
      <div className="flex items-center" style={indent(depth)}>
        {hasChildren && !searching ? (
          <button
            type="button"
            onClick={() => toggle(node.key)}
            aria-label={open ? t('settings.tree.collapse') : t('settings.tree.expand')}
            aria-expanded={open}
            className="w-5 h-5 shrink-0 flex items-center justify-center rounded text-bambu-gray hover:text-white"
          >
            <ChevronRight className={`w-3.5 h-3.5 transition-transform ${open ? 'rotate-90' : ''}`} />
          </button>
        ) : (
          <span className="w-5 shrink-0" aria-hidden="true" />
        )}
        <button
          type="button"
          onClick={() => go(node)}
          aria-current={isSelected(node) ? 'location' : undefined}
          aria-label={searching ? label(node) : undefined}
          className={rowClass(isSelected(node), isCurrentPage(node))}
          data-hint={label(node)}
        >
          {Icon && <Icon className="w-4 h-4 shrink-0" aria-hidden="true" />}
          <span className={`truncate ${node.kind === 'page' && depth === 0 ? 'font-medium' : ''}`}>{content}</span>
          {/* One slot width for every badge, so counts and dots share a centre line. */}
          {badges?.[node.key] && <span className="ml-auto flex w-6 shrink-0 justify-center">{badges[node.key]}</span>}
        </button>
      </div>
    );
  };

  const renderTree = (nodes: SettingsTreeNode[], depth: number): ReactNode =>
    nodes.map((node) => {
      const children = node.children ?? [];
      const open = expanded.has(node.key);
      return (
        <li key={node.key}>
          {renderRow(node, depth, open, children.length > 0, label(node))}
          {children.length > 0 && open && <ul>{renderTree(children, depth + 1)}</ul>}
        </li>
      );
    });

  const renderHits = (list: TreeHit[], depth: number): ReactNode =>
    list.map((hit) => (
      <li key={hit.node.key}>
        {renderRow(hit.node, depth, true, false, <Marked text={label(hit.node)} words={words} />)}
        {(hit.texts.length > 0 || hit.children.length > 0) && (
          <ul>
            {hit.texts.map((text) => (
              <li key={text} style={indent(depth + 1)} className="flex items-center">
                <span className="w-5 shrink-0" aria-hidden="true" />
                <button
                  type="button"
                  onClick={() => go(hit.node, text)}
                  data-hint={text}
                  aria-label={text}
                  className="flex-1 min-w-0 flex items-start gap-1.5 rounded-md px-2 py-1 text-left text-xs text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white"
                >
                  <CornerDownRight className="w-3 h-3 mt-0.5 shrink-0 opacity-60" aria-hidden="true" />
                  <span className="line-clamp-2">
                    <Marked text={text} words={words} />
                  </span>
                </button>
              </li>
            ))}
            {hit.moreTexts > 0 && (
              <li style={indent(depth + 1)} className="pl-7 py-0.5 text-xs text-bambu-gray/70">
                {t('settings.tree.moreMatches', { count: hit.moreTexts })}
              </li>
            )}
            {renderHits(hit.children, depth + 1)}
          </ul>
        )}
      </li>
    ));

  const currentLabel = useMemo(() => {
    const page = tree.find((node) => node.page === location.page);
    if (!page) return '';
    const sub = location.sub && location.sub !== DEFAULT_SUB_PAGE[location.page]
      ? page.children?.find((node) => node.kind === 'page' && node.sub === location.sub)
      : undefined;
    return sub ? `${label(page)} › ${label(sub)}` : label(page);
  }, [tree, location.page, location.sub, label]);

  const showTree = mobileOpen || searching;

  return (
    <nav aria-label={t('settings.tree.label')} className="flex flex-col gap-2 min-h-0">
      <div className="relative">
        <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray" aria-hidden="true" />
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Escape') setQuery('');
            if (event.key === 'Enter') {
              const first = firstHit(hits);
              if (first) go(first.node, first.text);
            }
          }}
          placeholder={t('settings.search.placeholder')}
          aria-label={t('settings.search.placeholder')}
          className="w-full bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg pl-9 pr-8 py-2 text-sm text-white placeholder-bambu-gray focus:outline-none focus:border-bambu-green [&::-webkit-search-cancel-button]:hidden"
        />
        {query && (
          <button
            type="button"
            onClick={() => setQuery('')}
            aria-label={t('settings.tree.clearSearch')}
            className="absolute right-2 top-1/2 -translate-y-1/2 p-1 rounded text-bambu-gray hover:text-white"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>

      {/* On a phone the tree folds away behind the page you are on. */}
      {!searching && (
        <button
          type="button"
          onClick={() => setMobileOpen((open) => !open)}
          aria-expanded={mobileOpen}
          className="lg:hidden flex items-center gap-2 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary px-3 py-2 text-sm text-white"
        >
          <Menu className="w-4 h-4 text-bambu-gray" aria-hidden="true" />
          <span className="truncate">{currentLabel}</span>
          <ChevronRight className={`w-4 h-4 ml-auto text-bambu-gray transition-transform ${mobileOpen ? 'rotate-90' : ''}`} />
        </button>
      )}

      <div
        className={`${showTree ? 'flex' : 'hidden'} lg:flex flex-col min-h-0 overflow-y-auto rounded-xl border border-bambu-dark-tertiary bg-bambu-dark-secondary p-1.5`}
      >
        {searching ? (
          hits.length ? (
            <ul>{renderHits(hits, 0)}</ul>
          ) : (
            <p className="px-3 py-2 text-sm text-bambu-gray">{t('settings.search.noResults')}</p>
          )
        ) : (
          <ul>{renderTree(tree, 0)}</ul>
        )}
      </div>
    </nav>
  );
}
