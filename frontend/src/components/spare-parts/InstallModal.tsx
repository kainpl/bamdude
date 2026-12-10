/**
 * A part onto a printer. The item is picked as everywhere — the ones that fit the printer's model
 * and the universal ones first. A new part goes oldest batch first (the server picks it; its code
 * is said after saving), a used one is picked from the shelf with its hours. The place takes the
 * places already typed as suggestions. What of this group is on the printer now is listed; the one
 * the server finds at the same place is ticked as replaced — the person can clear the tick or tick
 * another — and a ticked part is not saved until its destination is chosen: none starts chosen.
 */
import { useEffect, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Wrench } from 'lucide-react';
import { api, type SparePartItem } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { DestinationFields } from './DestinationFields';
import { destinationOut, destinationProblem, EMPTY_DESTINATION, type DestinationDraft } from './destination';
import { ItemPicker } from './ItemPicker';
import { formatQuantity } from './stockFormat';

const LABEL = 'block text-xs text-bambu-gray';
const DEBOUNCE_MS = 250;
type Source = 'new' | number | null;

export function InstallModal({
  printerId,
  printerModel,
  downtimeRecordId = null,
  onClose,
  onDone,
}: {
  printerId: number;
  printerModel: string | null;
  downtimeRecordId?: number | null;
  onClose: () => void;
  onDone?: () => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [item, setItem] = useState<SparePartItem | null>(null);
  // Undefined until the person picks: a new part when there is one.
  const [source, setSource] = useState<Source | undefined>(undefined);
  const [place, setPlace] = useState('');
  const [placeTerm, setPlaceTerm] = useState('');
  // The person's own tick, for the item and place it was made at; otherwise the server's same place.
  const [replaceChoice, setReplaceChoice] = useState<{ key: string; id: number | null } | null>(null);
  const [destination, setDestination] = useState<DestinationDraft>(EMPTY_DESTINATION);
  const [reason, setReason] = useState('');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setPlaceTerm(place.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [place]);

  const installable = item?.installable === true;
  const { data: stock } = useQuery({
    queryKey: ['spare-parts', 'item-stock', item?.id],
    queryFn: () => api.getSparePartItemStock(item!.id),
    enabled: installable,
  });
  const { data: places } = useQuery({
    queryKey: ['spare-parts', 'places', printerId, placeTerm],
    queryFn: () => api.getSparePartPlaces(printerId, placeTerm || undefined),
  });
  const onPrinterQuery = { printer_id: printerId, current: true, group_id: item?.group_id, place: placeTerm || undefined };
  const { data: onPrinter } = useQuery({
    queryKey: ['spare-parts', 'installations', onPrinterQuery],
    queryFn: () => api.getSparePartInstallations(onPrinterQuery),
    enabled: installable,
    // The list stays while the next place of the same group is asked about: no row blinks out
    // under the person. Another item's group starts empty.
    placeholderData: (previous, previousQuery) =>
      (previousQuery?.queryKey[2] as { group_id?: number } | undefined)?.group_id === item?.group_id ? previous : undefined,
  });

  const usedOnShelf = (stock?.instances ?? []).filter((instance) => instance.state === 'used');
  const chosenSource: Source = source !== undefined ? source : stock && stock.new > 0 ? 'new' : null;
  const sameGroup = onPrinter ?? [];
  const choiceKey = `${item?.id ?? ''}|${placeTerm}`;
  const replaceId =
    replaceChoice && replaceChoice.key === choiceKey ? replaceChoice.id : sameGroup.find((row) => row.same_place)?.id ?? null;
  const replaced = sameGroup.find((row) => row.id === replaceId) ?? null;

  const choose = (next: SparePartItem | null) => {
    setItem(next);
    setSource(undefined);
    setReplaceChoice(null);
    setDestination(EMPTY_DESTINATION);
    setError(null);
  };

  const save = useMutation({
    mutationFn: async () => {
      const result = await api.installSparePart({
        printer_id: printerId,
        item_id: item!.id,
        instance_id: chosenSource === 'new' ? null : chosenSource,
        place: place.trim() || null,
        downtime_record_id: downtimeRecordId,
        replace: replaced ? { installation_id: replaced.id, destination: destinationOut(destination, reason) } : null,
      });
      const act = result.acts.find((a) => a.kind === 'install' && a.printer_id === printerId) ?? result.acts[0];
      // The part the server picked: its code, from the act's own line.
      let code: string | null = null;
      try {
        const detail = await api.getSparePartAct(act.id);
        code = detail.lines.find((line) => line.instance_code)?.instance_code ?? null;
      } catch {
        code = null;
      }
      return { act, code };
    },
    onSuccess: ({ act, code }) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      showToast(code ? t('spareParts.install.saved', { code, act: act.code }) : t('spareParts.install.savedAct', { act: act.code }), 'success');
      onDone?.();
      onClose();
    },
    onError: (e: Error) => setError(e.message),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    let problem: string | null = null;
    if (!item) problem = 'spareParts.install.chooseItem';
    else if (!installable) problem = 'spareParts.install.notInstallable';
    else if (chosenSource === null) problem = 'spareParts.install.chooseSource';
    else if (replaced) {
      problem = destinationProblem(destination);
      if (!problem && destination.kind === 'retired' && !reason.trim()) problem = 'spareParts.install.retireReason';
    }
    if (problem) {
      setError(t(problem));
      return;
    }
    setError(null);
    save.mutate();
  };

  return (
    <Modal title={t('spareParts.install.title')} icon={<Wrench className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="2xl">
      <form className="space-y-4" onSubmit={submit} noValidate>
        <ItemPicker printerModel={printerModel} chosen={item} onChoose={choose} disabled={save.isPending} />

        {item && !installable && (
          <p role="status" className="text-sm text-amber-700 dark:text-amber-300">{t('spareParts.install.notInstallable')}</p>
        )}

        {installable && stock && (
          <fieldset className="space-y-1">
            <legend className={LABEL}>{t('spareParts.install.source')}</legend>
            <label className="flex items-center gap-2 text-sm text-white">
              <input
                type="radio"
                name="install-source"
                className="accent-bambu-green"
                checked={chosenSource === 'new'}
                disabled={stock.new <= 0}
                onChange={() => setSource('new')}
              />
              {t('spareParts.install.sourceNew', { count: stock.new })}
            </label>
            {usedOnShelf.map((instance) => (
              <label key={instance.id} className="flex items-center gap-2 text-sm text-white">
                <input
                  type="radio"
                  name="install-source"
                  className="accent-bambu-green"
                  checked={chosenSource === instance.id}
                  onChange={() => setSource(instance.id)}
                />
                {instance.code}
                {instance.label && <span className="text-bambu-gray">{instance.label}</span>}
                <span className="text-xs text-bambu-gray">
                  {t('spareParts.install.usedHours', { hours: formatQuantity(instance.hours) })}
                </span>
              </label>
            ))}
            {stock.new <= 0 && usedOnShelf.length === 0 && (
              <p className="text-sm text-amber-700 dark:text-amber-300">{t('spareParts.install.noneInStock')}</p>
            )}
          </fieldset>
        )}

        <div className="space-y-1">
          <label htmlFor="install-place" className={LABEL}>{t('spareParts.install.place')}</label>
          <input
            id="install-place"
            type="text"
            maxLength={120}
            list="install-place-suggestions"
            value={place}
            onChange={(e) => setPlace(e.target.value)}
            className={DOWNTIME_FIELD}
          />
          <datalist id="install-place-suggestions">
            {(places ?? []).map((suggestion) => (
              <option key={suggestion} value={suggestion} />
            ))}
          </datalist>
        </div>

        {installable && sameGroup.length > 0 && (
          <fieldset className="space-y-2 rounded-lg border border-bambu-dark-tertiary p-3">
            <legend className="px-1 text-xs text-bambu-gray">{t('spareParts.install.onPrinter')}</legend>
            <ul className="space-y-1">
              {sameGroup.map((row) => (
                <li key={row.id} data-testid={`install-replace-${row.id}`}>
                  <label className="flex flex-wrap items-center gap-2 text-sm text-white">
                    <input
                      type="checkbox"
                      className="accent-bambu-green"
                      checked={replaceId === row.id}
                      onChange={(e) => setReplaceChoice({ key: choiceKey, id: e.target.checked ? row.id : null })}
                    />
                    {t('spareParts.install.replaces')} {row.instance_code}
                    {row.label && <span className="text-bambu-gray">{row.label}</span>}
                    <span className="text-xs text-bambu-gray">
                      {[row.item.name, row.place].filter(Boolean).join(' · ')} ·{' '}
                      {t('spareParts.install.usedHours', { hours: formatQuantity(row.hours_here) })}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
            {replaced && (
              <div className="space-y-3 pt-1">
                <DestinationFields
                  idPrefix="install-replaced"
                  value={destination}
                  onChange={setDestination}
                  fromPrinterId={printerId}
                  disabled={save.isPending}
                />
                {destination.kind === 'retired' && (
                  <div className="space-y-1">
                    <label htmlFor="install-retire-reason" className={LABEL}>{t('spareParts.install.retireReasonLabel')}</label>
                    <textarea
                      id="install-retire-reason"
                      rows={2}
                      maxLength={500}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      className={DOWNTIME_FIELD}
                    />
                  </div>
                )}
              </div>
            )}
          </fieldset>
        )}

        {error && (
          <p role="alert" className="text-sm text-red-400">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" disabled={save.isPending}>
            {t('spareParts.install.save')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
