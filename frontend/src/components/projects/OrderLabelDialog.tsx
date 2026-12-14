import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Download, FileText, Loader2, Printer } from 'lucide-react';
import {
  api,
  type LabelDevice,
  type LabelPictureDpi,
  type LabelTemplate,
  type OrderLabelEntry,
} from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { claimTab, saveFile, showPdfInTab } from '../../utils/labelOutput';
import { labelMediaName } from '../../utils/labelMedia';
import { Button } from '../Button';
import { NumberInput } from '../NumberInput';
import { Select } from '../Select';
import { CardSelect, type CardOption } from '../labels/CardSelect';
import { LabelPicturePreview } from '../labels/LabelPicturePreview';
import { WorkshopDialog } from '../workshop/WorkshopDialog';

/** What the dialog needs of an order: its id, and how a person recognises it. */
export interface OrderForLabel {
  id: number;
  code: string;
  name: string;
}

type Route = 'driver' | 'device';

/** The design an install starts with (m306); preselected, since most farms have one order label. */
const SEEDED_ORDER_DESIGN = 'order_58x22';
const PICTURE_DPIS: LabelPictureDpi[] = [203, 300, 600];
const PREVIEW_DPI: LabelPictureDpi = 203;
const MAX_COPIES = 20;

/**
 * An order's label – the bag or box its finished parts leave in (G04 · N30, upstream #3655).
 *
 * The same designs, sheets, renderer and label printers a spool label uses, offered only the
 * designs drawn for an order. What this bag holds – how many parts, a line such as «Bag 2 of 3»
 * – is typed here and printed, never stored on the order. Several orders are labelled in one go
 * by handing the dialog a list: each keeps its own count and note.
 *
 * ⚠️ The label says what the order page shows the person printing it: the server reads the
 * order, the counts and the last print they may see. Nothing is composed here.
 */
