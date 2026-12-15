import { useState } from 'react';
import type { FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertCircle, ArrowLeft, ExternalLink, Loader2, Search, Store } from 'lucide-react';

import { api } from '../api/client';
import type { KotushkinItem, KotushkinSearchItem } from '../api/client';
import { Modal } from './Modal';
import { Button } from './Button';

/**
 * Look up a filament's prices in Ukrainian shops on kotushkin.com.
 *
 * Search is free of Kotushkin's kind limit; opening a kind's prices takes one
 * of `max` places for 7 days (the backend refuses a new kind past the limit
 * before asking Kotushkin, whose repeated refusals would block the account),
 * so a kind already opened this week is marked and a new one says so first.
 */
export function KotushkinPricesModal({ onClose, initialQuery = '' }: { onClose: () => void; initialQuery?: string }) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const [query, setQuery] = useState(initialQuery);
  const [submitted, setSubmitted] = useState(initialQuery.trim());
  const [item, setItem] = useState<KotushkinItem | null>(null);

  const { data: status } = useQuery({ queryKey: ['kotushkinStatus'], queryFn: api.kotushkinStatus });
  const used = status?.items.used ?? 0;
  const max = status?.items.max ?? 5;
  const opened = new Set(status?.items.ids ?? []);

  const search = useQuery({
    queryKey: ['kotushkinSearch', submitted],
    queryFn: () => api.kotushkinSearch(submitted),
    enabled: submitted.length > 0,
    retry: false,
    staleTime: 5 * 60 * 1000,
  });

  const open = useMutation({
    mutationFn: (id: number) => api.kotushkinItem(id),
    onSuccess: (data) => {
      setItem(data);
      queryClient.invalidateQueries({ queryKey: ['kotushkinStatus'] });
    },
  });

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    setItem(null);
    open.reset();
    setSubmitted(query.trim());
  };

  const money = (value: number | null) =>
    value == null ? '—' : `${Math.round(value).toLocaleString(i18n.language)} ₴`;

  const describe = (row: KotushkinSearchItem | KotushkinItem) =>
    [row.brand, row.material, row.color, row.weight_g ? `${row.weight_g} ${t('kotushkin.prices.grams')}` : null]
      .filter(Boolean)
      .join(' · ');

  const error = (open.error ?? search.error) as Error | null;

  return (
    <Modal
      onClose={onClose}
      size="2xl"
      bodyClassName="p-4"
      icon={<Store className="w-5 h-5 text-bambu-green" />}
      title={t('kotushkin.prices.title')}
      footer={
        <div className="flex w-full items-center justify-between gap-3 text-xs text-bambu-gray">
          <span>{t('kotushkin.kindsUsed', { used, max })}</span>
          <a href="https://kotushkin.com" target="_blank" rel="noopener noreferrer" className="hover:text-white">
            {t('kotushkin.prices.source')}
          </a>
        </div>
      }
    >
      {status && !status.connected ? (
        <p className="text-sm text-bambu-gray">{t('kotushkin.prices.notConnected')}</p>
      ) : item ? (
        <div className="space-y-4">
          <button
            type="button"
            onClick={() => setItem(null)}
            className="flex items-center gap-1 text-sm text-bambu-gray hover:text-white"
          >
            <ArrowLeft className="w-4 h-4" />
            {t('kotushkin.prices.back')}
          </button>
          <div>
            <div className="min-w-0">
              <div className="text-white font-medium">{item.title}</div>
              <div className="text-sm text-bambu-gray">{describe(item)}</div>
              {item.price_min != null && item.price_max != null && item.price_min !== item.price_max && (
                <div className="text-xs text-bambu-gray mt-1">
                  {t('kotushkin.prices.range', { min: money(item.price_min), max: money(item.price_max) })}
                </div>
              )}
            </div>
          </div>
          {item.offers.length === 0 ? (
            <p className="text-sm text-bambu-gray">{t('kotushkin.prices.noOffers')}</p>
          ) : (
            <ul className="divide-y divide-bambu-dark-tertiary border border-bambu-dark-tertiary rounded-lg">
              {item.offers.map((offer, index) => (
                <li key={`${offer.shop}-${index}`} className="flex items-center gap-3 px-3 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-sm text-white truncate">{offer.shop ?? '—'}</div>
                    <div className={`text-xs ${offer.in_stock ? 'text-bambu-green' : 'text-bambu-gray'}`}>
                      {offer.in_stock ? t('kotushkin.prices.inStock') : t('kotushkin.prices.outOfStock')}
                    </div>
                  </div>
                  <div className="text-right">
                    <div className="text-sm text-white tabular-nums">{money(offer.price)}</div>
                    {offer.per_kg != null && (
                      <div className="text-xs text-bambu-gray tabular-nums">
                        {t('kotushkin.prices.perKg', { price: money(offer.per_kg) })}
                      </div>
                    )}
                  </div>
                  {offer.url ? (
                    <a
                      href={offer.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="p-2 text-bambu-gray hover:text-white"
                      title={t('kotushkin.prices.buy')}
                      aria-label={t('kotushkin.prices.buy')}
                    >
                      <ExternalLink className="w-4 h-4" />
                    </a>
                  ) : (
                    <span className="w-8" />
                  )}
                </li>
              ))}
            </ul>
          )}
          {item.url && (
            <a href={item.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-sm text-bambu-green hover:underline">
              {t('kotushkin.prices.openOnSite')}
              <ExternalLink className="w-3.5 h-3.5" />
            </a>
          )}
        </div>
      ) : (
        <div className="space-y-3">
          <form onSubmit={onSubmit} className="flex gap-2">
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={t('kotushkin.prices.searchPlaceholder')}
              maxLength={120}
              className="flex-1 min-w-0 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray focus:outline-none focus:border-bambu-green"
              autoFocus
            />
            <Button type="submit" disabled={!query.trim() || search.isFetching}>
              {search.isFetching ? <Loader2 className="w-4 h-4 animate-spin" /> : <Search className="w-4 h-4" />}
              {t('kotushkin.prices.search')}
            </Button>
          </form>
          <p className="text-xs text-bambu-gray">{t('kotushkin.prices.limitHint', { max })}</p>

          {search.data && search.data.items.length === 0 && (
            <p className="text-sm text-bambu-gray">{t('kotushkin.prices.nothingFound')}</p>
          )}
          {search.data && search.data.items.length > 0 && (
            <ul className="divide-y divide-bambu-dark-tertiary border border-bambu-dark-tertiary rounded-lg">
              {search.data.items.map((row) => {
                const known = opened.has(row.id);
                const full = !known && used >= max;
                return (
                  <li key={row.id}>
                    <button
                      type="button"
                      disabled={full || open.isPending}
                      onClick={() => open.mutate(row.id)}
                      className="w-full flex items-center gap-3 px-3 py-2 text-left hover:bg-bambu-dark-tertiary disabled:opacity-50 disabled:cursor-not-allowed"
                      title={full ? t('kotushkin.prices.limitReached', { max }) : undefined}
                    >
                      <span className="min-w-0 flex-1">
                        <span className="block text-sm text-white truncate">{row.title}</span>
                        <span className="block text-xs text-bambu-gray truncate">{describe(row)}</span>
                      </span>
                      <span className="text-xs text-bambu-gray text-right flex-shrink-0">
                        {known ? t('kotushkin.prices.opened') : t('kotushkin.prices.shops', { count: row.shops })}
                      </span>
                      {open.isPending && open.variables === row.id && (
                        <Loader2 className="w-4 h-4 animate-spin text-bambu-green flex-shrink-0" />
                      )}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}

      {error && (
        <p className="mt-3 text-sm text-red-700 dark:text-red-400 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 flex-shrink-0" />
          {error.message}
        </p>
      )}
    </Modal>
  );
}
