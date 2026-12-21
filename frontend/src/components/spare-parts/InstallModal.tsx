/**
 * A part onto a printer. The item is picked as everywhere — the ones that fit the printer's model
 * and the universal ones first. A new part without a serial goes oldest batch first (the server
 * picks it; its code is said after saving), a new one with a serial is picked by it, a used one is
 * picked from the shelf with its hours. The place takes the
 * places already typed as suggestions. What of this group is on the printer now is listed; the one
 * the server finds at the same place is ticked as replaced — the person can clear the tick or tick
 * another — and a ticked part is not saved until its destination is chosen: none starts chosen.
 *
 * A part may go into an accessory standing on the printer, an AMS names its unit, a part on a
 * printer with more than one nozzle may name its nozzle. Before saving, the form says what the
 * install does with the price, from the server's preview: into the value of what it goes on,
 * depreciated on its own, or waiting — then, for whoever may, the carrier is valued in place.
 */
import { useEffect, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Wrench } from 'lucide-react';
import { api, type SparePartInstallPreview, type SparePartItem } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatMoney } from '../../utils/currency';
import { hasNozzleOffset, isDualNozzleModel } from '../../utils/printerCapabilities';
import { RACK_POSITIONS } from '../../utils/nozzleRack';
import { getAmsLabel } from '../../utils/amsHelpers';
import { Select } from '../Select';
import { ValuationSection } from '../ValuationSection';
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
/** The AMS units a printer numbers (`utils/trayIds`): regular A–D, the AMS Lite, AMS-HT A–H. */
const AMS_UNITS = [0, 1, 2, 3, 6, ...Array.from({ length: 8 }, (_, i) => 128 + i)];

/** The nozzles a part may name on this model: a dual head's sides, a rack's positions. */
function nozzleChoices(model: string | null): { value: string; side?: 'Right' | 'Left'; position?: number }[] {
  if (!hasNozzleOffset(model)) return [];
  const dual = isDualNozzleModel(model);
  const sides = dual
    ? [
        { value: 'extruder:0', side: 'Right' as const },
        { value: 'extruder:1', side: 'Left' as const },
      ]
    : [];
  const rack = !dual || (model ?? '').toUpperCase().replace(/[\s-]/g, '') === 'H2C';
  return [...sides, ...(rack ? RACK_POSITIONS.map((position) => ({ value: `rack:${position}`, position })) : [])];
}

