import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Plus, Edit2, Trash2, Globe, Check, X, RefreshCw, ExternalLink, Lock, AlertTriangle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../api/client';
import type { OIDCProvider, OIDCProviderCreate } from '../api/client';
import { Card, CardContent, CardHeader } from './Card';
import { Button } from './Button';
import { Toggle } from './Toggle';
import { ConfirmModal } from './ConfirmModal';
import { useToast } from '../contexts/ToastContext';
import { Select } from './Select';
import { rowsToMapping, toRows, type MappingRow } from './oidcGroupMapping';
import { NO_AUTOFILL, NO_AUTOFILL_SECRET } from '../utils/noAutofill';

const EMPTY_FORM: OIDCProviderCreate = {
  name: '',
  issuer_url: '',
  client_id: '',
  client_secret: '',
  scopes: 'openid email profile',
  is_enabled: true,
  auto_create_users: false,
  auto_link_existing_accounts: false,
  email_claim: 'email',
  require_email_verified: true,
  icon_url: undefined,
  default_group_id: null,
  is_autologin: false,
  autologin_remember: false,
  group_claim: 'groups',
  group_mapping: {},
};

// The name the backend seeds for the administrators' group (models/user.py ADMIN_GROUP_NAME).
const ADMIN_GROUP_NAME = 'Administrators';


// Common email-claim choices: PocketID/Authentik/Keycloak/Authelia/Google
// all use the standard 'email' claim. Azure Entra ID never sends
// email_verified, so the recommended config there is preferred_username
// (or upn for Active Directory hybrid setups).
const EMAIL_CLAIM_PRESETS = ['email', 'preferred_username', 'upn'];

