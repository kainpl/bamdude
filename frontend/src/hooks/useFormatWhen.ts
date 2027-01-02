import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { formatDateTime } from '../utils/date';

/** A moment of the server in the date and time format the farm has chosen. */
export function useFormatWhen(): (iso: string | null) => string {
  const { data } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences, staleTime: 60_000 });
  return (iso) => formatDateTime(iso, data?.time_format, data?.date_format);
}