/** What the install does with the price, as the preview says it — or null when it does nothing to say. */
function MoneyLine({
  preview,
  currency,
}: {
  preview: SparePartInstallPreview;
  currency: string | undefined;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const [valuing, setValuing] = useState(false);
  if (preview.route === 'none' || preview.amount == null) return null;
  const amount = formatMoney(preview.amount, currency);
  const carrier = preview.carrier;
  let text: string;
  if (preview.route === 'carrier') text = t('spareParts.install.money.carrier', { amount, carrier: carrier?.label ?? '' });
  else if (preview.route === 'own') text = t('spareParts.install.money.own', { amount });
  else if (carrier) text = t('spareParts.install.money.noLife', { amount, carrier: carrier.label });
  else text = t('spareParts.install.money.noLifeOwn', { amount });
  // Valuing the carrier is its own right: a printer's edit, an accessory's manage.
  const mayValue =
    preview.route === 'no_life' &&
    carrier != null &&
    hasPermission(carrier.kind === 'printer' ? 'printers:update' : 'spare_parts:manage');
  return (
    <div className="space-y-2">
      <p
        data-testid="install-money"
        className={`text-sm ${preview.route === 'no_life' ? 'text-amber-700 dark:text-amber-300' : 'text-bambu-gray'}`}
      >
        {text}
      </p>
      {mayValue && !valuing && (
        <Button type="button" size="sm" variant="secondary" onClick={() => setValuing(true)}>
          {t('spareParts.install.revalueCarrier', { carrier: carrier.label })}
        </Button>
      )}
      {mayValue && valuing && <ValuationSection subject={{ kind: carrier.kind, id: carrier.id }} currency={currency ?? ''} />}
    </div>
  );
}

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
  const { data: settings } = useUiPreferences();
  const [item, setItem] = useState<SparePartItem | null>(null);
  // '' = onto the printer itself; else the accessory's instance id.
  const [carrierId, setCarrierId] = useState('');
  const [amsUnit, setAmsUnit] = useState('');
  const [nozzle, setNozzle] = useState('');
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
  const isPart = item?.kind === 'part';
  const accessoriesQuery = { printer_id: printerId, current: true };
  const { data: onPrinterNow } = useQuery({
    queryKey: ['spare-parts', 'installations', accessoriesQuery],
    queryFn: () => api.getSparePartInstallations(accessoriesQuery),
    enabled: installable && isPart,
  });
  // The accessories standing on the printer: what a part may go into.
  const accessories = (onPrinterNow ?? []).filter((row) => row.item.kind !== 'part' && row.carrier_instance_id == null);
  const carrier = isPart && carrierId ? Number(carrierId) : null;
  const onPrinterQuery = {
    ...(carrier != null ? { carrier_instance_id: carrier } : { printer_id: printerId }),
    current: true,
    group_id: item?.group_id,
    place: placeTerm || undefined,
  };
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
  // A new part with a serial is installed by name: «the oldest new» is for the ones without.
  const newSerialled = (stock?.instances ?? []).filter((instance) => instance.state === 'new' && instance.serial);
  const newPlain = Math.max(0, (stock?.new ?? 0) - newSerialled.length);
  const chosenSource: Source = source !== undefined ? source : newPlain > 0 ? 'new' : null;
  const sameGroup = onPrinter ?? [];
  const choiceKey = `${item?.id ?? ''}|${placeTerm}`;
  const replaceId =
    replaceChoice && replaceChoice.key === choiceKey ? replaceChoice.id : sameGroup.find((row) => row.same_place)?.id ?? null;
  const replaced = sameGroup.find((row) => row.id === replaceId) ?? null;
  const nozzles = isPart && carrier == null ? nozzleChoices(printerModel) : [];
  const unit = amsUnit.trim() === '' ? null : Number(amsUnit);

  const previewQuery = {
    item_id: item?.id ?? 0,
    printer_id: carrier == null ? printerId : null,
    carrier_instance_id: carrier,
    instance_id: chosenSource === 'new' || chosenSource === null ? null : chosenSource,
  };
  const { data: preview } = useQuery({
    queryKey: ['spare-parts', 'install-preview', previewQuery],
    queryFn: () => api.previewSparePartInstall(previewQuery),
    enabled: installable && chosenSource !== null,
  });

  const choose = (next: SparePartItem | null) => {
    setItem(next);
    setCarrierId('');
    setAmsUnit('');
    setNozzle('');
    setSource(undefined);
    setReplaceChoice(null);
    setDestination(EMPTY_DESTINATION);
    setError(null);
  };

  const save = useMutation({
    mutationFn: async () => {
      const result = await api.installSparePart({
        printer_id: carrier == null ? printerId : null,
        carrier_instance_id: carrier,
        ams_unit: item!.kind === 'ams' ? unit : null,
        nozzle: nozzles.length > 0 && nozzle ? nozzle : null,
        item_id: item!.id,
        instance_id: chosenSource === 'new' ? null : chosenSource,
        place: place.trim() || null,
        downtime_record_id: downtimeRecordId,
        replace: replaced ? { installation_id: replaced.id, destination: destinationOut(destination, reason) } : null,
      });
      const act = result.acts.find((a) => a.kind === 'install') ?? result.acts[0];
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
    <Modal bodyClassName="p-4" title={t('spareParts.install.title')} icon={<Wrench className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="2xl">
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
                disabled={newPlain <= 0}
                onChange={() => setSource('new')}
              />
              {t('spareParts.install.sourceNew', { count: newPlain })}
            </label>
            {newSerialled.map((instance) => (
              <label key={instance.id} className="flex items-center gap-2 text-sm text-white">
                <input
                  type="radio"
                  name="install-source"
                  className="accent-bambu-green"
                  checked={chosenSource === instance.id}
                  onChange={() => setSource(instance.id)}
                />
                {t('spareParts.install.sourceNewSerial', { serial: instance.serial })}
                <span className="text-xs text-bambu-gray">{instance.code}</span>
              </label>
            ))}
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

        {installable && isPart && accessories.length > 0 && (
          <div className="space-y-1">
            <label htmlFor="install-carrier" className={LABEL}>{t('spareParts.install.carrier')}</label>
            <Select
              id="install-carrier"
              value={carrierId}
              onChange={(e) => {
                setCarrierId(e.target.value);
                setReplaceChoice(null);
              }}
            >
              <option value="">{t('spareParts.install.carrierPrinter')}</option>
              {accessories.map((row) => (
                <option key={row.instance_id} value={row.instance_id}>
                  {[row.instance_code, row.item.name].join(' · ')}
                </option>
              ))}
            </Select>
          </div>
        )}

        {installable && item?.kind === 'ams' && (
          <div className="space-y-1">
            <label htmlFor="install-ams-unit" className={LABEL}>{t('spareParts.install.amsUnit')}</label>
            <Select id="install-ams-unit" value={amsUnit} onChange={(e) => setAmsUnit(e.target.value)}>
              <option value="" />
              {AMS_UNITS.map((id) => (
                <option key={id} value={id}>
                  {getAmsLabel(id)}
                </option>
              ))}
            </Select>
          </div>
        )}

        {installable && nozzles.length > 0 && (
          <div className="space-y-1">
            <label htmlFor="install-nozzle" className={LABEL}>{t('spareParts.install.nozzle')}</label>
            <Select id="install-nozzle" value={nozzle} onChange={(e) => setNozzle(e.target.value)}>
              <option value="">{t('spareParts.install.nozzleNone')}</option>
              {nozzles.map((choice) => (
                <option key={choice.value} value={choice.value}>
                  {choice.side === 'Right'
                    ? t('spareParts.install.nozzleRight')
                    : choice.side === 'Left'
                      ? t('spareParts.install.nozzleLeft')
                      : t('spareParts.install.nozzleRack', { n: choice.position })}
                </option>
              ))}
            </Select>
          </div>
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

        {installable && preview && <MoneyLine preview={preview} currency={settings?.currency} />}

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
