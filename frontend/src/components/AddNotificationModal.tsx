import { useMemo, useState } from 'react';
import { useMutation, useQueryClient, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Save, Loader2, Send, CheckCircle, XCircle, MessageCircle, ExternalLink, Plus, Trash2 } from 'lucide-react';
import { Link } from 'react-router';
import { api } from '../api/client';
import type { NotificationProvider, NotificationProviderCreate, NotificationProviderUpdate, ProviderType } from '../api/client';
import { Button } from './Button';
import { Modal } from './Modal';
import { Toggle } from './Toggle';
import { ProviderEventToggles } from './ProviderEventToggles';
import { photoEventRows, useEventLabel, useProviderEvents } from './providerEvents';
import { Select } from './Select';
import { notificationSecretFields } from './notificationCredentials';
import { isNotifyPushOnlyTarget, isNotifyPhotoUnsupported } from '../utils/notify';
import { NO_AUTOFILL, NO_AUTOFILL_SECRET } from '../utils/noAutofill';

interface ConfigField {
  key: string;
  label: string;
  type: string;
  required: boolean;
  placeholder?: string;
  help?: string;
  // Values offered in a <datalist> under a text input; the user can still type any other value.
  suggestions?: readonly string[];
  options?: { value: string; label: string }[];
  showIf?: (config: Record<string, string>) => boolean;
  advanced?: boolean;
  pattern?: string;
}

const NOTIFY_METRICS = ['progress', 'eta', 'layers', 'nozzle', 'bed', 'chamber'] as const;
type NotifyMetric = (typeof NOTIFY_METRICS)[number];

interface AddNotificationModalProps {
  provider?: NotificationProvider | null;
  onClose: () => void;
}

// Built-in Pushover sound names, from https://pushover.net/api#sounds (upstream #1637). Offered as
// suggestions only: a custom sound uploaded to the user's Pushover account is used by its name, so
// the field accepts any text.
const PUSHOVER_SOUNDS = [
  'pushover', 'bike', 'bugle', 'cashregister', 'classical', 'cosmic', 'falling', 'gamelan',
  'incoming', 'intermission', 'magic', 'mechanical', 'pianobar', 'siren', 'spacealarm',
  'tugboat', 'alien', 'climb', 'persistent', 'echo', 'updown', 'vibrate', 'none',
] as const;

const PROVIDER_VALUES: ProviderType[] = ['email', 'telegram', 'discord', 'ntfy', 'pushover', 'bark', 'gotify', 'callmebot', 'webhook', 'homeassistant', 'signal', 'notify'];

