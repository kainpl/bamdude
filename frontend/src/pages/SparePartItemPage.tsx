/**
 * One spare part of the catalog with its stock («Extended maintenance»): what is left and what it
 * is worth, the batches it came in (oldest first, the order the stock is taken in) with the act
 * each came by, the parts of an installable item with their hours and the printer one is on —
 * named only inside the caller's printers — and the item's own acts. An installable item shows its
 * service life (the server's: parts worn out, their mean hours); a part's code opens its history on
 * printers. A part's label, and an accessory's serial, are edited in place; «Write off» takes
 * parts out of the stock.
 */
import { useState, type KeyboardEvent } from 'react';
import { Link, useParams } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, Check, Landmark, PackageMinus, Pencil, X } from 'lucide-react';
import { api, type SparePartInstance } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { useUiPreferences } from '../hooks/useUiPreferences';
import { formatMoney } from '../utils/currency';
import { formatDateOnly } from '../utils/date';
import { Button } from '../components/Button';
import { Card, CardContent } from '../components/Card';
import { Modal } from '../components/Modal';
import { ValuationSection } from '../components/ValuationSection';
import { ActModal } from '../components/spare-parts/ActModal';
import { ActsJournal } from '../components/spare-parts/ActsJournal';
import { PartHistoryModal } from '../components/spare-parts/PartHistoryModal';
import { WriteOffModal } from '../components/spare-parts/WriteOffModal';
import { formatQuantity, remainingText } from '../components/spare-parts/stockFormat';

const CELL = 'px-4 py-3';
const FIELD =
  'h-8 w-48 px-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

/** The two marks a part is edited by in place: a person's label, an accessory's serial. */
const MARK_KEYS = {
  label: { edit: 'spareParts.itemPage.editLabel', of: 'spareParts.itemPage.labelOf', save: 'spareParts.itemPage.saveLabel' },
  serial: { edit: 'spareParts.itemPage.editSerial', of: 'spareParts.itemPage.serialOf', save: 'spareParts.itemPage.saveSerial' },
} as const;