export function OrderLabelDialog({ orders, onClose }: { orders: OrderForLabel[]; onClose: () => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();

  const [entries, setEntries] = useState<Record<number, { quantity: number | null; note: string }>>(() =>
    Object.fromEntries(orders.map((order) => [order.id, { quantity: null, note: '' }])),
  );
  const [copies, setCopies] = useState(1);
  const [route, setRoute] = useState<Route>('driver');
  const [sheetId, setSheetId] = useState<number | null>(null);
  const [startInput, setStartInput] = useState('1');
  const [chosenDesign, setChosenDesign] = useState<number | null | undefined>(undefined);
  // ``null`` on a label printer: the design that fits the tape or cassette it reports.
  const [deviceDesign, setDeviceDesign] = useState<number | null>(null);
  const [pictureDpi, setPictureDpi] = useState<LabelPictureDpi>(300);
  const [printing, setPrinting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [sending, setSending] = useState<number | null>(null);

  const { data: templates } = useQuery({ queryKey: ['label-templates'], queryFn: api.getLabelTemplates });
  const { data: sheets } = useQuery({ queryKey: ['label-sheets'], queryFn: api.getLabelSheets });
  const mayQueue = hasPermission('label_jobs:create');
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences, enabled: mayQueue });
  const { data: allDevices } = useQuery({
    queryKey: ['label-devices'],
    queryFn: api.getLabelDevices,
    enabled: mayQueue && Boolean(settings?.device_labels_enabled),
  });
  const devices = (allDevices ?? []).filter((device: LabelDevice) => device.enabled);
  const routeIsAChoice = mayQueue && Boolean(settings?.device_labels_enabled) && devices.length > 0;
  const effectiveRoute: Route = routeIsAChoice ? route : 'driver';

  const orderDesigns = useMemo(() => (templates ?? []).filter((row) => row.subject === 'order'), [templates]);
  // A label printer has one bit: only the designs drawn for one.
  const deviceDesigns = orderDesigns.filter((row) => row.target === 'thermal');
  const sheet = (sheets ?? []).find((row) => row.id === sheetId) ?? null;
  const preselected = orderDesigns.find((row) => row.builtin_key === SEEDED_ORDER_DESIGN) ?? orderDesigns[0] ?? null;
  const driverDesign = chosenDesign === undefined ? (preselected?.id ?? null) : chosenDesign;

  const body: OrderLabelEntry[] = orders.map((order) => {
    const entry = entries[order.id];
    const note = entry.note.trim();
    return { project_id: order.id, quantity: entry.quantity, note: note || null };
  });
  const first = body[0];

  const cellsPerSheet = sheet ? sheet.cols * sheet.rows : null;
  const start = Number(startInput);
  const startValid = cellsPerSheet === null || (Number.isInteger(start) && start >= 1 && start <= cellsPerSheet);

  const cellComplaint = (design: LabelTemplate): string | null =>
    !sheet || sheet.fitting_design_ids.includes(design.id)
      ? null
      : t('inventory.labels.doesNotFitCell', {
          w: design.width_mm,
          h: design.height_mm,
          cw: sheet.cell_width_mm,
          ch: sheet.cell_height_mm,
        });

  const deviceComplaint = (device: LabelDevice): string | null => {
    const design = deviceDesigns.find((row) => row.id === deviceDesign);
    if (!design || device.fitting_design_ids === null || device.fitting_design_ids.includes(design.id)) return null;
    return device.network
      ? t('inventory.labels.doesNotFitMedia', { w: design.width_mm, h: design.height_mm, media: labelMediaName(device.media, t) })
      : t('inventory.labels.doesNotFitCassette', {
          w: design.width_mm,
          h: design.height_mm,
          cw: device.cassette_width_mm,
          ch: device.cassette_height_mm,
        });
  };

  const asOption = (design: LabelTemplate, complaint: string | null): CardOption => ({
    id: design.id,
    title: design.name,
    description: design.description,
    meta: `${design.width_mm}×${design.height_mm}`,
    complaint,
  });
  const driverOptions = orderDesigns.map((design) => asOption(design, cellComplaint(design)));
  const deviceOptions: CardOption[] = [
    { id: null, title: t('inventory.labels.deviceDesignAuto'), description: t('inventory.labels.deviceDesignAutoHint') },
    ...deviceDesigns.map((design) => asOption(design, null)),
  ];
  const paperOptions: CardOption[] = [
    { id: null, title: t('inventory.labels.sheet.none') },
    ...(sheets ?? []).map((row) => ({
      id: row.id,
      title: row.name,
      description: t(`labelSheets.page.${row.page_size}`, { defaultValue: row.page_size }),
      meta: `${row.cols}×${row.rows}`,
    })),
  ];
  const driverReady =
    driverDesign !== null && !driverOptions.find((option) => option.id === driverDesign)?.complaint && startValid;
  const busy = printing || saving || sending !== null;
  const previewDevice = devices.find((device) => deviceComplaint(device) === null) ?? null;
  const firstOrder = orders[0];
  const previewName = firstOrder ? `${firstOrder.code} · ${firstOrder.name}` : '';
  const previewCaption =
    orders.length > 1 ? t('orderLabels.previewFirstOf', { count: orders.length, name: previewName }) : previewName;

  async function print() {
    if (driverDesign === null || !driverReady || busy) return;
    // ⚠️ Before the await, while this is still the click – see claimTab.
    const tab = claimTab();
    setPrinting(true);
    try {
      const blob = await api.printOrderLabels({
        orders: body,
        template_id: driverDesign,
        copies,
        ...(sheetId !== null ? { sheet_id: sheetId } : {}),
        ...(sheetId !== null && start > 1 ? { starting_position: start } : {}),
      });
      showPdfInTab(tab, blob);
      onClose();
    } catch (error) {
      tab?.close();
      showToast(t('inventory.labels.error', { msg: error instanceof Error ? error.message : String(error) }), 'error');
    } finally {
      setPrinting(false);
    }
  }

  async function savePictures() {
    if (driverDesign === null || busy) return;
    setSaving(true);
    try {
      const saved = await api.renderOrderLabelPictures({ orders: body, template_id: driverDesign, dpi: pictureDpi });
      saveFile(saved.blob, saved.filename ?? (body.length === 1 ? 'bamdude-order-label.png' : 'bamdude-order-labels.zip'));
    } catch (error) {
      showToast(t('inventory.labels.png.error', { msg: error instanceof Error ? error.message : String(error) }), 'error');
    } finally {
      setSaving(false);
    }
  }

  async function sendTo(device: LabelDevice) {
    if (busy) return;
    setSending(device.id);
    try {
      const jobs = await api.createOrderLabelJobs({
        device_id: device.id,
        orders: body,
        copies,
        ...(deviceDesign !== null ? { template_id: deviceDesign } : {}),
      });
      qc.invalidateQueries({ queryKey: ['label-jobs'] });
      showToast(t('inventory.labels.queuedOnDevice', { count: jobs.length }), 'success');
      onClose();
    } catch (error) {
      showToast(error instanceof Error ? error.message : String(error), 'error');
    } finally {
      setSending(null);
    }
  }

  const setEntry = (id: number, patch: Partial<{ quantity: number | null; note: string }>) =>
    setEntries((current) => ({ ...current, [id]: { ...current[id], ...patch } }));

  return (
    <WorkshopDialog
      onClose={onClose}
      title={t('orderLabels.title')}
      subtitle={orders.length === 1 ? previewName : t('orderLabels.selected', { count: orders.length })}
      size="md"
      pending={busy}
      footer={
        <Button variant="secondary" onClick={onClose} disabled={busy}>
          {t('common.cancel')}
        </Button>
      }
    >
      <div className="space-y-3">
        {/* What this bag holds – per order, typed for this print only. */}
        <div className="space-y-2">
          {orders.map((order) => (
            <div key={order.id} className="grid grid-cols-1 sm:grid-cols-[minmax(0,1fr)_7rem] gap-2">
              {orders.length > 1 && (
                <div className="sm:col-span-2 text-xs text-bambu-gray truncate">
                  {order.code} · {order.name}
                </div>
              )}
              <label className="block min-w-0">
                <span className="text-xs text-bambu-gray">{t('orderLabels.note')}</span>
                <input
                  value={entries[order.id].note}
                  maxLength={200}
                  placeholder={t('orderLabels.notePlaceholder')}
                  onChange={(event) => setEntry(order.id, { note: event.target.value })}
                  disabled={busy}
                  data-testid={`order-label-note-${order.id}`}
                  className="w-full mt-1 px-2 py-1 text-sm bg-bambu-dark border border-bambu-dark-tertiary rounded text-white"
                />
              </label>
              <label className="block">
                <span className="text-xs text-bambu-gray">{t('orderLabels.quantity')}</span>
                <NumberInput
                  allowEmpty
                  integer
                  min={0}
                  max={1_000_000}
                  value={entries[order.id].quantity}
                  onChange={(value) => setEntry(order.id, { quantity: value })}
                  disabled={busy}
                  data-testid={`order-label-quantity-${order.id}`}
                  className="w-full mt-1 px-2 py-1 text-sm bg-bambu-dark border border-bambu-dark-tertiary rounded text-white"
                />
              </label>
            </div>
          ))}
          <label className="flex items-center gap-2">
            <span className="text-sm text-white">{t('orderLabels.copies')}</span>
            <NumberInput
              integer
              min={1}
              max={MAX_COPIES}
              value={copies}
              onChange={setCopies}
              disabled={busy}
              data-testid="order-label-copies"
              className="w-20 px-2 py-1 text-sm bg-bambu-dark border border-bambu-dark-tertiary rounded text-white"
            />
            <span className="text-xs text-bambu-gray">{t('orderLabels.copiesHint')}</span>
          </label>
        </div>

        {routeIsAChoice && (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2" role="radiogroup" aria-label={t('inventory.labels.route.title')}>
            {(
              [
                { option: 'driver', title: t('inventory.labels.route.driver'), hint: t('inventory.labels.route.driverHint') },
                { option: 'device', title: t('inventory.labels.route.device'), hint: t('inventory.labels.route.deviceHint') },
              ] as const
            ).map(({ option, title, hint }) => (
              <button
                key={option}
                type="button"
                role="radio"
                aria-checked={effectiveRoute === option}
                disabled={busy}
                onClick={() => setRoute(option)}
                className={`text-left p-2.5 rounded-lg border bg-bambu-dark flex items-center gap-2 disabled:opacity-50 ${
                  effectiveRoute === option ? 'border-bambu-green' : 'border-bambu-dark-tertiary hover:border-bambu-green'
                }`}
              >
                {option === 'driver' ? (
                  <FileText className="w-4 h-4 text-bambu-gray shrink-0" />
                ) : (
                  <Printer className="w-4 h-4 text-bambu-gray shrink-0" />
                )}
                <span className="min-w-0">
                  <span className="block font-medium text-white text-sm">{title}</span>
                  <span className="block text-xs text-bambu-gray">{hint}</span>
                </span>
              </button>
            ))}
          </div>
        )}

        {effectiveRoute === 'driver' && (
          <>
            {(sheets ?? []).length > 0 && (
              <CardSelect
                label={t('inventory.labels.sheet.label')}
                options={paperOptions}
                value={sheetId}
                onChange={(id) => {
                  setSheetId(id);
                  setStartInput('1');
                }}
                disabled={busy}
              />
            )}
            {sheet !== null && <p className="text-xs text-bambu-gray">{t('inventory.labels.sheet.scaleHint')}</p>}
            {cellsPerSheet !== null && (
              <div className="flex items-center gap-3">
                <label htmlFor="order-label-start" className="text-sm text-white whitespace-nowrap">
                  {t('inventory.labels.startingPosition')}
                </label>
                <input
                  id="order-label-start"
                  type="number"
                  min={1}
                  max={cellsPerSheet}
                  step={1}
                  value={startInput}
                  onChange={(event) => setStartInput(event.target.value)}
                  disabled={busy}
                  aria-invalid={!startValid}
                  className={`w-20 px-2 py-1 bg-bambu-dark border rounded text-white text-sm focus:outline-none ${
                    startValid ? 'border-bambu-dark-tertiary focus:border-bambu-green' : 'border-red-600 dark:border-red-500'
                  }`}
                />
                <span className={`text-xs ${startValid ? 'text-bambu-gray' : 'text-red-600 dark:text-red-400'}`}>
                  {t('inventory.labels.startingPositionHint', { max: cellsPerSheet })}
                </span>
              </div>
            )}

            {orderDesigns.length === 0 ? (
              <p className="text-sm text-bambu-gray p-2.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark">
                {t('orderLabels.noDesigns')}
              </p>
            ) : (
              <>
                <CardSelect
                  label={t('inventory.labels.design')}
                  options={driverOptions}
                  value={driverDesign}
                  onChange={setChosenDesign}
                  disabled={busy}
                />
                {driverDesign !== null && first && (
                  <LabelPicturePreview
                    requestKey={['order', driverDesign, first.project_id, first.quantity, first.note].join('|')}
                    load={(signal) =>
                      api.renderOrderLabelPictures({ orders: [first], template_id: driverDesign, dpi: PREVIEW_DPI }, signal)
                    }
                    name={previewName}
                    caption={previewCaption}
                  />
                )}
                <Button className="w-full" disabled={!driverReady || busy} onClick={print}>
                  {printing && <Loader2 className="w-4 h-4 animate-spin" />}
                  {t('common.print')}
                </Button>
                <div className="flex flex-wrap items-center gap-2">
                  <Button variant="secondary" disabled={driverDesign === null || busy} onClick={savePictures}>
                    {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Download className="w-4 h-4" />}
                    {t('inventory.labels.png.save')}
                  </Button>
                  <Select
                    aria-label={t('inventory.labels.png.resolution')}
                    value={pictureDpi}
                    onChange={(event) => setPictureDpi(Number(event.target.value) as LabelPictureDpi)}
                    disabled={busy}
                  >
                    {PICTURE_DPIS.map((dpi) => (
                      <option key={dpi} value={dpi}>
                        {t('inventory.labels.png.dpi', { dpi })}
                      </option>
                    ))}
                  </Select>
                </div>
              </>
            )}
          </>
        )}

        {effectiveRoute === 'device' && (
          <div className="space-y-2">
            {deviceDesigns.length === 0 ? (
              <p className="text-sm text-bambu-gray p-2.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark">
                {t('orderLabels.noDesigns')}
              </p>
            ) : (
              <>
                <CardSelect
                  label={t('inventory.labels.design')}
                  options={deviceOptions}
                  value={deviceDesign}
                  onChange={setDeviceDesign}
                  disabled={busy}
                />
                {previewDevice !== null && first && (
                  <LabelPicturePreview
                    requestKey={['order-device', previewDevice.id, deviceDesign, first.project_id, first.quantity, first.note].join('|')}
                    load={async (signal) => ({
                      blob: await api.previewOrderDeviceLabel(
                        {
                          device_id: previewDevice.id,
                          order: first,
                          ...(deviceDesign !== null ? { template_id: deviceDesign } : {}),
                        },
                        signal,
                      ),
                      warnings: [],
                    })}
                    name={previewName}
                    caption={previewCaption}
                  />
                )}
                {devices.map((device) => {
                  const complaint = deviceComplaint(device);
                  return (
                    <button
                      key={device.id}
                      type="button"
                      disabled={busy || complaint !== null}
                      onClick={() => sendTo(device)}
                      data-hint={complaint ?? undefined}
                      className="w-full text-left p-2 rounded-lg border border-bambu-dark-tertiary hover:border-bambu-green disabled:opacity-50 disabled:hover:border-bambu-dark-tertiary flex items-center gap-2"
                    >
                      <Printer className="w-4 h-4 text-bambu-gray shrink-0" />
                      <div className="flex-1 min-w-0">
                        <div className="text-sm text-white truncate">
                          {device.name || device.model || device.installation_id}
                        </div>
                        <div
                          className={`text-xs truncate ${complaint ? 'text-amber-600 dark:text-amber-400' : 'text-bambu-gray'}`}
                        >
                          {complaint ??
                            (device.network
                              ? t('inventory.labels.deviceMedia', { media: labelMediaName(device.media, t) })
                              : device.cassette_width_mm && device.cassette_height_mm
                                ? t('inventory.labels.deviceCassette', {
                                    width: device.cassette_width_mm,
                                    height: device.cassette_height_mm,
                                  })
                                : t('inventory.labels.deviceCassetteUnknown'))}
                        </div>
                      </div>
                      {sending === device.id && <Loader2 className="w-4 h-4 animate-spin text-bambu-green shrink-0" />}
                    </button>
                  );
                })}
              </>
            )}
          </div>
        )}
      </div>
    </WorkshopDialog>
  );
}
