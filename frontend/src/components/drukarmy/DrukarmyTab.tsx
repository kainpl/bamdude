import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertCircle, ArrowDown, ArrowUp, Loader2, Search, Settings, SlidersHorizontal } from 'lucide-react';

import { api, ApiError, type DrukArmyRequest, type DrukArmySection } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import type { DateFormat } from '../../utils/date';
import { DrukarmyLogo } from '../BrandIcons';
import { Button } from '../Button';
import { Card, CardContent } from '../Card';
import { FailureNote } from '../FailureNote';
import { LoadingBlock } from '../LoadingBlock';
import { Select } from '../Select';
import { RequestCard } from './RequestCard';
import { chosenFilters, FILTER_KEYS } from './filterKeys';
import { RequestFilters } from './RequestFilters';
import { RequestModal } from './RequestModal';
import { UntakenOrders } from './UntakenOrders';

const SECTIONS: DrukArmySection[] = ['engineering', 'medical', 'mockups', 'international', 'quality'];
const SORTS = ['priority', 'created_at', 'progress', 'deadline_date'] as const;
/** The route's own cap on the search words. */
const SEARCH_MAX = 200;
/** How far below the screen the end of the list may still be when the next requests are asked for. */
const NEAR_END = '800px 0px';
/** DrukArmy itself answers from a cache of ten minutes. */
const FRESH_MS = 5 * 60 * 1000;
/** Refusals only a new connection cures. */
const CONNECT_AGAIN = ['drukarmy_not_connected', 'drukarmy_ended', 'drukarmy_scope_missing'];

/** A whole number above zero out of an address, or null. */
function numberFrom(raw: string | null): number | null {
  return raw && /^[1-9][0-9]{0,14}$/.test(raw) ? Number(raw) : null;
}

