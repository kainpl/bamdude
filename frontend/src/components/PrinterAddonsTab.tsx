import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Cpu } from 'lucide-react';

import { api, type AddonInfo, type LifeRow, type PrinterSettingsGetResponse, type SparePartInstallation } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useUiPreferences } from '../hooks/useUiPreferences';
import { getAmsLabel } from '../utils/amsHelpers';
import { getPrinterImage } from '../utils/printer';
import { Button } from './Button';
import { formatMoney } from '../utils/currency';
import { BeforeTrackingModal } from './spare-parts/BeforeTrackingModal';
import { ReceiptModal } from './spare-parts/ReceiptModal';

interface Props {
  data: PrinterSettingsGetResponse;
  /** The printer the tab is for: its accessories from the stock are listed by it. */
  printerId?: number;
  onRefetch: () => void;
}

/** What the stock says of a serial the printer reports (spec equipment-wear §2). */
type SerialMark = 'unaccounted' | 'conflict' | null;

// Accessory thumbnails, served statically from `public/img/addons/` — they are NOT
// bundled into the JS; the browser loads them from the server on demand, exactly like
// the printer images under `public/img/printers/`.
//
// EDIT THIS MAP to swap or rename accessory images: keys are the backend's `image_key`,
// values are the filenames sitting in `public/img/addons/`. To use your own picture,
// drop the file into that folder and point the key's value at it (svg or png both work).
// (The printer's OWN row does NOT use this map — see `imageFor` below.)
// Mirrored from BambuStudio — attribution in `public/img/addons/NOTICE.md`.
const ADDON_IMG_BASE = '/img/addons';

const ADDON_IMAGE_FILES: Record<string, string> = {
  // AMS + filament handling
  ams: 'ams.png',
  ams_lite: 'ams_lite.png',
  ams_ht: 'ams_ht.png',
  air_pump: 'air_pump.png',
  filament_buffer_p2s: 'filament_buffer_p2s.png',
  filament_buffer_x2d: 'filament_buffer_x2d.png',
  filament_track: 'filament_track.png',
  // Accessories
  cutting: 'cutting.png',
  exhaust_fan: 'exhaust_fan.png',
  ext: 'ext.png',
  extinguish: 'extinguish.png',
  laser: 'laser.png',
  laser_40: 'laser_40.png',
  nozzle_rack: 'nozzle_rack.png',
  rotary: 'rotary.png',
};

function imageFor(key: string): string | undefined {
  // The printer's own row (`image_key` = "printer_<slug>") reuses the SHARED printer
  // thumbnails under public/img/printers/ — the same images as the printer cards, via
  // getPrinterImage — so there is no duplicate copy. "printer_generic" (unknown model)
  // uses the generic printer illustration moved into public/img/printers/generic.svg.
  if (key.startsWith('printer_')) {
    if (key === 'printer_generic') return '/img/printers/generic.svg';
    return getPrinterImage(key.slice('printer_'.length)); // slug e.g. "x2d" → /img/printers/x2d.png
  }
  const file = ADDON_IMAGE_FILES[key];
  return file ? `${ADDON_IMG_BASE}/${file}` : undefined;
}

/**
 * The printer's add-ons as it reports them; with «Extended maintenance» and the spare-parts right,
 * also the accessories from the stock standing on it (an AMS with its unit, each with the parts
 * in it, its life left and what needs action, as the service-life list says), and the serials the
 * stock knows otherwise: one it lacks is «unaccounted» — to receive, or to enter as installed before
 * tracking —, one another printer reports too is a «conflict». The marks are the server's.
 */
