import { useQuery, useQueries, useMutation, useQueryClient } from '@tanstack/react-query';
import { Loader2, CheckCircle, XCircle, Video, MonitorPlay } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { invalidatePrinterFleet } from '../../utils/printerFleetInvalidation';
import { cameraTestMessage } from '../../utils/cameraTestMessage';
import { useAuth } from '../../contexts/AuthContext';
import type { CameraLightPolicy } from '../../api/client';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { Button } from '../../components/Button';
import { Select } from '../../components/Select';
import { UsbCameraDevicePicker } from '../../components/UsbCameraDevicePicker';
import CameraTokensPanel from '../../components/settings/CameraTokensPanel';
import { StandaloneCamerasPanel } from '../../components/settings/StandaloneCamerasPanel';
import { StreamOverlayBuilder } from '../../components/StreamOverlayBuilder';
import { useToast } from '../../contexts/ToastContext';
import { useState, useRef } from 'react';
import { useSettingsDraft } from './settingsDraftContext';
import { NO_AUTOFILL_SECRET } from '../../utils/noAutofill';

export function CameraPage() {
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const { localSettings, updateSetting } = useSettingsDraft();

  // Moves when the streaming-overlay builder created a token, so the token
  // list above it reads the tokens again.
  const [overlayTokensCreated, setOverlayTokensCreated] = useState(0);

  // External camera test state
  const [extCameraTestResults, setExtCameraTestResults] = useState<Record<number, { success: boolean; error?: string; resolution?: string } | null>>({});
  const [extCameraTestLoading, setExtCameraTestLoading] = useState<Record<number, boolean>>({});

  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  // Which printers have a light BamDude can switch. One batched read into the
  // same ['printerStatus', id] cache the cards and the wall keep; no polling.
  const printerStatusQueries = useQueries({
    queries: (printers ?? []).map((p) => ({
      queryKey: ['printerStatus', p.id],
      queryFn: () => api.getPrinterStatus(p.id),
      staleTime: 30_000,
    })),
  });
  // The farm toggle is the master switch: off, and nothing per printer is
  // shown (nor acted on — the backend reads it the same way).
  const cameraLightSelectable = (printerId: number): boolean => {
    if (!localSettings?.camera_light_auto) return false;
    const index = (printers ?? []).findIndex((p) => p.id === printerId);
    const status = index >= 0 ? printerStatusQueries[index]?.data : undefined;
    return !(status?.connected && status.has_chamber_light === false);
  };

  const usbCameras = useQuery({
    queryKey: ['usb-cameras'],
    queryFn: ({ signal }) => api.getUsbCameras(signal),
    enabled: hasPermission('printers:update') &&
      !!printers?.some((printer) => printer.external_camera_enabled && printer.external_camera_type === 'usb'),
    staleTime: 30_000,
    retry: false,
  });

  const updatePrinterMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<{ secret_actions: Partial<Record<'external_camera_url' | 'external_camera_snapshot_url', 'keep' | 'clear' | 'replace'>>; external_camera_url: string | null; external_camera_type: string | null; external_camera_enabled: boolean; external_camera_snapshot_url: string | null; camera_rotation: number; camera_light_auto: CameraLightPolicy }> }) =>
      api.updatePrinter(id, data),
    onSuccess: (_, { data }) => {
      void invalidatePrinterFleet(queryClient);
      if ('external_camera_url' in data || 'external_camera_enabled' in data || 'external_camera_type' in data) {
        void queryClient.invalidateQueries({ queryKey: ['usb-cameras'] });
      }
      showToast(t('settings.toast.cameraSettingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(t('settings.toast.printerUpdateFailed', { message: error.message }), 'error');
    },
  });

  const handleTestExternalCamera = async (printerId: number, url: string, cameraType: string, source: 'stream' | 'snapshot' = 'stream') => {
    const printer = printers?.find(item => item.id === printerId);
    const saved = source === 'snapshot' ? printer?.external_camera_snapshot_url_configured : printer?.external_camera_url_configured;
    if (!url && !saved) {
      showToast(t('settings.toast.enterCameraUrl'), 'error');
      return;
    }
    setExtCameraTestLoading(prev => ({ ...prev, [printerId]: true }));
    setExtCameraTestResults(prev => ({ ...prev, [printerId]: null }));
    try {
      const result = await api.testExternalCamera(printerId, url || undefined, cameraType, source);
      setExtCameraTestResults(prev => ({ ...prev, [printerId]: result }));
      if (result.success) {
        showToast(cameraTestMessage(t, result.resolution), 'success');
      } else {
        showToast(result.error || t('settings.toast.connectionFailed'), 'error');
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : t('settings.toast.testFailed');
      setExtCameraTestResults(prev => ({ ...prev, [printerId]: { success: false, error: message } }));
      showToast(message, 'error');
    } finally {
      setExtCameraTestLoading(prev => ({ ...prev, [printerId]: false }));
    }
  };

  // Local state for camera URL inputs (to avoid saving on every keystroke)
  const [localCameraUrls, setLocalCameraUrls] = useState<Record<number, string>>({});
  const cameraUrlSaveTimeoutRef = useRef<Record<number, ReturnType<typeof setTimeout>>>({});
  // Same debounced-save pattern for the optional snapshot URL override (#1177).
  const [localSnapshotUrls, setLocalSnapshotUrls] = useState<Record<number, string>>({});
  const snapshotUrlSaveTimeoutRef = useRef<Record<number, ReturnType<typeof setTimeout>>>({});

  const handleCameraUrlChange = (printerId: number, url: string) => {
    // Update local state immediately for responsive UI
    setLocalCameraUrls(prev => ({ ...prev, [printerId]: url }));

    // Clear existing timeout for this printer
    if (cameraUrlSaveTimeoutRef.current[printerId]) {
      clearTimeout(cameraUrlSaveTimeoutRef.current[printerId]);
    }

    // Blank means keep; removal is a separate explicit action.
    if (!url) return;
    // Debounce the save (800ms delay)
    cameraUrlSaveTimeoutRef.current[printerId] = setTimeout(() => {
      updatePrinterMutation.mutate({
        id: printerId,
        data: { external_camera_url: url, secret_actions: { external_camera_url: 'replace' } }
      });
    }, 800);
  };

  const handleSnapshotUrlChange = (printerId: number, url: string) => {
    setLocalSnapshotUrls(prev => ({ ...prev, [printerId]: url }));

    if (snapshotUrlSaveTimeoutRef.current[printerId]) {
      clearTimeout(snapshotUrlSaveTimeoutRef.current[printerId]);
    }

    if (!url) return;
    snapshotUrlSaveTimeoutRef.current[printerId] = setTimeout(() => {
      updatePrinterMutation.mutate({
        id: printerId,
        data: { external_camera_snapshot_url: url, secret_actions: { external_camera_snapshot_url: 'replace' } }
      });
    }, 800);
  };

  const handleUpdatePrinterCamera = (printerId: number, updates: { type?: string; enabled?: boolean; rotation?: number; light?: CameraLightPolicy }) => {
    const data: Partial<{ external_camera_type: string | null; external_camera_enabled: boolean; camera_rotation: number; camera_light_auto: CameraLightPolicy }> = {};
    if (updates.type !== undefined) data.external_camera_type = updates.type || null;
    if (updates.enabled !== undefined) data.external_camera_enabled = updates.enabled;
    if (updates.rotation !== undefined) data.camera_rotation = updates.rotation;
    if (updates.light !== undefined) data.camera_light_auto = updates.light;
    updatePrinterMutation.mutate({ id: printerId, data });
  };

  return (
    <div id="page-camera" className="space-y-4">
        {/* Camera Settings */}
          <Card id="card-camera">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Video className="w-5 h-5 text-bambu-green" />
                {t('settings.tree.cameraSetup')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.cameraViewMode')}
                </label>
                <Select
                  className="w-full"
                  value={localSettings.camera_view_mode ?? 'window'}
                  onChange={(e) => updateSetting('camera_view_mode', e.target.value as 'window' | 'embedded')}
                >
                  <option value="window">{t('settings.newWindow')}</option>
                  <option value="embedded">{t('settings.embeddedOverlay')}</option>
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {localSettings.camera_view_mode === 'embedded'
                    ? t('settings.cameraOverlayDescription')
                    : t('settings.cameraWindowDescription')}
                </p>
                <p className="text-xs text-bambu-gray mt-1">{t('settings.cameraViewModeDefaultHint')}</p>
              </div>

              {/* The chamber light for the camera (backend services/camera_light).
                  Off by default; only a light that is off is switched on, and only
                  a light BamDude switched on is switched off. Obico is a separate
                  yes because it polls the camera for the whole print. */}
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.cameraLightAuto')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.cameraLightAutoDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.camera_light_auto ?? false}
                    onChange={(e) => updateSetting('camera_light_auto', e.target.checked)}
                    className="sr-only peer"
                  />
                <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              {localSettings.camera_light_auto && (localSettings.obico_enabled || localSettings.octoeverywhere_enabled) && (
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.cameraLightAutoObico')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.cameraLightAutoObicoDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.camera_light_auto_obico ?? false}
                    onChange={(e) => updateSetting('camera_light_auto_obico', e.target.checked)}
                    className="sr-only peer"
                  />
                <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              )}

              {/* External Cameras Section */}
              <div className="border-t border-bambu-dark-tertiary pt-4 mt-4">
                <h3 className="text-sm font-medium text-white mb-2">{t('settings.externalCameras')}</h3>
                <p className="text-xs text-bambu-gray mb-3">
                  {t('settings.externalCamerasDescription')}
                </p>

                {printers && printers.length > 0 ? (
                  <div className="space-y-3">
                    {printers.map(printer => (
                      <div key={printer.id} className="p-3 bg-bambu-dark rounded-lg">
                        <div className="flex items-center justify-between mb-2">
                          <span className="text-white font-medium text-sm">{printer.name}</span>
                          <label className="relative inline-flex items-center cursor-pointer">
                            <input
                              type="checkbox"
                              checked={printer.external_camera_enabled}
                              onChange={(e) => handleUpdatePrinterCamera(printer.id, { enabled: e.target.checked })}
                              className="sr-only peer"
                            />
                            <div className="w-9 h-5 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-bambu-green"></div>
                          </label>
                        </div>

                        {printer.external_camera_enabled && (
                          <div className="space-y-2 mt-2">
                            {printer.external_camera_type === 'usb' && hasPermission('printers:update') ? (
                              <UsbCameraDevicePicker
                                printerName={printer.name}
                                printerId={printer.id}
                                value={localCameraUrls[printer.id] ?? ''}
                                stored={!!printer.external_camera_url_configured}
                                listing={usbCameras.data}
                                isFetching={usbCameras.isFetching}
                                isError={usbCameras.isError}
                                onRefresh={() => void usbCameras.refetch()}
                                onSelect={(path) => handleCameraUrlChange(printer.id, path)}
                              />
                            ) : (
                              <input
                                {...NO_AUTOFILL_SECRET}
                                type="password"
                                aria-label={t('settings.cameraPlaceholderUrl')}
                                placeholder={printer.external_camera_url_configured ? t('settings.cameraCredentialStored') : t('settings.cameraPlaceholderUrl')}
                                value={localCameraUrls[printer.id] ?? ''}
                                onChange={(e) => handleCameraUrlChange(printer.id, e.target.value)}
                                className="w-full px-3 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded text-white text-sm focus:border-bambu-green focus:outline-none"
                              />
                            )}
                            {printer.external_camera_url_configured && (
                              <div className="flex items-center justify-between gap-2 text-xs text-bambu-gray">
                                <span>{printer.external_camera_host || t('settings.cameraCredentialStored')}</span>
                                <Button size="sm" variant="secondary" onClick={() => {
                                  clearTimeout(cameraUrlSaveTimeoutRef.current[printer.id]);
                                  setLocalCameraUrls(prev => ({ ...prev, [printer.id]: '' }));
                                  updatePrinterMutation.mutate({ id: printer.id, data: { external_camera_enabled: false, secret_actions: { external_camera_url: 'clear' } } });
                                }}>{t('settings.clearCameraUrl')}</Button>
                              </div>
                            )}
                            <div className="flex gap-2">
                              <Select
                                tone="raised"
                                className="flex-1"
                                value={printer.external_camera_type || 'mjpeg'}
                                onChange={(e) => handleUpdatePrinterCamera(printer.id, { type: e.target.value })}
                              >
                                <option value="mjpeg">{t('settings.cameraTypeMjpeg')}</option>
                                <option value="rtsp">{t('settings.cameraTypeRtsp')}</option>
                                <option value="snapshot">{t('settings.cameraTypeSnapshot')}</option>
                                <option value="usb">{t('settings.cameraTypeUsb')}</option>
                              </Select>
                              <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => handleTestExternalCamera(printer.id, localCameraUrls[printer.id] ?? '', printer.external_camera_type || 'mjpeg')}
                                disabled={extCameraTestLoading[printer.id] || !(localCameraUrls[printer.id] || printer.external_camera_url_configured)}
                              >
                                {extCameraTestLoading[printer.id] ? (
                                  <Loader2 className="w-4 h-4 animate-spin" />
                                ) : (
                                  t('settings.test')
                                )}
                              </Button>
                            </div>
                            {extCameraTestResults[printer.id] && (
                              <div className={`text-xs flex items-center gap-1 ${extCameraTestResults[printer.id]?.success ? 'text-green-500' : 'text-red-500'}`}>
                                {extCameraTestResults[printer.id]?.success ? (
                                  <>
                                    <CheckCircle className="w-3 h-3" />
                                    {t('settings.connected')}{extCameraTestResults[printer.id]?.resolution && ` (${extCameraTestResults[printer.id]?.resolution})`}
                                  </>
                                ) : (
                                  <>
                                    <XCircle className="w-3 h-3" />
                                    {extCameraTestResults[printer.id]?.error || t('settings.toast.connectionFailed')}
                                  </>
                                )}
                              </div>
                            )}
                            {(printer.external_camera_type === 'mjpeg' || printer.external_camera_type === 'rtsp' || printer.external_camera_type === 'usb') && (
                              <div className="space-y-1">
                                <label className="text-xs text-bambu-gray">{t('settings.cameraSnapshotUrl', 'Snapshot URL (optional)')}</label>
                                <div className="flex gap-2">
                                  <input
                                    {...NO_AUTOFILL_SECRET}
                                    type="password"
                                    placeholder={t('settings.cameraSnapshotUrlPlaceholder', 'http://192.168.1.61:1984/api/frame.jpeg?src=printer')}
                                    value={localSnapshotUrls[printer.id] ?? ''}
                                    onChange={(e) => handleSnapshotUrlChange(printer.id, e.target.value)}
                                    className="flex-1 px-3 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded text-white text-sm focus:border-bambu-green focus:outline-none"
                                  />
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    onClick={() => handleTestExternalCamera(printer.id, localSnapshotUrls[printer.id] ?? '', 'snapshot', 'snapshot')}
                                    disabled={extCameraTestLoading[printer.id] || !(localSnapshotUrls[printer.id] || printer.external_camera_snapshot_url_configured)}
                                  >
                                    {extCameraTestLoading[printer.id] ? (
                                      <Loader2 className="w-4 h-4 animate-spin" />
                                    ) : (
                                      t('settings.test')
                                    )}
                                  </Button>
                                </div>
                                {printer.external_camera_snapshot_url_configured && (
                                  <Button size="sm" variant="secondary" onClick={() => {
                                    clearTimeout(snapshotUrlSaveTimeoutRef.current[printer.id]);
                                    setLocalSnapshotUrls(prev => ({ ...prev, [printer.id]: '' }));
                                    updatePrinterMutation.mutate({ id: printer.id, data: { secret_actions: { external_camera_snapshot_url: 'clear' } } });
                                  }}>{t('settings.clearCameraUrl')}</Button>
                                )}
                                <p className="text-xs text-bambu-gray opacity-75">
                                  {t('settings.cameraSnapshotUrlHelp', 'Single-frame URL used for notification thumbnails, finish photos, timelapse and plate detection. Leave blank to capture from the live stream above. Useful for go2rtc (/api/frame.jpeg) and IP cameras with a dedicated snapshot endpoint.')}
                                </p>
                              </div>
                            )}
                            <div className="flex items-center gap-2">
                              <label className="text-xs text-bambu-gray">{t('settings.cameraRotation')}</label>
                              <Select
                                size="xs"
                                tone="raised"
                                value={printer.camera_rotation || 0}
                                onChange={(e) => handleUpdatePrinterCamera(printer.id, { rotation: parseInt(e.target.value) })}
                              >
                                <option value={0}>0°</option>
                                <option value={90}>90°</option>
                                <option value={180}>180°</option>
                                <option value={270}>270°</option>
                              </Select>
                            </div>
                          </div>
                        )}
                        {/* The printer's own answer on the light for the camera. Hidden
                            only for a printer that is connected and has reported no
                            chamber light: an offline one keeps its selector, so it can be
                            set before the printer is up. */}
                        {cameraLightSelectable(printer.id) && (
                          <div className="flex items-center gap-2 mt-2">
                            <label className="text-xs text-bambu-gray" htmlFor={`camera-light-${printer.id}`}>{t('settings.printerCameraLight')}</label>
                            <Select
                              size="xs"
                              tone="raised"
                              id={`camera-light-${printer.id}`}
                              value={printer.camera_light_auto ?? 'inherit'}
                              onChange={(e) => handleUpdatePrinterCamera(printer.id, { light: e.target.value as CameraLightPolicy })}
                            >
                              <option value="inherit">{t('settings.printerCameraLightInherit')}</option>
                              <option value="off">{t('settings.printerCameraLightOff')}</option>
                            </Select>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-bambu-gray italic">{t('settings.noPrintersConfigured')}</p>
                )}
              </div>

              {/* Cameras that belong to no printer — a room, a shelf, a dryer.
                  Same card as the printers' external cameras, because everything
                  about cameras is configured here; a different object, because a
                  camera of a place feeds none of a printer's consumers. */}
              <StandaloneCamerasPanel />
            </CardContent>
          </Card>
          {/* Long-lived camera, Cam Wall, overlay and monitor tokens (#1108) */}
          <Card id="card-camera-tokens">
            <CardHeader>
              <h3
                className="text-base font-semibold text-white flex items-center gap-2"
              >
                <Video className="w-4 h-4 text-bambu-green" />
                {t('cameraTokens.title')}
              </h3>
            </CardHeader>
            <CardContent>
              <CameraTokensPanel refreshKey={overlayTokensCreated} />
            </CardContent>
          </Card>

          {/* Streaming-overlay URL builder. Sits under the camera tokens it
              usually needs — an overlay on a login-enabled deployment is a
              token plus a URL, and both are made here. */}
          <Card id="card-stream-overlay">
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2">
                <MonitorPlay className="w-4 h-4 text-bambu-green" />
                {t('streamOverlay.builder.title')}
              </h3>
            </CardHeader>
            <CardContent>
              <StreamOverlayBuilder onTokenCreated={() => setOverlayTokensCreated((count) => count + 1)} />
            </CardContent>
          </Card>
      </div>
  );
}
