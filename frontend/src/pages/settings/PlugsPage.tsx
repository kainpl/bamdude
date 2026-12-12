import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { NumberInput } from '../../components/NumberInput';
import { Loader2, Plus, Plug, Zap, TrendingUp, Calendar, DollarSign, Power, PowerOff } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { getCurrencySymbol } from '../../utils/currency';
import type { SmartPlug, SmartPlugStatus, ZigbeeDevice } from '../../api/client';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { LoadingBlock } from '../../components/LoadingBlock';
import { Button } from '../../components/Button';
import { ZigbeeCoordinatorCard } from '../../components/zigbee/ZigbeeCoordinatorCard';
import { SensorsSection } from '../../components/zigbee/SensorsSection';
import { SmartPlugCard } from '../../components/SmartPlugCard';
import { AddSmartPlugModal } from '../../components/AddSmartPlugModal';
import { ConfirmModal } from '../../components/ConfirmModal';
import { useToast } from '../../contexts/ToastContext';
import { useAuth } from '../../contexts/AuthContext';
import { refusedBy } from '../../utils/refusedControl';
import { useState } from 'react';
import { summarizePlugEnergy } from '../../utils/plugEnergySummary';
import { useSettingsDraft } from './settingsDraftContext';

export function PlugsPage() {
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  // All On / All Off go through each plug's /control, Add through create; the
  // server refuses both without their permission.
  const canControl = hasPermission('smart_plugs:control');
  const canCreate = hasPermission('smart_plugs:create');
  const { localSettings, updateSetting } = useSettingsDraft();

  const [showPlugModal, setShowPlugModal] = useState(false);
  // Which paired device the operator pressed "add" on in the coordinator
  // card. The sensors section owns the dialog it opens; this only carries
  // the choice between two components that do not know about each other.
  const [adoptSensorDevice, setAdoptSensorDevice] = useState<ZigbeeDevice | null>(null);
  const [editingPlug, setEditingPlug] = useState<SmartPlug | null>(null);
  const [showBulkPlugConfirm, setShowBulkPlugConfirm] = useState<'on' | 'off' | null>(null);

  const { data: smartPlugs, isLoading: plugsLoading } = useQuery({
    queryKey: ['smart-plugs'],
    queryFn: api.getSmartPlugs,
  });

  // Fetch energy data for all smart plugs when on the plugs tab
  const { data: plugEnergySummary, isLoading: energyLoading } = useQuery({
    queryKey: ['smart-plugs-energy', smartPlugs?.map(p => p.id)],
    queryFn: async () => {
      if (!smartPlugs || smartPlugs.length === 0) return null;
      const statuses = await Promise.all(
        smartPlugs.filter(p => p.enabled).map(async (plug) => {
          try {
            const status = await api.getSmartPlugStatus(plug.id);
            return { plug, status };
          } catch {
            return { plug, status: null as SmartPlugStatus | null };
          }
        })
      );

      // Online = answers; energy is summed from those that meter (upstream #2859).
      return {
        ...summarizePlugEnergy(statuses),
        totalPlugs: smartPlugs.filter(p => p.enabled).length,
      };
    },
    enabled: !!smartPlugs && smartPlugs.length > 0,
    refetchInterval: 10000, // Refresh every 10s while the page is open
  });

  // Bulk action for smart plugs
  const bulkPlugActionMutation = useMutation({
    mutationFn: async (action: 'on' | 'off') => {
      if (!smartPlugs) return { success: 0, failed: 0 };
      const enabledPlugs = smartPlugs.filter(p => p.enabled);
      const results = await Promise.all(
        enabledPlugs.map(async (plug) => {
          try {
            await api.controlSmartPlug(plug.id, action);
            return { success: true };
          } catch {
            return { success: false };
          }
        })
      );
      return {
        success: results.filter(r => r.success).length,
        failed: results.filter(r => !r.success).length,
      };
    },
    onSuccess: (data, action) => {
      queryClient.invalidateQueries({ queryKey: ['smart-plugs'] });
      queryClient.invalidateQueries({ queryKey: ['smart-plugs-energy'] });
      if (data.failed === 0) {
        showToast(action === 'on'
          ? t('smartPlugs.bulk.turnedOn', { count: data.success })
          : t('smartPlugs.bulk.turnedOff', { count: data.success }), 'success');
      } else {
        showToast(action === 'on'
          ? t('smartPlugs.bulk.partlyOn', { success: data.success, failed: data.failed })
          : t('smartPlugs.bulk.partlyOff', { success: data.success, failed: data.failed }), 'error');
      }
    },
    onError: (error: Error) => {
      showToast(t('smartPlugs.bulk.failed', { message: error.message }), 'error');
    },
  });

  return (
    <>
      <div id="page-plugs" className="space-y-4">
          <div className="flex items-start justify-between">
            <div>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Plug className="w-5 h-5 text-bambu-green" />
                {t('settings.smartPlugs')}
              </h2>
              <p className="text-sm text-bambu-gray">
                {t('settings.smartPlugsDescription')}
              </p>
            </div>
            <div className="flex items-center gap-2 pt-1 shrink-0">
              {smartPlugs && smartPlugs.filter(p => p.enabled).length > 1 && (
                <>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="whitespace-nowrap"
                    onClick={() => setShowBulkPlugConfirm('on')}
                    disabled={bulkPlugActionMutation.isPending}
                    data-hint={t('settings.turnAllPlugsOn')}
                    {...refusedBy(canControl ? null : t('smartPlugs.permission.noControl'))}
                  >
                    {bulkPlugActionMutation.isPending ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Power className="w-4 h-4 text-bambu-green" />
                    )}
                    {t('settings.allOn')}
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="whitespace-nowrap"
                    onClick={() => setShowBulkPlugConfirm('off')}
                    disabled={bulkPlugActionMutation.isPending}
                    data-hint={t('settings.turnAllPlugsOff')}
                    {...refusedBy(canControl ? null : t('smartPlugs.permission.noControl'))}
                  >
                    {bulkPlugActionMutation.isPending ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <PowerOff className="w-4 h-4 text-red-600 dark:text-red-400" />
                    )}
                    {t('settings.allOff')}
                  </Button>
                </>
              )}
              <Button
                className="whitespace-nowrap"
                onClick={() => {
                  setEditingPlug(null);
                  setShowPlugModal(true);
                }}
                {...refusedBy(canCreate ? null : t('smartPlugs.permission.noCreate'))}
              >
                <Plus className="w-4 h-4" />
                {t('settings.addSmartPlug')}
              </Button>
            </div>
          </div>
          {/* The coordinator lives here rather than in its own tab: it exists to
          serve plugs, so this is where an operator looks for it, and the tab
          strip is already eleven entries long. */}
          <div id="card-zigbee-coordinator"><ZigbeeCoordinatorCard onAdoptSensor={setAdoptSensorDevice} /></div>

          {/* A stalled energy counter warns once per episode, then again this often while it stays stalled. */}
          <Card id="card-plug-stall">
            <CardContent>
              <div className="flex items-center justify-between gap-4">
                <div>
                  <label htmlFor="plug-stall-reminder-hours" className="block text-sm text-white">
                    {t('settings.plugStallReminderHours')}
                  </label>
                  <p className="text-xs text-bambu-gray mt-1">{t('settings.plugStallReminderHoursHelp')}</p>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <NumberInput
                    id="plug-stall-reminder-hours"
                    min={0}
                    max={720}
                    step={1}
                    value={localSettings.plug_stall_reminder_hours ?? 24}
                    onChange={(v) => updateSetting('plug_stall_reminder_hours', Math.round(v))}
                    fallback={24}
                    className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                  />
                  <span className="text-bambu-gray">{t('settings.plugStallReminderHoursUnit')}</span>
                </div>
              </div>
            </CardContent>
          </Card>

          {/* Energy Summary Card */}
          {smartPlugs && smartPlugs.length > 0 && (
            <Card id="card-energy-summary">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <Zap className="w-4 h-4 text-yellow-600 dark:text-yellow-400" />
                  {t('settings.energySummary')}
                  {energyLoading && (
                    <Loader2 className="w-4 h-4 animate-spin text-bambu-gray ml-2" />
                  )}
                </h3>
              </CardHeader>
              <CardContent>
                {plugEnergySummary ? (
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                    {/* Current Power */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <Zap className="w-3 h-3" />
                        {t('settings.currentPower')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalPower.toFixed(1)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">W</span>
                      </div>
                      <div className="text-xs text-bambu-gray mt-1">
                        {t('settings.plugsOnline', { reachable: plugEnergySummary.reachableCount, total: plugEnergySummary.totalPlugs })}
                      </div>
                    </div>

                    {/* Today */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <Calendar className="w-3 h-3" />
                        {t('settings.today')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalToday.toFixed(3)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">kWh</span>
                      </div>
                      {(localSettings?.energy_cost_per_kwh ?? 0) > 0 && (
                        <div className="text-xs text-bambu-gray mt-1">
                          ~{(plugEnergySummary.totalToday * (localSettings?.energy_cost_per_kwh ?? 0)).toFixed(2)} {getCurrencySymbol(localSettings?.currency || 'USD')}
                        </div>
                      )}
                    </div>

                    {/* Yesterday */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <TrendingUp className="w-3 h-3" />
                        {t('settings.yesterday')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalYesterday.toFixed(3)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">kWh</span>
                      </div>
                      {(localSettings?.energy_cost_per_kwh ?? 0) > 0 && (
                        <div className="text-xs text-bambu-gray mt-1">
                          ~{(plugEnergySummary.totalYesterday * (localSettings?.energy_cost_per_kwh ?? 0)).toFixed(2)} {getCurrencySymbol(localSettings?.currency || 'USD')}
                        </div>
                      )}
                    </div>

                    {/* Total Lifetime */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <DollarSign className="w-3 h-3" />
                        {t('settings.total')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalLifetime.toFixed(3)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">kWh</span>
                      </div>
                      {/* No money here: a lifetime total spans every price there ever was, and
                          today's price times all of it is nobody's bill. The Statistics page costs
                          the plugs' energy at the price of its own time. */}
                    </div>
                  </div>
                ) : !energyLoading ? (
                  <p className="text-sm text-bambu-gray">
                    {t('settings.enablePlugsForSummary')}
                  </p>
                ) : null}
              </CardContent>
            </Card>
          )}
          <div id="card-smart-plugs">
              {plugsLoading ? (
                <LoadingBlock label={t('common.loading')} className="py-12 text-bambu-gray" />
              ) : smartPlugs && smartPlugs.length > 0 ? (
                  <Card>
                    <CardContent className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                        {smartPlugs.map((plug) => (
                          <SmartPlugCard
                            key={plug.id}
                            plug={plug}
                            onEdit={(p) => {
                              setEditingPlug(p);
                              setShowPlugModal(true);
                            }}
                          />
                        ))}
                    </CardContent>
                  </Card>
              ) : (
                <Card>
                  <CardContent className="py-12">
                    <div className="text-center text-bambu-gray">
                      <Plug className="w-16 h-16 mx-auto mb-4 opacity-30" />
                      <p className="text-lg font-medium text-white mb-2">{t('settings.noSmartPlugsTitle')}</p>
                      <p className="text-sm mb-4">{t('settings.noSmartPlugsDescription')}</p>
                      <Button
                        onClick={() => {
                          setEditingPlug(null);
                          setShowPlugModal(true);
                        }}
                        {...refusedBy(canCreate ? null : t('smartPlugs.permission.noCreate'))}
                      >
                        <Plus className="w-4 h-4" />
                        {t('settings.addFirstSmartPlug')}
                      </Button>
                    </div>
                  </CardContent>
            </Card>
          )}
          </div>

          <div id="card-sensors"><SensorsSection adoptDevice={adoptSensorDevice} onAdoptHandled={() => setAdoptSensorDevice(null)} /></div>
        </div>
      {showPlugModal && (
        <AddSmartPlugModal
          plug={editingPlug}
          onClose={() => {
            setShowPlugModal(false);
            setEditingPlug(null);
          }}
        />
      )}
      {showBulkPlugConfirm && (
        <ConfirmModal
          title={showBulkPlugConfirm === 'on' ? t('settings.turnAllPlugsOn') : t('settings.turnAllPlugsOff')}
          message={showBulkPlugConfirm === 'on'
            ? t('settings.turnAllPlugsMessage', { count: smartPlugs?.filter(p => p.enabled).length || 0 })
            : t('settings.turnAllPlugsOffMessage', { count: smartPlugs?.filter(p => p.enabled).length || 0 })}
          confirmText={showBulkPlugConfirm === 'on' ? t('settings.turnAllPlugsOn') : t('settings.turnAllPlugsOff')}
          variant={showBulkPlugConfirm === 'off' ? 'danger' : 'warning'}
          onConfirm={() => {
            const action = showBulkPlugConfirm;
            setShowBulkPlugConfirm(null);
            bulkPlugActionMutation.mutate(action);
          }}
          onCancel={() => setShowBulkPlugConfirm(null)}
        />
      )}
    </>
  );
}