export function PrinterAddonsTab({ data, printerId, onRefetch }: Props) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { data: settings } = useUiPreferences();
  const [receiving, setReceiving] = useState<string | null>(null);
  const [entering, setEntering] = useState<string | null>(null);
  const addons = data.addons ?? [];
  const withStock =
    printerId != null && settings?.extended_maintenance_enabled === true && hasPermission('spare_parts:read');
  const { data: marks } = useQuery({
    queryKey: ['printer-accessory-marks', printerId],
    queryFn: () => api.getAccessoryMarks(printerId!),
    enabled: withStock,
  });
  const { data: groups } = useQuery({
    queryKey: ['spare-parts', 'groups', false],
    queryFn: () => api.getSparePartGroups(false),
    enabled: receiving != null,
  });
  const markOf = (serial: string | null | undefined): SerialMark => {
    if (!withStock || !serial || !marks) return null;
    if (marks.conflicts.includes(serial)) return 'conflict';
    if (marks.unaccounted.includes(serial)) return 'unaccounted';
    return null;
  };
  const mayReceive = hasPermission('spare_parts:update');

  if (addons.length === 0 && !withStock) {
    return <div className="text-bambu-gray">{t('printerSettings.waitingForPrinter')}</div>;
  }

  return (
    <div className="space-y-4">
      {addons.length === 0 ? (
        <div className="text-bambu-gray">{t('printerSettings.waitingForPrinter')}</div>
      ) : (
        <div className="space-y-2">
          {addons.map((a) => (
            <AddonRow
              key={`${a.name}-${a.display_name}`}
              addon={a}
              mark={markOf(a.serial)}
              onReceive={mayReceive && a.serial ? () => setReceiving(a.serial!) : undefined}
              onBeforeTracking={mayReceive && a.serial ? () => setEntering(a.serial!) : undefined}
            />
          ))}
        </div>
      )}
      {withStock && <StockAccessories printerId={printerId} />}
      <button
        type="button"
        className="px-3 py-1 bg-bambu-dark hover:bg-bambu-dark-tertiary rounded text-white text-sm"
        onClick={onRefetch}
      >
        {t('printerSettings.parts.refresh')}
      </button>
      {receiving != null && groups && (
        <ReceiptModal groups={groups} initialSerial={receiving} onClose={() => setReceiving(null)} />
      )}
      {entering != null && printerId != null && (
        <BeforeTrackingModal
          printerId={printerId}
          printerModel={null}
          totalHours={null}
          initialSerial={entering}
          onClose={() => setEntering(null)}
        />
      )}
    </div>
  );
}

/** The accessories from the stock standing on the printer, each with the parts in it. */
function StockAccessories({ printerId }: { printerId: number }) {
  const { t } = useTranslation();
  const query = { printer_id: printerId, current: true };
  const { data } = useQuery({
    queryKey: ['spare-parts', 'installations', query],
    queryFn: () => api.getSparePartInstallations(query),
  });
  // The service-life list's rows (one item row is enough: the subjects are what is read).
  const { data: life } = useQuery({
    queryKey: ['spare-parts', 'life', 'subjects'],
    queryFn: () => api.getSparePartLife({ limit: 1 }),
  });
  const lifeOf = new Map(
    (life?.subjects ?? []).filter((row) => row.subject.kind === 'instance').map((row) => [row.subject.id, row]),
  );
  const accessories = (data ?? []).filter((row) => row.item.kind !== 'part');
  return (
    <div className="space-y-2">
      <h3 className="text-sm font-medium text-white">{t('printerSettings.addons.stockTitle')}</h3>
      {data && accessories.length === 0 && (
        <p className="text-sm text-bambu-gray">{t('printerSettings.addons.stockEmpty')}</p>
      )}
      {accessories.map((row) => (
        <StockAccessory key={row.id} row={row} life={lifeOf.get(row.instance_id)} />
      ))}
    </div>
  );
}

/** Units as the server rounds them: up to two decimals, no trailing zeros. */
function units(value: number): string {
  return String(Math.round(value * 100) / 100);
}

