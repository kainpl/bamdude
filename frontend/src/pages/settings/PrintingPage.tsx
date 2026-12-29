import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { NumberInput } from '../../components/NumberInput';
import { Loader2, Archive, MapPin, Plus, RotateCcw, Trash2, Zap, Calendar, X, Printer, Lock, ChevronDown, Save, Flame, Code, Pencil, Sparkles, Tag, Clock, ListOrdered } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api, macrosApi } from '../../api/client';
import type { ModelDispatchOrder, Macro, MacroCreate, MacroUpdate } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { getCurrencySymbol, SUPPORTED_CURRENCIES } from '../../utils/currency';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { Button } from '../../components/Button';
import { Select } from '../../components/Select';
import { Modal } from '../../components/Modal';
import { ConfirmModal } from '../../components/ConfirmModal';
import { GcodeEditor } from '../../components/GcodeEditor';
import { Toggle } from '../../components/Toggle';
import { useToast } from '../../contexts/ToastContext';
import { useState, useEffect, useId } from 'react';
import { PrintOptionsPreferencesPanel } from '../../components/settings/PrintOptionsPreferencesPanel';
import { ArchivedPrintersPanel } from '../../components/settings/ArchivedPrintersPanel';
import { StaggerGroupPickers } from '../../components/settings/StaggerGroupPickers';
import { StaggerHoldWarning } from '../../components/settings/StaggerHoldWarning';
import { StaggerLoads } from '../../components/settings/StaggerLoads';
import { loadsUneven, MAX_LOAD } from '../../components/settings/staggerLoadRules';
import { PrinterLocationsCard } from '../../components/settings/PrinterLocationsCard';
import { PrinterTagsCard } from '../../components/settings/PrinterTagsCard';
import { PreheatFilamentTargetsEditor } from '../../components/PreheatFilamentTargetsEditor';
import { useSettingsDraft } from './settingsDraftContext';



// The server's rule for a price sensor (schemas/settings.py ENERGY_PRICE_ENTITY_PATTERN, never empty here).
const PRICE_ENTITY_PATTERN = /^(sensor|input_number|number)\.[a-z0-9_]+$/;

