import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { NumberInput } from '../../components/NumberInput';
import { Loader2, RefreshCw, Globe, CheckCircle, XCircle, TrendingUp, Wifi, Home, Lock } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { SecretInput } from '../../components/SecretInput';
import { credentialDraft } from '../../utils/credentialDraft';
import { useAuth } from '../../contexts/AuthContext';
import type { AppSettings, AppSettingsUpdate } from '../../api/client';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { Button } from '../../components/Button';
import { Select } from '../../components/Select';
import { Modal } from '../../components/Modal';
import { ManyfoldConnectionCard } from '../../components/ManyfoldConnectionCard';
import { useToast } from '../../contexts/ToastContext';
import { useState } from 'react';
import { DrukarmySettings } from '../../components/DrukarmySettings';
import { CloudLinkSettings } from '../../components/settings/CloudLinkSettings';
import { useSettingsDraft } from './settingsDraftContext';
import { NO_AUTOFILL } from '../../utils/noAutofill';

export function NetworkPage() {
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { isAdmin, hasPermission } = useAuth();
  const {
    settings, localSettings, setLocalSettings, updateSetting, serverBaselineRef, secretActions, setSecretActions,
  } = useSettingsDraft();

  // Home Assistant test connection state
  const [haTestResult, setHaTestResult] = useState<{ success: boolean; message: string | null; reason?: string | null; error: string | null } | null>(null);
  const [haTestLoading, setHaTestLoading] = useState(false);

  // MQTT status for Network tab
  const { data: mqttStatus } = useQuery({
    queryKey: ['mqtt-status'],
    queryFn: api.getMQTTStatus,
    refetchInterval: 5000, // Poll every 5s while the page is open
  });

  // BIQU Panda Breath heaters heard on the broker (upstream #1466), by the saved switches.
  const pandaBreathOn = settings?.mqtt_enabled === true && settings?.panda_breath_enabled === true;
  const { data: pandaBreathStatus } = useQuery({
    queryKey: ['panda-breath-status'],
    queryFn: api.getPandaBreathStatus,
    enabled: pandaBreathOn,
    refetchInterval: pandaBreathOn ? 5000 : false,
  });

  const haConnectionDraft = (): AppSettingsUpdate => {
    if (!localSettings) return {};
    const token = localSettings.ha_token_from_env ? {} : credentialDraft('ha_token', localSettings.ha_token,
      secretActions.ha_token, localSettings.ha_token_configured);
    const url = localSettings.ha_url_from_env ? {} : localSettings.ha_url_opaque
      ? credentialDraft('ha_url', localSettings.ha_url, secretActions.ha_url, true) : { ha_url: localSettings.ha_url };
    return { ...url, ...token, secret_actions: { ...('secret_actions' in url ? url.secret_actions : {}),
      ...('secret_actions' in token ? token.secret_actions : {}) } };
  };
  const haConnectionChanged = !!localSettings && !!settings && ((localSettings.ha_url ?? '') !== (settings.ha_url ?? '') ||
    (localSettings.ha_token ?? '') !== '' || !!secretActions.ha_url || !!secretActions.ha_token);
  const saveHAConnection = useMutation({
    mutationFn: (draft: AppSettingsUpdate) => api.updateSettings(draft),
    onSuccess: (data, submitted) => {
      serverBaselineRef.current = data;
      setLocalSettings(previous => {
        if (!previous) return previous;
        const next = { ...previous };
        if (('ha_url' in submitted || submitted.secret_actions?.ha_url) && (previous.ha_url ?? '') === (submitted.ha_url ?? '')) {
          next.ha_url = data.ha_url;
          next.ha_url_configured = data.ha_url_configured;
          next.ha_url_opaque = data.ha_url_opaque;
        }
        if (('ha_token' in submitted || submitted.secret_actions?.ha_token) && (previous.ha_token ?? '') === (submitted.ha_token ?? '')) {
          next.ha_token = '';
          next.ha_token_configured = data.ha_token_configured;
        }
        return next;
      });
      setSecretActions(previous => Object.fromEntries(Object.entries(previous).filter(([field, action]) => submitted.secret_actions?.[field] !== action)));
      queryClient.setQueryData(['settings'], data);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const mqttConnectionFields = ['mqtt_enabled', 'mqtt_broker', 'mqtt_port', 'mqtt_use_tls', 'mqtt_tls_verify', 'mqtt_username', 'mqtt_topic_prefix',
    'mqtt_ha_discovery_enabled', 'mqtt_ha_discovery_prefix', 'panda_breath_enabled'] as const;
  // Discovery prefixes the backend refuses (upstream #3724), to say why next to the field and keep the save back.
  const trimMqttPrefix = (value: string | undefined, fallback: string) =>
    (value ?? '').trim().replace(/^\/+|\/+$/g, '') || fallback;
  const mqttDiscoveryPrefix = trimMqttPrefix(localSettings?.mqtt_ha_discovery_prefix, 'homeassistant');
  const mqttPrefixConflict = trimMqttPrefix(localSettings?.mqtt_topic_prefix, 'bamdude') === mqttDiscoveryPrefix;
  const mqttPrefixWildcard = /[+#]/.test(mqttDiscoveryPrefix);
  // What the backend would refuse to save: a wildcard always, equal prefixes only with discovery on.
  const mqttDiscoveryInvalid = mqttPrefixWildcard ||
    (localSettings?.mqtt_enabled === true && localSettings?.mqtt_ha_discovery_enabled === true && mqttPrefixConflict);
  const mqttConnectionChanged = !!localSettings && !!settings && (mqttConnectionFields.some(field => localSettings[field] !== settings[field]) ||
    !!localSettings.mqtt_password || !!secretActions.mqtt_password);
  const mqttNeedsReplacement = !!localSettings?.mqtt_password_configured && (secretActions.mqtt_password ?? 'keep') === 'keep' &&
    ['mqtt_broker', 'mqtt_port', 'mqtt_use_tls', 'mqtt_tls_verify', 'mqtt_username'].some(field => localSettings?.[field as keyof AppSettings] !== settings?.[field as keyof AppSettings]);
  const prometheusConnectionChanged = !!localSettings && !!settings && (localSettings.prometheus_enabled !== settings.prometheus_enabled ||
    !!localSettings.prometheus_token || !!secretActions.prometheus_token);
  const invalidReplacement = (field: 'mqtt_password' | 'prometheus_token') => secretActions[field] === 'replace' && !localSettings?.[field]?.trim();
  const prometheusHasToken = secretActions.prometheus_token === 'replace' ? !!localSettings?.prometheus_token?.trim() :
    secretActions.prometheus_token !== 'clear' && !!localSettings?.prometheus_token_configured;
  const manualConnectionDraft = (kind: 'mqtt' | 'prometheus'): AppSettingsUpdate => {
    if (!localSettings) return {};
    if (kind === 'prometheus') return { prometheus_enabled: localSettings.prometheus_enabled,
      ...credentialDraft('prometheus_token', localSettings.prometheus_token, secretActions.prometheus_token, localSettings.prometheus_token_configured) };
    return { mqtt_enabled: localSettings.mqtt_enabled, mqtt_broker: localSettings.mqtt_broker, mqtt_port: localSettings.mqtt_port,
      mqtt_use_tls: localSettings.mqtt_use_tls, mqtt_tls_verify: localSettings.mqtt_tls_verify ?? false, mqtt_username: localSettings.mqtt_username, mqtt_topic_prefix: localSettings.mqtt_topic_prefix,
      mqtt_ha_discovery_enabled: localSettings.mqtt_ha_discovery_enabled ?? false,
      mqtt_ha_discovery_prefix: localSettings.mqtt_ha_discovery_prefix ?? 'homeassistant',
      panda_breath_enabled: localSettings.panda_breath_enabled ?? false,
      ...credentialDraft('mqtt_password', localSettings.mqtt_password, secretActions.mqtt_password, localSettings.mqtt_password_configured) };
  };
  const saveManualConnection = useMutation({
    mutationFn: ({ draft }: { kind: 'mqtt' | 'prometheus'; draft: AppSettingsUpdate }) => api.updateSettings(draft),
    onSuccess: (data, { kind, draft }) => {
      serverBaselineRef.current = data;
      const secret = kind === 'mqtt' ? 'mqtt_password' : 'prometheus_token';
      setLocalSettings(previous => {
        if (!previous) return previous;
        const next = { ...previous };
        for (const field of kind === 'mqtt' ? mqttConnectionFields : ['prometheus_enabled'] as const) {
          if (previous[field] === draft[field]) Object.assign(next, { [field]: data[field] });
        }
        if ((previous[secret] ?? '') === (draft[secret] ?? '')) {
          next[secret] = '';
          next[`${secret}_configured`] = data[`${secret}_configured`];
        }
        return next;
      });
      setSecretActions(previous => previous[secret] === draft.secret_actions?.[secret] &&
        (localSettings?.[secret] ?? '') === (draft[secret] ?? '') ? Object.fromEntries(Object.entries(previous).filter(([field]) => field !== secret)) : previous);
      queryClient.setQueryData(['settings'], data);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  return (
    <>
      <div id="page-network" className="space-y-4">
        {/* The installation's Manyfold connection (a model source) */}
          <div id="card-manyfold"><ManyfoldConnectionCard /></div>
          {/* External URL */}
          <Card id="card-external-url">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Globe className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                {t('settings.externalUrl')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.externalUrlDescription')}
              </p>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.bamdudeUrl')}
                </label>
                <input disabled={!isAdmin || !hasPermission('settings:update')}
                  type="text"
                  value={localSettings.external_url ?? ''}
                  onChange={(e) => updateSetting('external_url', e.target.value)}
                  placeholder="http://192.168.1.100:8000"
                  className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                />
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.externalUrlHint')}
                </p>
              </div>
            </CardContent>
          </Card>

          <Card id="card-ftp-retry">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <RefreshCw className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                {t('settings.ftpRetry')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.ftpRetryDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.enableRetry')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.autoRetryDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.ftp_retry_enabled ?? true}
                    onChange={(e) => updateSetting('ftp_retry_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {localSettings.ftp_retry_enabled && (
                <div className="space-y-4 pt-2 border-t border-bambu-dark-tertiary">
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.retryAttempts')}
                    </label>
                    <Select
                      className="w-44"
                      value={localSettings.ftp_retry_count ?? 3}
                      onChange={(e) => updateSetting('ftp_retry_count', parseInt(e.target.value))}
                    >
                      {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(n => (
                        <option key={n} value={n}>{t('settings.time', { count: n })}</option>
                      ))}
                    </Select>
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.retryDelay')}
                    </label>
                    <Select
                      className="w-44"
                      value={localSettings.ftp_retry_delay ?? 2}
                      onChange={(e) => updateSetting('ftp_retry_delay', parseInt(e.target.value))}
                    >
                      {[1, 2, 3, 5, 10, 15, 20, 30].map(n => (
                        <option key={n} value={n}>{t('settings.second', { count: n })}</option>
                      ))}
                    </Select>
                  </div>
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.connectionTimeout')}
                    </label>
                    <Select
                      className="w-44"
                      value={localSettings.ftp_timeout ?? 30}
                      onChange={(e) => updateSetting('ftp_timeout', parseInt(e.target.value))}
                    >
                      {[10, 15, 20, 30, 45, 60, 90, 120, 180, 300].map(n => (
                        <option key={n} value={n}>{t('settings.nSeconds', { count: n })}</option>
                      ))}
                    </Select>
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('settings.increaseForWeakWifi')}
                    </p>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          {/* Home Assistant Integration */}
          <Card id="card-home-assistant">
            <CardHeader>
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                  <Home className="w-5 h-5 text-bambu-green" />
                  {t('settings.homeAssistant')}
                </h2>
                {localSettings.ha_enabled && haTestResult && (
                  <div className="flex items-center gap-2">
                    <span className={`w-2.5 h-2.5 rounded-full ${haTestResult.success ? 'bg-green-400' : 'bg-red-400'}`} />
                    <span className={`text-sm ${haTestResult.success ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}`}>
                      {haTestResult.success ? t('settings.connected') : t('settings.disconnected')}
                    </span>
                  </div>
                )}
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.homeAssistantFullDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div className="flex-1">
                  <p className="text-white">{t('settings.enableHomeAssistant')}</p>
                  <p className="text-xs text-bambu-gray">{t('settings.homeAssistantDescription')}</p>
                  {localSettings.ha_env_managed && (
                    <div className="flex items-center gap-1 mt-1">
                      <Lock className="w-3 h-3 text-bambu-green" />
                      <span className="text-xs text-bambu-green">
                        {t('settings.autoEnabledViaEnv')}
                      </span>
                    </div>
                  )}
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.ha_enabled ?? false}
                    onChange={(e) => updateSetting('ha_enabled', e.target.checked)}
                    disabled={!isAdmin || !hasPermission('settings:update') || (localSettings.ha_env_managed)}
                    className="sr-only peer"
                  />
                  <div className={`w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green ${
                    localSettings.ha_env_managed ? 'opacity-60 cursor-not-allowed' : ''
                  }`}></div>
                </label>
              </div>

              {(localSettings.ha_enabled || localSettings.ha_token_configured || localSettings.ha_url_configured || isAdmin) && (
                <>
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.homeAssistantUrl')}
                      {localSettings.ha_url_from_env && (
                        <span className="ml-2 text-xs text-bambu-green">
                          {t('settings.environmentManagedLabel')}
                        </span>
                      )}
                    </label>
                    <div className="relative">
                      {localSettings.ha_url_opaque ? <SecretInput value={localSettings.ha_url ?? ''} action={secretActions.ha_url}
                        configured onActionChange={action => setSecretActions(previous => ({ ...previous, ha_url: action }))}
                        onChange={value => updateSetting('ha_url', value)}
                        disabled={!isAdmin || !hasPermission('settings:update') || localSettings.ha_url_from_env} /> : <input
                        {...NO_AUTOFILL}
                        type="text"
                        value={localSettings.ha_url ?? ''}
                        onChange={(e) => updateSetting('ha_url', e.target.value)}
                        placeholder="http://192.168.1.100:8123"
                        disabled={!isAdmin || !hasPermission('settings:update') || (localSettings.ha_url_from_env)}
                        className={`w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none ${
                          localSettings.ha_url_from_env ? 'opacity-60 cursor-not-allowed' : ''
                        }`}
                      />}
                      {localSettings.ha_url_from_env && (
                        <Lock className="absolute right-3 top-2.5 w-4 h-4 text-bambu-gray" />
                      )}
                    </div>
                    {localSettings.ha_url_from_env && (
                      <p className="text-xs text-bambu-gray mt-1">
                        {t('settings.urlFromEnvReadOnly')}
                      </p>
                    )}
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.longLivedAccessToken')}
                      {localSettings.ha_token_from_env && (
                        <span className="ml-2 text-xs text-bambu-green">
                          {t('settings.environmentManagedLabel')}
                        </span>
                      )}
                    </label>
                    <div className="relative">
                      <SecretInput value={localSettings.ha_token ?? ''} action={secretActions.ha_token}
                        configured={localSettings.ha_token_configured}
                        onChange={value => updateSetting('ha_token', value)}
                        onActionChange={action => setSecretActions(previous => ({ ...previous, ha_token: action }))}
                        disabled={!isAdmin || !hasPermission('settings:update') || (localSettings.ha_token_from_env)}
                      />
                      {localSettings.ha_token_from_env && (
                        <Lock className="absolute right-3 top-2.5 w-4 h-4 text-bambu-gray" />
                      )}
                    </div>
                    {localSettings.ha_token_from_env ? (
                      <p className="text-xs text-bambu-gray mt-1">
                        {t('settings.tokenFromEnvReadOnly')}
                      </p>
                    ) : (
                      <p className="text-xs text-bambu-gray mt-1">
                        {t('settings.haTokenHint')}
                      </p>
                    )}
                  </div>

                  {(localSettings.ha_url || localSettings.ha_url_configured) && (localSettings.ha_token || localSettings.ha_token_configured) && (
                    <div className="pt-2 border-t border-bambu-dark-tertiary">
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={haTestLoading}
                        onClick={async () => {
                          setHaTestLoading(true);
                          setHaTestResult(null);
                          try {
                            const draft = haConnectionDraft();
                            const result = await api.testHAConnection(draft.ha_url, draft.ha_token, draft.secret_actions);
                            setHaTestResult(result);
                          } catch (e) {
                            setHaTestResult({ success: false, message: null, error: e instanceof Error ? e.message : t('common.unknownError') });
                          } finally {
                            setHaTestLoading(false);
                          }
                        }}
                      >
                        {haTestLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Wifi className="w-4 h-4" />}
                        {t('settings.testConnection')}
                      </Button>
                    </div>
                  )}
                  <div className="space-y-2 pt-2 border-t border-bambu-dark-tertiary">
                    <Button onClick={() => saveHAConnection.mutate(haConnectionDraft())}
                      disabled={!isAdmin || !hasPermission('settings:update') || !haConnectionChanged || saveHAConnection.isPending}>
                      {t('settings.credentials.saveConnection')}
                    </Button>
                    <p className="text-xs text-bambu-gray">{t('settings.credentials.draftHint')}</p>
                  </div>
                </>
              )}
            </CardContent>
          </Card>

          {/* MQTT Publishing */}
          <Card id="card-mqtt">
            <CardHeader>
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                  <Wifi className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                  {t('settings.mqttPublishing')}
                </h2>
                {mqttStatus?.enabled && (
                  <div className="flex items-center gap-2">
                    <span className={`w-2.5 h-2.5 rounded-full ${mqttStatus.connected ? 'bg-green-400' : 'bg-red-400'}`} />
                    <span className={`text-sm ${mqttStatus.connected ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}`}>
                      {mqttStatus.connected ? t('settings.connected') : t('settings.disconnected')}
                    </span>
                  </div>
                )}
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.mqttDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.enableMqtt')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.mqttEnableDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input disabled={!isAdmin || !hasPermission('settings:update')}
                    type="checkbox"
                    checked={localSettings.mqtt_enabled ?? false}
                    onChange={(e) => updateSetting('mqtt_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {(localSettings.mqtt_enabled || localSettings.mqtt_password_configured) && (
                <div className="space-y-4 pt-2 border-t border-bambu-dark-tertiary">
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.brokerHostname')}
                    </label>
                    <input disabled={!isAdmin || !hasPermission('settings:update')}
                      type="text"
                      value={localSettings.mqtt_broker ?? ''}
                      onChange={(e) => updateSetting('mqtt_broker', e.target.value)}
                      placeholder={t('settings.brokerHostnamePlaceholder')}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                  </div>

                  <div className="flex items-end gap-4">
                    <div className="flex-1">
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.port')}
                      </label>
                      <NumberInput disabled={!isAdmin || !hasPermission('settings:update')}
                        min={1}
                        max={65535}
                        value={localSettings.mqtt_port ?? 1883}
                        onChange={(v) => updateSetting('mqtt_port', v)}
                        integer
                        fallback={1883}
                        className="accent-bambu-green w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                    </div>
                    <div className="flex items-center gap-3 pb-2">
                      <label className="relative inline-flex items-center cursor-pointer">
                        <input disabled={!isAdmin || !hasPermission('settings:update')}
                          type="checkbox"
                          checked={localSettings.mqtt_use_tls ?? false}
                          onChange={(e) => {
                            const useTls = e.target.checked;
                            updateSetting('mqtt_use_tls', useTls);
                            // Auto-populate port based on TLS selection
                            const currentPort = localSettings.mqtt_port ?? 1883;
                            if (useTls && currentPort === 1883) {
                              updateSetting('mqtt_port', 8883);
                            } else if (!useTls && currentPort === 8883) {
                              updateSetting('mqtt_port', 1883);
                            }
                          }}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                      <span className="text-white text-sm">{t('settings.useTls')}</span>
                    </div>
                  </div>
                  {(localSettings.mqtt_use_tls ?? false) && (
                    <div>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input disabled={!isAdmin || !hasPermission('settings:update')}
                          type="checkbox"
                          checked={localSettings.mqtt_tls_verify ?? false}
                          onChange={(e) => updateSetting('mqtt_tls_verify', e.target.checked)}
                          className="accent-bambu-green w-4 h-4"
                        />
                        <span className="text-white text-sm">{t('settings.mqttTlsVerify')}</span>
                      </label>
                      <p className="text-xs text-bambu-gray mt-1">{t('settings.mqttTlsVerifyHint')}</p>
                    </div>
                  )}

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.usernameOptional')}
                    </label>
                    <input {...NO_AUTOFILL} disabled={!isAdmin || !hasPermission('settings:update')}
                      type="text"
                      value={localSettings.mqtt_username ?? ''}
                      onChange={(e) => updateSetting('mqtt_username', e.target.value)}
                      placeholder={t('settings.leaveEmptyForAnonymous')}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.passwordOptional')}
                    </label>
                    <SecretInput disabled={!isAdmin || !hasPermission('settings:update') || saveManualConnection.isPending}
                      value={localSettings.mqtt_password ?? ''} action={secretActions.mqtt_password}
                      configured={localSettings.mqtt_password_configured}
                      onChange={value => updateSetting('mqtt_password', value)}
                      onActionChange={action => setSecretActions(previous => ({ ...previous, mqtt_password: action }))} />
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.topicPrefix')}
                    </label>
                    <input disabled={!isAdmin || !hasPermission('settings:update')}
                      type="text"
                      value={localSettings.mqtt_topic_prefix ?? 'bamdude'}
                      onChange={(e) => updateSetting('mqtt_topic_prefix', e.target.value)}
                      placeholder="bamdude"
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('settings.topicPrefixHint', { prefix: localSettings.mqtt_topic_prefix || 'bamdude' })}
                    </p>
                  </div>

                  {/* Home Assistant MQTT discovery (upstream #3724) */}
                  <div className="pt-3 mt-3 border-t border-bambu-dark-tertiary space-y-2">
                    <div className="flex items-center justify-between gap-3">
                      <div>
                        <p className="text-white text-sm">{t('settings.haDiscovery.title')}</p>
                        <p className="text-xs text-bambu-gray">{t('settings.haDiscovery.hint')}</p>
                      </div>
                      <label className="relative inline-flex items-center cursor-pointer shrink-0">
                        <input disabled={!isAdmin || !hasPermission('settings:update')}
                          type="checkbox"
                          aria-label={t('settings.haDiscovery.title')}
                          checked={localSettings.mqtt_ha_discovery_enabled ?? false}
                          onChange={(e) => updateSetting('mqtt_ha_discovery_enabled', e.target.checked)}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                    </div>
                    {localSettings.mqtt_ha_discovery_enabled && (
                      <div>
                        <label htmlFor="mqtt-ha-discovery-prefix" className="block text-sm text-bambu-gray mb-1">
                          {t('settings.haDiscovery.prefix')}
                        </label>
                        <input disabled={!isAdmin || !hasPermission('settings:update')}
                          id="mqtt-ha-discovery-prefix"
                          type="text"
                          value={localSettings.mqtt_ha_discovery_prefix ?? 'homeassistant'}
                          onChange={(e) => updateSetting('mqtt_ha_discovery_prefix', e.target.value)}
                          placeholder="homeassistant"
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        {mqttDiscoveryInvalid ? (
                          <p role="alert" className="text-xs text-red-400 mt-1">
                            {t(mqttPrefixWildcard ? 'settings.haDiscovery.prefixWildcard' : 'settings.haDiscovery.prefixConflict')}
                          </p>
                        ) : (
                          <p className="text-xs text-bambu-gray mt-1">{t('settings.haDiscovery.prefixHint')}</p>
                        )}
                      </div>
                    )}
                  </div>

                  {/* BIQU Panda Breath heaters on this broker (upstream #1466) */}
                  <div className="pt-3 mt-3 border-t border-bambu-dark-tertiary space-y-2">
                    <div className="flex items-center justify-between gap-3">
                      <div>
                        <p className="text-white text-sm">{t('settings.pandaBreath.title')}</p>
                        <p className="text-xs text-bambu-gray">{t('settings.pandaBreath.hint')}</p>
                      </div>
                      <label className="relative inline-flex items-center cursor-pointer shrink-0">
                        <input disabled={!isAdmin || !hasPermission('settings:update')}
                          type="checkbox"
                          aria-label={t('settings.pandaBreath.title')}
                          checked={localSettings.panda_breath_enabled ?? false}
                          onChange={(e) => updateSetting('panda_breath_enabled', e.target.checked)}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                    </div>
                    {pandaBreathOn && pandaBreathStatus && (
                      pandaBreathStatus.devices.length === 0 ? (
                        <p className="text-xs text-bambu-gray">{t('settings.pandaBreath.noDevices')}</p>
                      ) : (
                        <ul className="space-y-1" data-testid="panda-breath-devices">
                          {pandaBreathStatus.devices.map((device) => (
                            <li key={device.device_id} className="flex items-center gap-2 text-xs">
                              <span className={`w-2 h-2 rounded-full shrink-0 ${device.online === false ? 'bg-red-400' : 'bg-green-400'}`} />
                              <span className="text-white font-mono">{device.device_id}</span>
                              <span className="text-bambu-gray truncate">
                                {device.printer_name
                                  ? t('settings.pandaBreath.boundTo', { printer: device.printer_name })
                                  : device.bound
                                    ? t('settings.pandaBreath.unknownPrinter')
                                    : t('settings.pandaBreath.notBound')}
                              </span>
                            </li>
                          ))}
                        </ul>
                      )
                    )}
                  </div>

                  {/* Connection Info */}
                  {mqttStatus && (
                    <div className="pt-3 mt-3 border-t border-bambu-dark-tertiary">
                      <div className="flex items-center gap-2 text-sm">
                        <span className={`w-2 h-2 rounded-full ${mqttStatus.connected ? 'bg-green-400' : 'bg-red-400'}`} />
                        <span className="text-bambu-gray">
                          {mqttStatus.connected ? (
                            <>{t('settings.mqttConnectedTo')} <span className="text-white">{mqttStatus.broker}:{mqttStatus.port}</span></>
                          ) : (
                            t('settings.spoolmanDisconnected')
                          )}
                        </span>
                      </div>
                    </div>
                  )}
                </div>
              )}
              {mqttNeedsReplacement && <p className="text-sm text-amber-400">{t('settings.credentials.destinationChanged')}</p>}
              <Button onClick={() => saveManualConnection.mutate({ kind: 'mqtt', draft: manualConnectionDraft('mqtt') })}
                disabled={!isAdmin || !hasPermission('settings:update') || !mqttConnectionChanged || mqttNeedsReplacement || invalidReplacement('mqtt_password') || mqttDiscoveryInvalid || saveManualConnection.isPending}>
                {t('settings.credentials.saveConnection')}
              </Button>
            </CardContent>
          </Card>
          <Card id="card-prometheus">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <TrendingUp className="w-5 h-5 text-orange-600 dark:text-orange-400" />
                {t('settings.prometheusMetrics')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.prometheusEndpointDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.enableMetricsEndpoint')}</p>
                  <p className="text-xs text-bambu-gray">{t('settings.prometheusDescription')}</p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input disabled={!isAdmin || !hasPermission('settings:update')}
                    type="checkbox"
                    checked={localSettings.prometheus_enabled ?? false}
                    onChange={(e) => updateSetting('prometheus_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {(localSettings.prometheus_enabled || localSettings.prometheus_token_configured) && (
                <div className="space-y-4 pt-2 border-t border-bambu-dark-tertiary">
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.credentials.metricsToken')}
                    </label>
                    <SecretInput disabled={!isAdmin || !hasPermission('settings:update') || saveManualConnection.isPending}
                      value={localSettings.prometheus_token ?? ''} action={secretActions.prometheus_token}
                      configured={localSettings.prometheus_token_configured}
                      onChange={value => updateSetting('prometheus_token', value)}
                      onActionChange={action => setSecretActions(previous => ({ ...previous, prometheus_token: action }))} />
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('settings.credentials.metricsTokenRequired')}
                    </p>
                  </div>

                  <div className="pt-2 border-t border-bambu-dark-tertiary">
                    <p className="text-sm text-white mb-2">{t('settings.availableMetrics')}</p>
                    <div className="text-xs text-bambu-gray space-y-1">
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_printer_connected</code> - {t('settings.metricsConnectionStatus')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_printer_state</code> - {t('settings.metricsPrinterState')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_print_progress</code> - {t('settings.metricsPrintProgress')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_bed_temp_celsius</code> - {t('settings.metricsBedTemp')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_nozzle_temp_celsius</code> - {t('settings.metricsNozzleTemp')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_prints_total</code> - {t('settings.metricsPrintsTotal')}</p>
                      <p className="text-bambu-gray/70 italic">{t('settings.metricsMore')}</p>
                    </div>
                  </div>
                </div>
              )}
              {localSettings.prometheus_enabled && !prometheusHasToken && <p className="text-sm text-amber-400">{t('settings.credentials.metricsTokenRequired')}</p>}
              <Button onClick={() => saveManualConnection.mutate({ kind: 'prometheus', draft: manualConnectionDraft('prometheus') })}
                disabled={!isAdmin || !hasPermission('settings:update') || !prometheusConnectionChanged || invalidReplacement('prometheus_token') || (!!localSettings.prometheus_enabled && !prometheusHasToken) || saveManualConnection.isPending}>
                {t('settings.credentials.saveConnection')}
              </Button>
            </CardContent>
          </Card>

          {/* The person's own DrukArmy account; renders nothing without `drukarmy:auth`. */}
          <DrukarmySettings dateFormat={settings?.date_format} />

          {/* Cloud Link — pairing this farm with a BamDude portal. Panel owns
              its own status/audit queries and renders nothing without
              `cloud_link:manage`. */}
          <CloudLinkSettings />
      </div>
      {haTestResult && (
        <Modal
          onClose={() => setHaTestResult(null)}
          hideClose
          ariaLabel={haTestResult.success ? t('settings.connectionSuccessful') : t('settings.connectionFailed')}
          size="md"
        >
          <div className="p-4">
            <div className="flex items-center gap-3 mb-4">
              {haTestResult.success ? (
                <CheckCircle className="w-8 h-8 text-green-600 dark:text-green-400" />
              ) : (
                <XCircle className="w-8 h-8 text-red-600 dark:text-red-400" />
              )}
              <h3 className="text-lg font-medium text-white">
                {haTestResult.success ? t('settings.connectionSuccessful') : t('settings.connectionFailed')}
              </h3>
            </div>
            <p className="text-bambu-gray mb-4">
              {haTestResult.success
                ? haTestResult.message || t('settings.haConnectionSuccess')
                : haTestResult.reason
                  ? t(`settings.haTestReasons.${haTestResult.reason}`, { defaultValue: haTestResult.error || t('settings.haConnectionFailed') })
                  : haTestResult.error || t('settings.haConnectionFailed')}
            </p>
            <div className="flex justify-end">
              <Button
                variant="primary"
                onClick={() => setHaTestResult(null)}
              >
                {t('settings.ok')}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