/** Why there is nothing to show, and where the account is connected. */
function ConnectNote({ text }: { text: string }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  return (
    <Card>
      <CardContent className="py-8 flex flex-col items-center text-center gap-2">
        <AlertCircle className="w-8 h-8 text-bambu-gray" />
        <p className="text-white">{text}</p>
        {hasPermission('settings:read') && (
          <Link to="/settings?tab=network#card-drukarmy" className="inline-flex items-center gap-2 text-sm text-bambu-green hover:underline mt-2">
            <Settings className="w-4 h-4" />
            {t('drukarmyRequests.openSettings')}
          </Link>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * DrukArmy's print requests open to the person whose account is connected: their sections,
 * search and filters, and a request's details. The list grows as it is scrolled.
 * What the person took and has no order for stands above it.
 *
 * The place lives in the address, under the names the server takes: a reload, Back and a
 * shared link keep the section, the search, the filters and the open request.
 */
export function DrukarmyTab() {
  const { t, i18n } = useTranslation();
  const [address, setAddress] = useSearchParams();
  const section = SECTIONS.find((id) => id === address.get('section')) ?? 'engineering';
  const query = (address.get('q') ?? '').trim().slice(0, SEARCH_MAX);
  const sort = SORTS.find((id) => id === address.get('sort')) ?? 'priority';
  const ascending = address.get('descending') === 'false';
  const chosen = chosenFilters(address);
  const openId = numberFrom(address.get('request'));

  /** Another place: what is empty leaves the address. */
  const goTo = (place: Record<string, string | string[] | null>) =>
    setAddress((previous) => {
      const next = new URLSearchParams(previous);
      for (const [key, value] of Object.entries(place)) {
        next.delete(key);
        for (const entry of Array.isArray(value) ? value : [value]) if (entry) next.append(key, entry);
      }
      return next;
    });

  const [searchInput, setSearchInput] = useState(query);
  useEffect(() => setSearchInput(query), [query]);
  const [filtersOpen, setFiltersOpen] = useState(false);

  const search = new URLSearchParams({ section, sort, descending: String(!ascending) });
  if (query) search.set('q', query);
  for (const key of FILTER_KEYS) for (const value of chosen[key]) search.append(key, value);
  const filterCount = FILTER_KEYS.reduce((sum, key) => sum + chosen[key].length, 0);

  const status = useQuery({ queryKey: ['drukarmyStatus'], queryFn: api.drukarmyStatus });
  const preferences = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const dateFormat = (preferences.data?.date_format ?? 'system') as DateFormat;
  // Another account, or the same one connected anew, is another list.
  const connection = status.data?.connected ? status.data.connected_at ?? 'connected' : null;
  const read = { enabled: connection !== null, retry: false, staleTime: FRESH_MS } as const;
  const requests = useInfiniteQuery({
    ...read,
    queryKey: ['drukarmyRequests', connection, search.toString()],
    queryFn: ({ pageParam }) => {
      const part = new URLSearchParams(search);
      part.set('page', String(pageParam));
      return api.drukarmyRequests(part);
    },
    initialPageParam: 1,
    getNextPageParam: (last) => (last.page < last.pages ? last.page + 1 : undefined),
    placeholderData: keepPreviousData,
  });
  const mineSearch = new URLSearchParams(search);
  mineSearch.set('for_me', 'true');
  const forMe = useQuery({
    ...read,
    queryKey: ['drukarmyRequests', connection, mineSearch.toString()],
    queryFn: () => api.drukarmyRequests(mineSearch),
  });
  const filters = useQuery({
    ...read,
    queryKey: ['drukarmyRequestFilters', connection, section],
    queryFn: () => api.drukarmyRequestFilters(section),
    placeholderData: keepPreviousData,
  });

  // Watched anew after every page: an end still in sight asks for the next, a refused one waits for Retry.
  const listEnd = useRef<HTMLDivElement>(null);
  const { fetchNextPage } = requests;
  const loaded = requests.data?.pages.length;
  const canGrow = requests.hasNextPage && !requests.isFetching && !requests.isError && !requests.isPlaceholderData;
  useEffect(() => {
    if (!canGrow || !listEnd.current || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) void fetchNextPage({ cancelRefetch: false });
      },
      { rootMargin: NEAR_END },
    );
    observer.observe(listEnd.current);
    return () => observer.disconnect();
  }, [canGrow, loaded, fetchNextPage]);

  if (status.data === undefined) {
    return status.isError && !status.isFetching ? (
      <FailureNote text={status.error.message} onRetry={() => void status.refetch()} />
    ) : (
      <LoadingBlock label={t('common.loading')} />
    );
  }
  if (connection === null) {
    return <ConnectNote text={t(status.data.ended ? 'drukarmyRequests.ended' : 'drukarmyRequests.notConnected')} />;
  }
  const refused = requests.error;
  if (refused instanceof ApiError && CONNECT_AGAIN.includes(refused.code ?? '')) return <ConnectNote text={refused.message} />;

  const submitSearch = (event: FormEvent) => {
    event.preventDefault();
    const words = searchInput.trim();
    if (words === query) void requests.refetch();
    else goTo({ q: words });
  };
  // Typing is not a search yet, an emptied box is: it shows the whole list again.
  const typeSearch = (text: string) => {
    setSearchInput(text);
    if (!text && query) goTo({ q: null });
  };
  const failed = (query: { isError: boolean; isFetching: boolean }) => query.isError && !query.isFetching;
  /** One Retry asks again for everything that failed. */
  const askAgain = () => {
    if (requests.isFetchNextPageError) void fetchNextPage();
    else if (requests.isError) void requests.refetch();
    for (const query of [forMe, filters]) if (query.isError) void query.refetch();
  };
  // Six cards in a row at most: none is narrower than a sixth of the row (6.01 leaves room for rounding).
  const cards = (items: DrukArmyRequest[], readAt: number) => (
    <div className="grid gap-4 grid-cols-[repeat(auto-fill,minmax(max(min(100%,16rem),calc((100%-5rem)/6.01)),1fr))]">
      {items.map((request) => (
        <RequestCard key={request.id} request={request} readAt={readAt} dateFormat={dateFormat} onOpen={() => goTo({ request: String(request.id) })} />
      ))}
    </div>
  );
  const mine = forMe.data?.items ?? [];
  // One note is enough when nothing answered.
  const mineFailed = failed(forMe) && !requests.isError;
  const total = requests.data?.pages.at(-1)?.total;
  // Every request once: DrukArmy's list may move between two reads, and, as on its own site,
  // what is meant for this person stands above and is not repeated.
  const listed = new Map(requests.data?.pages.flatMap(({ items }) => items).map((request) => [request.id, request]));
  for (const { id } of mine) listed.delete(id);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap sm:flex-nowrap items-center gap-x-4 gap-y-2">
        {i18n.language.startsWith('uk') && <DrukarmyLogo className="h-11 w-auto shrink-0 text-white" />}
        <p className="text-bambu-gray">{t('drukarmyRequests.intro')}</p>
      </div>
      <UntakenOrders connection={connection} silent={requests.isError} />
      <div role="group" aria-label={t('drukarmyRequests.sections.title')} className="flex flex-wrap gap-2">
        {SECTIONS.map((id) => {
          const count = filters.data?.counts[id];
          return (
            <button
              key={id}
              type="button"
              aria-pressed={id === section}
              // The filters of one section say nothing about another: only the search goes along.
              onClick={() => id !== section && goTo({ ...Object.fromEntries(FILTER_KEYS.map((key) => [key, null])), section: id })}
              className={`px-3 py-1.5 rounded-lg border text-sm transition-colors ${
                id === section
                  ? 'bg-bambu-green border-bambu-green text-white'
                  : 'bg-bambu-dark-secondary border-bambu-dark-tertiary text-bambu-gray hover:text-white'
              }`}
            >
              {t(`drukarmyRequests.sections.${id}`)}
              {count !== undefined && <span className="ml-1.5 opacity-80">{count}</span>}
            </button>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <form onSubmit={submitSearch} className="flex flex-1 min-w-64 max-w-xl items-center gap-2" role="search">
          <div className="relative flex-1 min-w-0">
            <Search className="w-4 h-4 text-bambu-gray absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="search"
              value={searchInput}
              maxLength={SEARCH_MAX}
              onChange={(event) => typeSearch(event.target.value)}
              placeholder={t('drukarmyRequests.searchPlaceholder')}
              aria-label={t('drukarmyRequests.searchLabel')}
              className="w-full pl-9 pr-3 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:border-bambu-green focus:outline-none"
            />
          </div>
          <Button type="submit" variant="secondary">{t('drukarmyRequests.search')}</Button>
        </form>
        <Select value={sort} onChange={(event) => goTo({ sort: event.target.value })} aria-label={t('drukarmyRequests.sort.title')} className="min-w-0">
          {SORTS.map((id) => (
            <option key={id} value={id}>
              {t(`drukarmyRequests.sort.${id}`)}
            </option>
          ))}
        </Select>
        <Button
          variant="outline"
          onClick={() => goTo({ descending: ascending ? null : 'false' })}
          aria-label={t(ascending ? 'drukarmyRequests.sort.ascending' : 'drukarmyRequests.sort.descending')}
          data-hint={t(ascending ? 'drukarmyRequests.sort.ascending' : 'drukarmyRequests.sort.descending')}
        >
          {ascending ? <ArrowUp className="w-4 h-4" /> : <ArrowDown className="w-4 h-4" />}
        </Button>
        <Button variant="outline" onClick={() => setFiltersOpen(!filtersOpen)} aria-expanded={filtersOpen} className="lg:hidden">
          <SlidersHorizontal className="w-4 h-4" />
          {filterCount > 0 ? t('drukarmyRequests.filters.titleCount', { count: filterCount }) : t('drukarmyRequests.filters.title')}
        </Button>
      </div>

      <div className="flex flex-col lg:flex-row items-stretch lg:items-start gap-4">
        <aside aria-label={t('drukarmyRequests.filters.title')} className={`${filtersOpen ? '' : 'hidden'} lg:block lg:w-60 shrink-0 space-y-3`}>
          {failed(filters) && !requests.isError && <FailureNote text={filters.error?.message ?? ''} onRetry={askAgain} />}
          <RequestFilters
            available={filters.data}
            loading={filters.isLoading || filters.isPlaceholderData}
            chosen={chosen}
            onChange={goTo}
            onReset={() => goTo(Object.fromEntries(FILTER_KEYS.map((key) => [key, null])))}
          />
        </aside>
        <div className="flex-1 min-w-0 space-y-4">
          {(mine.length > 0 || mineFailed) && (
            <section className="rounded-lg border border-bambu-green p-3 space-y-3">
              <h2 className="text-white font-medium" data-hint={t('drukarmyRequests.forYouHint')}>{t('drukarmyRequests.forYou')}</h2>
              {mineFailed && <FailureNote text={forMe.error?.message ?? ''} onRetry={askAgain} />}
              {forMe.data && forMe.data.total > mine.length && (
                <p className="text-sm text-bambu-gray">{t('drukarmyRequests.forYouPart', { shown: mine.length, total: forMe.data.total })}</p>
              )}
              {cards(mine, forMe.dataUpdatedAt)}
            </section>
          )}
          <p role="status" className="flex items-center gap-2 text-sm text-bambu-gray min-h-5">
            {total !== undefined && t('drukarmyRequests.found', { count: total })}
            {requests.isFetching && !requests.isFetchingNextPage && <Loader2 className="w-4 h-4 animate-spin" />}
          </p>
          {failed(requests) && !requests.isFetchNextPageError && <FailureNote text={requests.error?.message ?? ''} onRetry={askAgain} />}
          {total !== undefined && (
            <div className={requests.isPlaceholderData ? 'opacity-60' : undefined}>
              {cards([...listed.values()], requests.dataUpdatedAt)}
              {total === 0 && <p className="text-bambu-gray">{t('drukarmyRequests.nothing')}</p>}
            </div>
          )}
          <div ref={listEnd} className="flex justify-center">
            {requests.isFetchingNextPage && <Loader2 className="w-6 h-6 animate-spin text-bambu-gray" />}
            {failed(requests) && requests.isFetchNextPageError && <FailureNote text={requests.error?.message ?? ''} onRetry={askAgain} />}
          </div>
        </div>
      </div>
      {openId !== null && <RequestModal key={openId} id={openId} connection={connection} forAbroad={section === 'international'} dateFormat={dateFormat} onClose={() => goTo({ request: null })} />}
    </div>
  );
}
