import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { PrinterLocationSelect } from '../PrinterLocationSelect';
import { Sparkles } from 'lucide-react';
import { api } from '../../api/client';
import type { AutoQueueFilamentOverride, FeedPolicy, Printer, RoutingPreview } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { formatWeight } from '../../utils/weight';
import { getColorName } from '../../utils/colors';
import { stockShortage } from '../../utils/filamentStock';
import { ChannelSuggestions } from './ChannelSuggestions';
import type { AutoModeOptionsState } from './types';
import { modelCompatibility, type ModelCompatibilityMatrix } from '../../utils/modelCompatibility';
import { Select } from '../Select';
import { MixedFilamentList } from '../MixedFilamentList';
import type { MixedFilament } from '../../types/plates';

interface AutoModeOptionsProps {
  options: AutoModeOptionsState;
  onChange: (next: AutoModeOptionsState) => void;
  printers: Printer[] | undefined;
  /** Suggested model from the sliced 3MF — pre-selects when target_model is null. */
  slicedForModel?: string | null;
  modelMatrix?: ModelCompatibilityMatrix;
  /** The target came from the file, not the operator — show it, do not offer it. */
  locked?: boolean;
  preview?: RoutingPreview;
  loading?: boolean;
  failed?: boolean;
  onRetry?: () => void;
  overrides?: AutoQueueFilamentOverride[];
  onOverridesChange?: (overrides: AutoQueueFilamentOverride[]) => void;
  /** Copies the job makes of a plate: what a pinned channel needs from the inventory. */
  copiesForPlate?: (plateIndex: number) => number;
  /** The mixes a plate prints (G01·Н §8): shown under its channels, never a channel of their own. */
  mixesForPlate?: (plateIndex: number) => MixedFilament[] | undefined;
}

/**
 * Auto-distribute mode controls: target model + location filter +
 * force-color-match toggle. The auto-queue scheduler fans the item out
 * to any matching idle printer; backend auto-extracts target_model and
 * required filaments from the 3MF when target_model is left empty.
 */
