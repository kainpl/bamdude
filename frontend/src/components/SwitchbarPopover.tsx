import { useEffect, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Plug, Power, PowerOff, Loader2, Wifi, WifiOff, Zap, Radio, Eye } from 'lucide-react';
import { api } from '../api/client';
import type { SmartPlug } from '../api/client';
import { ConfirmModal } from './ConfirmModal';
import { ZigbeeStatusBadge } from './zigbee/ZigbeeStatusBadge';
import { useAuth } from '../contexts/AuthContext';
import { refusedBy } from '../utils/refusedControl';

interface SwitchbarPopoverProps {
  onClose: () => void;
  /** Held true while a confirmation is up. The dialog is rendered from inside
   *  this popover, so a close would unmount the very thing being confirmed —
   *  and moving the pointer onto the dialog reads as leaving. */
  onPinnedChange?: (pinned: boolean) => void;
}

function SwitchItem({ plug, onPinnedChange }: { plug: SmartPlug; onPinnedChange?: (pinned: boolean) => void }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  // The server refuses /control without it.
  const canControl = hasPermission('smart_plugs:control');
  const queryClient = useQueryClient();
  const [confirmAction, setConfirmAction] = useState<'on' | 'off' | null>(null);

  // Only one confirmation can be open at a time — the dialog covers the screen —
  // so reporting per item needs no counting above.
  useEffect(() => {
    onPinnedChange?.(confirmAction !== null);
  }, [confirmAction, onPinnedChange]);

  // Fetch current status
  const { data: status, isLoading: statusLoading } = useQuery({
    queryKey: ['smart-plug-status', plug.id],
    queryFn: () => api.getSmartPlugStatus(plug.id),
    refetchInterval: 10000, // Refresh every 10 seconds when popover is open
  });

  // Control mutation
  const controlMutation = useMutation({
    mutationFn: (action: 'on' | 'off') => api.controlSmartPlug(plug.id, action),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['smart-plug-status', plug.id] });
    },
  });

  const isOn = status?.state === 'ON';
  // For MQTT plugs, consider reachable if we have power data
  const hasMqttData = plug.plug_type === 'mqtt' && (status?.energy?.power !== null && status?.energy?.power !== undefined);
  const isReachable = (status?.reachable ?? false) || hasMqttData;
  const isPending = controlMutation.isPending;
  const isMqtt = plug.plug_type === 'mqtt';

  const handleConfirm = () => {
    if (confirmAction) {
      controlMutation.mutate(confirmAction);
      setConfirmAction(null);
    }
  };

  return (
    <>
      <div className="flex items-center justify-between py-2 px-3 hover:bg-bambu-dark-tertiary rounded-lg transition-colors">
        <div className="flex items-center gap-2">
          <div className={`p-1.5 rounded ${
            isMqtt
              ? (isReachable ? 'bg-teal-100 dark:bg-teal-500/20' : 'bg-red-100 dark:bg-red-500/20')
              : (isReachable ? (isOn ? 'bg-bambu-green/20' : 'bg-bambu-dark') : 'bg-red-100 dark:bg-red-500/20')
          }`}>
            {isMqtt ? (
              <Radio className={`w-4 h-4 ${isReachable ? 'text-teal-600 dark:text-teal-400' : 'text-red-600 dark:text-red-400'}`} />
            ) : (
              <Plug className={`w-4 h-4 ${isReachable ? (isOn ? 'text-bambu-green' : 'text-bambu-gray') : 'text-red-600 dark:text-red-400'}`} />
            )}
          </div>
          <div>
            <p className="text-sm text-white font-medium">{plug.name}</p>
            <div className="flex items-center gap-1 text-xs">
              {statusLoading ? (
                <Loader2 className="w-3 h-3 text-bambu-gray animate-spin" />
              ) : isMqtt ? (
                /* MQTT plugs show power and monitor-only indicator */
                isReachable ? (
                  <>
                    <Zap className="w-3 h-3 text-teal-600 dark:text-teal-400" />
                    <span className="text-teal-700 dark:text-teal-400">{Math.round(status?.energy?.power ?? 0)}W</span>
                    <span className="text-bambu-gray mx-1">|</span>
                    <Eye className="w-3 h-3 text-bambu-gray" />
                    <span className="text-bambu-gray">{t('smartPlugs.monitorOnly')}</span>
                  </>
                ) : (
                  <>
                    <WifiOff className="w-3 h-3 text-status-error" />
                    <span className="text-status-error">{t('smartPlugs.waiting')}</span>
                  </>
                )
              ) : isReachable ? (
                <>
                  <Wifi className="w-3 h-3 text-status-ok" />
                  <span className={isOn ? 'text-status-ok' : 'text-bambu-gray'}>{status?.state || t('smartPlugs.unknown')}</span>
                  {status?.energy?.power !== null && status?.energy?.power !== undefined && (
                    <>
                      <span className="text-bambu-gray mx-1">|</span>
                      <Zap className="w-3 h-3 text-yellow-600 dark:text-yellow-400" />
                      <span className="text-yellow-700 dark:text-yellow-400">{Math.round(status.energy.power)}W</span>
                    </>
                  )}
                </>
              ) : (
                <>
                  <WifiOff className="w-3 h-3 text-status-error" />
                  <span className="text-status-error">{t('smartPlugs.offline')}</span>
                </>
              )}
            </div>
          </div>
        </div>

        {/* Hide on/off buttons for MQTT plugs (monitor-only) */}
        {!isMqtt && (
          <div className="flex gap-1">
            <button
              onClick={() => setConfirmAction('on')}
              disabled={!isReachable || isPending}
              className={`p-1.5 rounded transition-colors ${
                isOn
                  ? 'bg-bambu-green text-white'
                  : 'bg-bambu-dark text-bambu-gray hover:text-white'
              } disabled:opacity-50 disabled:cursor-not-allowed aria-disabled:opacity-50 aria-disabled:cursor-not-allowed`}
              aria-label={t('smartPlugs.turnOn')} data-hint={t('smartPlugs.turnOn')}
              {...refusedBy(canControl ? null : t('smartPlugs.permission.noControl'))}
            >
              {isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Power className="w-4 h-4" />}
            </button>
            <button
              onClick={() => setConfirmAction('off')}
              disabled={!isReachable || isPending}
              className={`p-1.5 rounded transition-colors ${
                !isOn && isReachable
                  ? 'bg-bambu-dark-tertiary text-white'
                  : 'bg-bambu-dark text-bambu-gray hover:text-white'
              } disabled:opacity-50 disabled:cursor-not-allowed aria-disabled:opacity-50 aria-disabled:cursor-not-allowed`}
              aria-label={t('smartPlugs.turnOff')} data-hint={t('smartPlugs.turnOff')}
              {...refusedBy(canControl ? null : t('smartPlugs.permission.noControl'))}
            >
              {isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <PowerOff className="w-4 h-4" />}
            </button>
          </div>
        )}
      </div>

      {confirmAction && (
        <ConfirmModal
          title={confirmAction === 'on' ? t('smartPlugs.turnOnSmartPlug') : t('smartPlugs.turnOffSmartPlug')}
          message={confirmAction === 'on'
            ? t('smartPlugs.turnOnConfirm', { name: plug.name })
            : t('smartPlugs.turnOffConfirm', { name: plug.name })}
          confirmText={confirmAction === 'on' ? t('smartPlugs.turnOn') : t('smartPlugs.turnOff')}
          variant={confirmAction === 'off' ? 'warning' : 'default'}
          onConfirm={handleConfirm}
          onCancel={() => setConfirmAction(null)}
        />
      )}
    </>
  );
}

