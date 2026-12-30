import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Loader2, Plus, Bell, FileText, Edit2, Send, CheckCircle, XCircle, History } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import type { NotificationProvider, NotificationTemplate } from '../../api/client';
import { Card, CardContent } from '../../components/Card';
import { LoadingBlock } from '../../components/LoadingBlock';
import { Button } from '../../components/Button';
import { NotificationProviderCard } from '../../components/NotificationProviderCard';
import { AddNotificationModal } from '../../components/AddNotificationModal';
import { NotificationTemplateEditor } from '../../components/NotificationTemplateEditor';
import { NotificationLogViewer } from '../../components/NotificationLogViewer';
import { Toggle } from '../../components/Toggle';
import { useToast } from '../../contexts/ToastContext';
import { useAuth } from '../../contexts/AuthContext';
import { useState } from 'react';
import { providerCardAnchor, type NotificationsSubPage } from '../../components/settings/tree/settingsTree';
import { useSettingsDraft } from './settingsDraftContext';

export function NotificationsPage({ sub }: { sub: NotificationsSubPage }) {
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { localSettings, updateSetting } = useSettingsDraft();
  const { isAdmin } = useAuth();

  const [showNotificationModal, setShowNotificationModal] = useState(false);
  const [editingProvider, setEditingProvider] = useState<NotificationProvider | null>(null);
  const [editingTemplate, setEditingTemplate] = useState<NotificationTemplate | null>(null);
  const [showLogViewer, setShowLogViewer] = useState(false);

  const { data: notificationProviders, isLoading: providersLoading } = useQuery({
    queryKey: ['notification-providers'],
    queryFn: api.getNotificationProviders,
    // A bot out of reach is tried again by the server, and the next message may get through: show when it is back.
    refetchInterval: (query) =>
      query.state.data?.some((p) => p.failing_since || p.bot_state === 'connecting' || p.bot_state === 'conflict')
        ? 10_000
        : false,
  });

  const { data: notificationTemplates, isLoading: templatesLoading } = useQuery({
    queryKey: ['notification-templates'],
    queryFn: api.getNotificationTemplates,
  });

  // Advanced auth status for user creation
  const { data: advancedAuthStatus = { advanced_auth_enabled: false, smtp_configured: false, local_login_enabled: true, autologin_provider_id: null } } = useQuery({
    queryKey: ['advancedAuthStatus'],
    queryFn: () => api.getAdvancedAuthStatus(),
  });

  // Test all notification providers
  const [testAllResult, setTestAllResult] = useState<{
    tested: number;
    success: number;
    failed: number;
    results: Array<{
      provider_id: number;
      provider_name: string;
      provider_type: string;
      success: boolean;
      message: string;
    }>;
  } | null>(null);

  const testAllMutation = useMutation({
    mutationFn: api.testAllNotificationProviders,
    onSuccess: (data) => {
      setTestAllResult(data);
      queryClient.invalidateQueries({ queryKey: ['notification-providers'] });
      queryClient.invalidateQueries({ queryKey: ['telegram-chats'] });
      if (data.failed === 0) {
        showToast(t('settings.testAllPassed', { count: data.tested }), 'success');
      } else {
        showToast(t('settings.testAllPartly', { success: data.success, tested: data.tested }), data.failed > 0 ? 'error' : 'success');
      }
    },
    onError: (error: Error) => {
      showToast(t('settings.testAllFailed', { message: error.message }), 'error');
    },
  });

  return (
    <>
      <>
        {/* Providers Sub-tab */}
        {sub === 'providers' && (
          <div id="page-notifications" className="space-y-4">
            {/* Settings + Actions bar */}
            <div className="flex items-center justify-end">
              <div className="flex items-center gap-2">
                <Button size="sm" variant="secondary" onClick={() => setShowLogViewer(true)}>
                  <History className="w-4 h-4" />
                  {t('settings.log')}
                </Button>
                {notificationProviders && notificationProviders.length > 0 && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => { setTestAllResult(null); testAllMutation.mutate(); }}
                    disabled={testAllMutation.isPending}
                  >
                    {testAllMutation.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
                    {t('settings.testAll')}
                  </Button>
                )}
                <Button size="sm" onClick={() => { setEditingProvider(null); setShowNotificationModal(true); }}>
                  <Plus className="w-4 h-4" />
                  {t('settings.addNotificationProvider')}
                </Button>
              </div>
            </div>

            {/* User Notifications Toggle */}
            {advancedAuthStatus?.advanced_auth_enabled && (
              <Card>
                <CardContent className="py-3">
                  <div className="flex items-center justify-between">
                    <div>
                      <p className="text-white text-sm font-medium">{t('settings.userNotificationsEnabled')}</p>
                      <p className="text-xs text-bambu-gray">{t('settings.userNotificationsEnabledDescription')}</p>
                    </div>
                    <Toggle
                      checked={localSettings.user_notifications_enabled ?? true}
                      onChange={(checked) => updateSetting('user_notifications_enabled', checked)}
                    />
                  </div>
                </CardContent>
              </Card>
            )}

            {/* The submitter's email in print notifications: an administrator's consent */}
            <Card>
              <CardContent className="py-3">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <p className="text-white text-sm font-medium">{t('settings.notificationSubmitterEmail')}</p>
                    <p className="text-xs text-bambu-gray">{t('settings.notificationSubmitterEmailDescription')}</p>
                    {!isAdmin && (
                      <p className="text-xs text-bambu-gray mt-1">{t('settings.notificationSubmitterEmailAdminOnly')}</p>
                    )}
                  </div>
                  <Toggle
                    label={t('settings.notificationSubmitterEmail')}
                    checked={localSettings.notification_submitter_email_enabled ?? false}
                    disabled={!isAdmin}
                    onChange={(checked) => updateSetting('notification_submitter_email_enabled', checked)}
                  />
                </div>
              </CardContent>
            </Card>

            {/* Test All Results */}
            {testAllResult && (
              <Card>
                <CardContent className="py-3">
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm font-medium text-white">{t('settings.testResults')}</span>
                    <button onClick={() => setTestAllResult(null)} className="text-bambu-gray hover:text-white text-xs">
                      {t('common.dismiss')}
                    </button>
                  </div>
                  <div className="flex items-center gap-4 text-sm mb-2">
                    <span className="flex items-center gap-1 text-bambu-green">
                      <CheckCircle className="w-4 h-4" />
                      {t('settings.testPassedCount', { count: testAllResult.success })}
                    </span>
                    {testAllResult.failed > 0 && (
                      <span className="flex items-center gap-1 text-red-700 dark:text-red-400">
                        <XCircle className="w-4 h-4" />
                        {t('settings.testFailedCount', { count: testAllResult.failed })}
                      </span>
                    )}
                  </div>
                  {testAllResult.results.filter(r => !r.success).length > 0 && (
                    <div className="space-y-1 mt-2 pt-2 border-t border-bambu-dark-tertiary">
                      {testAllResult.results.filter(r => !r.success).map((result) => (
                        <div key={result.provider_id} className="text-xs text-red-700 dark:text-red-400">
                          <span className="font-medium">{result.provider_name}:</span> {result.message}
                        </div>
                      ))}
                    </div>
                  )}
                </CardContent>
              </Card>
            )}

            {/* Provider list - full width, vertical stack */}
            <div id="card-notification-providers">
            {providersLoading ? (
              <LoadingBlock label={t('common.loading')} className="py-12 text-bambu-gray" />
            ) : notificationProviders && notificationProviders.length > 0 ? (
              <div className="space-y-3">
                {notificationProviders.map((provider) => (
                  <div key={provider.id} id={providerCardAnchor(provider.id)}>
                    <NotificationProviderCard
                      provider={provider}
                      onEdit={(p) => { setEditingProvider(p); setShowNotificationModal(true); }}
                    />
                  </div>
                ))}
              </div>
            ) : (
              <Card>
                <CardContent className="py-8">
                  <div className="text-center text-bambu-gray">
                    <Bell className="w-12 h-12 mx-auto mb-3 opacity-30" />
                    <p className="text-sm font-medium text-white mb-2">{t('settings.noProvidersTitle')}</p>
                    <p className="text-xs mb-3">{t('settings.noProvidersDescription')}</p>
                    <Button size="sm" onClick={() => { setEditingProvider(null); setShowNotificationModal(true); }}>
                      <Plus className="w-4 h-4" />
                      {t('settings.addProvider')}
                    </Button>
                  </div>
                </CardContent>
              </Card>
            )}
            </div>
          </div>
        )}

        {/* Templates Sub-tab */}
        {sub === 'templates' && (
          <div id="page-notifications-templates">
            <p className="text-sm text-bambu-gray mb-4">
              {t('settings.messageTemplatesDescription')}
            </p>

            {templatesLoading ? (
              <LoadingBlock label={t('common.loading')} className="py-8 text-bambu-gray" />
            ) : notificationTemplates && notificationTemplates.length > 0 ? (
              (() => {
                // Per-event metadata: which group it belongs to and which
                // channels actually consume the template at dispatch time.
                // Source of truth is static — the channel/group info doesn't
                // change at runtime, it's purely for the operator's mental
                // model. Anything not listed lands in 'other'.
                type EventGroup =
                  | 'print'
                  | 'printer'
                  | 'ams'
                  | 'queue'
                  | 'userEmail'
                  | 'system'
                  | 'test'
                  | 'other';
                type EventChannel = 'all' | 'email' | 'test';

                const EVENT_META: Record<string, { group: EventGroup; channel: EventChannel }> = {
                  // Print lifecycle — fan out to every provider that wants the event.
                  print_start: { group: 'print', channel: 'all' },
                  print_complete: { group: 'print', channel: 'all' },
                  print_failed: { group: 'print', channel: 'all' },
                  print_stopped: { group: 'print', channel: 'all' },
                  print_paused: { group: 'print', channel: 'all' },
                  print_resumed: { group: 'print', channel: 'all' },
                  print_progress: { group: 'print', channel: 'all' },
                  print_missing_spool_assignment: { group: 'print', channel: 'all' },
                  plate_not_empty: { group: 'print', channel: 'all' },
                  bed_cooled: { group: 'print', channel: 'all' },
                  first_layer_complete: { group: 'print', channel: 'all' },
                  pause_coming_up: { group: 'print', channel: 'all' },
                  print_outcome_unchecked: { group: 'print', channel: 'all' },
                  // Printer status
                  printer_offline: { group: 'printer', channel: 'all' },
                  printer_error: { group: 'printer', channel: 'all' },
                  filament_low: { group: 'printer', channel: 'all' },
                  maintenance_due: { group: 'printer', channel: 'all' },
                  plate_changer_empty: { group: 'printer', channel: 'all' },
                  // AMS — ams_ht_* reuse these templates (see notification_service.py)
                  ams_humidity_high: { group: 'ams', channel: 'all' },
                  ams_temperature_high: { group: 'ams', channel: 'all' },
                  // Queue
                  queue_job_added: { group: 'queue', channel: 'all' },
                  queue_job_started: { group: 'queue', channel: 'all' },
                  queue_job_waiting: { group: 'queue', channel: 'all' },
                  filament_out_of_stock: { group: 'queue', channel: 'all' },
                  queue_job_skipped: { group: 'queue', channel: 'all' },
                  queue_job_failed: { group: 'queue', channel: 'all' },
                  queue_completed: { group: 'queue', channel: 'all' },
                  printer_queue_completed: { group: 'queue', channel: 'all' },
                  // Per-user "owner emails" — sent only via SMTP to job owner.
                  user_print_start: { group: 'userEmail', channel: 'email' },
                  user_print_complete: { group: 'userEmail', channel: 'email' },
                  user_print_failed: { group: 'userEmail', channel: 'email' },
                  user_print_stopped: { group: 'userEmail', channel: 'email' },
                  // System emails — welcome, password reset.
                  user_created: { group: 'system', channel: 'email' },
                  password_reset: { group: 'system', channel: 'email' },
                  // Test helper used by the "Send test" buttons.
                  test: { group: 'test', channel: 'test' },
                };

                const GROUP_ORDER: EventGroup[] = ['print', 'printer', 'ams', 'queue', 'userEmail', 'system', 'test', 'other'];

                // Bucket templates by group, alphabetised within each bucket.
                const buckets: Record<EventGroup, typeof notificationTemplates> = {
                  print: [],
                  printer: [],
                  ams: [],
                  queue: [],
                  userEmail: [],
                  system: [],
                  test: [],
                  other: [],
                };
                for (const tmpl of notificationTemplates) {
                  const group = EVENT_META[tmpl.event_type]?.group ?? 'other';
                  buckets[group].push(tmpl);
                }
                for (const g of GROUP_ORDER) {
                  buckets[g].sort((a, b) => a.name.localeCompare(b.name));
                }

                const channelBadge = (channel: EventChannel) => {
                  if (channel === 'email') {
                    return (
                      <span className="px-1.5 py-0.5 bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300 text-[10px] rounded uppercase tracking-wide">
                        {t('settings.notificationChannels.email')}
                      </span>
                    );
                  }
                  if (channel === 'test') {
                    return (
                      <span className="px-1.5 py-0.5 bg-amber-500/20 text-amber-700 dark:text-amber-300 text-[10px] rounded uppercase tracking-wide">
                        {t('settings.notificationChannels.test')}
                      </span>
                    );
                  }
                  return (
                    <span className="px-1.5 py-0.5 bg-bambu-green/20 text-bambu-green text-[10px] rounded uppercase tracking-wide">
                      {t('settings.notificationChannels.all')}
                    </span>
                  );
                };

                return (
                  <div className="space-y-4">
                    {GROUP_ORDER.map((group) => {
                      const items = buckets[group];
                      if (items.length === 0) return null;
                      return (
                        <div key={group}>
                          <h4 className="text-xs text-bambu-gray uppercase tracking-wide mb-2">
                            {t(`settings.notificationTemplateGroups.${group}`)}
                          </h4>
                          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2">
                            {items.map((template) => {
                              const meta = EVENT_META[template.event_type] ?? { channel: 'all' as EventChannel };
                              return (
                                <Card
                                  key={template.id}
                                  className="cursor-pointer hover:border-bambu-green/50 transition-colors"
                                  onClick={() => setEditingTemplate(template)}
                                >
                                  <CardContent className="py-2.5 px-3">
                                    <div className="flex items-center justify-between gap-2">
                                      <div className="min-w-0 flex-1">
                                        <div className="flex items-center gap-1.5">
                                          <p className="text-white font-medium text-sm truncate">{template.name}</p>
                                          {channelBadge(meta.channel)}
                                        </div>
                                        <p className="text-bambu-gray text-xs truncate mt-0.5">{template.title_template}</p>
                                      </div>
                                      <button
                                        className="p-1.5 hover:bg-bambu-dark-tertiary rounded transition-colors shrink-0"
                                        onClick={(e) => { e.stopPropagation(); setEditingTemplate(template); }}
                                      >
                                        <Edit2 className="w-4 h-4 text-bambu-gray" />
                                      </button>
                                    </div>
                                  </CardContent>
                                </Card>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                );
              })()
            ) : (
              <Card>
                <CardContent className="py-8">
                  <div className="text-center text-bambu-gray">
                    <FileText className="w-12 h-12 mx-auto mb-3 opacity-30" />
                    <p className="text-sm">{t('settings.noTemplatesAvailable')}</p>
                  </div>
                </CardContent>
              </Card>
            )}
          </div>
        )}
      </>
      {showNotificationModal && (
        <AddNotificationModal
          provider={editingProvider}
          onClose={() => {
            setShowNotificationModal(false);
            setEditingProvider(null);
          }}
        />
      )}
      {editingTemplate && (
        <NotificationTemplateEditor
          template={editingTemplate}
          onClose={() => setEditingTemplate(null)}
        />
      )}
      {showLogViewer && (
        <NotificationLogViewer
          onClose={() => setShowLogViewer(false)}
        />
      )}
    </>
  );
}