export function AutoModeOptions({ options, onChange, printers, slicedForModel, modelMatrix, locked = false,
  preview, loading, failed, onRetry, overrides = [], onOverridesChange, copiesForPlate, mixesForPlate }: AutoModeOptionsProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const editable = !!onOverridesChange;
  const canReadStock = hasPermission('inventory:read');
  const canChangeStockSetting = hasPermission('settings:update');
  const suggestModel = options.target_model ?? slicedForModel ?? null;

  // G02 N16 (upstream #3590): what a channel could be pinned to – the filaments loaded on the job's
  // model now and, with the farm's setting on, the inventory's stock.
  const loadedQuery = useQuery({
    queryKey: ['available-filaments', suggestModel, options.target_location_id ?? null],
    queryFn: () => api.getAvailableFilaments(suggestModel as string, options.target_location_id ?? undefined),
    enabled: editable && !!suggestModel,
    staleTime: 30_000,
  });
  const stockQuery = useQuery({
    queryKey: ['filament-stock'],
    queryFn: api.getFilamentStock,
    enabled: editable && canReadStock,
    staleTime: 30_000,
  });
  const stockSetting = useMutation({
    mutationFn: (enabled: boolean) => api.updateSettings({ filament_override_inventory: enabled }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['filament-stock'] });
      void queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
    onError: () => showToast(t('filamentRouting.inventoryColoursFailed'), 'error'),
  });
  const loaded = loadedQuery.data ?? [];
  const stockInfo = stockQuery.data;
  const stock = stockInfo?.enabled && stockInfo.inventory_available ? stockInfo.filaments : null;

  // What each pinned channel needs, over every plate of the job and its copies.
  const neededGrams = useMemo(() => {
    const needed = new Map<number, number>();
    for (const plate of preview?.plates ?? []) {
      const copies = copiesForPlate?.(plate.requested_plate_id) ?? 1;
      for (const filament of plate.filaments) {
        needed.set(filament.slot_id, (needed.get(filament.slot_id) ?? 0) + (filament.used_grams || 0) * copies);
      }
    }
    return needed;
  }, [preview, copiesForPlate]);

  // The file's model can target exact or explicitly compatible machines.
  const availableModels = useMemo(() => {
    const models = new Set<string>();
    (printers ?? []).forEach((p) => {
      if (p.model) models.add(p.model);
    });
    const all = [...models].sort();
    if (!slicedForModel) return all;
    return all.filter((m) => ['exact', 'compatible'].includes(modelCompatibility(slicedForModel, m, modelMatrix)));
  }, [printers, slicedForModel, modelMatrix]);


  return (
    <div className="mb-4 bg-bambu-dark rounded-lg p-3 space-y-3 border border-bambu-green/30">
      <div className="flex items-center gap-2 text-sm text-white">
        <Sparkles className="w-4 h-4 text-bambu-green" />
        <span className="font-medium">{t('printModal.autoMode.title')}</span>
      </div>
      <p className="text-xs text-bambu-gray">{t('printModal.autoMode.hint')}</p>

      <div>
        <label className="text-xs text-bambu-gray block mb-1">
          {t('printModal.autoMode.targetModel')}
        </label>
        <Select
          size="sm"
          tone="raised"
          className="w-full"
          value={options.target_model ?? ''}
          onChange={(e) => onChange({ ...options, target_model: e.target.value || null })}
          disabled={locked}
        >
          <option value="">
            {slicedForModel
              ? t('printModal.autoMode.autoDetectFromFile', { model: slicedForModel })
              : t('printModal.autoMode.autoDetect')}
          </option>
          {availableModels.map((model) => (
            <option key={model} value={model}>
              {model}
            </option>
          ))}
        </Select>
      </div>

      <div>
        <label className="text-xs text-bambu-gray block mb-1">
          {t('printModal.autoMode.targetLocation')}
        </label>
        {/* The same component the printer form uses. These were two independent
            free-text fields, so a place had to be typed twice and matched
            exactly — a slip meant the work waited for a location no printer
            was in, with nothing to say so. */}
        <PrinterLocationSelect
          value={options.target_location_id ?? null}
          onChange={(id) => onChange({ ...options, target_location_id: id })}
        />
      </div>

      <label className="block text-xs text-bambu-gray">
        {t('filamentRouting.feedPolicy')}
        <Select
          size="sm"
          tone="raised"
          className="mt-1 w-full" value={options.feed_policy ?? 'auto'}
          onChange={event => onChange({ ...options, feed_policy: event.target.value as FeedPolicy })}>
          <option value="auto">{t('filamentRouting.feedAuto')}</option>
          <option value="ams_only">{t('filamentRouting.feedAms')}</option>
          <option value="external_only">{t('filamentRouting.feedExternal')}</option>
        </Select>
      </label>

      <label className="flex items-center justify-between gap-3 cursor-pointer">
        <div className="min-w-0 flex-1">
          <span className="text-sm text-white">{t('printModal.autoMode.forceColorMatch')}</span>
          <p className="text-xs text-bambu-gray">{t('printModal.autoMode.forceColorMatchDesc')}</p>
        </div>
        <button type="button" role="switch" aria-checked={options.force_color_match}
          aria-label={t('printModal.autoMode.forceColorMatch')}
          className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
            options.force_color_match ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
          }`}
          onClick={() => onChange({ ...options, force_color_match: !options.force_color_match })}
        >
          <div
            className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${
              options.force_color_match ? 'translate-x-5' : 'translate-x-0.5'
            }`}
          />
        </button>
      </label>

      <label className="flex items-center justify-between gap-3 cursor-pointer">
        <div className="min-w-0 flex-1">
          <span className="text-sm text-white">{t('filamentRouting.baseMaterialMatch')}</span>
          <p className="text-xs text-bambu-gray">{t('filamentRouting.baseMaterialMatchDesc')}</p>
        </div>
        <button type="button" role="switch" aria-checked={options.allow_base_material_match}
          aria-label={t('filamentRouting.baseMaterialMatch')}
          className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
            options.allow_base_material_match ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
          }`}
          onClick={() => onChange({ ...options, allow_base_material_match: !options.allow_base_material_match })}
        >
          <div className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${
            options.allow_base_material_match ? 'translate-x-5' : 'translate-x-0.5'
          }`} />
        </button>
      </label>

      {editable && canReadStock && stockInfo?.inventory_available && (
        <label className="flex items-start gap-2 text-xs cursor-pointer"
          data-hint={canChangeStockSetting ? undefined : t('filamentRouting.inventoryColoursNoPermission')}>
          <input type="checkbox" className="mt-0.5" data-testid="filament-override-inventory"
            checked={stockInfo.enabled} disabled={!canChangeStockSetting || stockSetting.isPending}
            onChange={event => stockSetting.mutate(event.target.checked)} />
          <span className="min-w-0 flex-1">
            <span className="text-white">{t('filamentRouting.inventoryColours')}</span>
            <span className="block text-bambu-gray">{t('filamentRouting.inventoryColoursDesc')}</span>
          </span>
        </label>
      )}

      <div aria-live="polite" className="space-y-3 text-xs">
        {loading && <p className="text-bambu-gray">{t('filamentRouting.loading')}</p>}
        {failed && <div className="text-amber-300">
          <p>{t('filamentRouting.failed')}</p>
          <button type="button" onClick={onRetry} className="underline mt-1">{t('filamentRouting.retry')}</button>
        </div>}
        {preview?.advisory_unavailable && <p className="text-amber-300">{t('filamentRouting.advisoryUnavailable')}</p>}
        {preview?.plates.map(plate => <section key={plate.requested_plate_id} className="border-t border-bambu-dark-tertiary pt-3 space-y-2">
          <p className="text-white font-medium">{t('filamentRouting.plate', { id: plate.plate_id ?? plate.requested_plate_id })}</p>
          {plate.reason && <p className="text-amber-300">{plate.reason.message}</p>}
          {plate.filaments.map(filament => {
            const override = overrides.find(value => value.slot_id === filament.slot_id);
            const update = (patch: Partial<AutoQueueFilamentOverride>) => onOverridesChange?.([
              ...overrides.filter(value => value.slot_id !== filament.slot_id),
              { ...override, slot_id: filament.slot_id, ...patch },
            ]);
            const shortage = stockShortage(override, filament.type, stock, neededGrams.get(filament.slot_id) ?? 0);
            const pinned = override?.color ? {
              filament: override.type || filament.type,
              colour: override.color_name || getColorName(override.color, override.type || filament.type, override.tray_info_idx),
            } : null;
            return <div key={filament.slot_id} className="rounded bg-bambu-dark-secondary p-2 space-y-2">
              <div className="flex gap-2 items-center text-white">
                <span>{t('filamentRouting.channel', { id: filament.slot_id })}</span>
                <span>{filament.type}</span>
                <span>{filament.color ?? '–'}</span>
                {filament.nozzle_id != null && <span className="text-bambu-gray">{t('filamentRouting.nozzle', { id: filament.nozzle_id })}</span>}
              </div>
              {editable && <ChannelSuggestions slotId={filament.slot_id} type={override?.type || filament.type}
                loaded={loaded} stock={stock}
                onPick={pick => update({ ...pick, force_color_match: true })} />}
              <div className="flex gap-3 flex-wrap items-center">
                <label className="text-bambu-gray">{t('filamentRouting.material')}
                  <input aria-label={t('filamentRouting.materialForChannel', { id: filament.slot_id })}
                    value={override?.type ?? filament.type} maxLength={64}
                    onChange={event => update({ type: event.target.value, tray_info_idx: null })}
                    className="ml-2 w-24 bg-bambu-dark rounded px-2 py-1 text-white" />
                </label>
                <label className="flex items-center gap-2 text-bambu-gray">{t('filamentRouting.color')}
                  <input type="color" aria-label={t('filamentRouting.colorForChannel', { id: filament.slot_id })}
                    value={`#${(override?.color ?? filament.color ?? 'FFFFFF').replace('#', '').slice(0, 6)}`}
                    onChange={event => update({ color: event.target.value, color_name: null })} className="w-7 h-6 bg-transparent" />
                </label>
                <label className="flex items-center gap-2 text-white">
                  <input type="checkbox" checked={override?.force_color_match ?? false}
                    onChange={event => update({ force_color_match: event.target.checked })} />
                  {t('filamentRouting.pinColor')}
                </label>
                {override && <button type="button" className="text-bambu-gray underline"
                  onClick={() => onOverridesChange?.(overrides.filter(value => value.slot_id !== filament.slot_id))}>
                  {t('filamentRouting.reset')}
                </button>}
              </div>
              {shortage && pinned && <p className="text-amber-300">
                {shortage.kind === 'none'
                  ? t('filamentRouting.stockNoneWarning', pinned)
                  : t('filamentRouting.stockShort', { ...pinned,
                    remaining: formatWeight(shortage.remaining, t),
                    needed: formatWeight(neededGrams.get(filament.slot_id) ?? 0, t) })}
              </p>}
            </div>;
          })}
          <MixedFilamentList
            mixes={mixesForPlate?.(plate.plate_id ?? plate.requested_plate_id)}
            filaments={plate.filaments.map(filament => ({ ...filament, color: filament.color ?? '' }))}
          />
          {plate.status === 'ok' && <>
            <p className="text-bambu-gray">{t('filamentRouting.compatibilityHint')}</p>
            {plate.groups.length === 0 && !preview.advisory_unavailable && <p className="text-amber-300">{t('filamentRouting.noPrinters', { model: plate.target_model ?? plate.model ?? '–' })}</p>}
            {plate.groups.map(group => <div key={group.key} className="rounded border border-bambu-dark-tertiary p-2 space-y-1">
              <p className="text-white">{group.model} · {t('filamentRouting.nozzles', { count: group.nozzles })} · {t(`filamentRouting.ams_${group.ams}`)}</p>
              <p className={group.compatible ? 'text-bambu-green' : 'text-amber-300'}>
                {t('filamentRouting.counts', { compatible: group.compatible, total: group.total, ready: group.ready })}
              </p>
              {(group.unknown > 0 || group.incompatible > 0) && <p className="text-amber-300">
                {t('filamentRouting.unresolvedCounts', { unknown: group.unknown, incompatible: group.incompatible })}
              </p>}
              {group.reasons.map(reason => <p key={reason.code} className="text-bambu-gray">{reason.message} ({reason.count})</p>)}
            </div>)}
          </>}
        </section>)}
        {overrides.length > 0 && <p className="text-bambu-gray">{t('filamentRouting.nextFileReview')}</p>}
      </div>
    </div>
  );
}