export function SwitchbarPopover({ onClose, onPinnedChange }: SwitchbarPopoverProps) {
  const { t } = useTranslation();
  // Fetch all smart plugs
  const { data: plugs, isLoading } = useQuery({
    queryKey: ['smart-plugs'],
    queryFn: api.getSmartPlugs,
  });

  // Filter to only show plugs with show_in_switchbar enabled
  const switchbarPlugs = plugs?.filter(p => p.show_in_switchbar) || [];

  return (
    <div
      className="absolute bottom-full left-0 mb-2 w-72 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-xl shadow-xl z-50 origin-bottom-left animate-in fade-in-0 zoom-in-95 slide-in-from-bottom-1"
      onMouseLeave={onClose}
    >
      {/* Header */}
      <div className="px-4 py-3 border-b border-bambu-dark-tertiary">
        <h3 className="text-sm font-semibold text-white flex items-center gap-2">
          <Plug className="w-4 h-4 text-bambu-green" />
          {t('nav.smartSwitches')}
          {/* A dead radio makes every Zigbee switch in this panel stop
              responding, and nothing else here would say why. */}
          <ZigbeeStatusBadge variant="dot" />
        </h3>
      </div>

      {/* Content */}
      <div className="p-2 max-h-80 overflow-y-auto">
        {isLoading ? (
          <div className="flex items-center justify-center py-8">
            <Loader2 className="w-6 h-6 text-bambu-gray animate-spin" />
          </div>
        ) : switchbarPlugs.length === 0 ? (
          <div className="text-center py-4 px-4">
            <Plug className="w-8 h-8 text-bambu-gray mx-auto mb-2" />
            <p className="text-sm text-bambu-gray">{t('smartPlugs.noSwitchesInSwitchbar')}</p>
            <p className="text-xs text-bambu-gray mt-1">
              {t('smartPlugs.enableSwitchbarHint')}
            </p>
          </div>
        ) : (
          <div className="space-y-1">
            {switchbarPlugs.map(plug => (
              <SwitchItem key={plug.id} plug={plug} onPinnedChange={onPinnedChange} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