export function PrintingPage() {
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { isAdmin, hasPermission } = useAuth();
  const { settings, localSettings, setLocalSettings, updateSetting, updateMutation } = useSettingsDraft();
  // In Spoolman mode there is no built-in stock to list (G02 N16), so its toggle is not offered.
  const { data: spoolmanSettings } = useQuery({ queryKey: ['spoolman-settings'], queryFn: api.getSpoolmanSettings });
  const spoolmanMode = (spoolmanSettings?.spoolman_enabled ?? '').trim().toLowerCase() === 'true';

  const macroHeadingId = useId();

  // Macro management state
  const [showMacroModal, setShowMacroModal] = useState(false);
  const [editingMacro, setEditingMacro] = useState<Macro | null>(null);
  const [macroForm, setMacroForm] = useState<MacroCreate>({
    name: '',
    description: null,
    printer_models: ['*'],
    swap_mode_only: false,
    swap_profile: null,
    event: 'swap_mode_start',
    action_type: 'gcode',
    mqtt_action: null,
    mqtt_action_param: null,
    trigger_layer: null,
    delay_seconds: 0,
    gcode: '',
    enabled: true,
  });
  const [deleteMacroId, setDeleteMacroId] = useState<number | null>(null);

  // Macros
  const { data: macros } = useQuery({
    queryKey: ['macros'],
    queryFn: macrosApi.getMacros,
  });

  const { data: macroMeta } = useQuery({
    queryKey: ['macroMeta'],
    queryFn: macrosApi.getMacroMeta,
  });

  const createMacroMutation = useMutation({
    mutationFn: (data: MacroCreate) => macrosApi.createMacro(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['macros'] });
      setShowMacroModal(false);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const updateMacroMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: MacroUpdate }) => macrosApi.updateMacro(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['macros'] });
      setShowMacroModal(false);
      setEditingMacro(null);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const deleteMacroMutation = useMutation({
    mutationFn: (id: number) => macrosApi.deleteMacro(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['macros'] });
      setDeleteMacroId(null);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const handleOpenAddMacro = () => {
    setEditingMacro(null);
    setMacroForm({
      name: '',
      description: null,
      printer_models: ['*'],
      swap_mode_only: false,
      swap_profile: null,
      event: 'swap_mode_start',
      action_type: 'gcode',
      mqtt_action: null,
      mqtt_action_param: null,
      trigger_layer: null,
      delay_seconds: 0,
      gcode: '',
      enabled: true,
    });
    setShowMacroModal(true);
  };

  const handleOpenEditMacro = (macro: Macro) => {
    setEditingMacro(macro);
    setMacroForm({
      name: macro.name,
      description: macro.description,
      printer_models: macro.printer_models,
      swap_mode_only: macro.swap_mode_only,
      swap_profile: macro.swap_profile,
      event: macro.event,
      action_type: macro.action_type,
      mqtt_action: macro.mqtt_action,
      mqtt_action_param: macro.mqtt_action_param,
      trigger_layer: macro.trigger_layer,
      delay_seconds: macro.delay_seconds,
      gcode: macro.gcode,
      enabled: macro.enabled,
    });
    setShowMacroModal(true);
  };

  const handleSaveMacro = () => {
    if (editingMacro) {
      updateMacroMutation.mutate({ id: editingMacro.id, data: macroForm });
    } else {
      createMacroMutation.mutate(macroForm);
    }
  };

  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  // The electricity price source. Choosing a sensor is committed by its button, not by typing:
  // the save makes the server read the sensor at once, so a half-typed entity must never reach
  // the debounced save. The draft lives here until the server holds it.
  const [priceSourceDraft, setPriceSourceDraft] = useState<{ source: 'fixed' | 'homeassistant'; entity: string } | null>(null);
  const savedPriceSource = localSettings?.energy_price_source ?? 'fixed';
  const savedPriceEntity = localSettings?.energy_price_ha_entity ?? '';
  const shownPriceSource = priceSourceDraft?.source ?? savedPriceSource;
  const shownPriceEntity = priceSourceDraft?.entity ?? savedPriceEntity;
  const canEditPriceSource = isAdmin && hasPermission('settings:update');
  const priceEntityValid = PRICE_ENTITY_PATTERN.test(shownPriceEntity.trim());
  const priceSourcePending = !!priceSourceDraft && priceSourceDraft.source === 'homeassistant' &&
    (savedPriceSource !== 'homeassistant' || savedPriceEntity !== priceSourceDraft.entity.trim());
  useEffect(() => {
    // The server holds what was drafted: the draft has done its work.
    if (priceSourceDraft && settings && (settings.energy_price_source ?? 'fixed') === priceSourceDraft.source &&
      (priceSourceDraft.source === 'fixed' || (settings.energy_price_ha_entity ?? '') === priceSourceDraft.entity.trim())) {
      setPriceSourceDraft(null);
    }
  }, [settings, priceSourceDraft]);
  const choosePriceSource = (source: 'fixed' | 'homeassistant') => {
    if (source === 'homeassistant') {
      setPriceSourceDraft({ source, entity: shownPriceEntity });
      return;
    }
    setPriceSourceDraft(null);
    if (savedPriceSource !== 'fixed') updateSetting('energy_price_source', 'fixed');
  };
  const applyPriceSensor = () => {
    if (!priceSourceDraft || !priceEntityValid) return;
    if (!canEditPriceSource) {
      showToast(t('settings.toast.noPermissionUpdate'), 'error');
      return;
    }
    const entity = priceSourceDraft.entity.trim();
    setLocalSettings(prev => prev ? { ...prev, energy_price_source: 'homeassistant', energy_price_ha_entity: entity } : prev);
  };
  const { data: priceSensorEntities } = useQuery({
    queryKey: ['ha-bindable-entities', 'energy-price'],
    queryFn: () => api.getBindableHAEntities(),
    enabled: shownPriceSource === 'homeassistant' && canEditPriceSource && !!localSettings?.ha_enabled,
    staleTime: 60_000,
    retry: false,
  });

  // With a split on, the concurrent cap is per group, not farm-wide — so the
  // field has to say so, or the same number reads as a very different promise.
  const staggerSplitOn = !!(localSettings?.stagger_split_by_tags || localSettings?.stagger_split_by_location);
  // Likewise once some printer weighs other than 1: the number is then a sum of loads, not a count of printers.
  const staggerByLoad = loadsUneven(printers ?? [], localSettings?.stagger_model_loads, localSettings?.stagger_default_load ?? 1);

  return (
    <>
      <div id="page-printing" className="space-y-4">
        {/* Saved Print Profiles — admin view of every per-(user, model)
              PrintModal toggle preference. Add/edit/delete and copy across
              users so onboarding a new operator can inherit the lead's
              calibrated defaults. */}
          <Card id="card-print-options-prefs">
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2">
                <Save className="w-4 h-4 text-bambu-green" />
                {t('printOptionsPrefs.cardTitle')}
              </h3>
            </CardHeader>
            <CardContent>
              <PrintOptionsPreferencesPanel />
            </CardContent>
          </Card>

          {/* Locations — its own card, and gated on the permission the
              locations API actually checks. It used to sit INSIDE the archived
              printers card, which put it under printers:delete: anyone who
              could manage places but not retire a printer never saw it. */}
          {hasPermission('printers:update') && (
            <Card id="card-printer-locations">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <MapPin className="w-4 h-4 text-bambu-green" />
                  {t('printers.locations.title')}
                </h3>
              </CardHeader>
              <CardContent>
                <PrinterLocationsCard />
              </CardContent>
            </Card>
          )}

          {/* Tags — beside Locations because they answer the same kind of
              question about a printer, and behind the same gate: the tags API
              checks printers:update too. A place is where a printer stands and
              it has exactly one; a tag is a label and it can carry several,
              which is why these are two cards and not one. */}
          {hasPermission('printers:update') && (
            <Card id="card-printer-tags">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <Tag className="w-4 h-4 text-bambu-green" />
                  {t('printers.tags.title')}
                </h3>
              </CardHeader>
              <CardContent>
                <PrinterTagsCard />
              </CardContent>
            </Card>
          )}

          {/* Archived printers — soft-retired printers, hidden everywhere else.
              Restore (unarchive) or delete permanently. Admin-grade
              (printers:delete), the same gate as the archive action itself. */}
          {hasPermission('printers:delete') && (
            <Card id="card-archived-printers">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <Archive className="w-4 h-4 text-bambu-green" />
                  {t('printers.archive.sectionTitle')}
                </h3>
              </CardHeader>
              <CardContent>
                <ArchivedPrintersPanel />
              </CardContent>
            </Card>
          )}

          {/* Cost Tracking */}
          <Card id="card-cost-tracking">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.costTracking')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('settings.currency')}</label>
                <Select
                  className="w-full"
                  value={localSettings.currency}
                  onChange={(e) => updateSetting('currency', e.target.value)}
                >
                  {SUPPORTED_CURRENCIES.map((c) => (
                    <option key={c.code} value={c.code}>{c.label}</option>
                  ))}
                </Select>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.defaultFilamentCost')}
                </label>
                <div className="relative">
                  <span className="absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray text-sm pointer-events-none">
                    {getCurrencySymbol(localSettings.currency)}
                  </span>
                  <NumberInput
                    step="0.01"
                    min={0}
                    value={localSettings.default_filament_cost}
                    onChange={(v) => updateSetting('default_filament_cost', v)}
                    fallback={0}
                    style={{ paddingLeft: `${Math.max(2, getCurrencySymbol(localSettings.currency).length * 0.6 + 1)}rem` }}
                    className="w-full pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                </div>
              </div>
              <div>
                <label htmlFor="energy-price-source" className="block text-sm text-bambu-gray mb-1">
                  {t('settings.electricityPriceSource')}
                </label>
                <Select
                  id="energy-price-source"
                  className="w-full"
                  value={shownPriceSource}
                  onChange={(e) => choosePriceSource(e.target.value as 'fixed' | 'homeassistant')}
                  disabled={!canEditPriceSource}
                >
                  <option value="fixed">{t('settings.electricityPriceSourceFixed')}</option>
                  <option value="homeassistant">{t('settings.electricityPriceSourceHA')}</option>
                </Select>
              </div>
              {shownPriceSource === 'homeassistant' && (
                <div>
                  <label htmlFor="energy-price-entity" className="block text-sm text-bambu-gray mb-1">
                    {t('settings.electricityPriceEntity')}
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <input
                      id="energy-price-entity"
                      type="text"
                      list="energy-price-entities"
                      value={shownPriceEntity}
                      onChange={(e) => setPriceSourceDraft({ source: 'homeassistant', entity: e.target.value })}
                      onKeyDown={(e) => { if (e.key === 'Enter') applyPriceSensor(); }}
                      placeholder="sensor.electricity_price"
                      disabled={!canEditPriceSource}
                      autoComplete="off"
                      spellCheck={false}
                      className="flex-1 min-w-[12rem] px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none disabled:opacity-60"
                    />
                    <datalist id="energy-price-entities">
                      {(priceSensorEntities ?? []).filter((entity) => entity.domain === 'sensor').map((entity) => (
                        <option key={entity.entity_id} value={entity.entity_id}>
                          {`${entity.friendly_name}${entity.state !== null ? ` – ${entity.state}` : ''}${entity.unit_of_measurement ? ` ${entity.unit_of_measurement}` : ''}`}
                        </option>
                      ))}
                    </datalist>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={applyPriceSensor}
                      disabled={!canEditPriceSource || !priceSourcePending || !priceEntityValid || updateMutation.isPending}
                    >
                      {updateMutation.isPending && priceSourcePending && <Loader2 className="w-4 h-4 animate-spin" />}
                      {updateMutation.isPending && priceSourcePending ? t('settings.electricityPriceReading') : t('settings.electricityPriceApply')}
                    </Button>
                  </div>
                  <p className="text-xs text-bambu-gray mt-1">
                    {localSettings.ha_enabled ? t('settings.electricityPriceEntityHelp') : t('settings.electricityPriceNeedsHA')}
                  </p>
                </div>
              )}
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {savedPriceSource === 'homeassistant' ? t('settings.electricityCostLastRead') : t('settings.electricityCost')}
                </label>
                <div className="relative">
                  <span className="absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray text-sm pointer-events-none">
                    {getCurrencySymbol(localSettings.currency)}
                  </span>
                  <NumberInput
                    step="0.001"
                    min={0}
                    value={localSettings.energy_cost_per_kwh}
                    onChange={(v) => updateSetting('energy_cost_per_kwh', v)}
                    fallback={0}
                    disabled={savedPriceSource === 'homeassistant'}
                    style={{ paddingLeft: `${Math.max(2, getCurrencySymbol(localSettings.currency).length * 0.6 + 1)}rem` }}
                    className="w-full pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none disabled:opacity-70"
                  />
                </div>
                {savedPriceSource === 'homeassistant' && (
                  <p className="text-xs text-bambu-gray mt-1">{t('settings.electricityCostFromHAHelp')}</p>
                )}
              </div>
            </CardContent>
          </Card>
          {/* Macros */}
          <Card id="card-macros">
            <CardHeader>
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                  <Code className="w-5 h-5 text-amber-600 dark:text-amber-400" />
                  {t('settings.macros')}
                </h2>
                <Button size="sm" onClick={handleOpenAddMacro}>
                  <Plus className="w-4 h-4" />
                  {t('settings.addMacro')}
                </Button>
              </div>
            </CardHeader>
            <CardContent>
              {!macros || macros.length === 0 ? (
                <p className="text-sm text-bambu-gray">{t('settings.noMacros')}</p>
              ) : (
                <div className="space-y-2 max-h-[24rem] overflow-y-auto pr-1">
                  {macros.map((macro) => (
                    <div
                      key={macro.id}
                      className="flex items-center justify-between p-3 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary"
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="font-medium text-white text-sm">{macro.name}</span>
                            <span className="text-xs px-1.5 py-0.5 rounded bg-amber-900/40 text-amber-400 border border-amber-800/50">
                              {t(`settings.macroEvents.${macro.event}` as const) || macro.event}
                            </span>
                            {!(macro.printer_models.length === 1 && macro.printer_models[0] === '*') && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-dark-tertiary text-bambu-gray">
                                {macro.printer_models.map(code => macroMeta?.printer_models?.[code] || code).join(', ')}
                              </span>
                            )}
                            {macro.swap_mode_only && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-purple-900/40 text-purple-400 border border-purple-800/50" data-hint={t('settings.macroSwapOnly')}>{t('settings.macroSwapBadge')}</span>
                            )}
                            {macro.action_type === 'mqtt_action' && (
                              <span
                                className="text-xs px-1.5 py-0.5 rounded bg-amber-900/40 text-amber-400 border border-amber-800/50"
                                data-hint={[macro.mqtt_action, macro.mqtt_action_param].filter(Boolean).join(': ')}
                              >
                                MQTT
                              </span>
                            )}
                            {macro.trigger_layer != null && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-sky-900/40 text-sky-400 border border-sky-800/50">
                                {t('settings.macroLayerBadge', { layer: macro.trigger_layer })}
                              </span>
                            )}
                            {macro.action_type !== 'mqtt_action' && macro.gcode && <span className="text-xs text-bambu-gray" data-hint={t('settings.macroHasGcode')}><Code className="w-3 h-3 inline" /></span>}
                            {!macro.is_custom && <span className="text-xs text-bambu-gray" data-hint={t('settings.macroBuiltIn')}><Lock className="w-3 h-3 inline" /></span>}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-2 flex-shrink-0 ml-3">
                        <Toggle checked={macro.enabled} onChange={(checked) => updateMacroMutation.mutate({ id: macro.id, data: { enabled: checked } })} />
                        <button onClick={() => handleOpenEditMacro(macro)} className="p-1.5 text-bambu-gray hover:text-white transition-colors" aria-label={t('settings.editMacro')} data-hint={t('settings.editMacro')}><Pencil className="w-4 h-4" /></button>
                        {macro.is_custom ? (
                          <button onClick={() => setDeleteMacroId(macro.id)} className="p-1.5 text-bambu-gray hover:text-red-600 dark:hover:text-red-400 transition-colors"><Trash2 className="w-4 h-4" /></button>
                        ) : (
                          <span className="p-1.5 text-bambu-dark-tertiary"><Lock className="w-4 h-4" /></span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          {/* G-code Injection (#422) — per-printer-model start/end snippets
              spliced into plate gcode at print time. Toggle lives in PrintModal;
              this card is the place where operators define the snippets.

              Directly under Macros on purpose: both are "gcode this install
              sends that the slicer did not", and they were a column apart with
              unrelated cards between them. */}
          <Card id="card-gcode-injection">
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2">
                <Code className="w-4 h-4 text-bambu-green" />
                {t('settings.gcodeInjection')}
              </h3>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-xs text-bambu-gray">
                {t('settings.gcodeInjectionDescription')}
              </p>
              {(() => {
                const gcodeSnippets: Record<string, { start_gcode: string; end_gcode: string }> = (() => {
                  try {
                    return localSettings.gcode_snippets ? JSON.parse(localSettings.gcode_snippets) : {};
                  } catch {
                    return {};
                  }
                })();
                const printerModels = [...new Set((printers || []).filter((p) => p.model).map((p) => p.model as string))].sort();

                const updateSnippet = (model: string, field: 'start_gcode' | 'end_gcode', value: string) => {
                  const updated = { ...gcodeSnippets };
                  if (!updated[model]) {
                    updated[model] = { start_gcode: '', end_gcode: '' };
                  }
                  updated[model][field] = value;
                  if (!updated[model].start_gcode && !updated[model].end_gcode) {
                    delete updated[model];
                  }
                  const newValue = Object.keys(updated).length > 0 ? JSON.stringify(updated) : '';
                  setLocalSettings(prev => prev ? { ...prev, gcode_snippets: newValue } : null);
                };

                const saveGcodeSnippets = () => {
                  if (localSettings.gcode_snippets !== settings?.gcode_snippets) {
                    updateMutation.mutate({ gcode_snippets: localSettings.gcode_snippets });
                  }
                };

                if (printerModels.length === 0) {
                  return (
                    <p className="text-sm text-bambu-gray italic">
                      {t('settings.gcodeInjectionNoPrinters')}
                    </p>
                  );
                }

                return printerModels.map((model) => {
                  const snippet = gcodeSnippets[model] || { start_gcode: '', end_gcode: '' };
                  const hasContent = !!(snippet.start_gcode || snippet.end_gcode);
                  return (
                    <details
                      key={model}
                      open={hasContent}
                      className="border border-bambu-dark-tertiary rounded-lg px-3 py-2 group"
                    >
                      <summary className="cursor-pointer flex items-center gap-2 list-none">
                        <ChevronDown className="w-4 h-4 text-bambu-gray transition-transform group-open:rotate-180" />
                        <h4 className="text-sm font-medium text-white">{model}</h4>
                        {hasContent && (
                          <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-green/20 text-bambu-green">
                            {t('settings.gcodeConfigured')}
                          </span>
                        )}
                      </summary>
                      <div className="space-y-2 mt-2">
                        <div>
                          <label className="block text-xs text-bambu-gray mb-1">
                            {t('settings.gcodeStartLabel')}
                          </label>
                          <textarea
                            value={snippet.start_gcode}
                            onChange={(e) => updateSnippet(model, 'start_gcode', e.target.value)}
                            onBlur={saveGcodeSnippets}
                            placeholder={t('settings.gcodeStartPlaceholder')}
                            rows={3}
                            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-xs font-mono focus:outline-none focus:border-bambu-green resize-y"
                          />
                        </div>
                        <div>
                          <label className="block text-xs text-bambu-gray mb-1">
                            {t('settings.gcodeEndLabel')}
                          </label>
                          <textarea
                            value={snippet.end_gcode}
                            onChange={(e) => updateSnippet(model, 'end_gcode', e.target.value)}
                            onBlur={saveGcodeSnippets}
                            placeholder={t('settings.gcodeEndPlaceholder')}
                            rows={3}
                            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-xs font-mono focus:outline-none focus:border-bambu-green resize-y"
                          />
                        </div>
                      </div>
                    </details>
                  );
                });
              })()}
            </CardContent>
          </Card>

          {/* Queue & Scheduling */}
          <Card id="card-queue">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Calendar className="w-5 h-5 text-bambu-green" />
                {t('settings.queueAndScheduling')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Staggered Start */}
              <div className="space-y-3">
                <div className="flex items-center gap-2 text-white">
                  <Zap className="w-4 h-4 text-yellow-600 dark:text-yellow-400" />
                  <span className="font-medium">{t('settings.staggeredStart')}</span>
                </div>
                <p className="text-xs text-bambu-gray">
                  {t('settings.staggeredStartDescription')}
                </p>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">
                      {t('settings.staggerEnabled')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-0.5">
                      {t('settings.staggerEnabledDescription')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.stagger_enabled ?? false}
                      onChange={(e) => updateSetting('stagger_enabled', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                {localSettings.stagger_enabled && (
                  <>
                    <div className="flex items-center justify-between">
                      <div>
                        <label htmlFor="stagger-limit" className="block text-sm text-white">
                          {/* The keys stand whole: the settings search reads them from here. */}
                          {t(staggerByLoad
                            ? (staggerSplitOn ? 'settings.staggerLoadLimitPerGroup' : 'settings.staggerLoadLimit')
                            : (staggerSplitOn ? 'settings.staggerConcurrentPerGroup' : 'settings.staggerConcurrent'))}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t(staggerByLoad
                            ? (staggerSplitOn ? 'settings.staggerLoadLimitPerGroupDescription' : 'settings.staggerLoadLimitDescription')
                            : (staggerSplitOn ? 'settings.staggerConcurrentPerGroupDescription' : 'settings.staggerConcurrentDescription'))}
                        </p>
                      </div>
                      <NumberInput
                        min={1}
                        max={MAX_LOAD}
                        step="1"
                        value={localSettings.stagger_concurrent ?? 2}
                        onChange={(v) => updateSetting('stagger_concurrent', v)}
                        integer
                        fallback={2}
                        id="stagger-limit"
                        className="w-28 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                      />
                    </div>
                    <div className="flex items-center justify-between">
                      <div>
                        <label className="block text-sm text-white">
                          {t('settings.staggerInterval')}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t('settings.staggerIntervalDescription')}
                        </p>
                      </div>
                      {/* ⚠️ 0 is a real value here — cap the concurrent starts (and wait
                          for the bed, if that is on) but add no delay on top. The old
                          `parseInt(...) || 5` could never store it: 0 is falsy, so typing
                          zero silently became five. */}
                      <NumberInput
                        min={0}
                        max={60}
                        step="1"
                        value={localSettings.stagger_interval_minutes ?? 5}
                        onChange={(v) => updateSetting('stagger_interval_minutes', v)}
                        integer
                        fallback={5}
                        className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                      />
                    </div>
                    <div className="flex items-center justify-between">
                      <div>
                        <label className="block text-sm text-white">
                          {t('settings.staggerWaitForBed')}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t('settings.staggerWaitForBedDescription')}
                        </p>
                      </div>
                      <label className="relative inline-flex items-center cursor-pointer">
                        <input
                          type="checkbox"
                          checked={localSettings.stagger_wait_for_bed ?? true}
                          onChange={(e) => updateSetting('stagger_wait_for_bed', e.target.checked)}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                    </div>

                    <StaggerHoldWarning settings={localSettings} printers={printers ?? []} />

                    {/* Strict mode for direct dispatches — block Print Now if no slot */}
                    <div className="flex items-center justify-between">
                      <div>
                        <label className="block text-sm text-white">
                          {t('settings.staggerStrictForDirect')}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t('settings.staggerStrictForDirectDescription')}
                        </p>
                      </div>
                      <label className="relative inline-flex items-center cursor-pointer">
                        <input
                          type="checkbox"
                          checked={localSettings.stagger_strict_for_direct_dispatch ?? false}
                          onChange={(e) => updateSetting('stagger_strict_for_direct_dispatch', e.target.checked)}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                    </div>

                    <StaggerGroupPickers
                      byTags={localSettings.stagger_split_by_tags ?? false}
                      tagIds={localSettings.stagger_group_tag_ids ?? '[]'}
                      tagLimits={localSettings.stagger_tag_limits ?? '{}'}
                      byLocation={localSettings.stagger_split_by_location ?? false}
                      locationIds={localSettings.stagger_group_location_ids ?? '[]'}
                      locationLimits={localSettings.stagger_location_limits ?? '{}'}
                      globalCap={localSettings.stagger_concurrent ?? 2}
                      onChange={(key, value) => updateSetting(key, value)}
                    />
                    <StaggerLoads printers={printers ?? []} settings={localSettings} onChange={(key, value) => updateSetting(key, value)} />
                  </>
                )}
              </div>

              {/* Loaded filament first (upstream #3587, G02 N12): a printer queue's job waiting for filament
                  lets the jobs behind it run, until its maximum wait. */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary" data-testid="queue-loaded-filament-first">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <label htmlFor="queue-loaded-filament-first" className="block text-sm text-white">{t('settings.queueLoadedFilamentFirst')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.queueLoadedFilamentFirstDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer shrink-0">
                    <input
                      id="queue-loaded-filament-first"
                      type="checkbox"
                      checked={localSettings.queue_loaded_filament_first ?? false}
                      onChange={(e) => updateSetting('queue_loaded_filament_first', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="max-w-xs">
                  <label htmlFor="queue-max-wait-hours" className="block text-xs text-bambu-gray mb-1">{t('settings.queueMaxWaitHours')}</label>
                  <NumberInput
                    id="queue-max-wait-hours"
                    min={1}
                    max={8760}
                    integer
                    allowEmpty
                    value={localSettings.queue_max_wait_hours === undefined ? 48 : localSettings.queue_max_wait_hours}
                    onChange={(v) => updateSetting('queue_max_wait_hours', v)}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green disabled:opacity-50"
                    disabled={!(localSettings.queue_loaded_filament_first ?? false)}
                  />
                  <p className="text-xs text-bambu-gray mt-1">{t('settings.queueMaxWaitHoursHelp')}</p>
                </div>
              </div>

              {/* Read new AMS spools before a job (upstream #3131, G02 C25): an idle printer a waiting job could
                  take reads the spools the AMS holds but has not read, before the job is matched. */}
              <div className="flex items-center justify-between gap-4 pt-4 border-t border-bambu-dark-tertiary" data-testid="queue-reread-spools">
                <div>
                  <label htmlFor="queue-reread-spools" className="block text-sm text-white">{t('settings.queueRereadSpools')}</label>
                  <p className="text-xs text-bambu-gray mt-0.5">{t('settings.queueRereadSpoolsDescription')}</p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer shrink-0">
                  <input
                    id="queue-reread-spools"
                    type="checkbox"
                    checked={localSettings.queue_reread_unidentified_spools ?? false}
                    onChange={(e) => updateSetting('queue_reread_unidentified_spools', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {/* Inventory colours in AutoQueue's filament override (upstream #3590, G02 N16): the dialog lists the
                  inventory's stock, and a waiting job names a pinned colour the inventory has none of. */}
              {!spoolmanMode && (
                <div className="flex items-center justify-between gap-4 pt-4 border-t border-bambu-dark-tertiary" data-testid="filament-override-inventory-setting">
                  <div>
                    <label htmlFor="filament-override-inventory" className="block text-sm text-white">{t('settings.filamentOverrideInventory')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.filamentOverrideInventoryDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer shrink-0">
                    <input
                      id="filament-override-inventory"
                      type="checkbox"
                      checked={localSettings.filament_override_inventory ?? false}
                      onChange={(e) => updateSetting('filament_override_inventory', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
              )}

              {/* ETA forecast allowances (vault 60-specs/farm-forecast-v2-spec 7).
                  Stagger, preheat and each printer's plate-clear setting are read
                  from their own places; these two are the only figures the
                  forecast cannot read anywhere else. */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <Clock className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.etaForecastTitle')}</span>
                </div>
                <p className="text-xs text-bambu-gray">{t('settings.etaForecastDescription')}</p>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.etaUploadSeconds')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.etaUploadSecondsDescription')}</p>
                  </div>
                  {/* 0 is a real value here: no allowance at all. */}
                  <NumberInput
                    min={0}
                    max={3600}
                    step="10"
                    value={localSettings.forecast_upload_seconds ?? 120}
                    onChange={(v) => updateSetting('forecast_upload_seconds', v)}
                    integer
                    fallback={120}
                    className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                  />
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.etaPlateClearMinutes')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.etaPlateClearMinutesDescription')}</p>
                  </div>
                  <NumberInput
                    min={0}
                    max={1440}
                    step="1"
                    value={localSettings.forecast_plate_clear_minutes ?? 10}
                    onChange={(v) => updateSetting('forecast_plate_clear_minutes', v)}
                    integer
                    fallback={10}
                    className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                  />
                </div>
              </div>

              <div className="space-y-3 border-t border-bambu-dark-tertiary pt-4">
                <label className="flex items-center gap-2 text-sm text-white">
                  <input type="checkbox" checked={localSettings.forecast_operator_absence_enabled ?? false}
                    onChange={(e) => updateSetting('forecast_operator_absence_enabled', e.target.checked)} />
                  {t('settings.operatorAbsenceTitle')}
                </label>
                <p className="text-xs text-bambu-gray">{t('settings.operatorAbsenceDescription')}</p>
                <fieldset disabled={!localSettings.forecast_operator_absence_enabled} className="grid grid-cols-1 sm:grid-cols-3 gap-3 disabled:opacity-60">
                  <label className="text-sm text-white">{t('settings.operatorAbsenceStart')}
                    <input type="time" value={localSettings.forecast_operator_absence_start ?? '23:00'}
                      onChange={(e) => updateSetting('forecast_operator_absence_start', e.target.value)}
                      className="mt-1 w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white" />
                  </label>
                  <label className="text-sm text-white">{t('settings.operatorAbsenceEnd')}
                    <input type="time" value={localSettings.forecast_operator_absence_end ?? '08:00'}
                      onChange={(e) => updateSetting('forecast_operator_absence_end', e.target.value)}
                      className="mt-1 w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white" />
                  </label>
                  <label className="text-sm text-white">{t('settings.operatorTimezone')}
                    <input type="text" value={localSettings.forecast_operator_timezone ?? 'UTC'} placeholder="Europe/Kyiv"
                      onChange={(e) => updateSetting('forecast_operator_timezone', e.target.value)}
                      className="mt-1 w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white" />
                  </label>
                </fieldset>
              </div>

              {/* Auto-queue routing (SJF) */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <Sparkles className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.autoQueueRouting')}</span>
                </div>
                <p className="text-xs text-bambu-gray">{t('settings.autoQueueRoutingDescription')}</p>
                <label className="flex items-start justify-between gap-4 min-h-11 cursor-pointer py-2">
                  <span className="min-w-0">
                    <span className="block text-sm text-white">{t('settings.autoQueueReturnFailed')}</span>
                    <span id="auto-queue-return-help" className="block text-xs text-bambu-gray mt-1">{t('settings.autoQueueReturnFailedDescription')}</span>
                  </span>
                  <input type="checkbox" className="w-5 h-5 mt-1 shrink-0 accent-bambu-green"
                    aria-describedby="auto-queue-return-help"
                    checked={localSettings.auto_queue_return_failed ?? false}
                    onChange={(e) => updateSetting('auto_queue_return_failed', e.target.checked)} />
                </label>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.queueShortestFirst')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.queueShortestFirstDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.queue_shortest_first ?? false}
                      onChange={(e) => updateSetting('queue_shortest_first', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.queueGroupBatches')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.queueGroupBatchesDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.queue_group_batches ?? true}
                      onChange={(e) => updateSetting('queue_group_batches', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.autoQueueRebalance')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.autoQueueRebalanceDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.auto_queue_rebalance_models ?? false}
                      onChange={(e) => updateSetting('auto_queue_rebalance_models', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.autoQueueCompatibleModels')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.autoQueueCompatibleModelsDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.auto_queue_compatible_models ?? false}
                      onChange={(e) => updateSetting('auto_queue_compatible_models', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.autoOrderForBatches')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.autoOrderForBatchesDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.auto_order_for_batches ?? false}
                      onChange={(e) => updateSetting('auto_order_for_batches', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.defaultForceColorMatch')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.defaultForceColorMatchDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.default_force_color_match ?? false}
                      aria-label={t('settings.defaultForceColorMatch')}
                      onChange={(e) => updateSetting('default_force_color_match', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
              </div>

              {/* The AutoQueue printer order (C01, upstream #2915) */}
              <div id="settings-dispatch-order" className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <ListOrdered className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.dispatchOrderTitle')}</span>
                </div>
                <p className="text-xs text-bambu-gray">{t('settings.dispatchOrderDescription')}</p>
                <div className="w-full sm:w-1/2">
                  <label htmlFor="model_dispatch_order" className="block text-sm text-white mb-1">
                    {t('settings.dispatchOrderLabel')}
                  </label>
                  <Select
                    id="model_dispatch_order"
                    className="w-full"
                    aria-describedby="model-dispatch-order-help"
                    value={localSettings.model_dispatch_order ?? 'fewest_hours'}
                    onChange={(e) => updateSetting('model_dispatch_order', e.target.value as ModelDispatchOrder)}
                  >
                    <option value="fewest_hours">{t('settings.dispatchOrderFewestHours')}</option>
                    <option value="most_hours">{t('settings.dispatchOrderMostHours')}</option>
                    <option value="least_recently_used">{t('settings.dispatchOrderLeastRecentlyUsed')}</option>
                    <option value="priority">{t('settings.dispatchOrderPriority')}</option>
                  </Select>
                </div>
                <p id="model-dispatch-order-help" className="text-xs text-bambu-gray">{t('settings.dispatchOrderHelp')}</p>
              </div>

              {/* Per-Printer Mapping Default (Print Modal) */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <Printer className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.printModal')}</span>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">
                      {t('settings.expandCustomMapping')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-0.5">
                      {t('settings.expandCustomMappingDescription')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.per_printer_mapping_expanded ?? false}
                      onChange={(e) => updateSetting('per_printer_mapping_expanded', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
              </div>

              {/* Bed Cooled Threshold */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">
                      {t('settings.bedCooledThreshold')}
                    </label>
                  </div>
                  <div className="flex items-center gap-1">
                    <NumberInput
                      min={20}
                      max={80}
                      step={1}
                      value={localSettings.bed_cooled_threshold ?? 35}
                      onChange={(v) => updateSetting('bed_cooled_threshold', v)}
                      className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                    />
                    <span className="text-bambu-gray">°C</span>
                  </div>
                </div>
              </div>

              {/* Lead time of the “Pause coming up” event */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <label htmlFor="pause-warning-minutes" className="block text-sm text-white">
                      {t('settings.pauseWarningMinutes')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-1">{t('settings.pauseWarningMinutesHelp')}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <NumberInput
                      id="pause-warning-minutes"
                      min={0}
                      max={120}
                      step={1}
                      value={localSettings.pause_warning_minutes ?? 5}
                      onChange={(v) => updateSetting('pause_warning_minutes', Math.round(v))}
                      fallback={0}
                      className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                    />
                    <span className="text-bambu-gray">{t('settings.pauseWarningMinutesUnit')}</span>
                  </div>
                </div>
              </div>

              {/* How long a completed print may stay unchecked before its one reminder */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <label htmlFor="outcome-reminder-minutes" className="block text-sm text-white">
                      {t('settings.outcomeReminderMinutes')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-1">{t('settings.outcomeReminderMinutesHelp')}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <NumberInput
                      id="outcome-reminder-minutes"
                      min={5}
                      max={10080}
                      step={5}
                      value={localSettings.outcome_reminder_after_minutes ?? 60}
                      onChange={(v) => updateSetting('outcome_reminder_after_minutes', Math.round(v))}
                      fallback={60}
                      className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                    />
                    <span className="text-bambu-gray">{t('settings.pauseWarningMinutesUnit')}</span>
                  </div>
                </div>
              </div>
            </CardContent>
          </Card>

          {/* Preheat & Heat Soak (#1468) — bed/chamber warm-up + soak before
              each queued print. Master toggle + per-filament chamber targets;
              the per-item override lives in the Print modal. */}
          <Card id="card-preheat">
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2">
                <Flame className="w-4 h-4 text-amber-600 dark:text-amber-400" />
                {t('settings.preheatTitle')}
              </h3>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-xs text-bambu-gray">
                {t('settings.preheatDescription')}
              </p>
              <div className="flex items-center justify-between">
                <div className="flex-1 mr-4">
                  <p className="text-sm text-white">
                    {t('settings.preheatEnabled')}
                  </p>
                  <p className="text-xs text-bambu-gray mt-0.5">
                    {t('settings.preheatEnabledDesc')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.preheat_enabled ?? false}
                    onChange={(e) => updateSetting('preheat_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                <div>
                  <label className="block text-xs text-bambu-gray mb-1">
                    {t('settings.preheatMaxWait')}
                  </label>
                  <NumberInput
                    min={60}
                    max={3600}
                    value={localSettings.preheat_max_wait_seconds ?? 900}
                    onChange={(v) => updateSetting('preheat_max_wait_seconds', v)}
                    integer
                    fallback={900}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green disabled:opacity-50"
                    disabled={!(localSettings.preheat_enabled ?? false)}
                  />
                  <p className="text-xs text-bambu-gray mt-1">
                    {t('settings.preheatMaxWaitHelp')}
                  </p>
                </div>
                <div>
                  <label className="block text-xs text-bambu-gray mb-1">
                    {t('settings.preheatSoak')}
                  </label>
                  <NumberInput
                    min={0}
                    max={1800}
                    value={localSettings.preheat_soak_seconds ?? 300}
                    onChange={(v) => updateSetting('preheat_soak_seconds', v)}
                    integer
                    fallback={0}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green disabled:opacity-50"
                    disabled={!(localSettings.preheat_enabled ?? false)}
                  />
                  <p className="text-xs text-bambu-gray mt-1">
                    {t('settings.preheatSoakHelp')}
                  </p>
                </div>
              </div>
              {/* Per-filament chamber target editor (#1468) */}
              <div className="pt-2 border-t border-bambu-dark-tertiary/50">
                <div className="flex items-center justify-between mb-1">
                  <label className="text-sm text-white">
                    {t('settings.preheatFilamentTargetsLabel')}
                  </label>
                  <button
                    type="button"
                    onClick={() => updateSetting('preheat_filament_targets', '')}
                    aria-label={t('settings.preheatFilamentTargetsReset')} data-hint={t('settings.preheatFilamentTargetsReset')}
                    className="text-bambu-gray hover:text-white transition-colors p-1 rounded hover:bg-bambu-dark-tertiary"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                  </button>
                </div>
                <p className="text-xs text-bambu-gray mb-2">
                  {t('settings.preheatFilamentTargetsHint')}
                </p>
                <PreheatFilamentTargetsEditor
                  value={localSettings.preheat_filament_targets ?? ''}
                  onChange={(v) => updateSetting('preheat_filament_targets', v)}
                  disabled={!(localSettings.preheat_enabled ?? false)}
                />
              </div>
              <p className="text-xs text-bambu-gray pt-1 border-t border-bambu-dark-tertiary/50">
                <span className="font-medium text-bambu-gray/90">{t('settings.preheatHardwareTitle')}</span>{' '}
                {t('settings.preheatHardwareDetail')}
              </p>
            </CardContent>
          </Card>
      </div>
      {showMacroModal && (
        <Modal
          onClose={() => { setShowMacroModal(false); setEditingMacro(null); }}
          labelledBy={macroHeadingId}
          header={
            <>
              <Code className="w-5 h-5 text-amber-600 dark:text-amber-400" />
              <h2 id={macroHeadingId} className="text-lg font-semibold text-white">
                {editingMacro ? t('settings.editMacro') : t('settings.addMacro')}
              </h2>
              {editingMacro && !editingMacro.is_custom && (
                <span className="text-xs text-bambu-gray flex items-center gap-1">
                  <Lock className="w-3 h-3" />
                  {t('settings.macroBuiltIn')}
                </span>
              )}
            </>
          }
          size="5xl"
        >
          <CardContent>
            <div className="flex flex-col lg:flex-row gap-4">
              {/* Left - metadata */}
              <div className="lg:w-1/4 space-y-3">
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroName')}</label>
                  <input
                    type="text"
                    value={macroForm.name}
                    onChange={(e) => setMacroForm(prev => ({ ...prev, name: e.target.value }))}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                  />
                </div>
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroDescription')}</label>
                  <textarea
                    value={macroForm.description ?? ''}
                    onChange={(e) => setMacroForm(prev => ({ ...prev, description: e.target.value || null }))}
                    rows={3}
                    placeholder={t('settings.macroDescriptionPlaceholder')}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm resize-none"
                  />
                </div>
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroEvent')}</label>
                  <Select
                    className="w-full"
                    value={macroForm.event}
                    onChange={(e) => setMacroForm(prev => ({ ...prev, event: e.target.value }))}
                  >
                    {macroMeta?.events ? (
                      Object.entries(macroMeta.events).map(([code, label]) => (
                        <option key={code} value={code}>
                          {t(`settings.macroEvents.${code}`, { defaultValue: label })}
                        </option>
                      ))
                    ) : (
                      <>
                        <option value="swap_mode_start">{t('settings.macroEvents.swap_mode_start')}</option>
                        <option value="swap_mode_change_table">{t('settings.macroEvents.swap_mode_change_table')}</option>
                      </>
                    )}
                  </Select>
                </div>
                {macroForm.event === 'layer_reached' && (
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroTriggerLayer')}</label>
                    <NumberInput
                      min={1}
                      value={macroForm.trigger_layer ?? 1}
                      onChange={(v) => setMacroForm(prev => ({
                        ...prev,
                        trigger_layer: v,
                      }))}
                      integer
                      fallback={1}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                    />
                    <p className="text-xs text-bambu-gray mt-1">{t('settings.macroTriggerLayerHint')}</p>
                  </div>
                )}
                {/* Action-type selector: gcode (default, sends gcode to printer) vs
                    mqtt_action (invokes a named MQTT command like chamber_light). */}
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroActionType')}</label>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => setMacroForm(prev => ({
                        ...prev,
                        action_type: 'gcode',
                        mqtt_action: null,
                      }))}
                      className={`flex-1 px-3 py-2 rounded-lg border text-sm transition-colors ${
                        (macroForm.action_type ?? 'gcode') === 'gcode'
                          ? 'border-bambu-green bg-bambu-green/10 text-bambu-green'
                          : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                      }`}
                    >
                      {t('settings.macroActionTypeGcode')}
                    </button>
                    <button
                      type="button"
                      onClick={() => setMacroForm(prev => ({
                        ...prev,
                        action_type: 'mqtt_action',
                        mqtt_action: prev.mqtt_action ?? (macroMeta?.mqtt_actions?.[0]?.id ?? null),
                      }))}
                      className={`flex-1 px-3 py-2 rounded-lg border text-sm transition-colors ${
                        macroForm.action_type === 'mqtt_action'
                          ? 'border-bambu-green bg-bambu-green/10 text-bambu-green'
                          : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                      }`}
                    >
                      {t('settings.macroActionTypeMqtt')}
                    </button>
                  </div>
                </div>
                {macroForm.action_type === 'mqtt_action' && (
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroMqttAction')}</label>
                    <Select
                      className="w-full"
                      value={macroForm.mqtt_action ?? ''}
                      onChange={(e) => {
                        const nextId = e.target.value || null;
                        const nextSpec = (macroMeta?.mqtt_actions ?? []).find(a => a.id === nextId)?.param ?? null;
                        setMacroForm(prev => ({
                          ...prev,
                          mqtt_action: nextId,
                          mqtt_action_param: nextSpec?.default ?? null,
                        }));
                      }}
                    >
                      {(macroMeta?.mqtt_actions ?? []).map((a) => (
                        <option key={a.id} value={a.id}>
                          {t(`settings.mqttActions.${a.i18n_key}`, { defaultValue: a.label })}
                        </option>
                      ))}
                    </Select>
                  </div>
                )}
                {/* The parameter control is described by the server, so this
                    block never learns that print_speed in particular has four
                    levels — a new action with a value renders here for free. */}
                {(() => {
                  if (macroForm.action_type !== 'mqtt_action') return null;
                  const spec = (macroMeta?.mqtt_actions ?? []).find(a => a.id === macroForm.mqtt_action)?.param;
                  if (!spec) return null;
                  return (
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t(`settings.mqttActionParams.${spec.i18n_key}`, { defaultValue: spec.i18n_key })}
                      </label>
                      <Select
                        className="w-full"
                        value={macroForm.mqtt_action_param ?? spec.default ?? ''}
                        onChange={(e) => setMacroForm(prev => ({ ...prev, mqtt_action_param: e.target.value }))}
                      >
                        {spec.choices.map((c) => (
                          <option key={c.value} value={c.value}>
                            {t(`settings.mqttActionValues.${c.i18n_key}`, { defaultValue: c.label })}
                          </option>
                        ))}
                      </Select>
                    </div>
                  );
                })()}
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">
                    {t('settings.macroDelaySeconds')}
                  </label>
                  <NumberInput
                    min={0}
                    max={3600}
                    value={macroForm.delay_seconds ?? 0}
                    onChange={(v) => setMacroForm(prev => ({
                      ...prev,
                      delay_seconds: v,
                    }))}
                    integer
                    fallback={0}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                  />
                  <p className="text-xs text-bambu-gray mt-1">{t('settings.macroDelayHint')}</p>
                </div>
                <div className="space-y-1">
                  <label className="block text-sm text-bambu-gray">{t('settings.macroModel')}</label>
                  <div className="flex flex-wrap gap-1 mb-1.5">
                    {macroForm.printer_models.map(code => (
                      <span key={code} className="text-xs px-1.5 py-0.5 bg-bambu-dark-tertiary text-white rounded flex items-center gap-1">
                        {code === '*' ? t('settings.macroAllModels') : (macroMeta?.printer_models?.[code] || code)}
                        <button
                          type="button"
                          onClick={() => setMacroForm(prev => ({
                            ...prev,
                            printer_models: prev.printer_models.filter(m => m !== code),
                          }))}
                          className="hover:text-red-600 dark:hover:text-red-400 transition-colors"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </span>
                    ))}
                  </div>
                  <Select
                    size="sm"
                    className="w-full"
                    value=""
                    onChange={(e) => {
                      const val = e.target.value;
                      if (!val) return;
                      setMacroForm(prev => {
                        if (val === '*') return { ...prev, printer_models: ['*'] };
                        const without_wildcard = prev.printer_models.filter(m => m !== '*');
                        if (without_wildcard.includes(val)) return prev;
                        return { ...prev, printer_models: [...without_wildcard, val] };
                      });
                    }}
                  >
                    <option value="">{t('settings.macroAddModel')}</option>
                    <option value="*" disabled={macroForm.printer_models.includes('*')}>{t('settings.macroAllModels')}</option>
                    {macroMeta?.printer_models && Object.entries(macroMeta.printer_models).filter(([code]) => code !== '*').map(([code, name]) => (
                      <option key={code} value={code} disabled={macroForm.printer_models.includes(code) || macroForm.printer_models.includes('*')}>
                        {name}
                      </option>
                    ))}
                  </Select>
                </div>
                {/* Swap-only toggle is only relevant for swap events. Other
                    event types (e.g. print_started) get their own trigger path
                    and should not be gated on swap mode. */}
                {macroMeta?.swap_events?.includes(macroForm.event) && (
                  <div className="flex items-center justify-between">
                    <label className="text-sm text-white">{t('settings.macroSwapOnly')}</label>
                    <Toggle
                      checked={macroForm.swap_mode_only}
                      onChange={(checked) => setMacroForm(prev => ({ ...prev, swap_mode_only: checked }))}
                    />
                  </div>
                )}
                {/* Swap profile binding - only relevant for the two swap events.
                    Dropdown options are filtered by the printer_models already
                    selected (a profile's "models" must intersect). Value "" = generic. */}
                {macroMeta?.swap_events?.includes(macroForm.event) && (
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.macroSwapProfile')}
                    </label>
                    <Select
                      className="w-full"
                      value={macroForm.swap_profile ?? ''}
                      onChange={(e) => setMacroForm(prev => ({ ...prev, swap_profile: e.target.value || null }))}
                    >
                      <option value="">{t('settings.macroSwapProfileGeneric')}</option>
                      {(macroMeta?.swap_profiles ?? [])
                        .filter((p) =>
                          macroForm.printer_models.includes('*') ||
                          p.models.some((m) => macroForm.printer_models.includes(m))
                        )
                        .map((p) => (
                          <option key={p.id} value={p.id}>{p.label}</option>
                        ))}
                    </Select>
                    {macroForm.swap_profile && (
                      <p className="text-xs text-bambu-gray mt-1">
                        {macroMeta?.swap_profiles?.find((p) => p.id === macroForm.swap_profile)?.description}
                      </p>
                    )}
                  </div>
                )}
                <div className="flex items-center justify-between">
                  <label className="text-sm text-white">{t('settings.macroEnabled')}</label>
                  <Toggle
                    checked={macroForm.enabled}
                    onChange={(checked) => setMacroForm(prev => ({ ...prev, enabled: checked }))}
                  />
                </div>
              </div>
              {/* Right - G-code editor (only for action_type='gcode'; mqtt_action
                  macros have no gcode body, so we show a placeholder panel instead). */}
              <div className="lg:w-3/4 flex flex-col">
                {macroForm.action_type === 'mqtt_action' ? (
                  <div className="flex-1 flex items-center justify-center p-8 border border-dashed border-bambu-dark-tertiary rounded-lg text-sm text-bambu-gray text-center">
                    {t('settings.macroMqttActionDescription')}
                  </div>
                ) : (
                  <>
                    <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroGcode')}</label>
                    <GcodeEditor
                      value={macroForm.gcode}
                      onChange={(val) => setMacroForm(prev => ({ ...prev, gcode: val }))}
                    />
                  </>
                )}
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-4">
              <Button
                variant="ghost"
                onClick={() => { setShowMacroModal(false); setEditingMacro(null); }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={handleSaveMacro}
                disabled={createMacroMutation.isPending || updateMacroMutation.isPending}
              >
                {(createMacroMutation.isPending || updateMacroMutation.isPending) && (
                  <Loader2 className="w-4 h-4 animate-spin" />
                )}
                {t('common.save')}
              </Button>
            </div>
          </CardContent>
        </Modal>
      )}
      {deleteMacroId !== null && (
        <ConfirmModal
          title={t('settings.macroDeleteConfirm')}
          message={t('settings.macroDeleteConfirm')}
          confirmText={t('common.delete')}
          variant="danger"
          onConfirm={() => deleteMacroMutation.mutate(deleteMacroId)}
          onCancel={() => setDeleteMacroId(null)}
        />
      )}
    </>
  );
}