// ─── Provider form (create / edit) ───────────────────────────────────────────
function ProviderForm({
  initial,
  isEdit = false,
  onSave,
  onCancel,
  isPending,
  secretConfigured = false,
  mappingDamaged = false,
}: {
  initial: OIDCProviderCreate;
  isEdit?: boolean;
  onSave: (data: OIDCProviderCreate) => void;
  onCancel: () => void;
  isPending: boolean;
  secretConfigured?: boolean;
  /** N07 §F: the stored mapping is damaged; a save keeps it until the operator chooses to replace it. */
  mappingDamaged?: boolean;
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState<OIDCProviderCreate>(initial);
  const [secretChanged, setSecretChanged] = useState(false);
  const [secretCleared, setSecretCleared] = useState(false);
  const [rows, setRows] = useState<MappingRow[]>(() => toRows(initial.group_mapping));
  const [replacingDamaged, setReplacingDamaged] = useState(false);
  const [removedManaged, setRemovedManaged] = useState(false);
  const set = (key: keyof OIDCProviderCreate, value: unknown) =>
    setForm((prev) => ({ ...prev, [key]: value }));

  // Group list for the default-group dropdown (#1173). Fetch on demand —
  // operators rarely open this form so keeping the list out of the parent's
  // hot path is fine.
  const { data: groupsList } = useQuery({
    queryKey: ['groups'],
    queryFn: () => api.getGroups(),
  });

  const inputCls =
    'w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors text-sm';
  const labelCls = 'block text-sm font-medium text-white mb-1';

  const existingGroupIds = groupsList ? new Set(groupsList.map((g) => g.id)) : null;
  const adminGroupId = groupsList?.find((g) => g.name === ADMIN_GROUP_NAME)?.id;
  const editingMapping = !mappingDamaged || replacingDamaged;
  const { mapping: mappingToSend, duplicates: duplicateKeys } = rowsToMapping(rows, existingGroupIds);
  const mappingBlocked = editingMapping && duplicateKeys.length > 0;
  const clearsMapping =
    editingMapping && Object.keys(mappingToSend).length === 0 && (replacingDamaged || toRows(initial.group_mapping).length > 0);
  const updateRow = (index: number, change: Partial<MappingRow>) =>
    setRows((prev) => prev.map((row, i) => (i === index ? { ...row, ...change } : row)));
  const removeRow = (index: number) => {
    setRows((prev) => prev.filter((_, i) => i !== index));
    setRemovedManaged(true);
  };

  const handleSave = () => {
    const payload = { ...form };
    // N07 §F: a damaged mapping is never overwritten by an ordinary save — only by the
    // explicit replacement, which sends the whole new mapping.
    if (editingMapping) payload.group_mapping = mappingToSend;
    else delete (payload as Partial<OIDCProviderCreate>).group_mapping;
    if (isEdit && !secretChanged) {
      delete (payload as Partial<OIDCProviderCreate>).client_secret;
    }
    payload.secret_actions = secretCleared || secretChanged || !isEdit || secretConfigured
      ? { client_secret: secretCleared ? 'clear' : secretChanged || !isEdit ? 'replace' : 'keep' }
      : undefined;
    if (secretCleared) delete (payload as Partial<OIDCProviderCreate>).client_secret;
    onSave(payload);
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div>
          <label className={labelCls}>{t('settings.oidc.form.name')} <span className="text-red-700 dark:text-red-400">*</span></label>
          <input className={inputCls} value={form.name} onChange={(e) => set('name', e.target.value)} placeholder="Google" />
        </div>
        <div>
          <label className={labelCls}>{t('settings.oidc.form.issuerUrl')} <span className="text-red-700 dark:text-red-400">*</span></label>
          <input className={inputCls} value={form.issuer_url} onChange={(e) => set('issuer_url', e.target.value)} placeholder="https://accounts.google.com" />
        </div>
        <div>
          <label className={labelCls}>{t('settings.oidc.form.clientId')} <span className="text-red-700 dark:text-red-400">*</span></label>
          <input {...NO_AUTOFILL} className={inputCls} value={form.client_id} onChange={(e) => set('client_id', e.target.value)} placeholder="your-client-id" />
        </div>
        <div>
          <label className={labelCls}>
            {t('settings.oidc.form.clientSecret')}
            {!isEdit && <span className="text-red-700 dark:text-red-400"> *</span>}
            {isEdit && <span className="text-bambu-gray text-xs ml-1">({t('settings.oidc.form.secretHint')})</span>}
          </label>
          <input
            {...NO_AUTOFILL_SECRET}
            className={inputCls}
            type="password"
            value={secretChanged ? form.client_secret : ''}
            placeholder={isEdit && !secretChanged ? '••••••••' : t('settings.oidc.form.secretPlaceholder')}
            onChange={(e) => {
              setSecretChanged(true);
              setSecretCleared(false);
              set('client_secret', e.target.value);
            }}
          />
          {isEdit && <Button variant="secondary" onClick={() => {
            setSecretCleared(true);
            setSecretChanged(true);
            set('client_secret', '');
            set('is_enabled', false);
          }}>{t('settings.oidc.form.clearSecret')}</Button>}
        </div>
        <div>
          <label className={labelCls}>{t('settings.oidc.form.scopes')}</label>
          <input className={inputCls} value={form.scopes} onChange={(e) => set('scopes', e.target.value)} placeholder="openid email profile" />
        </div>
        <div>
          <label className={labelCls}>{t('settings.oidc.form.iconUrl')}</label>
          <input className={inputCls} value={form.icon_url ?? ''} onChange={(e) => set('icon_url', e.target.value || undefined)} placeholder="https://..." />
        </div>
        <div>
          <label className={labelCls}>{t('settings.oidc.form.emailClaim')}</label>
          <input
            className={inputCls}
            list="oidc-email-claim-presets"
            value={form.email_claim ?? 'email'}
            onChange={(e) => set('email_claim', e.target.value || 'email')}
            placeholder="email"
          />
          <datalist id="oidc-email-claim-presets">
            {EMAIL_CLAIM_PRESETS.map((claim) => <option key={claim} value={claim} />)}
          </datalist>
          <p className="text-bambu-gray text-xs mt-1">{t('settings.oidc.form.emailClaimHelp')}</p>
        </div>
        <div>
          <label className={labelCls}>{t('settings.oidc.form.defaultGroup')}</label>
          <Select
            size="lg"
            tone="raised"
            className="w-full"
            value={form.default_group_id ?? ''}
            onChange={(e) => set('default_group_id', e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">{t('settings.oidc.form.defaultGroupViewers')}</option>
            {groupsList?.map((g) => (
              <option key={g.id} value={g.id}>{g.name}</option>
            ))}
          </Select>
          <p className="text-bambu-gray text-xs mt-1">{t('settings.oidc.form.defaultGroupHelp')}</p>
        </div>
        <div>
          <label className={labelCls}>{t('settings.oidc.form.groupClaim')}</label>
          <input
            className={inputCls}
            value={form.group_claim ?? 'groups'}
            onChange={(e) => set('group_claim', e.target.value || 'groups')}
            placeholder="groups"
            data-testid="oidc-group-claim"
          />
          <p className="text-bambu-gray text-xs mt-1">{t('settings.oidc.form.groupClaimHelp')}</p>
        </div>
      </div>

      {/* N07: IdP group → BamDude group. The mapped groups follow the IdP at every OIDC sign-in. */}
      <div className="space-y-2" data-testid="oidc-group-mapping">
        <p className={labelCls}>{t('settings.oidc.form.groupMapping')}</p>
        <p className="text-bambu-gray text-xs">{t('settings.oidc.form.groupMappingHelp')}</p>
        {mappingDamaged && !replacingDamaged ? (
          <div className="flex flex-col gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3">
            <p className="flex items-start gap-2 text-sm text-amber-700 dark:text-amber-300">
              <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
              {t('settings.oidc.form.mappingDamaged')}
            </p>
            <div>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  setRows([]);
                  setReplacingDamaged(true);
                }}
                data-testid="oidc-mapping-replace"
              >
                {t('settings.oidc.form.mappingReplace')}
              </Button>
            </div>
          </div>
        ) : (
          <>
            {rows.map((row, index) => {
              const deleted = row.groupId !== '' && existingGroupIds !== null && !existingGroupIds.has(row.groupId);
              return (
                <div key={index} className="flex flex-col sm:flex-row gap-2 sm:items-center">
                  <input
                    className={inputCls}
                    value={row.idp}
                    onChange={(e) => updateRow(index, { idp: e.target.value })}
                    placeholder={t('settings.oidc.form.mappingIdpGroup')}
                    aria-label={t('settings.oidc.form.mappingIdpGroup')}
                  />
                  <Select
                    size="lg"
                    tone="raised"
                    className="w-full"
                    value={deleted ? '' : row.groupId}
                    onChange={(e) => updateRow(index, { groupId: e.target.value ? Number(e.target.value) : '' })}
                    aria-label={t('settings.oidc.form.mappingGroup')}
                  >
                    <option value="">{deleted ? t('settings.oidc.form.mappingGroupDeleted') : t('settings.oidc.form.mappingGroup')}</option>
                    {groupsList?.map((g) => (
                      <option key={g.id} value={g.id}>{g.name}</option>
                    ))}
                  </Select>
                  <Button variant="secondary" size="sm" onClick={() => removeRow(index)} aria-label={t('settings.oidc.form.mappingRemove')}>
                    <Trash2 className="w-4 h-4" />
                  </Button>
                </div>
              );
            })}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setRows((prev) => [...prev, { idp: '', groupId: '' }])}
              className="inline-flex items-center gap-2"
              data-testid="oidc-mapping-add"
            >
              <Plus className="w-4 h-4" />
              {t('settings.oidc.form.mappingAdd')}
            </Button>
            {removedManaged && <p className="text-bambu-gray text-xs">{t('settings.oidc.form.mappingRemovedHint')}</p>}
            {adminGroupId !== undefined && Object.values(mappingToSend).includes(adminGroupId) && (
              <p className="text-xs text-amber-700 dark:text-amber-300">{t('settings.oidc.form.mappingAdminHint')}</p>
            )}
            {duplicateKeys.length > 0 && (
              <p className="text-xs text-red-700 dark:text-red-400" data-testid="oidc-mapping-duplicates">
                {t('settings.oidc.form.mappingDuplicate', { names: duplicateKeys.join(', ') })}
              </p>
            )}
            {clearsMapping && (
              <p className="text-xs text-amber-700 dark:text-amber-300" data-testid="oidc-mapping-clear-warning">
                {t('settings.oidc.form.mappingClearWarning')}
              </p>
            )}
          </>
        )}
      </div>

      {/* Toggles laid out as a 2-column grid so the new "Require email_verified"
          toggle doesn't push the row into a wrap that hides existing toggles
          (A.32 — upstream's reflow bug). */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2">
        <label className="flex items-center gap-3 cursor-pointer">
          <Toggle checked={form.is_enabled ?? true} onChange={(v) => set('is_enabled', v)} />
          <span className="text-white text-sm">{t('settings.oidc.form.enabled')}</span>
        </label>
        <label className="flex items-center gap-3 cursor-pointer">
          <Toggle checked={form.auto_create_users ?? false} onChange={(v) => set('auto_create_users', v)} />
          <div>
            <p className="text-white text-sm">{t('settings.oidc.form.autoCreate')}</p>
            <p className="text-bambu-gray text-xs">{t('settings.oidc.form.autoCreateDesc')}</p>
          </div>
        </label>
        <label className="flex items-center gap-3 cursor-pointer">
          <Toggle checked={form.auto_link_existing_accounts ?? false} onChange={(v) => set('auto_link_existing_accounts', v)} />
          <div>
            <p className="text-white text-sm">{t('settings.oidc.form.autoLink')}</p>
            <p className="text-bambu-gray text-xs">{t('settings.oidc.form.autoLinkDesc')}</p>
          </div>
        </label>
        <label className="flex items-center gap-3 cursor-pointer">
          <Toggle
            checked={form.require_email_verified ?? true}
            onChange={(v) => set('require_email_verified', v)}
            disabled={(form.email_claim ?? 'email') !== 'email'}
          />
          <div>
            <p className="text-white text-sm">{t('settings.oidc.form.requireEmailVerified')}</p>
            <p className="text-bambu-gray text-xs">
              {(form.email_claim ?? 'email') !== 'email'
                ? t('settings.oidc.form.requireEmailVerifiedNAForCustomClaim')
                : t('settings.oidc.form.requireEmailVerifiedDesc')}
            </p>
          </div>
        </label>
        <label className="flex items-center gap-3 cursor-pointer w-full">
          <Toggle checked={form.is_autologin ?? false} onChange={(v) => set('is_autologin', v)} />
          <div>
            <p className="text-white text-sm">{t('settings.oidc.form.autologin')}</p>
            <p className="text-bambu-gray text-xs">{t('settings.oidc.form.autologinDesc')}</p>
          </div>
        </label>
        {form.is_autologin && (
          <label className="flex items-center gap-3 cursor-pointer w-full">
            <Toggle checked={form.autologin_remember ?? false} onChange={(v) => set('autologin_remember', v)} />
            <div>
              <p className="text-white text-sm">{t('settings.oidc.form.autologinRemember')}</p>
              <p className="text-bambu-gray text-xs">{t('settings.oidc.form.autologinRememberDesc')}</p>
            </div>
          </label>
        )}
      </div>

      <div className="flex gap-3 pt-2">
        <Button variant="secondary" onClick={onCancel} className="flex-1">
          {t('common.cancel')}
        </Button>
        <Button
          variant="primary"
          className="flex-1"
          disabled={!form.name || !form.issuer_url || !form.client_id || (!isEdit && !form.client_secret) || (isEdit && secretChanged && !secretCleared && !form.client_secret) || (secretCleared && form.is_enabled) || mappingBlocked || isPending}
          onClick={handleSave}
        >
          {isPending ? t('common.saving') : t('common.save')}
        </Button>
      </div>
    </div>
  );
}

// ─── Main component ───────────────────────────────────────────────────────────
export function OIDCProviderSettings() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();

  const [showCreate, setShowCreate] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<OIDCProvider | null>(null);

  const { data: providers, isLoading } = useQuery({
    queryKey: ['oidc-providers-all'],
    queryFn: () => api.getOIDCProvidersAll(),
  });
  // The group names behind a mapping's ids; a mapped id that no longer exists is marked (§B, §G).
  const { data: groupsList } = useQuery({ queryKey: ['groups'], queryFn: () => api.getGroups() });
  const groupLabel = (groupId: number) => {
    if (!groupsList) return `#${groupId}`;
    const group = groupsList.find((g) => g.id === groupId);
    return group ? group.name : `#${groupId} (${t('settings.oidc.form.mappingGroupDeleted')})`;
  };

  const createMutation = useMutation({
    mutationFn: (data: OIDCProviderCreate) => api.createOIDCProvider(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['oidc-providers-all'] });
      setShowCreate(false);
      showToast(t('settings.oidc.created'), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<OIDCProviderCreate> }) =>
      api.updateOIDCProvider(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['oidc-providers-all'] });
      setEditingId(null);
      showToast(t('settings.oidc.updated'), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => api.deleteOIDCProvider(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['oidc-providers-all'] });
      setDeleteTarget(null);
      showToast(t('settings.oidc.deleted'), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const toggleEnabled = (provider: OIDCProvider) =>
    updateMutation.mutate({ id: provider.id, data: { is_enabled: !provider.is_enabled } });

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-12">
        <RefreshCw className="w-6 h-6 animate-spin text-bambu-green" />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <Card id="card-oidc">
        <CardHeader>
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-white font-semibold">{t('settings.oidc.title')}</h3>
              <p className="text-bambu-gray text-sm">{t('settings.oidc.desc')}</p>
            </div>
            {!showCreate && (
              <Button variant="primary" size="sm" onClick={() => setShowCreate(true)} className="flex items-center gap-2">
                <Plus className="w-4 h-4" />
                {t('settings.oidc.addProvider')}
              </Button>
            )}
          </div>
        </CardHeader>

        {showCreate && (
          <CardContent>
            <div className="border-t border-bambu-dark-tertiary pt-4">
              <h4 className="text-white font-medium mb-4">{t('settings.oidc.newProvider')}</h4>
              <ProviderForm
                initial={EMPTY_FORM}
                onSave={(data) => createMutation.mutate(data)}
                onCancel={() => setShowCreate(false)}
                isPending={createMutation.isPending}
              />
            </div>
          </CardContent>
        )}
      </Card>

      {/* Provider list */}
      {providers && providers.length === 0 && !showCreate && (
        <Card id="card-oidc-empty">
          <CardContent>
            <div className="text-center py-4 space-y-3">
              <Globe className="w-12 h-12 text-bambu-gray mx-auto" />
              <p className="text-bambu-gray">{t('settings.oidc.empty')}</p>
              <Button variant="primary" size="sm" onClick={() => setShowCreate(true)} className="inline-flex items-center gap-2">
                <Plus className="w-4 h-4" />
                {t('settings.oidc.addProvider')}
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {providers?.map((provider) => (
        <Card key={provider.id}>
          <CardHeader>
            <div className="flex items-center gap-3">
              {provider.has_icon ? (
                <img src={`/api/v1/auth/oidc/providers/${provider.id}/icon`} alt={provider.name} className="w-8 h-8 rounded object-contain" onError={(e) => { (e.target as HTMLImageElement).style.display = 'none'; }} />
              ) : (
                <div className="w-8 h-8 rounded-full bg-bambu-dark-tertiary flex items-center justify-center">
                  <Globe className="w-4 h-4 text-bambu-gray" />
                </div>
              )}
              <div className="flex-1">
                <div className="flex items-center gap-2">
                  <h4 className="text-white font-medium">{provider.name}</h4>
                  {provider.is_enabled ? (
                    <span className="flex items-center gap-1 text-xs text-green-700 dark:text-green-400 bg-green-50 dark:bg-green-400/10 px-2 py-0.5 rounded-full">
                      <Check className="w-3 h-3" /> {t('common.enabled')}
                    </span>
                  ) : (
                    <span className="flex items-center gap-1 text-xs text-bambu-gray bg-bambu-dark-tertiary px-2 py-0.5 rounded-full">
                      <X className="w-3 h-3" /> {t('common.disabled')}
                    </span>
                  )}
                  {provider.is_env_managed && (
                    <span
                      className="flex items-center gap-1 text-xs text-bambu-green"
                      data-hint={t('settings.oidc.envManagedHint')}
                    >
                      <Lock className="w-3 h-3" /> {t('settings.oidc.envManaged')}
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-1 text-bambu-gray text-xs mt-0.5">
                  <ExternalLink className="w-3 h-3" />
                  <span>{provider.issuer_url}</span>
                </div>
              </div>
              <div className="flex items-center gap-2">
                {/* #2593: startup rewrites the env-managed row from BAMDUDE_OIDC_*
                    and the API answers 409, so offering these would promise a
                    change that cannot land. Hidden rather than disabled — a
                    greyed-out toggle invites a second attempt. */}
                {!provider.is_env_managed && (
                  <>
                    <Toggle
                      checked={provider.is_enabled}
                      onChange={() => toggleEnabled(provider)}
                      disabled={updateMutation.isPending}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setEditingId(editingId === provider.id ? null : provider.id)}
                      data-testid={`edit-provider-${provider.id}`}
                    >
                      <Edit2 className="w-4 h-4" />
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={() => setDeleteTarget(provider)}
                      data-testid={`delete-provider-${provider.id}`}
                    >
                      <Trash2 className="w-4 h-4" />
                    </Button>
                  </>
                )}
              </div>
            </div>
          </CardHeader>

          {editingId === provider.id && (
            <CardContent>
              <div className="border-t border-bambu-dark-tertiary pt-4">
                <ProviderForm
                  isEdit={true}
                  secretConfigured={provider.client_secret_configured ?? true}
                  mappingDamaged={provider.group_mapping_invalid ?? false}
                  initial={{
                    name: provider.name,
                    issuer_url: provider.issuer_url,
                    client_id: provider.client_id,
                    client_secret: '',
                    scopes: provider.scopes,
                    is_enabled: provider.is_enabled,
                    auto_create_users: provider.auto_create_users,
                    auto_link_existing_accounts: provider.auto_link_existing_accounts,
                    email_claim: provider.email_claim,
                    require_email_verified: provider.require_email_verified,
                    icon_url: provider.icon_url ?? undefined,
                    default_group_id: provider.default_group_id ?? null,
                    is_autologin: provider.is_autologin,
                    autologin_remember: provider.autologin_remember ?? false,
                    group_claim: provider.group_claim ?? 'groups',
                    group_mapping: provider.group_mapping ?? {},
                  }}
                  onSave={(data) => updateMutation.mutate({ id: provider.id, data })}
                  onCancel={() => setEditingId(null)}
                  isPending={updateMutation.isPending}
                />
              </div>
            </CardContent>
          )}

          {editingId !== provider.id && (
            <CardContent>
              <dl className="grid grid-cols-2 sm:grid-cols-3 gap-x-6 gap-y-2 text-sm">
                <div>
                  <dt className="text-bambu-gray">{t('settings.oidc.form.clientId')}</dt>
                  <dd className="text-white font-mono truncate">{provider.client_id}</dd>
                </div>
                <div>
                  <dt className="text-bambu-gray">{t('settings.oidc.form.scopes')}</dt>
                  <dd className="text-white">{provider.scopes}</dd>
                </div>
                <div>
                  <dt className="text-bambu-gray">{t('settings.oidc.form.autoCreate')}</dt>
                  <dd className={provider.auto_create_users ? 'text-green-700 dark:text-green-400' : 'text-bambu-gray'}>
                    {provider.auto_create_users ? t('common.yes') : t('common.no')}
                  </dd>
                </div>
                <div>
                  <dt className="text-bambu-gray">{t('settings.oidc.form.autoLink')}</dt>
                  <dd className={provider.auto_link_existing_accounts ? 'text-green-700 dark:text-green-400' : 'text-bambu-gray'}>
                    {provider.auto_link_existing_accounts ? t('common.yes') : t('common.no')}
                  </dd>
                </div>
                <div>
                  <dt className="text-bambu-gray">{t('settings.oidc.form.emailClaim')}</dt>
                  <dd className="text-white font-mono">{provider.email_claim}</dd>
                </div>
                <div>
                  <dt className="text-bambu-gray">{t('settings.oidc.form.requireEmailVerified')}</dt>
                  <dd className={provider.require_email_verified ? 'text-green-400' : 'text-bambu-gray'}>
                    {provider.require_email_verified ? t('common.yes') : t('common.no')}
                  </dd>
                </div>
                <div className="col-span-2 sm:col-span-3">
                  <dt className="text-bambu-gray">{t('settings.oidc.form.groupMapping')}</dt>
                  <dd className="text-white" data-testid={`oidc-mapping-summary-${provider.id}`}>
                    {provider.group_mapping_invalid ? (
                      <span className="text-amber-700 dark:text-amber-300">{t('settings.oidc.form.mappingDamagedShort')}</span>
                    ) : Object.keys(provider.group_mapping ?? {}).length === 0 ? (
                      <span className="text-bambu-gray">{t('settings.oidc.form.mappingNone')}</span>
                    ) : (
                      <span className="font-mono text-xs">
                        {provider.group_claim}:{' '}
                        {Object.entries(provider.group_mapping ?? {})
                          .map(([idp, groupId]) => `${idp} → ${groupLabel(groupId)}`)
                          .join(', ')}
                      </span>
                    )}
                  </dd>
                </div>
              </dl>
            </CardContent>
          )}
        </Card>
      ))}

      {/* Delete confirm */}
      {deleteTarget && (
        <ConfirmModal
          title={t('settings.oidc.deleteTitle')}
          message={t('settings.oidc.deleteMessage', { name: deleteTarget.name })}
          confirmText={t('common.delete')}
          variant="danger"
          onConfirm={() => deleteMutation.mutate(deleteTarget.id)}
          onCancel={() => setDeleteTarget(null)}
        />
      )}
    </div>
  );
}
