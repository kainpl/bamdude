import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, type DrukArmyRecipient, type FulfilmentRecipient, type NpEntry } from '../../../api/client';

const clean = (s?: string | null) => (s ?? '').trim().toLowerCase().replace(/[’`ʼ]/g, "'").replace(/\s+/g, ' ');
const place = (s: string) => clean(s).replace(/^(місто\s+|м\.\s*|село\s+|с\.\s*|селище\s+|смт\.?\s+)/, '');
const area = (s?: string | null) => clean(s).replace(/\s+(область|обл\.?)$/, '');
const phone = (s?: string | null) => {
  const digits = clean(s).replace(/[\s()+-]/g, '');
  return /^0\d{9}$/.test(digits) ? '38' + digits : /^380\d{9}$/.test(digits) ? digits : '';
};

function branchHint(value?: string | null) {
  const label = clean(value).split(':')[0];
  const number = label.match(/(?:№|#)\s*(\d+)(?=\s|$|[,;(])/u)?.[1] ??
    label.match(/^(?:відділення\s+)?(\d+)$/u)?.[1];
  const kind = label.includes('поштомат') ? 'locker' : label.includes('відділення') ? 'office' : '';
  return { number, kind };
}

export function deliveryHints(person?: FulfilmentRecipient, source?: DrukArmyRecipient | null) {
  const same = person?.delivery_details && person.delivery_details === source?.delivery_details;
  const city = same ? place(source?.locality || '') : '';
  const region = same ? area(source?.region) : '';
  const type = same ? clean(source?.locality).match(/^(місто|село|селище|смт)\s/)?.[1] : '';
  const point = branchHint(same ? source?.np_branch : null);
  const number = phone(person?.phone);
  const name = clean(person?.name);
  return {
    city, branch: point.number ?? '', name, number,
    cities: (row: NpEntry) => {
      const [title, province, kind] = row.name.split(',').map(clean);
      return !!city && place(title) === city && (!region || area(province) === region) &&
        (!type || type === kind || (type === 'місто' && kind === 'м.') || (type === 'село' && kind === 'с.'));
    },
    branches: (row: NpEntry) => {
      const actual = branchHint(row.name);
      return !!point.kind && point.kind === actual.kind && !!point.number && actual.number === point.number;
    },
    recipients: (row: NpEntry) => !!name && clean(row.name) === name && (!row.phone || (!!number && phone(row.phone) === number)),
    contacts: (row: NpEntry) => !!number && phone(row.phone) === number &&
      (!name || clean(row.name) === name || clean(row.name).split(' ').slice(0, 2).join(' ') === name),
  };
}

type Kind = 'cities' | 'branches' | 'recipients' | 'contacts';

// Each parent and input owns its selection. A late reply cannot overwrite a manual choice.
export function useDirectoryMatch(
  enabled: boolean, user: number | undefined, kind: Kind, term: string,
  match: (row: NpEntry) => boolean, parent?: string,
) {
  const [manual, setManual] = useState<{ scope: string; ref: string }>();
  const scope = JSON.stringify([user, kind, parent, term]);
  const override = manual?.scope === scope ? manual.ref : undefined;
  const query = term;
  const ready = enabled && !!user && term.length >= (parent === undefined ? 2 : 1) &&
    term.length <= 100 && parent !== '';
  const options = useQuery({
    queryKey: ['np-match', user, kind, parent, query],
    queryFn: () => api.npDirectory(kind, parent, query, 1),
    enabled: ready, gcTime: 0, retry: false, staleTime: Infinity, refetchOnWindowFocus: false,
  });
  const rows = ready ? options.data?.entries.filter(row => kind !== 'branches' || row.city === parent) ?? [] : [];
  const matches = rows.filter(match);
  const exact = matches.length === 1 && !options.data?.has_more ? matches[0] : undefined;
  return {
    kind, parent, rows, loading: ready && options.isFetching,
    value: override ?? exact?.ref ?? '',
    manual: override === '' || (!!override && !rows.some(r => r.ref === override)),
    choose: (ref: string) => setManual({ scope, ref }),
    reset: () => setManual(undefined),
  };
}
