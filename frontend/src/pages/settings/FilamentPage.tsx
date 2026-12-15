import { NumberInput } from '../../components/NumberInput';
import { Droplets, Thermometer, Database, Flame } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../../contexts/AuthContext';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { DryingSchedulesCard } from '../../components/settings/DryingSchedulesCard';
import { SpoolmanSettings } from '../../components/SpoolmanSettings';
import { ThreeDfpSettings } from '../../components/ThreeDfpSettings';
import { SpoolDisplayNameSettings } from '../../components/SpoolDisplayNameSettings';
import { SpoolSortOrderSettings } from '../../components/SpoolSortOrderSettings';
import { SpoolCatalogSettings } from '../../components/SpoolCatalogSettings';
import { ColorCatalogSettings } from '../../components/ColorCatalogSettings';
import { KotushkinSettings } from '../../components/KotushkinSettings';
import { useState } from 'react';
import { useSettingsDraft } from './settingsDraftContext';

export function FilamentPage() {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { localSettings, updateSetting } = useSettingsDraft();

  // Transient typed strings for the per-filament humidity threshold inputs
  // (#1605). Committed back to localSettings.ams_humidity_thresholds on blur so
  // intermediate values ("", "3", "5") aren't eaten by the [5, 95] clamp mid-type.
  const [humidityDrafts, setHumidityDrafts] = useState<Record<string, string>>({});
  // The same treatment for the sustained-humidity minutes: clamped to 5..240
  // when the field is left, so "2" on the way to "25" is not rewritten mid-type.
  const [sustainedDraft, setSustainedDraft] = useState<string | null>(null);

  return (
    <>
        <div id="page-filament" className="space-y-4">
          <div id="card-spoolman"><SpoolmanSettings /></div>
          <ThreeDfpSettings />

            <Card id="card-filament-checks">
              <CardHeader>
                <h2 className="text-lg font-semibold text-white">{t('settings.filamentChecks')}</h2>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.disableFilamentWarnings')}</p>
                    <p className="text-sm text-bambu-gray">
                      {t('settings.disableFilamentWarningsDesc')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.disable_filament_warnings}
                      onChange={(e) => updateSetting('disable_filament_warnings', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.preferLowestFilament')}</p>
                    <p className="text-sm text-bambu-gray">
                      {t('settings.preferLowestFilamentDesc')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.prefer_lowest_filament ?? true}
                      onChange={(e) => updateSetting('prefer_lowest_filament', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
              </CardContent>
            </Card>

            <Card id="card-usage-accuracy">
              <CardHeader>
                <h2 className="text-lg font-semibold text-white">{t('settings.usageAccuracy.title')}</h2>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.zeroPoint')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.zeroPointDesc')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.runout_zero_point_enabled ?? true}
                      onChange={(e) => updateSetting('runout_zero_point_enabled', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.zeroPointArchive')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.zeroPointArchiveDesc')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={(localSettings.runout_zero_point_enabled ?? true) && (localSettings.runout_archive_spool_enabled ?? false)}
                      disabled={!(localSettings.runout_zero_point_enabled ?? true)}
                      onChange={(e) => updateSetting('runout_archive_spool_enabled', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green peer-disabled:opacity-50 peer-disabled:cursor-not-allowed"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.bidirectional')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.bidirectionalDesc')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.ams_sync_bidirectional ?? true}
                      onChange={(e) => updateSetting('ams_sync_bidirectional', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.purgeGrams')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.purgeGramsDesc')}</p>
                  </div>
                  <NumberInput
                    min={0}
                    max={500}
                    value={localSettings.runout_purge_grams ?? 0}
                    onChange={(v) => updateSetting('runout_purge_grams', v)}
                    integer
                    fallback={0}
                    className="w-20 px-2 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-right"
                  />
                </div>
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.journalRetention')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.journalRetentionDesc')}</p>
                  </div>
                  <NumberInput
                    min={1}
                    max={8760}
                    value={localSettings.usage_events_retention_hours ?? 72}
                    onChange={(v) => updateSetting('usage_events_retention_hours', v)}
                    integer
                    fallback={72}
                    className="w-20 px-2 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-right"
                  />
                </div>
              </CardContent>
            </Card>

            <Card id="card-ams-thresholds">
              <CardHeader>
                <h2 className="text-lg font-semibold text-white">{t('settings.amsDisplayThresholds')}</h2>
              </CardHeader>
              <CardContent className="space-y-4">
                <p className="text-sm text-bambu-gray">
                  {t('settings.amsThresholdsDescription')}
                </p>

                {/* Humidity Thresholds */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-white">
                    <Droplets className="w-4 h-4 text-blue-600 dark:text-blue-400" />
                    <span className="font-medium">{t('settings.humidity')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.goodGreen')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          min={0}
                          max={100}
                          value={localSettings.ams_humidity_good ?? 40}
                          onChange={(v) => updateSetting('ams_humidity_good', v)}
                          integer
                          fallback={40}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">%</span>
                      </div>
                    </div>
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.fairOrange')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          min={0}
                          max={100}
                          value={localSettings.ams_humidity_fair ?? 60}
                          onChange={(v) => updateSetting('ams_humidity_fair', v)}
                          integer
                          fallback={60}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">%</span>
                      </div>
                    </div>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.aboveFairBad')}
                  </p>
                  <p className="text-xs text-amber-700/80 dark:text-amber-400/70">
                    {t('settings.fairAlsoDryingThreshold')}
                  </p>
                </div>

                {/* Temperature Thresholds */}
                <div className="space-y-3 pt-2 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center gap-2 text-white">
                    <Thermometer className="w-4 h-4 text-orange-600 dark:text-orange-400" />
                    <span className="font-medium">{t('settings.temperature')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.goodBlue')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          step="0.5"
                          min={0}
                          max={60}
                          value={localSettings.ams_temp_good ?? 28}
                          onChange={(v) => updateSetting('ams_temp_good', v)}
                          fallback={28}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">°C</span>
                      </div>
                    </div>
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.fairOrange')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          step="0.5"
                          min={0}
                          max={60}
                          value={localSettings.ams_temp_fair ?? 35}
                          onChange={(v) => updateSetting('ams_temp_fair', v)}
                          fallback={35}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">°C</span>
                      </div>
                    </div>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.aboveFairHot')}
                  </p>
                  {/* The alarm's own threshold (upstream #2905): Good / Fair colour the
                      card, this sends the notification. The placeholder shows the Fair
                      value it falls back to — blank with no hint would read as "no alarm". */}
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.tempAlarmThreshold')}
                    </label>
                    <div className="flex items-center gap-2">
                      <input
                        type="number"
                        step="0.5"
                        min="0.5"
                        max="120"
                        value={localSettings.ams_temp_alarm ?? ''}
                        placeholder={String(localSettings.ams_temp_fair ?? 35)}
                        onChange={(e) => {
                          const raw = e.target.value.trim();
                          const parsed = parseFloat(raw);
                          updateSetting('ams_temp_alarm', raw === '' || Number.isNaN(parsed) ? null : parsed);
                        }}
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <span className="text-bambu-gray">°C</span>
                    </div>
                  </div>
                  {/* Warn rather than clamp: clamping a controlled input mid-keystroke
                      makes "0.5" untypeable. The backend ignores a non-positive value and
                      falls back to Fair, so say so. */}
                  {(localSettings.ams_temp_alarm ?? 1) <= 0 && (
                    <p className="text-xs text-red-600 dark:text-red-400">
                      {t('settings.tempAlarmMustBePositive')}
                    </p>
                  )}
                  <p className="text-xs text-bambu-gray">
                    {t('settings.tempAlarmSeparateFromBand')}
                  </p>
                </div>

                {/* History Retention */}
                <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center gap-2 text-white">
                    <Database className="w-4 h-4 text-purple-600 dark:text-purple-400" />
                    <span className="font-medium">{t('settings.historyRetention')}</span>
                  </div>
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.keepSensorHistory')}
                    </label>
                    <div className="flex items-center gap-2">
                      <NumberInput
                        min={1}
                        max={365}
                        value={localSettings.ams_history_retention_days ?? 30}
                        onChange={(v) => updateSetting('ams_history_retention_days', v)}
                        integer
                        fallback={30}
                        className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <span className="text-bambu-gray">{t('common.days')}</span>
                    </div>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.historyRetentionDescription')}
                  </p>
                </div>

                {/* Queue Auto-Drying */}
                <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center gap-2 text-white">
                    <Flame className="w-4 h-4 text-amber-600 dark:text-amber-400" />
                    <span className="font-medium">{t('settings.queueDrying')}</span>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.queueDryingDescription')}
                  </p>
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.queueDryingEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.queueDryingEnabledDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={localSettings.queue_drying_enabled ?? false}
                        onChange={(e) => updateSetting('queue_drying_enabled', e.target.checked)}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  {localSettings.queue_drying_enabled && (
                    <>
                      <div className="flex items-center justify-between">
                        <div>
                          <label className="block text-sm text-white">
                            {t('settings.queueDryingBlock')}
                          </label>
                          <p className="text-xs text-bambu-gray mt-0.5">
                            {t('settings.queueDryingBlockDescription')}
                          </p>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={localSettings.queue_drying_block ?? false}
                            onChange={(e) => updateSetting('queue_drying_block', e.target.checked)}
                            className="sr-only peer"
                          />
                          <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-amber-500"></div>
                        </label>
                      </div>
                    </>
                  )}
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.ambientDryingEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.ambientDryingEnabledDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={localSettings.ambient_drying_enabled ?? false}
                        onChange={(e) => updateSetting('ambient_drying_enabled', e.target.checked)}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.printDryingEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.printDryingEnabledDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={localSettings.print_drying_enabled ?? false}
                        onChange={(e) => updateSetting('print_drying_enabled', e.target.checked)}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  {/* Sustained-humidity wait: a property of auto-drying as a
                      whole (it covers a mid-print start with ambient off), so
                      it is not nested under the ambient switch. */}
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.autoDryingSustainedEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.autoDryingSustainedDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={(localSettings.auto_drying_sustained_minutes ?? 15) > 0}
                        onChange={(e) => {
                          setSustainedDraft(null);
                          updateSetting('auto_drying_sustained_minutes', e.target.checked ? 15 : 0);
                        }}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  {(localSettings.auto_drying_sustained_minutes ?? 15) > 0 && (
                    <div>
                      <label htmlFor="auto-drying-sustained-minutes" className="block text-sm text-bambu-gray mb-1">
                        {t('settings.autoDryingSustainedMinutes')}
                      </label>
                      <input
                        id="auto-drying-sustained-minutes"
                        type="number"
                        min={5}
                        max={240}
                        value={sustainedDraft ?? String(localSettings.auto_drying_sustained_minutes ?? 15)}
                        onChange={(e) => setSustainedDraft(e.target.value)}
                        onBlur={(e) => {
                          const parsed = parseInt(e.target.value, 10);
                          if (!Number.isNaN(parsed)) {
                            updateSetting('auto_drying_sustained_minutes', Math.max(5, Math.min(240, parsed)));
                          }
                          setSustainedDraft(null);
                        }}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            (e.currentTarget as HTMLInputElement).blur();
                          }
                        }}
                        className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                    </div>
                  )}
                  {/* Per-Filament Humidity Thresholds (#1605) */}
                  <div className="space-y-2">
                    <p className="text-sm text-white font-medium">{t('settings.humidityThresholds')}</p>
                    <p className="text-xs text-bambu-gray">{t('settings.humidityThresholdsDescription')}</p>
                    <div className="overflow-x-auto">
                      <table className="w-full text-xs">
                        <thead>
                          <tr className="text-bambu-gray border-b border-bambu-dark-tertiary">
                            <th className="text-left py-1.5">{t('settings.dryingFilament')}</th>
                            <th className="text-right py-1.5 pr-2">{t('settings.humidityThresholdCol')}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(() => {
                            const defaultFair = localSettings.ams_humidity_fair ?? 60;
                            const filamentTypes = ['PLA', 'PETG', 'TPU', 'ABS', 'ASA', 'PA', 'PC', 'PVA'];
                            let thresholds: Record<string, number> = {};
                            try {
                              if (localSettings.ams_humidity_thresholds) {
                                const parsed = JSON.parse(localSettings.ams_humidity_thresholds);
                                if (typeof parsed === 'object' && parsed !== null) {
                                  thresholds = parsed;
                                }
                              }
                            } catch { /* invalid → empty */ }

                            const rows: Array<{ key: string; label: string; value: number; isDefault: boolean }> = [
                              {
                                key: 'default',
                                label: t('settings.humidityThresholdDefault'),
                                value: Number(thresholds.default ?? defaultFair),
                                isDefault: true,
                              },
                              ...filamentTypes.map((fil) => ({
                                key: fil,
                                label: fil,
                                value: Number(thresholds[fil] ?? thresholds.default ?? defaultFair),
                                isDefault: false,
                              })),
                            ];

                            const commitThreshold = (key: string, raw: string) => {
                              // Empty / blank → drop the override, falling back to
                              // the default (or to ams_humidity_fair for the
                              // default row itself).
                              if (raw.trim() === '') {
                                const next = { ...thresholds };
                                delete next[key];
                                updateSetting('ams_humidity_thresholds', JSON.stringify(next));
                                return;
                              }
                              const parsed = parseInt(raw, 10);
                              if (Number.isNaN(parsed)) {
                                return;
                              }
                              const clamped = Math.max(5, Math.min(95, parsed));
                              const next = { ...thresholds, [key]: clamped };
                              updateSetting('ams_humidity_thresholds', JSON.stringify(next));
                            };

                            return rows.map((row) => {
                              // Show the draft string if the user is mid-edit;
                              // otherwise fall through to the resolved row value.
                              const draft = humidityDrafts[row.key];
                              const displayValue = draft !== undefined ? draft : String(row.value);
                              return (
                                <tr key={row.key} className="border-b border-bambu-dark-tertiary/50">
                                  <td className={`py-1.5 pr-2 font-medium ${row.isDefault ? 'text-bambu-gray italic' : 'text-white'}`}>{row.label}</td>
                                  <td className="py-1 pr-2">
                                    <div className="flex items-center justify-end gap-1">
                                      <input
                                        type="number"
                                        min={5}
                                        max={95}
                                        value={displayValue}
                                        onChange={(e) => setHumidityDrafts((prev) => ({ ...prev, [row.key]: e.target.value }))}
                                        onBlur={(e) => {
                                          commitThreshold(row.key, e.target.value);
                                          setHumidityDrafts((prev) => {
                                            const next = { ...prev };
                                            delete next[row.key];
                                            return next;
                                          });
                                        }}
                                        onKeyDown={(e) => {
                                          if (e.key === 'Enter') {
                                            (e.currentTarget as HTMLInputElement).blur();
                                          }
                                        }}
                                        className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                      />
                                      <span className="text-bambu-gray">%</span>
                                    </div>
                                  </td>
                                </tr>
                              );
                            });
                          })()}
                        </tbody>
                      </table>
                    </div>
                  </div>
                  {/* Drying Presets Table - always visible since manual drying also uses these */}
                  <div className="space-y-2">
                    <p className="text-sm text-white font-medium">{t('settings.dryingPresets')}</p>
                    <p className="text-xs text-bambu-gray">{t('settings.dryingPresetsDescription')}</p>
                    <div className="overflow-x-auto">
                      <table className="w-full text-xs">
                        <thead>
                          <tr className="text-bambu-gray border-b border-bambu-dark-tertiary">
                            <th className="text-left py-1.5">{t('settings.dryingFilament')}</th>
                            <th className="text-center py-1.5" colSpan={2}>AMS 2 Pro</th>
                            <th className="text-center py-1.5" colSpan={2}>AMS-HT</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(() => {
                            const defaults: Record<string, { n3f: number; n3s: number; n3f_hours: number; n3s_hours: number }> = {
                              PLA: { n3f: 45, n3s: 45, n3f_hours: 12, n3s_hours: 12 },
                              PETG: { n3f: 65, n3s: 65, n3f_hours: 12, n3s_hours: 12 },
                              TPU: { n3f: 65, n3s: 75, n3f_hours: 12, n3s_hours: 18 },
                              ABS: { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
                              ASA: { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
                              PA: { n3f: 65, n3s: 85, n3f_hours: 12, n3s_hours: 12 },
                              PC: { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
                              PVA: { n3f: 65, n3s: 85, n3f_hours: 12, n3s_hours: 18 },
                            };
                            let presets = { ...defaults };
                            try {
                              if (localSettings.drying_presets) {
                                const parsed = JSON.parse(localSettings.drying_presets);
                                if (typeof parsed === 'object' && parsed !== null) {
                                  presets = { ...defaults, ...parsed };
                                }
                              }
                            } catch { /* use defaults */ }

                            const updatePreset = (fil: string, key: string, value: number) => {
                              const updated = { ...presets, [fil]: { ...presets[fil], [key]: value } };
                              updateSetting('drying_presets', JSON.stringify(updated));
                            };

                            return Object.entries(presets).map(([fil, preset]) => (
                              <tr key={fil} className="border-b border-bambu-dark-tertiary/50">
                                <td className="py-1.5 pr-2 text-white font-medium">{fil}</td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center justify-end gap-1">
                                    <NumberInput
                                      min={1}
                                      max={65}
                                      value={preset.n3f}
                                      onChange={(v) => updatePreset(fil, 'n3f', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">°C</span>
                                  </div>
                                </td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center gap-1">
                                    <NumberInput
                                      min={1}
                                      max={24}
                                      value={preset.n3f_hours}
                                      onChange={(v) => updatePreset(fil, 'n3f_hours', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">h</span>
                                  </div>
                                </td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center justify-end gap-1">
                                    <NumberInput
                                      min={1}
                                      max={85}
                                      value={preset.n3s}
                                      onChange={(v) => updatePreset(fil, 'n3s', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">°C</span>
                                  </div>
                                </td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center gap-1">
                                    <NumberInput
                                      min={1}
                                      max={24}
                                      value={preset.n3s_hours}
                                      onChange={(v) => updatePreset(fil, 'n3s_hours', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">h</span>
                                  </div>
                                </td>
                              </tr>
                            ));
                          })()}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </div>

              </CardContent>
            </Card>
            {hasPermission('printers:read') && <DryingSchedulesCard />}
            <div id="card-spool-display-name"><SpoolDisplayNameSettings /></div>
            <div id="card-spool-sort-order"><SpoolSortOrderSettings /></div>
            <SpoolCatalogSettings />
            <div id="card-color-catalog"><ColorCatalogSettings /></div>
            <KotushkinSettings />
        </div>
        </>
  );
}
