/**
 * Taking a catalog item for a printer: what fits its model (and the universal
 * parts) first, everything else below. Any item can be taken; taking one that
 * is not listed for the model asks once — quietly, after the pick — whether to
 * add the model to the ones it fits, so the list corrects itself. Only a person
 * who may manage the catalog is asked; «No» changes nothing.
 */
import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Search } from 'lucide-react';
import { api, type SparePartItem } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { ConfirmModal } from '../ConfirmModal';
import { Button } from '../Button';
import { DOWNTIME_FIELD } from '../downtime/causes';

interface Props {
  printerModel: string | null;
  chosen: SparePartItem | null;
  onChoose: (item: SparePartItem | null) => void;
  disabled?: boolean;
}

const DEBOUNCE_MS = 250;

function OptionList({ testId, title, items, onPick, disabled }: { testId: string; title: string; items: SparePartItem[]; onPick: (item: SparePartItem) => void; disabled?: boolean }) {
  if (items.length === 0) return null;
  return (
    <div className="space-y-1">
      <h4 className="text-xs font-medium uppercase tracking-wide text-bambu-gray">{title}</h4>
      <div data-testid={testId} className="flex flex-wrap gap-1.5">
        {items.map((item) => (
          <button
            key={item.id}
            type="button"
            disabled={disabled}
            onClick={() => onPick(item)}
            className="rounded-lg border border-bambu-dark-tertiary px-2.5 py-1 text-left text-sm text-white transition-colors hover:border-bambu-green/60 hover:bg-bambu-dark-tertiary disabled:opacity-50"
          >
            {item.name}
          </button>
        ))}
      </div>
    </div>
  );
}

export function ItemPicker({ printerModel, chosen, onChoose, disabled }: Props) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canManage = hasPermission('spare_parts:manage');
  const [search, setSearch] = useState('');
  const [term, setTerm] = useState('');
  const [asking, setAsking] = useState<SparePartItem | null>(null);
  const asked = useRef(new Set<number>());

  useEffect(() => {
    const timer = setTimeout(() => setTerm(search.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search]);

  const query = { printer_model: printerModel ?? undefined, q: term || undefined };
  const { data: items, isLoading } = useQuery({
    queryKey: ['spare-parts', 'items', query],
    queryFn: () => api.getSparePartItems(query),
    enabled: chosen === null,
  });

  const addModel = useMutation({
    mutationFn: (item: SparePartItem) => api.updateSparePart(item.id, { models: [...item.models, printerModel!] }),
    onSuccess: (updated) => {
      setAsking(null);
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      showToast(t('spareParts.picker.modelAdded', { model: printerModel, name: updated.name }), 'success');
      onChoose(updated);
    },
    onError: (e: Error) => {
      setAsking(null);
      showToast(e.message, 'error');
    },
  });

  const pick = (item: SparePartItem) => {
    onChoose(item);
    if (printerModel && item.compatible === false && canManage && !asked.current.has(item.id)) {
      asked.current.add(item.id);
      setAsking(item);
    }
  };

  const all = items ?? [];
  const fits = printerModel ? all.filter((item) => item.compatible !== false) : all;
  const others = printerModel ? all.filter((item) => item.compatible === false) : [];

  return (
    <div className="space-y-2">
      {chosen ? (
        <div data-testid="spare-part-chosen" className="flex flex-wrap items-center gap-2 text-sm">
          <span className="font-medium text-white">{chosen.name}</span>
          <Button type="button" size="sm" variant="ghost" onClick={() => onChoose(null)} disabled={disabled}>
            {t('spareParts.picker.change')}
          </Button>
        </div>
      ) : (
        <>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-bambu-gray" />
            <input
              type="search"
              value={search}
              disabled={disabled}
              aria-label={t('spareParts.picker.search')}
              placeholder={t('spareParts.picker.search')}
              onChange={(e) => setSearch(e.target.value)}
              className={`${DOWNTIME_FIELD} pl-8`}
            />
          </div>
          {isLoading ? (
            <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
          ) : all.length === 0 ? (
            <p className="text-sm text-bambu-gray">{term ? t('spareParts.picker.noMatch') : t('spareParts.picker.none')}</p>
          ) : (
            <div className="max-h-64 space-y-3 overflow-y-auto">
              <OptionList
                testId="spare-part-options-fit"
                title={printerModel ? t('spareParts.picker.fits', { model: printerModel }) : t('spareParts.picker.fitsAny')}
                items={fits}
                onPick={pick}
                disabled={disabled}
              />
              <OptionList testId="spare-part-options-other" title={t('spareParts.picker.others')} items={others} onPick={pick} disabled={disabled} />
            </div>
          )}
        </>
      )}
      {asking && printerModel && (
        <ConfirmModal
          title={t('spareParts.picker.addModelTitle')}
          message={t('spareParts.picker.addModelMessage', { model: printerModel, name: asking.name })}
          confirmText={t('spareParts.picker.addModelYes')}
          cancelText={t('spareParts.picker.addModelNo')}
          isLoading={addModel.isPending}
          onConfirm={() => addModel.mutate(asking)}
          onCancel={() => setAsking(null)}
        />
      )}
    </div>
  );
}