function StockAccessory({ row, life }: { row: SparePartInstallation; life?: LifeRow }) {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const query = { carrier_instance_id: row.instance_id, current: true };
  const { data: parts } = useQuery({
    queryKey: ['spare-parts', 'installations', query],
    queryFn: () => api.getSparePartInstallations(query),
  });
  return (
    <div
      data-testid={`stock-accessory-${row.instance_id}`}
      className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark p-3"
    >
      <div className="font-medium text-white">{row.item.name}</div>
      <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-bambu-gray">
        <span>{row.instance_code}</span>
        {row.serial && (
          <span>
            {t('printerSettings.addons.serial')}: <span className="text-bambu-light">{row.serial}</span>
          </span>
        )}
        {row.ams_unit != null && <span>{t('printerSettings.addons.amsUnit', { n: getAmsLabel(row.ams_unit) })}</span>}
        {life?.left != null && (
          <span>{t('printerSettings.addons.lifeLeft', { left: units(life.left), unit: t(`spareParts.valuation.units.${life.basis}`) })}</span>
        )}
      </div>
      {life && (life.level !== 'ok' || life.needs_action) && (
        <div className="mt-1 flex flex-wrap gap-1.5">
          {life.level !== 'ok' && (
            <span
              className={`rounded px-1.5 py-0.5 text-xs ${
                life.level === 'soon'
                  ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                  : 'bg-red-500/15 text-red-600 dark:text-red-400'
              }`}
            >
              {life.level === 'soon' ? t('spareParts.lifeSection.soon') : t('spareParts.lifeSection.due')}
            </span>
          )}
          {life.needs_action && (
            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-xs text-amber-700 dark:text-amber-300">
              {t('spareParts.lifeSection.needsAction')}
              {life.pending_amount != null &&
                ` · ${t('spareParts.lifeSection.waiting', { amount: formatMoney(life.pending_amount, settings?.currency) })}`}
            </span>
          )}
        </div>
      )}
      {parts && parts.length > 0 && (
        <div className="mt-2 border-t border-bambu-dark-tertiary pt-2">
          <div className="text-xs text-bambu-gray">{t('printerSettings.addons.parts')}</div>
          <ul className="mt-1 space-y-0.5 text-sm text-white">
            {parts.map((part) => (
              <li key={part.id}>
                <span>{part.item.name}</span>
                <span className="ml-2 text-xs text-bambu-gray">{part.instance_code}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function AddonRow({
  addon,
  mark,
  onReceive,
  onBeforeTracking,
}: {
  addon: AddonInfo;
  mark: SerialMark;
  onReceive?: () => void;
  onBeforeTracking?: () => void;
}) {
  const { t } = useTranslation();
  const img = imageFor(addon.image_key);
  return (
    <div
      data-testid={addon.serial ? `addon-${addon.serial}` : undefined}
      className="flex items-center gap-3 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark p-3"
    >
      <div className="flex h-14 w-14 flex-shrink-0 items-center justify-center">
        {img ? (
          <img src={img} alt="" className="max-h-14 max-w-14 object-contain" />
        ) : (
          <Cpu className="h-8 w-8 text-bambu-gray" />
        )}
      </div>
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium text-white">{addon.display_name}</div>
        <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-bambu-gray">
          {addon.sw_ver && (
            <span>
              {t('printerSettings.addons.firmware')}: <span className="text-bambu-light">{addon.sw_ver}</span>
            </span>
          )}
          {addon.hw_ver && (
            <span>
              {t('printerSettings.addons.hardware')}: <span className="text-bambu-light">{addon.hw_ver}</span>
            </span>
          )}
          {addon.serial && (
            <span>
              {t('printerSettings.addons.serial')}: <span className="text-bambu-light">{addon.serial}</span>
            </span>
          )}
        </div>
        {mark && (
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <span
              className="rounded bg-amber-500/15 px-1.5 py-0.5 text-xs text-amber-700 dark:text-amber-300"
              data-hint={t(mark === 'conflict' ? 'printerSettings.addons.conflictHint' : 'printerSettings.addons.unaccountedHint')}
            >
              {t(mark === 'conflict' ? 'printerSettings.addons.conflict' : 'printerSettings.addons.unaccounted')}
            </span>
            {mark === 'unaccounted' && onReceive && (
              <Button type="button" size="sm" variant="secondary" onClick={onReceive}>
                {t('printerSettings.addons.receive')}
              </Button>
            )}
            {mark === 'unaccounted' && onBeforeTracking && (
              <Button type="button" size="sm" variant="secondary" onClick={onBeforeTracking}>
                {t('spareParts.beforeTracking.title')}
              </Button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
