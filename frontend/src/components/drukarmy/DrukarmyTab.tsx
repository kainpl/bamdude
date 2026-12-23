import { useEffect, useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertCircle, ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Loader2, Search, Settings, SlidersHorizontal } from 'lucide-react';

import { api, ApiError, type DrukArmyRequest, type DrukArmySection } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import type { DateFormat } from '../../utils/date';
import { Button } from '../Button';
import { Card, CardContent } from '../Card';
import { FailureNote } from '../FailureNote';
import { LoadingBlock } from '../LoadingBlock';
import { Select } from '../Select';
import { RequestCard } from './RequestCard';
import { FILTER_KEYS, RequestFilters, type FilterKey } from './RequestFilters';
import { RequestModal } from './RequestModal';

const SECTIONS: DrukArmySection[] = ['engineering', 'medical', 'mockups', 'international', 'quality'];
const SORTS = ['priority', 'created_at', 'progress', 'deadline_date'] as const;
/** The route's own cap on the search words. */
const SEARCH_MAX = 200;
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
          <Link to="/settings?tab=network" className="inline-flex items-center gap-2 text-sm text-bambu-green hover:underline mt-2">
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
 * search and filters, and a request's details. Nothing is taken or changed here.
 *
 * The place lives in the address, under the names the server takes: a reload, Back and a
 * shared link keep the section, the search, the filters, the page and the open request.
 */
export function DrukarmyTab() {
  const { t } = useTranslation();
  const [address, setAddress] = useSearchParams();
  const section = SECTIONS.find((id) => id === address.get('section')) ?? 'engineering';
  const query = (address.get('q') ?? '').trim().slice(0, SEARCH_MAX);
  const sort = SORTS.find((id) => id === address.get('sort')) ?? 'priority';
  const ascending = address.get('descending') === 'false';
  const page = numberFrom(address.get('page')) ?? 1;
  const openId = numberFrom(address.get('request'));

  /** Another place: what is empty leaves the address, and any change but the page's own starts at page 1. */
  const goTo = (place: Record<string, string | string[] | null>) =>
    setAddress((previous) => {
      const next = new URLSearchParams(previous);
      if (!('request' in place)) next.delete('page');
      for (const [key, value] of Object.entries(place)) {
        next.delete(key);
        for (const entry of Array.isArray(value) ? value : [value]) if (entry) next.append(key, entry);
      }
      return next;
    });

  const [searchInput, setSearchInput] = useState(query);
  useEffect(() => setSearchInput(query), [query]);
  const [filtersOpen, setFiltersOpen] = useState(false);

  const search = new URLSearchParams({ section, sort, page: String(page), descending: String(!ascending) });
  if (query) search.set('q', query);
  for (const key of FILTER_KEYS) for (const value of address.getAll(key)) search.append(key, value);
  const filterCount = FILTER_KEYS.reduce((sum, key) => sum + address.getAll(key).length, 0);

  const status = useQuery({ queryKey: ['drukarmyStatus'], queryFn: api.drukarmyStatus });
  const settings = useQuery({ queryKey: ['settings'], queryFn: api.getSettings });
  const dateFormat = (settings.data?.date_format ?? 'system') as DateFormat;
  // Another account, or the same one connected anew, is another list.
  const connection = status.data?.connected ? status.data.connected_at ?? 'connected' : null;
  const read = { enabled: connection !== null, retry: false, staleTime: FRESH_MS } as const;
  const requests = useQuery({
    ...read,
    queryKey: ['drukarmyRequests', connection, search.toString()],
    queryFn: () => api.drukarmyRequests(search),
    placeholderData: keepPreviousData,
  });
  const forMe = useQuery({
    ...read,
    enabled: read.enabled && page === 1,
    queryKey: ['drukarmyRequests', connection, search.toString(), 'forMe'],
    queryFn: () => api.drukarmyRequests(new URLSearchParams([...search, ['for_me', 'true']])),
  });
  const filters = useQuery({
    ...read,
    queryKey: ['drukarmyRequestFilters', connection, section],
    queryFn: () => api.drukarmyRequestFilters(section),
    placeholderData: keepPreviousData,
  });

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
  const cards = (items: DrukArmyRequest[]) => (
    <div className="grid gap-4 grid-cols-[repeat(auto-fill,minmax(min(100%,16rem),1fr))]">
      {items.map((request) => (
        <RequestCard key={request.id} request={request} dateFormat={dateFormat} onOpen={() => goTo({ request: String(request.id) })} />
      ))}
    </div>
  );
  const shown = requests.data;
  const mine = page === 1 ? forMe.data?.items ?? [] : [];

  return (
    <div className="space-y-4">
      <p className="text-bambu-gray">{t('drukarmyRequests.intro')}</p>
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
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder={t('drukarmyRequests.searchPlaceholder')}
              aria-label={t('drukarmyRequests.searchPlaceholder')}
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
        <aside aria-label={t('drukarmyRequests.filters.title')} className={`${filtersOpen ? '' : 'hidden'} lg:block lg:w-60 shrink-0`}>
          <RequestFilters
            available={filters.data}
            chosen={(key: FilterKey) => address.getAll(key)}
            onChange={(key, values) => goTo({ [key]: values })}
            onReset={() => goTo(Object.fromEntries(FILTER_KEYS.map((key) => [key, null])))}
          />
        </aside>
        <div className="flex-1 min-w-0 space-y-4">
          {mine.length > 0 && (
            <section className="rounded-lg border border-bambu-green p-3 space-y-3">
              <h2 className="text-white font-medium" data-hint={t('drukarmyRequests.forYouHint')}>{t('drukarmyRequests.forYou')}</h2>
              {cards(mine)}
            </section>
          )}
          <p role="status" className="flex items-center gap-2 text-sm text-bambu-gray min-h-5">
            {shown && !requests.isError && t('drukarmyRequests.found', { count: shown.total })}
            {requests.isFetching && <Loader2 className="w-4 h-4 animate-spin" />}
          </p>
          {requests.isError && !requests.isFetching && (
            <FailureNote text={requests.error.message} onRetry={() => void requests.refetch()} />
          )}
          {shown && !requests.isError && (
            <div className={requests.isPlaceholderData ? 'opacity-60' : undefined}>
              {shown.items.length > 0 ? cards(shown.items) : <p className="text-bambu-gray">{t('drukarmyRequests.nothing')}</p>}
            </div>
          )}
          {(page > 1 || (shown?.pages ?? 1) > 1) && (
            <div className="flex items-center justify-center gap-3 pr-14 text-sm text-bambu-gray">
              <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => goTo({ page: page > 2 ? String(page - 1) : null })} aria-label={t('common.previousPage')}>
                <ChevronLeft className="w-4 h-4" />
              </Button>
              <span>{t('common.pageOf', { page, total: Math.max(shown?.pages ?? page, page) })}</span>
              <Button size="sm" variant="secondary" disabled={!shown || page >= shown.pages} onClick={() => goTo({ page: String(page + 1) })} aria-label={t('common.nextPage')}>
                <ChevronRight className="w-4 h-4" />
              </Button>
            </div>
          )}
        </div>
      </div>
      {openId !== null && <RequestModal key={openId} id={openId} dateFormat={dateFormat} onClose={() => goTo({ request: null })} />}
    </div>
  );
}