function MarkCell({
  instance,
  field,
  canEdit,
  muted = false,
}: {
  instance: SparePartInstance;
  field: keyof typeof MARK_KEYS;
  canEdit: boolean;
  muted?: boolean;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const current = instance[field] ?? null;
  const [value, setValue] = useState(current ?? '');
  const keys = MARK_KEYS[field];

  const save = useMutation({
    mutationFn: () => api.updateSparePartInstance(instance.id, { [field]: value.trim() || null }),
    onSuccess: () => {
      setEditing(false);
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  if (!editing) {
    return (
      <span className="inline-flex items-center gap-1.5">
        <span className={current && !muted ? 'text-white' : 'text-bambu-gray'}>{current ?? '–'}</span>
        {canEdit && (
          <button
            type="button"
            onClick={() => {
              setValue(current ?? '');
              setEditing(true);
            }}
            aria-label={t(keys.edit, { code: instance.code })}
            data-hint={t(keys.edit, { code: instance.code })}
            className="rounded p-1 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white"
          >
            <Pencil className="w-3.5 h-3.5" />
          </button>
        )}
      </span>
    );
  }
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      save.mutate();
    } else if (e.key === 'Escape') {
      // The row's own Esc: the mark goes back, the page stays.
      e.stopPropagation();
      setEditing(false);
    }
  };
  return (
    <span className="inline-flex items-center gap-1">
      <input
        autoFocus
        type="text"
        maxLength={64}
        value={value}
        aria-label={t(keys.of, { code: instance.code })}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={onKey}
        disabled={save.isPending}
        className={FIELD}
      />
      <button
        type="button"
        onClick={() => save.mutate()}
        disabled={save.isPending}
        aria-label={t(keys.save)}
        data-hint={t(keys.save)}
        className="rounded p-1 text-bambu-green transition-colors hover:bg-bambu-dark-tertiary"
      >
        <Check className="w-4 h-4" />
      </button>
      <button
        type="button"
        onClick={() => setEditing(false)}
        disabled={save.isPending}
        aria-label={t('common.cancel')}
        data-hint={t('common.cancel')}
        className="rounded p-1 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white"
      >
        <X className="w-4 h-4" />
      </button>
    </span>
  );
}

export function SparePartItemPage() {
  const { t } = useTranslation();
  const { itemId } = useParams();
  const id = Number(itemId);
  const { hasPermission } = useAuth();
  const canWrite = hasPermission('spare_parts:update');
  const canValue = hasPermission('spare_parts:manage');
  const { data: settings } = useUiPreferences();
  const currency = settings?.currency;
  const dateFormat = settings?.date_format || 'system';
  const [writingOff, setWritingOff] = useState(false);
  const [openAct, setOpenAct] = useState<number | null>(null);
  const [history, setHistory] = useState<SparePartInstance | null>(null);
  const [valuing, setValuing] = useState<SparePartInstance | null>(null);

  const { data: stock, isLoading, isError } = useQuery({
    queryKey: ['spare-parts', 'item-stock', id],
    queryFn: () => api.getSparePartItemStock(id),
    enabled: Number.isInteger(id) && id > 0,
  });

  const back = (
    <Link to="/maintenance/spare-parts" className="inline-flex items-center gap-1.5 text-sm text-bambu-gray hover:text-white">
      <ArrowLeft className="w-4 h-4" />
      {t('spareParts.itemPage.back')}
    </Link>
  );
  if (isLoading) return <div className="p-4 space-y-4">{back}<p className="text-bambu-gray">{t('common.loading')}</p></div>;
  if (isError || !stock) return <div className="p-4 space-y-4">{back}<p className="text-bambu-gray">{t('spareParts.itemPage.notFound')}</p></div>;

  const { item } = stock;
  const inStock = stock.new + stock.used > 0;

  return (
    <div className="p-4 space-y-4">
      {back}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-2xl font-bold text-white">{item.name}</h1>
          <p className="text-sm text-bambu-gray">
            {item.group_name}
            {item.part_number && <> · {item.part_number}</>}
            {item.is_archived && <> · {t('spareParts.archived')}</>}
          </p>
          {item.installable && (
            <p className="text-sm text-white" data-testid="spare-part-item-life">
              {stock.life.mean_hours !== null
                ? t('spareParts.itemPage.meanLife', { hours: formatQuantity(stock.life.mean_hours), count: stock.life.retired })
                : t('spareParts.itemPage.notWornOut')}
            </p>
          )}
        </div>
        {canWrite && (
          <Button size="sm" variant="secondary" onClick={() => setWritingOff(true)} disabled={!inStock}>
            <PackageMinus className="w-4 h-4" />
            {t('spareParts.itemPage.writeOff')}
          </Button>
        )}
      </div>

      <Card>
        <CardContent>
          <dl data-testid="spare-part-item-header" className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4">
            <div>
              <dt className="text-xs text-bambu-gray">{t('spareParts.stock.remaining')}</dt>
              <dd className={`tabular-nums ${stock.below_min ? 'text-amber-400' : 'text-white'}`}>
                {remainingText({ installable: item.installable, new: stock.new, used: stock.used, unit: item.unit }, t)}
                {stock.below_min && <span className="ml-2 text-xs">{t('spareParts.stock.belowMinMark')}</span>}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-bambu-gray">{t('spareParts.items.min')}</dt>
              <dd className="text-white tabular-nums">{item.min_quantity ? `${formatQuantity(item.min_quantity)} ${item.unit}` : '–'}</dd>
            </div>
            <div>
              <dt className="text-xs text-bambu-gray">{t('spareParts.items.shelf')}</dt>
              <dd className="text-white">{item.shelf_location ?? '–'}</dd>
            </div>
            <div>
              <dt className="text-xs text-bambu-gray">{t('spareParts.stock.valueColumn')}</dt>
              <dd className="text-white tabular-nums">{formatMoney(stock.value, currency)}</dd>
            </div>
          </dl>
        </CardContent>
      </Card>

      <section className="space-y-2">
        <h2 className="text-sm font-medium uppercase tracking-wide text-bambu-gray">{t('spareParts.itemPage.batches')}</h2>
        <Card>
          <CardContent className="p-0">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                    <th className={`${CELL} font-medium`}>{t('spareParts.itemPage.receivedAt')}</th>
                    <th className={`${CELL} font-medium text-right`}>{t('spareParts.itemPage.received')}</th>
                    <th className={`${CELL} font-medium text-right`}>{t('spareParts.itemPage.left')}</th>
                    <th className={`${CELL} font-medium text-right`}>{t('spareParts.itemPage.price')}</th>
                    <th className={`${CELL} font-medium`}>{t('spareParts.itemPage.act')}</th>
                    <th className={`${CELL} font-medium`}>{t('spareParts.act.supplier')}</th>
                  </tr>
                </thead>
                <tbody>
                  {stock.batches.map((batch) => (
                    <tr key={batch.id} data-testid={`spare-part-batch-${batch.id}`} className="border-b border-bambu-dark-tertiary/50">
                      <td className={`${CELL} text-white`}>{formatDateOnly(batch.received_at, undefined, dateFormat)}</td>
                      <td className={`${CELL} text-right tabular-nums text-bambu-gray`}>{formatQuantity(batch.quantity_received)}</td>
                      <td className={`${CELL} text-right tabular-nums text-white`}>{formatQuantity(batch.quantity_remaining)}</td>
                      <td className={`${CELL} text-right tabular-nums text-bambu-gray`}>{formatMoney(batch.unit_price, currency)}</td>
                      <td className={CELL}>
                        <button type="button" onClick={() => setOpenAct(batch.act_id)} className="text-bambu-green hover:underline">
                          {batch.act_code}
                        </button>
                        <span className="ml-1 text-xs text-bambu-gray">{t(`spareParts.actKind.${batch.act_kind}`)}</span>
                      </td>
                      <td className={`${CELL} text-bambu-gray`}>{batch.supplier ?? '–'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {stock.batches.length === 0 && <p className="py-8 text-center text-bambu-gray">{t('spareParts.itemPage.noBatches')}</p>}
            </div>
          </CardContent>
        </Card>
      </section>

      {item.installable && (
        <section className="space-y-2">
          <h2 className="text-sm font-medium uppercase tracking-wide text-bambu-gray">{t('spareParts.itemPage.parts')}</h2>
          <Card>
            <CardContent className="p-0">
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                      <th className={`${CELL} font-medium`}>{t('spareParts.itemPage.code')}</th>
                      <th className={`${CELL} font-medium`}>{t('spareParts.itemPage.label')}</th>
                      <th className={`${CELL} font-medium`}>{t('spareParts.itemPage.state')}</th>
                      <th className={`${CELL} font-medium text-right`}>{t('spareParts.itemPage.hours')}</th>
                      <th className={`${CELL} font-medium`}>{t('spareParts.itemPage.where')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {stock.instances.map((instance) => (
                      <tr key={instance.id} data-testid={`spare-part-instance-${instance.id}`} className="border-b border-bambu-dark-tertiary/50">
                        <td className={`${CELL} font-medium`}>
                          <button
                            type="button"
                            onClick={() => setHistory(instance)}
                            aria-label={t('spareParts.history.title', { code: instance.code })}
                            data-hint={t('spareParts.history.title', { code: instance.code })}
                            className="text-white hover:text-bambu-green hover:underline"
                          >
                            {instance.code}
                          </button>
                          {item.kind !== 'part' ? (
                            <span className="ml-2 text-xs">
                              <MarkCell instance={instance} field="serial" canEdit={canWrite} muted />
                            </span>
                          ) : (
                            instance.serial && <span className="ml-2 text-xs text-bambu-gray">{instance.serial}</span>
                          )}
                          {/* A part is valued only where its group counts a life. */}
                          {canValue && item.wear_basis != null && (
                            <button
                              type="button"
                              onClick={() => setValuing(instance)}
                              aria-label={t('spareParts.itemPage.valuationOf', { code: instance.code })}
                              data-hint={t('spareParts.itemPage.valuationOf', { code: instance.code })}
                              className="ml-2 inline-flex rounded p-1 align-middle text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white"
                            >
                              <Landmark className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </td>
                        <td className={CELL}>
                          <MarkCell instance={instance} field="label" canEdit={canWrite} />
                        </td>
                        <td className={`${CELL} text-bambu-gray`}>{t(`spareParts.instanceState.${instance.state}`)}</td>
                        <td className={`${CELL} text-right tabular-nums text-white`}>
                          {t('spareParts.itemPage.hoursValue', { hours: formatQuantity(instance.hours) })}
                        </td>
                        <td className={`${CELL} text-bambu-gray`}>
                          {instance.state === 'installed'
                            ? instance.printer_name
                              ? [
                                  instance.printer_name,
                                  instance.carrier_code
                                    ? t('spareParts.itemPage.inAccessory', { code: instance.carrier_code })
                                    : null,
                                  instance.place,
                                ]
                                  .filter(Boolean)
                                  .join(' · ')
                              : t('spareParts.itemPage.onAnotherPrinter')
                            : instance.shelf_location ?? item.shelf_location ?? '–'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {stock.instances.length === 0 && <p className="py-8 text-center text-bambu-gray">{t('spareParts.itemPage.noParts')}</p>}
              </div>
            </CardContent>
          </Card>
        </section>
      )}

      <section className="space-y-2">
        <h2 className="text-sm font-medium uppercase tracking-wide text-bambu-gray">{t('spareParts.itemPage.acts')}</h2>
        <ActsJournal itemId={item.id} />
      </section>

      {writingOff && <WriteOffModal stock={stock} onClose={() => setWritingOff(false)} />}
      {valuing && (
        <Modal bodyClassName="p-4"
          title={t('spareParts.itemPage.valuationOf', { code: valuing.code })}
          icon={<Landmark className="w-5 h-5 text-bambu-green" />}
          onClose={() => setValuing(null)}
          size="2xl"
        >
          <ValuationSection subject={{ kind: 'instance', id: valuing.id }} currency={currency ?? ''} standalone />
        </Modal>
      )}
      {openAct !== null && <ActModal key={openAct} actId={openAct} onClose={() => setOpenAct(null)} />}
      {history && <PartHistoryModal instance={history} onClose={() => setHistory(null)} />}
    </div>
  );
}