export function AddNotificationModal({ provider, onClose }: AddNotificationModalProps) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const isEditing = !!provider;
  const secretFields = notificationSecretFields(provider?.provider_type || 'email', provider);
  const [secretActions, setSecretActions] = useState<Record<string, 'keep' | 'clear' | 'replace'>>({});

  const [name, setName] = useState(provider?.name || '');
  const [providerType, setProviderType] = useState<ProviderType>(provider?.provider_type || 'email');
  // Printer scope (m157 3b): null = all printers, [ids] = only those.
  const [printerIds, setPrinterIds] = useState<number[] | null>(provider?.printer_ids ?? null);
  const [quietHoursEnabled, setQuietHoursEnabled] = useState(provider?.quiet_hours_enabled || false);
  const [quietHoursStart, setQuietHoursStart] = useState(provider?.quiet_hours_start || '22:00');
  const [quietHoursEnd, setQuietHoursEnd] = useState(provider?.quiet_hours_end || '07:00');

  // Camera frames: on unless the channel opted out
  const [attachPhoto, setAttachPhoto] = useState(
    provider?.provider_type === 'notify' && isNotifyPhotoUnsupported(String(provider.config?.device_id || ''))
      ? false
      : provider?.attach_photo ?? true
  );

  // Notify! (upstream Bambuddy #3265): Live Activities, Lock Screen widgets and the tile's metrics.
  const [notifyLiveActivities, setNotifyLiveActivities] = useState(
    provider?.config?.live_activities === true && !isNotifyPushOnlyTarget(String(provider?.config?.device_id || ''))
  );
  const [notifyLockScreenWidgets, setNotifyLockScreenWidgets] = useState(
    provider?.config?.lock_screen_widgets === true && !isNotifyPushOnlyTarget(String(provider?.config?.device_id || ''))
  );
  const [notifyMetrics, setNotifyMetrics] = useState<NotifyMetric[]>(() => {
    const metrics = provider?.config?.live_activity_metrics;
    return Array.isArray(metrics) ? NOTIFY_METRICS.filter((metric) => metrics.includes(metric)) : [];
  });

  // Daily digest
  // Events sent without the camera frame although photos are on (upstream #2877).
  const [photoSkipEvents, setPhotoSkipEvents] = useState<string[]>(provider?.photo_skip_events ?? []);
  const [dailyDigestEnabled, setDailyDigestEnabled] = useState(provider?.daily_digest_enabled || false);
  const [dailyDigestTime, setDailyDigestTime] = useState(provider?.daily_digest_time || '08:00');

  // Event subscriptions, keyed by the provider flag.
  //
  // ⚠️ NOT a fixed list. It used to be eighteen `useState` written out by hand,
  // and the backend grew to thirty-four flags without them: AMS alarms, the
  // whole queue group, the sensor aggregates and two print events were simply
  // missing from this form. Six of them default to ON, so a new provider began
  // sending events its creator was never shown. The list now comes from
  // `GET /notifications/events` (`useProviderEvents`), and an unset flag falls
  // back to that row's `default` — see `applyEventDefaults` below.
  const [events, setEvents] = useState<Record<string, boolean>>(() => {
    if (!provider) return {};
    const seeded: Record<string, boolean> = {};
    for (const [key, value] of Object.entries(provider as unknown as Record<string, unknown>)) {
      if (key.startsWith('on_') && typeof value === 'boolean') seeded[key] = value;
    }
    return seeded;
  });
  const { data: providerEvents, isSuccess: eventsReady } = useProviderEvents();
  const eventLabel = useEventLabel();
  // A NEW provider shows the defaults it would be saved with, rather than
  // showing everything off and letting the backend quietly fill six of them in.
  // An EXISTING one falls back to off instead: a flag its row does not carry is
  // one nobody subscribed to, and opening the form must never switch it on.
  const eventsWithDefaults = useMemo(() => {
    const merged: Record<string, boolean> = {};
    for (const event of providerEvents ?? []) {
      merged[event.flag] = events[event.flag] ?? (provider ? false : event.default);
    }
    return merged;
  }, [providerEvents, events, provider]);
  // Only the photo events this channel sends are offered; a hidden one keeps its choice for when
  // its event is switched back on.
  const photoEvents = photoEventRows(providerEvents, (flag) => eventsWithDefaults[flag], providerType === 'telegram');

  // Provider-specific config (scalar fields only — event_priorities is split out
  // into its own state because it's an object, not a string).
  const [config, setConfig] = useState<Record<string, string>>(
    provider?.config
      ? Object.fromEntries(
          Object.entries(provider.config)
            .filter(([k]) => k !== 'event_priorities' && k !== 'live_activities' && k !== 'live_activity_metrics' && k !== 'lock_screen_widgets' && !secretFields.includes(k))
            .map(([k, v]) => [k, String(v)]),
        )
      : {},
  );

  // Per-event priority for ntfy (#990) and Gotify (upstream #2743). Map of
  // event key → 1-5. Persisted into config.event_priorities on save for those two only.
  const initialEventPriorities = (() => {
    const raw = provider?.config?.event_priorities;
    if (!raw || typeof raw !== 'object') return {} as Record<string, number>;
    const out: Record<string, number> = {};
    for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
      const n = Number(v);
      if (Number.isInteger(n) && n >= 1 && n <= 5) out[k] = n;
    }
    return out;
  })();
  const [eventPriorities, setEventPriorities] = useState<Record<string, number>>(initialEventPriorities);

  // Signal recipients (recipient_type/numbers/group_id) don't fit the generic
  // scalar-field config model: signal-cli-rest-api can't mix individual
  // numbers and a group in one request, so this is a type switch rather than
  // one generic recipients list.
  const initialSignalNumbers = (() => {
    const raw = provider?.config?.numbers;
    if (typeof raw !== 'string' || !raw.trim()) return [''];
    const parts = raw.split(',').map((n) => n.trim()).filter(Boolean);
    return parts.length > 0 ? parts : [''];
  })();
  const [signalRecipientType, setSignalRecipientType] = useState<'numbers' | 'group'>(
    provider?.config?.recipient_type === 'group' ? 'group' : 'numbers',
  );
  const [signalNumbers, setSignalNumbers] = useState<string[]>(initialSignalNumbers);
  const [signalGroupId, setSignalGroupId] = useState(String(provider?.config?.group_id || ''));

  const notifyPushOnlyTarget = providerType === 'notify' && isNotifyPushOnlyTarget(config.device_id || '');
  const notifyPhotosUnsupported = providerType === 'notify' && isNotifyPhotoUnsupported(config.device_id || '');
  // An HA action sends only the Data object, so there is nowhere for a photo (upstream #2778)
  const haActionMode = providerType === 'homeassistant' && config.mode === 'action';
  const photosUnsupported = notifyPhotosUnsupported || haActionMode;

  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Merges the config fields that live outside the generic `config` blob
  // (ntfy's and Gotify's event_priorities, Signal's recipient_type/numbers/group_id) back
  // in. Shared by the test button and the actual save so a test always
  // reflects what would be persisted.
  const buildFinalConfig = (): Record<string, unknown> => {
    const safeConfig = { ...config };
    if (['ntfy', 'webhook', 'signal'].includes(providerType)) {
      safeConfig.auth_mode ||= (config.auth_token || config.auth_header || provider?.secrets_configured?.auth_token || provider?.secrets_configured?.auth_header) ? 'authenticated' : 'anonymous';
    }
    for (const key of notificationSecretFields(providerType, provider)) {
      if (!safeConfig[key]?.trim() || secretActions[key] === 'clear') delete safeConfig[key];
    }
    if (providerType === 'notify') {
      // Upstream's configForRequest: typed booleans and the metric list, iOS features off for push-only IDs.
      return {
        ...safeConfig,
        live_activities: notifyLiveActivities && !notifyPushOnlyTarget,
        lock_screen_widgets: notifyLockScreenWidgets && !notifyPushOnlyTarget,
        live_activity_privacy: config.live_activity_privacy === 'true',
        live_activity_stage: config.live_activity_stage === 'true',
        live_activity_metrics: notifyMetrics,
        time_sensitive: config.time_sensitive === 'true',
      };
    }
    if ((providerType === 'ntfy' || providerType === 'gotify') && Object.keys(eventPriorities).length > 0) {
      return { ...safeConfig, event_priorities: eventPriorities };
    }
    if (providerType === 'pushover' && typeof safeConfig.sound === 'string') {
      // A sound name pasted with spaces around it is stored and tested trimmed (upstream #1637).
      return { ...safeConfig, sound: safeConfig.sound.trim() };
    }
    if (providerType === 'signal') {
      return {
        ...safeConfig,
        recipient_type: signalRecipientType,
        ...(signalRecipientType === 'numbers'
          ? { numbers: signalNumbers.map((n) => n.trim()).filter(Boolean).join(',') }
          : { group_id: signalGroupId.trim() }),
      };
    }
    return safeConfig;
  };

  const configured = (key: string) => provider?.provider_type === providerType && !!provider.secrets_configured?.[key];
  const buildSecretActions = (): Record<string, 'keep' | 'clear' | 'replace'> => {
    const actions: Record<string, 'keep' | 'clear' | 'replace'> = {};
    for (const key of notificationSecretFields(providerType, provider)) {
      if (secretActions[key] === 'clear') actions[key] = 'clear';
      else if (config[key]?.trim()) actions[key] = 'replace';
      else if (configured(key)) actions[key] = 'keep';
    }
    return actions;
  };
  const hasFieldValue = (key: string) => !!config[key]?.trim() ||
    (configured(key) && secretActions[key] !== 'clear') ||
    (provider?.enabled === false && notificationSecretFields(providerType, provider).includes(key));

  // Fetch printers for linking
  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  // Test configuration mutation
  const testMutation = useMutation({
    mutationFn: () => api.testNotificationConfig({ provider_type: providerType, config: buildFinalConfig(), secret_actions: buildSecretActions(), ...(provider ? { provider_id: provider.id } : {}) }),
    onSuccess: (result) => {
      setTestResult(result);
      setError(null);
    },
    onError: (err: Error) => {
      setTestResult({ success: false, message: err.message });
    },
  });

  // Create mutation
  const createMutation = useMutation({
    mutationFn: (data: NotificationProviderCreate) => api.createNotificationProvider(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['notification-providers'] });
      onClose();
    },
    onError: (err: Error) => {
      setError(err.message);
    },
  });

  // Update mutation
  const updateMutation = useMutation({
    mutationFn: (data: NotificationProviderUpdate) => api.updateNotificationProvider(provider!.id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['notification-providers'] });
      onClose();
    },
    onError: (err: Error) => {
      setError(err.message);
    },
  });

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (!name.trim()) {
      setError(t('notifications.nameRequired'));
      return;
    }

    // Validate provider-specific config
    const requiredFields = getRequiredFields(providerType);
    for (const field of requiredFields) {
      if (!hasFieldValue(field.key)) {
        setError(t('notifications.fieldRequired', { field: field.label }));
        return;
      }
    }

    // HA custom service-data has to be a JSON object (#1441). Checked here as
    // well as in the sender: a malformed blob saved now would only surface as a
    // failed notification later, at the moment it was needed.
    // An action has no default service to fall back on (upstream #2778)
    if (haActionMode && !config.service?.trim()) {
      setError(t('notifications.haActionNeedsService'));
      return;
    }

    if (providerType === 'homeassistant' && config.data?.trim()) {
      let parsed: unknown;
      try {
        parsed = JSON.parse(config.data);
      } catch {
        setError(t('notifications.haDataInvalid'));
        return;
      }
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        setError(t('notifications.haDataInvalid'));
        return;
      }
    }

    // signal-cli-rest-api can't mix individual numbers and a group in one
    // request, so exactly one recipient shape must be filled in.
    if (providerType === 'signal') {
      if (signalRecipientType === 'numbers') {
        if (!signalNumbers.some((n) => n.trim())) {
          setError(t('notifications.signalRecipientsRequired'));
          return;
        }
      } else if (!signalGroupId.trim()) {
        setError(t('notifications.signalGroupRequired'));
        return;
      }
    }

    const finalConfig = buildFinalConfig();

    const data = {
      name: name.trim(),
      provider_type: providerType,
      config: finalConfig,
      secret_actions: buildSecretActions(),
      printer_ids: printerIds,
      quiet_hours_enabled: quietHoursEnabled,
      quiet_hours_start: quietHoursEnabled ? quietHoursStart : null,
      quiet_hours_end: quietHoursEnabled ? quietHoursEnd : null,
      attach_photo: attachPhoto && !photosUnsupported,
      photo_skip_events: photoSkipEvents,
      // Daily digest; an HA action runs per event and has none (upstream #2778)
      daily_digest_enabled: dailyDigestEnabled && !haActionMode,
      daily_digest_time: dailyDigestEnabled && !haActionMode ? dailyDigestTime : null,
      // Every flag the API knows about, so the backend never has to fill one
      // in silently — that is how six events arrived switched on unseen.
      ...eventsWithDefaults,
    };

    if (isEditing) {
      updateMutation.mutate(data);
    } else {
      createMutation.mutate(data);
    }
  };

  const isPending = createMutation.isPending || updateMutation.isPending;

  // Get config fields for each provider type
  const getConfigFields = (type: ProviderType): ConfigField[] => {
    switch (type) {
      case 'callmebot':
        return [
          { key: 'phone', label: t('notifications.fields.phoneNumber'), placeholder: '+1234567890', type: 'text', required: true },
          { key: 'apikey', label: t('notifications.fields.apiKey'), placeholder: t('notifications.fields.callmebotApiKeyPlaceholder'), type: 'text', required: true },
        ];
      case 'ntfy':
        return [
          { key: 'server', label: t('notifications.fields.serverUrl'), placeholder: 'https://ntfy.sh', type: 'text', required: false },
          { key: 'topic', label: t('notifications.fields.topic'), placeholder: 'my-bamdude', type: 'text', required: true },
          { key: 'auth_token', label: t('notifications.fields.authToken'), placeholder: t('notifications.fields.authTokenPlaceholder'), type: 'password', required: false },
          { key: 'auth_mode', label: t('notifications.authenticationMode'), type: 'select', required: false, options: [{value:'authenticated', label:t('notifications.authenticated')}, {value:'anonymous', label:t('notifications.anonymous')}] },
        ];
      case 'pushover':
        return [
          { key: 'user_key', label: t('notifications.fields.userKey'), placeholder: t('notifications.fields.pushoverUserKeyPlaceholder'), type: 'text', required: true },
          { key: 'app_token', label: t('notifications.fields.appToken'), placeholder: t('notifications.fields.pushoverAppTokenPlaceholder'), type: 'text', required: true },
          { key: 'priority', label: t('notifications.fields.priority'), placeholder: t('notifications.fields.priorityPlaceholder'), type: 'number', required: false },
          // Emergency priority (2) requires retry/expire — Pushover rejects the
          // message otherwise. Only shown when priority is set to 2.
          {
            key: 'retry',
            label: t('notifications.pushoverRetry'),
            placeholder: '60',
            type: 'number',
            required: false,
            showIf: (cfg: Record<string, string>) => cfg.priority === '2',
          },
          {
            key: 'expire',
            label: t('notifications.pushoverExpire'),
            placeholder: '3600',
            type: 'number',
            required: false,
            showIf: (cfg: Record<string, string>) => cfg.priority === '2',
          },
          // Notification sound (upstream #1637). Left empty, the backend sends no sound and the
          // phone plays its own default sound.
          {
            key: 'sound',
            label: t('notifications.pushoverSound'),
            placeholder: t('notifications.pushoverSoundPlaceholder'),
            help: t('notifications.pushoverSoundHelp'),
            type: 'text',
            required: false,
            suggestions: PUSHOVER_SOUNDS,
          },
        ];
      case 'bark':
        return [
          { key: 'device_key', label: t('notifications.barkDeviceKey'), placeholder: t('notifications.fields.barkDeviceKeyPlaceholder'), type: 'text', required: true },
          { key: 'server', label: t('notifications.fields.serverUrl'), placeholder: 'https://api.day.app', type: 'text', required: false },
          { key: 'group', label: t('notifications.barkGroup'), placeholder: 'BamDude', type: 'text', required: false },
          { key: 'sound', label: t('notifications.barkSound'), placeholder: 'minuet', type: 'text', required: false },
          { key: 'level', label: t('notifications.barkLevel'), type: 'select', required: false, options: [
            { value: '', label: t('notifications.barkLevelDefault') },
            { value: 'active', label: t('notifications.barkLevelActive') },
            { value: 'timeSensitive', label: t('notifications.barkLevelTimeSensitive') },
            { value: 'critical', label: t('notifications.barkLevelCritical') },
            { value: 'passive', label: t('notifications.barkLevelPassive') },
          ]},
        ];
      case 'gotify':
        return [
          { key: 'server', label: t('notifications.fields.serverUrl'), placeholder: 'https://gotify.example.com', type: 'text', required: true },
          { key: 'app_token', label: t('notifications.fields.appToken'), placeholder: t('notifications.fields.gotifyAppTokenPlaceholder'), type: 'password', required: true },
        ];
      case 'notify':
        return [
          { key: 'device_id', label: t('notifications.notifyDeviceId'), type: 'text', required: true },
          { key: 'token', label: t('notifications.notifyToken'), type: 'password', required: true },
          { key: 'icon_url', label: t('notifications.notifyIconUrl'), placeholder: 'https://example.com/icon.png', type: 'url', pattern: 'https://.*', required: false },
          { key: 'group_type', label: t('notifications.notifyGroupType'), type: 'text', required: false, help: t('notifications.notifyGroupTypeHelp') },
          {
            key: 'time_sensitive', label: t('notifications.notifyTimeSensitive'), type: 'select', required: false,
            options: [{ value: 'false', label: t('common.no') }, { value: 'true', label: t('common.yes') }],
            help: t('notifications.notifyTimeSensitiveHelp'),
          },
          {
            key: 'live_activity_privacy', label: t('notifications.notifyPrivacy'), type: 'select', required: false, advanced: true,
            options: [{ value: 'false', label: t('common.no') }, { value: 'true', label: t('common.yes') }],
            help: t('notifications.notifyPrivacyHelp'),
          },
          {
            key: 'live_activity_stage', label: t('notifications.notifyShowStage'), type: 'select', required: false, advanced: true,
            options: [{ value: 'false', label: t('common.no') }, { value: 'true', label: t('common.yes') }],
          },
          {
            key: 'live_activity_style', label: t('notifications.notifyStyle'), type: 'select', required: false, advanced: true,
            options: [
              { value: 'bar', label: t('notifications.notifyStyleBar') },
              { value: 'segments', label: t('notifications.notifyStyleSegments') },
              { value: 'none', label: t('notifications.notifyStyleNone') },
            ],
          },
          { key: 'live_activity_button_url', label: t('notifications.notifyDashboardUrl'), type: 'url', pattern: 'https://.*', placeholder: 'https://bamdude.example.com', required: false, advanced: true },
          { key: 'live_activity_symbol', label: t('notifications.notifySymbol'), type: 'text', placeholder: 'printer.fill', required: false, advanced: true },
          { key: 'live_activity_tint', label: t('notifications.notifyTint'), type: 'text', placeholder: '#00AE42', pattern: '#[0-9a-fA-F]{6}', required: false, advanced: true },
        ];
      case 'telegram':
        return [
          { key: 'bot_token', label: t('notifications.fields.botToken'), placeholder: t('notifications.fields.botTokenPlaceholder'), type: 'password', required: true },
        ];
      case 'email':
        return [
          { key: 'smtp_server', label: t('notifications.fields.smtpServer'), placeholder: 'smtp.gmail.com', type: 'text', required: true },
          { key: 'smtp_port', label: t('notifications.fields.smtpPort'), placeholder: '587', type: 'number', required: false },
          { key: 'security', label: t('notifications.fields.security'), type: 'select', required: false, options: [
            { value: 'starttls', label: t('notifications.fields.securityStarttls') },
            { value: 'ssl', label: t('notifications.fields.securitySsl') },
            { value: 'none', label: t('notifications.fields.securityNone') },
          ]},
          { key: 'auth_enabled', label: t('notifications.fields.authentication'), type: 'select', required: false, options: [
            { value: 'true', label: t('common.enabled') },
            { value: 'false', label: t('common.disabled') },
          ]},
          { key: 'username', label: t('notifications.fields.username'), placeholder: 'your@email.com', type: 'text', required: false },
          { key: 'password', label: t('notifications.fields.password'), placeholder: t('notifications.fields.appPasswordPlaceholder'), type: 'password', required: false },
          { key: 'from_email', label: t('notifications.fields.fromEmail'), placeholder: 'your@email.com', type: 'text', required: true },
          { key: 'to_email', label: t('notifications.fields.toEmail'), placeholder: 'recipient@email.com', type: 'text', required: true },
        ];
      case 'discord':
        return [
          { key: 'webhook_url', label: t('notifications.fields.webhookUrl'), placeholder: 'https://discord.com/api/webhooks/...', type: 'text', required: true },
        ];
      case 'webhook':
        return [
          { key: 'webhook_url', label: t('notifications.fields.webhookUrl'), placeholder: 'https://example.com/webhook', type: 'text', required: true },
          { key: 'payload_format', label: t('notifications.fields.payloadFormat'), type: 'select', required: false, options: [
            { value: 'generic', label: t('notifications.fields.payloadGeneric') },
            { value: 'slack', label: 'Slack / Mattermost' },
          ], help: t('notifications.webhookFormatHelp')},
          { key: 'auth_header', label: t('notifications.fields.authorization'), placeholder: t('notifications.fields.bearerTokenPlaceholder'), type: 'password', required: false },
          { key: 'auth_mode', label: t('notifications.authenticationMode'), type: 'select', required: false, options: [{value:'authenticated', label:t('notifications.authenticated')}, {value:'anonymous', label:t('notifications.anonymous')}] },
          { key: 'field_title', label: t('notifications.fields.titleFieldName'), placeholder: 'title', type: 'text', required: false, showIf: (cfg: Record<string, string>) => cfg.payload_format !== 'slack' },
          { key: 'field_message', label: t('notifications.fields.messageFieldName'), placeholder: 'message', type: 'text', required: false, showIf: (cfg: Record<string, string>) => cfg.payload_format !== 'slack' },
        ];
      case 'homeassistant':
        return [
          // Action mode (upstream #2778): the Data object is the whole service call, so
          // light.turn_off, script.turn_on and the like pass HA's schema.
          {
            key: 'mode', label: t('notifications.haMode'), type: 'select', required: false,
            options: [
              { value: 'notification', label: t('notifications.haModeNotification') },
              { value: 'action', label: t('notifications.haModeAction') },
            ],
            help: t('notifications.haModeHelp'),
          },
          { key: 'service', label: t('notifications.fields.haService'), placeholder: config.mode === 'action' ? 'light.turn_off' : 'notify.mobile_app_myphone', type: 'text', required: false },
          {
            key: 'data', label: t('notifications.haDataLabel'), type: 'textarea', required: false,
            placeholder: config.mode === 'action' ? '{"entity_id": "light.printer_room"}' : '{"priority": "high", "ttl": 0, "channel": "3D Printing"}',
            help: t('notifications.haDataHelp'),
          },
        ];
      case 'signal':
        return [
          { key: 'server', label: t('notifications.fields.signalApiUrl'), placeholder: t('notifications.fields.signalApiUrlPlaceholder'), type: 'text', required: true },
          { key: 'sender_number', label: t('notifications.fields.senderNumber'), placeholder: '+15551234567', type: 'text', required: true },
          { key: 'auth_header', label: t('notifications.fields.authorization'), placeholder: t('notifications.fields.bearerTokenPlaceholder'), type: 'password', required: false },
          { key: 'auth_mode', label: t('notifications.authenticationMode'), type: 'select', required: false, options: [{value:'authenticated', label:t('notifications.authenticated')}, {value:'anonymous', label:t('notifications.anonymous')}] },
        ];
      default:
        return [];
    }
  };

  const getRequiredFields = (type: ProviderType) => {
    return getConfigFields(type).filter(f => f.required);
  };

  const configFields = getConfigFields(providerType);

  const renderConfigFields = (fields: ConfigField[]) =>
    fields
      .filter((field) => field.showIf?.(config) !== false)
      .map((field) => (
            <div key={field.key}>
              <label htmlFor={`notification-config-${field.key}`} className="block text-sm text-bambu-gray mb-1">
                {field.label} {field.required && '*'}
              </label>
              {field.type === 'select' && field.options ? (
                <Select
                  id={`notification-config-${field.key}`}
                  className="w-full"
                  value={config[field.key] || (field.key === 'auth_mode' ? ((config.auth_token || config.auth_header || configured('auth_token') || configured('auth_header')) ? 'authenticated' : 'anonymous') : field.options[0]?.value) || ''}
                  onChange={(e) => {
                    setConfig({ ...config, [field.key]: e.target.value });
                    if (notificationSecretFields(providerType, provider).includes(field.key)) setSecretActions({ ...secretActions, [field.key]: e.target.value ? 'replace' : 'keep' });
                    setTestResult(null);
                  }}
                >
                  {field.options.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </Select>
              ) : field.type === 'textarea' ? (
                <textarea
                  id={`notification-config-${field.key}`}
                  value={config[field.key] || ''}
                  onChange={(e) => {
                    setConfig({ ...config, [field.key]: e.target.value });
                    setTestResult(null);
                  }}
                  placeholder={field.placeholder}
                  rows={3}
                  className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none font-mono text-sm"
                />
              ) : (
                <input
                  {...(notificationSecretFields(providerType, provider).includes(field.key) ? NO_AUTOFILL_SECRET : NO_AUTOFILL)}
                  id={`notification-config-${field.key}`}
                  list={field.suggestions ? `notification-config-${field.key}-suggestions` : undefined}
                  pattern={field.pattern}
                  type={notificationSecretFields(providerType, provider).includes(field.key) ? 'password' : field.type}
                  value={config[field.key] || ''}
                  onChange={(e) => {
                    setConfig({ ...config, [field.key]: e.target.value });
                    if (notificationSecretFields(providerType, provider).includes(field.key)) setSecretActions({ ...secretActions, [field.key]: e.target.value ? 'replace' : 'keep' });
                    if (providerType === 'notify' && field.key === 'device_id' && isNotifyPushOnlyTarget(e.target.value)) {
                      setNotifyLiveActivities(false);
                      setNotifyLockScreenWidgets(false);
                    }
                    if (providerType === 'notify' && field.key === 'device_id' && isNotifyPhotoUnsupported(e.target.value)) {
                      setAttachPhoto(false);
                    }
                    setTestResult(null);
                  }}
                  placeholder={configured(field.key) ? t('notifications.secretConfigured') : field.placeholder}
                  className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                />
              )}
              {field.suggestions && (
                <datalist id={`notification-config-${field.key}-suggestions`}>
                  {field.suggestions.map((value) => (
                    <option key={value} value={value} />
                  ))}
                </datalist>
              )}
              {configured(field.key) && (
                <div className="flex items-center justify-between gap-2 mt-1 text-xs text-bambu-gray">
                  <span>{secretActions[field.key] === 'clear' ? t('notifications.secretWillClear') : t('notifications.secretConfigured')}</span>
                  <button type="button" className="text-bambu-green" onClick={() => {
                    setSecretActions({ ...secretActions, [field.key]: secretActions[field.key] === 'clear' ? 'keep' : 'clear' });
                    setConfig({ ...config, [field.key]: '' });
                    setTestResult(null);
                  }}>{secretActions[field.key] === 'clear' ? t('notifications.secretKeep') : t('notifications.secretClear')}</button>
                </div>
              )}
              {field.help && <p className="text-xs text-bambu-gray mt-1">{field.help}</p>}
            </div>
      ));


  return (
    <Modal
      onClose={onClose}
      title={isEditing ? t('notifications.editTitle') : t('notifications.addTitle')}
      size="lg"
    >
      {/* Form */}
      <form onSubmit={handleSubmit} className="p-4 space-y-4">
        {error && (
          <div className="p-3 bg-red-100 dark:bg-red-500/20 border border-red-300 dark:border-red-500/50 rounded-lg text-sm text-red-700 dark:text-red-400">
            {error}
          </div>
        )}

        {/* Name */}
        <div>
          <label className="block text-sm text-bambu-gray mb-1">{t('notifications.nameLabel')}</label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={t('notifications.namePlaceholder')}
            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
          />
        </div>

        {/* Provider Type */}
        <div>
          <label className="block text-sm text-bambu-gray mb-1">{t('notifications.providerTypeLabel')}</label>
          <Select
            className="w-full"
            value={providerType}
            onChange={(e) => {
              setProviderType(e.target.value as ProviderType);
              setConfig({}); // Reset config when changing type
              setSecretActions({});
              setSignalRecipientType('numbers');
              setSignalNumbers(['']);
              setSignalGroupId('');
              setNotifyLiveActivities(false);
              setNotifyLockScreenWidgets(false);
              setNotifyMetrics([]);
              setTestResult(null);
            }}
            disabled={isEditing}
          >
            {/* Sorted by the label shown, so the order holds in every language */}
            {PROVIDER_VALUES.map((value) => ({ value, label: t(`notifications.providerTypes.${value}`, value) }))
              .sort((a, b) => a.label.localeCompare(b.label, i18n.language, { sensitivity: 'base' }))
              .map(({ value, label }) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
          </Select>
          <p className="text-xs text-bambu-gray mt-1">
            {t(`notifications.providerDescriptions.${providerType}`, '')}
          </p>
        </div>

        {/* Provider-specific configuration */}
        <div className="space-y-3">
          <p className="text-sm text-bambu-gray">{t('notifications.configuration')}</p>
          {renderConfigFields(configFields.filter((field) => !field.advanced))}
          {providerType === 'notify' && (
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-3" role="group" aria-label={t('notifications.notifyLiveActivities')}>
                <div>
                  <label className="text-sm text-white">{t('notifications.notifyLiveActivities')}</label>
                  <p className="text-xs text-bambu-gray">{t('notifications.notifyLiveActivitiesHelp')}</p>
                </div>
                <Toggle
                  checked={notifyLiveActivities && !notifyPushOnlyTarget}
                  disabled={notifyPushOnlyTarget}
                  onChange={(checked) => {
                    setNotifyLiveActivities(checked);
                    setTestResult(null);
                    setError(null);
                  }}
                />
              </div>
              {notifyLiveActivities && !notifyPushOnlyTarget && (
                <>
                  <p className="text-xs text-bambu-gray">{t('notifications.notifyLifecycleHelp')}</p>
                  <details className="rounded-lg border border-bambu-dark-tertiary p-3">
                    <summary className="cursor-pointer text-sm text-white">{t('notifications.notifyAppearance')}</summary>
                    <div className="mt-3 space-y-3">
                      {renderConfigFields(configFields.filter((field) => field.advanced))}
                      <fieldset>
                        <legend className="text-sm text-bambu-gray mb-1">{t('notifications.notifyMetrics')}</legend>
                        <p className="text-xs text-bambu-gray mb-2">{t('notifications.notifyMetricsHelp')}</p>
                        <div className="flex flex-wrap gap-3">
                          {NOTIFY_METRICS.map((metric) => (
                            <label key={metric} className="flex items-center gap-1 text-sm text-white">
                              <input
                                type="checkbox"
                                checked={notifyMetrics.includes(metric)}
                                onChange={(e) => {
                                  setNotifyMetrics(e.target.checked
                                    ? [...notifyMetrics, metric]
                                    : notifyMetrics.filter((selected) => selected !== metric));
                                  setTestResult(null);
                                }}
                                className="accent-bambu-green"
                              />
                              {t(metric === 'progress' ? 'notifications.progress'
                                : metric === 'eta' ? 'streamOverlay.eta'
                                : metric === 'layers' ? 'streamOverlay.layer'
                                : `printers.temperatures.${metric}`)}
                            </label>
                          ))}
                        </div>
                      </fieldset>
                    </div>
                  </details>
                </>
              )}
              <div className="flex items-center justify-between gap-3" role="group" aria-label={t('notifications.notifyLockScreenWidgets')}>
                <div>
                  <label className="text-sm text-white">{t('notifications.notifyLockScreenWidgets')}</label>
                  <p className="text-xs text-bambu-gray">{t('notifications.notifyLockScreenWidgetsHelp')}</p>
                </div>
                <Toggle
                  checked={notifyLockScreenWidgets && !notifyPushOnlyTarget}
                  disabled={notifyPushOnlyTarget}
                  onChange={(checked) => {
                    setNotifyLockScreenWidgets(checked);
                    setTestResult(null);
                    setError(null);
                  }}
                />
              </div>
              {notifyPushOnlyTarget && (
                <p className="text-xs text-bambu-gray">{t('notifications.notifyIosFeaturesUnavailable')}</p>
              )}
              <p className="text-xs text-bambu-gray">{t('notifications.notifyTestHelp')}</p>
            </div>
          )}
        </div>

        {/* Signal recipients - signal-cli-rest-api can't mix individual
            numbers and a group in one request, so this is a type switch
            rather than one generic recipients list. */}
        {providerType === 'signal' && (
          <div className="space-y-3 p-3 bg-bambu-dark rounded-lg">
            <div>
              <label className="block text-sm text-bambu-gray mb-1">{t('notifications.signalRecipientType')}</label>
              <Select
                tone="raised"
                className="w-full"
                value={signalRecipientType}
                onChange={(e) => {
                  setSignalRecipientType(e.target.value as 'numbers' | 'group');
                  setTestResult(null);
                }}
              >
                <option value="numbers">{t('notifications.signalRecipientTypeNumbers')}</option>
                <option value="group">{t('notifications.signalRecipientTypeGroup')}</option>
              </Select>
            </div>

            {signalRecipientType === 'numbers' ? (
              <div className="space-y-2">
                <label className="block text-sm text-bambu-gray">{t('notifications.signalNumbers')} *</label>
                {signalNumbers.map((number, index) => (
                  <div key={index} className="flex gap-2">
                    <input
                      type="text"
                      value={number}
                      onChange={(e) => {
                        const next = [...signalNumbers];
                        next[index] = e.target.value;
                        setSignalNumbers(next);
                        setTestResult(null);
                      }}
                      placeholder="+15551234567"
                      className="flex-1 px-3 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => setSignalNumbers(signalNumbers.filter((_, i) => i !== index))}
                      disabled={signalNumbers.length <= 1}
                      className="px-2 text-bambu-gray hover:text-red-400 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                      aria-label={t('notifications.signalRemoveNumber')}
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  onClick={() => setSignalNumbers([...signalNumbers, ''])}
                  className="flex items-center gap-1 text-sm text-bambu-green hover:opacity-80 transition-opacity"
                >
                  <Plus className="w-4 h-4" />
                  {t('notifications.signalAddNumber')}
                </button>
              </div>
            ) : (
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('notifications.signalGroupId')} *</label>
                <input
                  type="text"
                  value={signalGroupId}
                  onChange={(e) => {
                    setSignalGroupId(e.target.value);
                    setTestResult(null);
                  }}
                  placeholder="group.XXXXXXXX=="
                  className="w-full px-3 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                />
              </div>
            )}
          </div>
        )}

        {/* Test Button (not shown for Telegram - bot restarts automatically) */}
        {providerType !== 'telegram' && (
          <div className="flex gap-2">
            <Button
              type="button"
              variant="secondary"
              onClick={() => {
                setTestResult(null);
                testMutation.mutate();
              }}
              disabled={testMutation.isPending || getRequiredFields(providerType).some(field => !hasFieldValue(field.key))}
              className="flex-1"
            >
              {testMutation.isPending ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Send className="w-4 h-4" />
              )}
              {t('notifications.testConfiguration')}
            </Button>
          </div>
        )}

        {/* Test Result */}
        {testResult && (
          <div className={`p-3 rounded-lg flex items-center gap-2 ${
            testResult.success
              ? 'bg-bambu-green/20 border border-bambu-green/50 text-bambu-green'
              : 'bg-red-100 dark:bg-red-500/20 border border-red-300 dark:border-red-500/50 text-red-700 dark:text-red-400'
          }`}>
            {testResult.success ? (
              <>
                <CheckCircle className="w-5 h-5" />
                <span>{testResult.message}</span>
              </>
            ) : (
              <>
                <XCircle className="w-5 h-5" />
                <span>{testResult.message}</span>
              </>
            )}
          </div>
        )}

        {/* Printer scope — all / one / several (m157 3b). Not for
            telegram: the scope lives on each chat there, like every other
            telegram knob. */}
        {providerType !== 'telegram' && (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <div>
              <label className="block text-sm text-white">{t('notifications.printerFilter')}</label>
              <p className="text-xs text-bambu-gray">{t('notifications.onlyFromPrinter')}</p>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs text-bambu-gray">{t('notifications.allPrinters')}</span>
              <Toggle
                checked={printerIds === null}
                onChange={(all) => setPrinterIds(all ? null : [])}
              />
            </div>
          </div>
          {printerIds !== null && (
            <div className="space-y-1 bg-bambu-dark rounded border border-bambu-dark-tertiary p-3 max-h-40 overflow-y-auto">
              {(printers ?? []).map((p) => (
                <label
                  key={p.id}
                  className="flex items-center gap-2 text-xs text-white cursor-pointer hover:bg-bambu-dark-tertiary rounded px-1 py-0.5"
                >
                  <input
                    type="checkbox"
                    checked={printerIds.includes(p.id)}
                    onChange={() =>
                      setPrinterIds(
                        printerIds.includes(p.id)
                          ? printerIds.filter((id) => id !== p.id)
                          : [...printerIds, p.id]
                      )
                    }
                    className="accent-bambu-green w-3.5 h-3.5 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  {p.name}
                </label>
              ))}
              {printerIds.length === 0 && (
                <p className="text-[10px] text-amber-500">{t('telegram.printerScopeEmpty')}</p>
              )}
            </div>
          )}
        </div>
        )}

        {/* Telegram-only hint: per-event opt-ins and quiet hours live on
            each chat now (m045). Provider keeps only enabled + digest. */}
        {providerType === 'telegram' && (
          <div className="p-3 bg-blue-50 dark:bg-blue-500/10 border border-blue-300 dark:border-blue-500/30 rounded-lg flex items-start gap-2">
            <MessageCircle className="w-4 h-4 text-blue-600 dark:text-blue-400 flex-shrink-0 mt-0.5" />
            <div className="text-xs text-bambu-gray space-y-1">
              <p className="text-white">{t('notifications.telegram.perChatHintTitle')}</p>
              <p>{t('notifications.telegram.perChatHintBody')}</p>
              <Link to="/telegram" className="inline-flex items-center gap-1 text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300">
                {t('notifications.telegram.openChatsPage')}
                <ExternalLink className="w-3 h-3" />
              </Link>
            </div>
          </div>
        )}

        {/* Quiet Hours — provider-level. Telegram skips this; per-chat
            quiet hours are configured on each TelegramChat row. */}
        {providerType !== 'telegram' && (
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <label className="text-sm text-white">{t('notifications.quietHoursDnd')}</label>
              <Toggle
                checked={quietHoursEnabled}
                onChange={setQuietHoursEnabled}
              />
            </div>
            {quietHoursEnabled && (
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs text-bambu-gray mb-1">{t('notifications.quietStart')}</label>
                  <input
                    type="time"
                    value={quietHoursStart}
                    onChange={(e) => setQuietHoursStart(e.target.value)}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                </div>
                <div>
                  <label className="block text-xs text-bambu-gray mb-1">{t('notifications.quietEnd')}</label>
                  <input
                    type="time"
                    value={quietHoursEnd}
                    onChange={(e) => setQuietHoursEnd(e.target.value)}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                </div>
              </div>
            )}
          </div>
        )}

        {/* Camera frames */}
        <div className="flex items-center justify-between">
          <div>
            <label className="text-sm text-white">{t('notifications.attachPhoto')}</label>
            <p className="text-xs text-bambu-gray">{t(haActionMode ? 'notifications.haActionNoPhoto' : notifyPhotosUnsupported ? 'notifications.notifyPhotoUnavailable' : 'notifications.attachPhotoHint')}</p>
          </div>
          <Toggle
            checked={attachPhoto && !photosUnsupported}
            disabled={photosUnsupported}
            onChange={setAttachPhoto}
          />
        </div>
        {attachPhoto && !photosUnsupported && photoEvents.length > 0 && (
          <fieldset className="pl-4 border-l-2 border-bambu-dark-tertiary">
            <legend className="text-xs text-bambu-gray mb-2">{t('notifications.attachPhotoEvents')}</legend>
            <div className="flex flex-wrap gap-x-4 gap-y-2">
              {photoEvents.map((event) => {
                const type = event.event_types[0];
                return (
                  <label key={event.flag} className="flex items-center gap-1 text-sm text-white">
                    <input
                      type="checkbox"
                      checked={!photoSkipEvents.includes(type)}
                      onChange={(e) =>
                        setPhotoSkipEvents(e.target.checked
                          ? photoSkipEvents.filter((skipped) => skipped !== type)
                          : [...photoSkipEvents, type])
                      }
                      className="accent-bambu-green"
                    />
                    {eventLabel(event)}
                  </label>
                );
              })}
            </div>
          </fieldset>
        )}

        {/* Daily Digest */}
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <div>
              <label className="text-sm text-white">{t('notifications.dailyDigestLabel')}</label>
              <p className="text-xs text-bambu-gray">{t(haActionMode ? 'notifications.haActionNoDigest' : 'notifications.batchNotifications')}</p>
            </div>
            <Toggle
              checked={dailyDigestEnabled && !haActionMode}
              disabled={haActionMode}
              onChange={setDailyDigestEnabled}
            />
          </div>
          {dailyDigestEnabled && !haActionMode && (
            <div>
              <label className="block text-xs text-bambu-gray mb-1">{t('notifications.sendDigestAt')}</label>
              <input
                type="time"
                value={dailyDigestTime}
                onChange={(e) => setDailyDigestTime(e.target.value)}
                className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
              />
              <p className="text-xs text-bambu-gray mt-1">
                {t('notifications.digestCollected')}
              </p>
            </div>
          )}
        </div>

        {/* Event Toggles — provider-level. Telegram lives per-chat instead.
            The list itself comes from the API; see ProviderEventToggles. */}
        {providerType !== 'telegram' && (
        <div className="space-y-3">
          <p className="text-sm text-bambu-gray">{t('notifications.notificationEvents')}</p>

          <ProviderEventToggles
            value={eventsWithDefaults}
            onChange={(flag, on) => setEvents((prev) => ({ ...prev, [flag]: on }))}
            columns={2}
          />

          {/* Per-event priority: ntfy (#990), Gotify (upstream #2743) */}
          {(providerType === 'ntfy' || providerType === 'gotify') && (() => {
            const enabledEvents = (providerEvents ?? [])
              .filter((event) => eventsWithDefaults[event.flag])
              .map((event) => ({ key: event.flag, label: eventLabel(event) }));

            if (enabledEvents.length === 0) return null;

            return (
              <div className="space-y-2 p-3 bg-bambu-dark rounded-lg">
                <p className="text-xs text-bambu-gray uppercase tracking-wide mb-1">
                  {providerType === 'gotify'
                    ? t('notifications.eventPriority.sectionTitleGotify')
                    : t('notifications.eventPriority.sectionTitle')}
                </p>
                <p className="text-xs text-bambu-gray mb-2">
                  {providerType === 'gotify'
                    ? t('notifications.eventPriority.helpGotify')
                    : t('notifications.eventPriority.helpNtfy')}
                </p>
                <div className="space-y-2">
                  {enabledEvents.map((ev) => (
                    <div key={ev.key} className="flex items-center justify-between gap-3">
                      <span className="text-sm text-white">{ev.label}</span>
                      <Select
                        size="sm"
                        tone="raised"
                        value={eventPriorities[ev.key] ?? 3}
                        onChange={(e) => {
                          const next = Number(e.target.value);
                          setEventPriorities((prev) => ({ ...prev, [ev.key]: next }));
                        }}
                      >
                        <option value={1}>{t('notifications.eventPriority.min')}</option>
                        <option value={2}>{t('notifications.eventPriority.low')}</option>
                        <option value={3}>{t('notifications.eventPriority.default')}</option>
                        <option value={4}>{t('notifications.eventPriority.high')}</option>
                        <option value={5}>{t('notifications.eventPriority.urgent')}</option>
                      </Select>
                    </div>
                  ))}
                </div>
              </div>
            );
          })()}
        </div>
        )}

        {/* Actions */}
        <div className="flex gap-3 pt-2">
          <Button
            type="button"
            variant="secondary"
            onClick={onClose}
            className="flex-1"
          >
            {t('notifications.cancel')}
          </Button>
          {/* ⚠️ Saving waits for the event list, and that is not cosmetic:
              without it the payload would carry no on_* fields at all and the
              backend would apply its own defaults — six of which are ON, which
              is the exact bug this form was changed to end. */}
          <Button
            type="submit"
            disabled={isPending || !eventsReady}
            className="flex-1"
          >
            {isPending ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Save className="w-4 h-4" />
            )}
            {isEditing ? t('notifications.save') : t('notifications.add')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
