import { NumberInput } from '../../components/NumberInput';
import { ScanEye } from 'lucide-react';
import { availableEngines, hasEngineChoice, resolveEngine, type SliceEngineId } from '../../lib/sliceEngines';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../../contexts/AuthContext';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { Select } from '../../components/Select';
import { SlicerPipelinesPanel } from '../../components/SlicerPipelinesPanel';
import { SlicerHealthIndicator } from '../../components/SlicerHealthIndicator';
import { useSettingsDraft } from './settingsDraftContext';

export function SlicingPage() {
  const { t } = useTranslation();
  const { isAdmin, hasPermission } = useAuth();
  const { localSettings, updateSetting } = useSettingsDraft();
  return (
    <div id="page-slicing" className="space-y-4">
          <Card id="card-slicer-configuration">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <ScanEye className="w-5 h-5" />
                {t('settings.tree.slicerConfiguration')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Where slicing runs. Rendered only once more than one engine is
                  actually usable — while the sidecar is the only one, a picker
                  with a single entry is noise, and an entry the user can see
                  but never select reads as a broken feature. Adding a browser
                  engine to lib/sliceEngines.ts is what makes this appear. */}
              {hasEngineChoice() && (
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.sliceEngine')}</label>
                  <Select
                    className="w-full"
                    value={resolveEngine(localSettings.slice_engine)}
                    onChange={(e) => updateSetting('slice_engine', e.target.value as SliceEngineId)}
                  >
                    {availableEngines().map((engine) => (
                      <option key={engine.id} value={engine.id}>
                        {t(engine.labelKey)}
                      </option>
                    ))}
                  </Select>
                  <p className="text-xs text-bambu-gray mt-1">
                    {t(
                      availableEngines().find((e) => e.id === resolveEngine(localSettings.slice_engine))
                        ?.descriptionKey ?? 'settings.sliceEngineSidecarHint',
                    )}
                  </p>
                </div>
              )}
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.preferredSlicer')}
                </label>
                <Select
                  className="w-full"
                  value={localSettings.preferred_slicer ?? 'bambu_studio'}
                  onChange={(e) => updateSetting('preferred_slicer', e.target.value as 'bambu_studio' | 'orcaslicer')}
                >
                  <option value="bambu_studio">{t('settings.slicerBambuStudio')}</option>
                  <option value="orcaslicer">{t('settings.slicerOrcaSlicer')}</option>
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.preferredSlicerDescription')}
                </p>
                {/* Upstream OrcaSlicer 2.3.2 / 2.4.0-dev have two known
                    CLI bugs that block slicing many Bambu-authored 3MFs:
                    a SIGSEGV on painted multi-extruder 3MFs (#12426) and
                    a strict range-check on sentinel parameter values
                    BambuStudio writes by default. Until the upstream
                    fixes land, surface a clear warning when a user has
                    OrcaSlicer selected so they know what to expect; we
                    don't auto-switch them in case they're testing. */}
                {(localSettings.preferred_slicer ?? 'bambu_studio') === 'orcaslicer' && (
                  <div
                    role="alert"
                    className="text-xs text-amber-800 dark:text-amber-200 bg-amber-50 dark:bg-amber-900/20 border border-amber-300 dark:border-amber-700/40 rounded p-2 mt-2"
                  >
                    {t(
                      'settings.orcaslicerKnownIssuesWarning',
                      'OrcaSlicer 2.3.2 / 2.4.0-dev have known CLI bugs that block slicing many Bambu-authored 3MFs — see upstream issues #12426 (segfault on painted multi-extruder files) and #13386 (parameter-range strict-validation reject). Bambu Studio is recommended until the upstream fixes land.',
                    )}
                  </div>
                )}
              </div>

              {/* Desktop "Open in Slicer" override. Independent of the API
                  slicer so a user can slice via one sidecar but open files
                  locally in the other application. */}
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.openInSlicerLabel')}
                </label>
                <Select
                  className="w-full"
                  value={localSettings.open_in_slicer ?? ''}
                  onChange={(e) =>
                    updateSetting(
                      'open_in_slicer',
                      e.target.value === '' ? null : (e.target.value as 'bambu_studio' | 'orcaslicer'),
                    )
                  }
                >
                  <option value="">{t('settings.openInSlicerInherit')}</option>
                  <option value="bambu_studio">{t('settings.slicerBambuStudio')}</option>
                  <option value="orcaslicer">{t('settings.slicerOrcaSlicer')}</option>
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.openInSlicerDescription')}
                </p>
              </div>

              {/* Server-side slicing sidecar. The per-engine URL fields override
                  env defaults; both must be reachable from BamDude. */}
              <div className="border-t border-bambu-dark-tertiary/40 pt-4 space-y-4">
                <label className="flex items-start gap-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.use_slicer_api ?? false}
                    onChange={(e) => updateSetting('use_slicer_api', e.target.checked)}
                    className="accent-bambu-green mt-0.5 w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <span className="flex-1">
                    <span className="block text-sm text-white">
                      {t('settings.useSlicerApi', 'Enable server-side slicing')}
                    </span>
                    <span className="block text-xs text-bambu-gray mt-0.5">
                      {t(
                        'settings.useSlicerApiDescription',
                        'Surface the Slice action on STL/3MF/STEP files. Requires a running OrcaSlicer or BambuStudio HTTP sidecar.',
                      )}
                    </span>
                  </span>
                </label>
                {(localSettings.use_slicer_api ?? false) && (
                  <>
                    <p className="text-xs text-bambu-gray/80 italic">
                      {t(
                        'settings.bothSlicersHint',
                        'When both URLs are set and reachable, the Slice modal lets you pick which slicer to use per file.',
                      )}
                    </p>
                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="block text-sm text-bambu-gray">
                          {t('settings.orcaslicerApiUrl', 'OrcaSlicer API URL')}
                        </label>
                        <SlicerHealthIndicator slicer="orcaslicer" variant="inline" />
                      </div>
                      <input disabled={!isAdmin || !hasPermission('settings:update')}
                        type="text"
                        value={localSettings.orcaslicer_api_url ?? ''}
                        onChange={(e) => updateSetting('orcaslicer_api_url', e.target.value)}
                        placeholder="http://localhost:3003"
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <p className="text-xs text-bambu-gray mt-1">
                        {t(
                          'settings.orcaslicerApiUrlDescription',
                          'Empty falls back to the SLICER_API_URL env default.',
                        )}
                      </p>
                    </div>
                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="block text-sm text-bambu-gray">
                          {t('settings.bambuStudioApiUrl', 'BambuStudio API URL')}
                        </label>
                        <SlicerHealthIndicator slicer="bambu_studio" variant="inline" />
                      </div>
                      <input disabled={!isAdmin || !hasPermission('settings:update')}
                        type="text"
                        value={localSettings.bambu_studio_api_url ?? ''}
                        onChange={(e) => updateSetting('bambu_studio_api_url', e.target.value)}
                        placeholder="http://localhost:3001"
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <p className="text-xs text-bambu-gray mt-1">
                        {t(
                          'settings.bambuStudioApiUrlDescription',
                          'Empty falls back to the BAMBU_STUDIO_API_URL env default.',
                        )}
                      </p>
                    </div>
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.slicerStallTimeout', 'Slicer stall timeout (minutes)')}
                      </label>
                      <NumberInput
                        min={1}
                        max={240}
                        value={localSettings.slicer_stall_timeout_minutes ?? 15}
                        onChange={(v) => updateSetting('slicer_stall_timeout_minutes', v)}
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <p className="text-xs text-bambu-gray mt-1">
                        {t(
                          'settings.slicerStallTimeoutDescription',
                          'How long to keep waiting with no progress from the sidecar. This is not a limit on how long a model may take — a heavy model that keeps reporting runs to completion. On a sidecar that does not report progress it applies to total slicing time instead.',
                        )}
                      </p>
                    </div>
                  </>
                )}
              </div>
            </CardContent>
          </Card>

          {(localSettings.use_slicer_api ?? false) && (
            <div id="card-slicer-pipelines">
              <SlicerPipelinesPanel />
            </div>
          )}
        </div>
  );
}
