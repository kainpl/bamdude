import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { NumberInput } from '../../components/NumberInput';
import { Loader2, Plus, AlertTriangle, RotateCcw, Edit2, Trash2, Key, Shield, Users, Lock, Save, Mail } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import { api } from '../../api/client';
import { checkPasswordComplexity, isPasswordValid } from '../../utils/password';
import { useAuth } from '../../contexts/AuthContext';
import type { UserCreate, UserUpdate, UserResponse } from '../../api/client';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { Button } from '../../components/Button';
import { Modal } from '../../components/Modal';
import { LdapUserPicker } from '../../components/LdapUserPicker';
import { ConfirmModal } from '../../components/ConfirmModal';
import { CreateUserAdvancedAuthModal } from '../../components/CreateUserAdvancedAuthModal';
import { PasswordField } from '../../components/PasswordField';
import { SubmitBlockedHint } from '../../components/SubmitBlockedHint';
import { EmailSettings } from '../../components/EmailSettings';
import { LDAPSettings } from '../../components/LDAPSettings';
import { TwoFactorSettings } from '../../components/TwoFactorSettings';
import { OIDCProviderSettings } from '../../components/OIDCProviderSettings';
import { PrinterAccessSettings } from '../../components/PrinterAccessSettings';
import { SecurityStatusCard } from '../../components/SecurityStatusCard';
import { getGroupName, getGroupDescription } from '../../utils/groupI18n';
import { useToast } from '../../contexts/ToastContext';
import { useState } from 'react';
import { type UsersSubPage } from '../../components/settings/tree/settingsTree';
import { useSettingsDraft } from './settingsDraftContext';

export function UsersPage({ sub, accessPrinterId }: { sub: UsersSubPage; accessPrinterId: number | null }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { authEnabled, user, isAdmin, hasPermission } = useAuth();
  const { localSettings, updateSetting } = useSettingsDraft();

  const [showChangePasswordModal, setShowChangePasswordModal] = useState(false);
  const [changePasswordData, setChangePasswordData] = useState({ currentPassword: '', newPassword: '', confirmPassword: '' });
  const [changePasswordLoading, setChangePasswordLoading] = useState(false);

  // User management state
  const [showCreateUserModal, setShowCreateUserModal] = useState(false);
  // Tab toggle inside the create-user modal: Local form vs LDAP picker
  // (upstream Bambuddy #1298). Resets whenever the modal is opened so a
  // previously-active LDAP tab doesn't surprise the admin on next open.
  const [createUserAuthSource, setCreateUserAuthSource] = useState<'local' | 'ldap'>('local');
  const [showEditUserModal, setShowEditUserModal] = useState(false);
  const [editingUserId, setEditingUserId] = useState<number | null>(null);
  const [deleteUserId, setDeleteUserId] = useState<number | null>(null);
  const [deleteUserItemCounts, setDeleteUserItemCounts] = useState<{ archives: number; queue_items: number; library_files: number; auto_queue_items: number } | null>(null);
  const [deleteUserLoading, setDeleteUserLoading] = useState(false);
  const [userFormData, setUserFormData] = useState<{
    username: string;
    password?: string;
    email?: string;
    confirmPassword: string;
    role: string;
    group_ids: number[];
  }>({
    username: '',
    password: '',
    email: '',
    confirmPassword: '',
    role: 'user',
    group_ids: [],
  });

  // Group management state
  const [deleteGroupId, setDeleteGroupId] = useState<number | null>(null);

  // Advanced auth status for user creation
  const { data: advancedAuthStatus = { advanced_auth_enabled: false, smtp_configured: false, local_login_enabled: true, autologin_provider_id: null } } = useQuery({
    queryKey: ['advancedAuthStatus'],
    queryFn: () => api.getAdvancedAuthStatus(),
  });

  const { data: ldapStatus } = useQuery({
    queryKey: ['ldapStatus'],
    queryFn: () => api.getLDAPStatus(),
  });

  // User management queries and mutations
  const { data: usersData = [], isLoading: usersLoading } = useQuery({
    queryKey: ['users'],
    queryFn: () => api.getUsers(),
    enabled: authEnabled && hasPermission('users:read'),
  });

  const { data: groupsData = [], isLoading: groupsLoading } = useQuery({
    queryKey: ['groups'],
    queryFn: () => api.getGroups(),
    enabled: authEnabled && hasPermission('groups:read'),
  });

  const createUserMutation = useMutation({
    mutationFn: (data: UserCreate) => api.createUser(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['users'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      setShowCreateUserModal(false);
      setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
      showToast(t('settings.toast.userCreated'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const updateUserMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: UserUpdate }) => api.updateUser(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['users'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      setShowEditUserModal(false);
      setEditingUserId(null);
      setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
      showToast(t('settings.toast.userUpdated'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const deleteUserMutation = useMutation({
    mutationFn: ({ id, deleteItems }: { id: number; deleteItems: boolean }) => api.deleteUser(id, deleteItems),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['users'] });
      showToast(result?.affected_orders.length
        ? t('settings.toast.userDeletedOrderWork', { orders: result.affected_orders.map(order => order.name).join(', ') })
        : t('settings.toast.userDeleted'));
      setDeleteUserId(null);
      setDeleteUserItemCounts(null);
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const resetPasswordMutation = useMutation({
    mutationFn: (userId: number) => api.resetUserPassword({ user_id: userId }),
    onSuccess: (response) => {
      showToast(response.message, 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  // Function to initiate user deletion with item count check
  const handleDeleteUserClick = async (userId: number) => {
    setDeleteUserId(userId);
    setDeleteUserLoading(true);
    try {
      const counts = await api.getUserItemsCount(userId);
      setDeleteUserItemCounts(counts);
    } catch {
      // If we can't get counts, just proceed without showing item options
      setDeleteUserItemCounts({ archives: 0, queue_items: 0, library_files: 0, auto_queue_items: 0 });
    } finally {
      setDeleteUserLoading(false);
    }
  };

  const deleteGroupMutation = useMutation({
    mutationFn: (id: number) => api.deleteGroup(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      showToast(t('settings.toast.groupDeleted'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  // User management handlers
  const handleCreateUser = () => {
    // Use the status from the query hook
    const advancedAuthEnabled = advancedAuthStatus?.advanced_auth_enabled || false;

    if (!userFormData.username) {
      showToast(t('settings.toast.fillRequiredFields'), 'error');
      return;
    }

    // Email is required when advanced auth is enabled
    if (advancedAuthEnabled && !userFormData.email) {
      showToast(t('settings.toast.emailRequiredAdvancedAuth'), 'error');
      return;
    }

    // Password validation only when advanced auth is disabled
    if (!advancedAuthEnabled) {
      if (!userFormData.password) {
        showToast(t('settings.toast.fillRequiredFields'), 'error');
        return;
      }
      if (userFormData.password !== userFormData.confirmPassword) {
        showToast(t('settings.toast.passwordsDoNotMatch'), 'error');
        return;
      }
      const passwordError = checkPasswordComplexity(userFormData.password);
      if (passwordError) {
        showToast(t(passwordError), 'error');
        return;
      }
    }

    createUserMutation.mutate({
      username: userFormData.username,
      password: advancedAuthEnabled ? undefined : userFormData.password,
      email: userFormData.email || undefined,
      role: userFormData.role,
      group_ids: userFormData.group_ids.length > 0 ? userFormData.group_ids : undefined,
    });
  };

  const handleUpdateUser = (id: number) => {
    if (userFormData.password) {
      if (userFormData.password !== userFormData.confirmPassword) {
        showToast(t('settings.toast.passwordsDoNotMatch'), 'error');
        return;
      }
      const passwordError = checkPasswordComplexity(userFormData.password);
      if (passwordError) {
        showToast(t(passwordError), 'error');
        return;
      }
    }
    const updateData: UserUpdate = {
      username: userFormData.username || undefined,
      password: userFormData.password || undefined,
      email: userFormData.email || undefined,
      role: userFormData.role,
      group_ids: userFormData.group_ids,
    };
    if (!updateData.password) {
      delete updateData.password;
    }
    updateUserMutation.mutate({ id, data: updateData });
  };

  const startEditUser = (userToEdit: UserResponse) => {
    setEditingUserId(userToEdit.id);
    setUserFormData({
      username: userToEdit.username,
      password: '',
      email: userToEdit.email || '',
      confirmPassword: '',
      role: userToEdit.role,
      group_ids: userToEdit.groups?.map(g => g.id) || [],
    });
    setShowEditUserModal(true);
  };

  const toggleUserGroup = (groupId: number) => {
    setUserFormData(prev => ({
      ...prev,
      group_ids: prev.group_ids.includes(groupId)
        ? prev.group_ids.filter(id => id !== groupId)
        : [...prev.group_ids, groupId],
    }));
  };

  return (
    <>
      <div className="space-y-4">
          {/* Users Sub-tab */}
          {sub === 'users' && (
          <div id="page-users" className="space-y-4">
            {/* Auth status header - auth is always on since the opt-in mode was removed. */}
              <Card>
                <CardContent className="py-4">
                  <div className="flex items-center gap-3">
                    <div className="w-10 h-10 rounded-full flex items-center justify-center bg-green-100 dark:bg-green-500/20">
                      <Lock className="w-5 h-5 text-green-600 dark:text-green-400" />
                    </div>
                    <div>
                      <h3 className="text-white font-medium">{t('settings.authentication')}</h3>
                      <p className="text-sm text-bambu-gray">
                        {t('settings.authEnabledDescription')}
                      </p>
                    </div>
                  </div>
                </CardContent>
              </Card>

              {/* Advanced Authentication Notice Box */}
              {advancedAuthStatus?.advanced_auth_enabled && (
                <Card className="border-blue-500/30 bg-blue-500/5">
                  <CardContent className="py-4">
                    <div className="flex items-start gap-3">
                      <div className="w-10 h-10 rounded-full flex items-center justify-center bg-blue-100 dark:bg-blue-500/20 flex-shrink-0">
                        <Mail className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                      </div>
                      <div>
                        <h3 className="text-white font-medium">{t('settings.email.advancedAuthEnabled')}</h3>
                        <p className="text-sm text-bambu-gray">
                          {t('settings.email.advancedAuthEnabledDesc')}
                        </p>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              )}
            {authEnabled && (
            <>
                {/* Session Policy (#1706, adapted) — admin ceiling on the effective
                    session lifetime (our refresh-token TTL). Presets + custom hours,
                    hard-capped at 720h (30d). Read-only for non-settings:update users. */}
                <Card id="card-session-policy" className="scroll-mt-24">
                  <CardHeader>
                    <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                      <Lock className="w-5 h-5 text-bambu-green" />
                      {t('settings.sessionPolicy.title')}
                    </h3>
                  </CardHeader>
                  <CardContent>
                    <p className="text-sm text-bambu-gray mb-4">
                      {t('settings.sessionPolicy.description')}
                    </p>
                    {(() => {
                      const sessionDisabled = !isAdmin || !hasPermission('settings:update');
                      const currentHours = localSettings?.session_max_hours ?? 720;
                      const presets: { hours: number; labelKey: string }[] = [
                        { hours: 24, labelKey: 'settings.sessionPolicy.preset24h' },
                        { hours: 168, labelKey: 'settings.sessionPolicy.preset7d' },
                        { hours: 720, labelKey: 'settings.sessionPolicy.preset30d' },
                      ];
                      return (
                        <>
                          <div className="flex flex-wrap gap-2 mb-4">
                            {presets.map((preset) => (
                              <button
                                key={preset.hours}
                                type="button"
                                disabled={sessionDisabled}
                                onClick={() => updateSetting('session_max_hours', preset.hours)}
                                className={`px-3 py-2 rounded-lg text-sm font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
                                  currentHours === preset.hours
                                    ? 'bg-bambu-green/20 border-bambu-green text-bambu-green'
                                    : 'bg-bambu-dark border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                                }`}
                              >
                                {t(preset.labelKey)}
                              </button>
                            ))}
                          </div>
                          <div className="flex items-center justify-between gap-3">
                            <label htmlFor="session-max-hours-input" className="text-sm text-white">
                              {t('settings.sessionPolicy.customHoursLabel')}
                            </label>
                            <div className="flex items-center gap-1">
                              <NumberInput
                                id="session-max-hours-input"
                                min={1}
                                max={720}
                                step={1}
                                disabled={!isAdmin || !hasPermission('settings:update') || (sessionDisabled)}
                                value={currentHours}
                                onChange={(v) => updateSetting('session_max_hours', v)}
                                integer
                                className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center disabled:opacity-50 disabled:cursor-not-allowed"
                              />
                              <span className="text-bambu-gray text-sm">
                                {t('settings.sessionPolicy.hoursSuffix')}
                              </span>
                            </div>
                          </div>
                          {currentHours > 168 && (
                            <div className="mt-4 flex items-start gap-2 rounded-lg bg-yellow-500/10 border border-yellow-500/30 p-3">
                              <AlertTriangle className="w-5 h-5 text-yellow-500 flex-shrink-0 mt-0.5" />
                              <p className="text-sm text-yellow-200/90">
                                {t('settings.sessionPolicy.warning')}
                              </p>
                            </div>
                          )}
                        </>
                      );
                    })()}
                  </CardContent>
                </Card>

                {/* Current User Card */}
                {user && (
                  <Card id="card-current-user">
                    <CardHeader>
                      <div className="flex items-center justify-between">
                        <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                          <Users className="w-5 h-5 text-bambu-green" />
                          {t('settings.currentUser')}
                        </h3>
                        {user.auth_source !== 'ldap' && (
                        <Button size="sm" variant="ghost" onClick={() => setShowChangePasswordModal(true)}>
                          <Key className="w-4 h-4" />
                          {t('settings.changePassword')}
                        </Button>
                        )}
                      </div>
                    </CardHeader>
                    <CardContent>
                      <div className="flex items-center justify-between">
                        <div>
                          <p className="text-white font-medium text-lg">{user.username}</p>
                          <div className="flex flex-wrap gap-1 mt-2">
                            {user.is_admin && (
                              <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300">
                                {t('settings.admin')}
                              </span>
                            )}
                            {user.groups?.map(group => (
                              <span
                                key={group.id}
                                className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                                  group.name === 'Administrators'
                                    ? 'bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300'
                                    : group.name === 'Operators'
                                    ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300'
                                    : group.name === 'Viewers'
                                    ? 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-300'
                                    : 'bg-gray-500/20 text-gray-300'
                                }`}
                              >
                                {getGroupName(group.name, t)}
                              </span>
                            ))}
                          </div>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                )}

                {/* User List */}
                <Card id="card-users">
                  <CardHeader>
                    <div className="flex items-center justify-between">
                      <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                        <Users className="w-5 h-5 text-bambu-green" />
                        {t('settings.users')}
                      </h3>
                      {hasPermission('users:create') && (
                        <Button
                          size="sm"
                          onClick={() => {
                            setShowCreateUserModal(true);
                            setCreateUserAuthSource('local');
                            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
                          }}
                        >
                          <Plus className="w-4 h-4" />
                          {t('settings.addUser')}
                        </Button>
                      )}
                    </div>
                  </CardHeader>
                  <CardContent>
                    {usersLoading ? (
                      <div className="flex items-center justify-center py-8">
                        <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
                      </div>
                    ) : usersData.length === 0 ? (
                      <p className="text-center text-bambu-gray py-8">{t('settings.noUsersFound')}</p>
                    ) : (
                      <div className="divide-y divide-bambu-dark-tertiary">
                        {usersData.map((userItem) => (
                          <div key={userItem.id} className="py-3 flex items-center justify-between">
                            <div className="flex-1 min-w-0">
                              <p className="text-white font-medium truncate">{userItem.username}</p>
                              <div className="flex flex-wrap gap-1 mt-1">
                                {userItem.auth_source === 'ldap' && (
                                  <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-cyan-100 dark:bg-cyan-500/20 text-cyan-700 dark:text-cyan-300">
                                    LDAP
                                  </span>
                                )}
                                {userItem.is_admin && (
                                  <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300">
                                    {t('settings.admin')}
                                  </span>
                                )}
                                {userItem.groups?.map(group => (
                                  <span
                                    key={group.id}
                                    className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                                      group.name === 'Administrators'
                                        ? 'bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300'
                                        : group.name === 'Operators'
                                        ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300'
                                        : group.name === 'Viewers'
                                        ? 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-300'
                                        : 'bg-gray-500/20 text-gray-300'
                                    }`}
                                  >
                                    {getGroupName(group.name, t)}
                                  </span>
                                ))}
                              </div>
                            </div>
                            <div className="flex items-center gap-1 ml-4">
                              {/* Editing a user is admin-only on the server, though users:update is not. */}
                              {isAdmin && hasPermission('users:update') && (
                                <Button size="sm" variant="ghost" aria-label={`${t('settings.editUser')}: ${userItem.username}`} onClick={() => startEditUser(userItem)}>
                                  <Edit2 className="w-4 h-4" />
                                </Button>
                              )}
                              {hasPermission('users:delete') && userItem.id !== user?.id && (
                                <Button size="sm" variant="ghost" aria-label={`${t('settings.deleteUserTitle')}: ${userItem.username}`} onClick={() => handleDeleteUserClick(userItem.id)}>
                                  <Trash2 className="w-4 h-4" />
                                </Button>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </CardContent>
                </Card>
                <Card id="card-groups">
                  <CardHeader>
                    <div className="flex items-center justify-between">
                      <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                        <Shield className="w-5 h-5 text-bambu-green" />
                        {t('settings.groups')}
                      </h3>
                      {hasPermission('groups:create') && (
                        <Button
                          size="sm"
                          onClick={() => navigate('/groups/new')}
                        >
                          <Plus className="w-4 h-4" />
                          {t('settings.addGroup')}
                        </Button>
                      )}
                    </div>
                  </CardHeader>
                  <CardContent>
                    {groupsLoading ? (
                      <div className="flex items-center justify-center py-8">
                        <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
                      </div>
                    ) : groupsData.length === 0 ? (
                      <p className="text-center text-bambu-gray py-8">{t('settings.noGroupsFound')}</p>
                    ) : (
                      <div className="divide-y divide-bambu-dark-tertiary">
                        {groupsData.map((group) => (
                          <div key={group.id} className="py-3">
                            <div className="flex items-center justify-between">
                              <div className="flex items-center gap-2">
                                <Shield
                                  className={`w-4 h-4 ${
                                    group.name === 'Administrators'
                                      ? 'text-purple-600 dark:text-purple-400'
                                      : group.name === 'Operators'
                                      ? 'text-blue-600 dark:text-blue-400'
                                      : group.name === 'Viewers'
                                      ? 'text-green-600 dark:text-green-400'
                                      : 'text-bambu-gray'
                                  }`}
                                />
                                <span className="text-white font-medium">{getGroupName(group.name, t)}</span>
                                {group.is_system && (
                                  <span className="px-2 py-0.5 rounded text-xs bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400">
                                    {t('settings.systemLabel')}
                                  </span>
                                )}
                              </div>
                              <div className="flex items-center gap-1">
                                {hasPermission('groups:update') && (
                                  <Button size="sm" variant="ghost" onClick={() => navigate(`/groups/${group.id}/edit`)}>
                                    <Edit2 className="w-4 h-4" />
                                  </Button>
                                )}
                                {hasPermission('groups:delete') && !group.is_system && (
                                  <Button size="sm" variant="ghost" onClick={() => setDeleteGroupId(group.id)}>
                                    <Trash2 className="w-4 h-4" />
                                  </Button>
                                )}
                              </div>
                            </div>
                            <p className="text-sm text-bambu-gray ml-6">
                              {getGroupDescription(group.name, group.description, t) || t('settings.noDescription')}
                            </p>
                            <div className="flex items-center gap-4 mt-2 ml-6 text-xs text-bambu-gray">
                              <span>{t('settings.userCount', { count: group.user_count })}</span>
                              <span>{t('settings.permissionCount', { count: group.permissions.length })}</span>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </CardContent>
                </Card>
            </>
          )}
          </div>
          )}

          {/* Email Auth Sub-tab */}
          {sub === 'email' && isAdmin && hasPermission('settings:read') && (
            <div id="page-users-email" className="space-y-4">
              <EmailSettings />
            </div>
          )}

          {sub === 'ldap' && isAdmin && hasPermission('settings:read') && (
            <div id="page-users-ldap" className="space-y-4">
              <LDAPSettings />
            </div>
          )}

          {sub === 'twofa' && (
            <div id="page-users-twofa" className="space-y-4">
              <TwoFactorSettings />
            </div>
          )}

          {sub === 'oidc' && isAdmin && (
            <div id="page-users-oidc" className="space-y-4">
              <Card>
                <CardContent className="space-y-3 p-4">
                  <label className="flex items-start gap-3 cursor-pointer">
                    <input disabled={!isAdmin || !hasPermission('settings:update')}
                      type="checkbox"
                      checked={localSettings.local_login_enabled === false}
                      onChange={(e) => updateSetting('local_login_enabled', !e.target.checked)}
                      className="accent-bambu-green mt-1 h-4 w-4 rounded border-bambu-dark-tertiary bg-bambu-dark-secondary text-bambu-green focus:ring-bambu-green/50 cursor-pointer"
                    />
                    <div>
                      <p className="text-sm font-medium text-white">{t('settings.localLogin.disable')}</p>
                      <p className="text-xs text-bambu-gray mt-0.5">{t('settings.localLogin.disableHint')}</p>
                    </div>
                  </label>
                </CardContent>
              </Card>
              <OIDCProviderSettings />
            </div>
          )}

          {sub === 'printer-access' && isAdmin && <div id="page-users-printer-access" className="space-y-4"><PrinterAccessSettings initialPrinterId={accessPrinterId} /></div>}

          {sub === 'security' && isAdmin && (
            <div id="page-users-security" className="space-y-4">
              <SecurityStatusCard />
            </div>
          )}
        </div>
      {showCreateUserModal && !advancedAuthStatus?.advanced_auth_enabled && (
        <Modal
          onClose={() => {
            setShowCreateUserModal(false);
            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
          }}
          title={t('settings.createUser')}
          icon={<Users className="w-5 h-5 text-bambu-green" />}
          size="md"
        >
          <CardContent>
            {/* Local / LDAP tab toggle — only when LDAP is enabled.
                Upstream Bambuddy #1298. When LDAP tab is active the rest
                of the local-create form is hidden and replaced by the
                directory picker; the picker calls our onSuccess handler
                to close the modal + invalidate the users query. */}
            {isAdmin && hasPermission('users:create') && ldapStatus?.ldap_enabled && (
              <div className="flex gap-2 mb-4 border-b border-bambu-dark-tertiary">
                <button
                  type="button"
                  onClick={() => setCreateUserAuthSource('local')}
                  className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
                    createUserAuthSource === 'local'
                      ? 'border-bambu-green text-white'
                      : 'border-transparent text-bambu-gray hover:text-white'
                  }`}
                >
                  {t('users.modal.tabLocal')}
                </button>
                <button
                  type="button"
                  onClick={() => setCreateUserAuthSource('ldap')}
                  className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
                    createUserAuthSource === 'ldap'
                      ? 'border-bambu-green text-white'
                      : 'border-transparent text-bambu-gray hover:text-white'
                  }`}
                >
                  {t('users.modal.tabLdap')}
                </button>
              </div>
            )}

            {isAdmin && hasPermission('users:create') && createUserAuthSource === 'ldap' ? (
              <LdapUserPicker
                onSuccess={() => {
                  setShowCreateUserModal(false);
                  setCreateUserAuthSource('local');
                  queryClient.invalidateQueries({ queryKey: ['users'] });
                }}
              />
            ) : (
            <>
            <div className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('settings.username')}</label>
                <input
                  type="text"
                  value={userFormData.username}
                  onChange={(e) => setUserFormData({ ...userFormData, username: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('settings.enterUsername')}
                  autoComplete="username"
                />
              </div>
              {/* Email is optional here and required in advanced-auth mode,
                  where the generated password is mailed out. The field was
                  missing entirely even though the form state and the create
                  mutation both already carried it. */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('users.form.email')}</label>
                <input
                  type="email"
                  value={userFormData.email}
                  onChange={(e) => setUserFormData({ ...userFormData, email: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('users.form.emailPlaceholder')}
                  autoComplete="email"
                />
              </div>
              <PasswordField
                label={t('settings.password')}
                value={userFormData.password ?? ''}
                onChange={(password) => setUserFormData({ ...userFormData, password })}
                placeholder={t('settings.enterPassword')}
                showRules
              />
              <PasswordField
                label={t('settings.confirmPassword')}
                value={userFormData.confirmPassword}
                onChange={(confirmPassword) => setUserFormData({ ...userFormData, confirmPassword })}
                placeholder={t('settings.confirmPasswordPlaceholder')}
                mustMatch={userFormData.password ?? ''}
              />
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('settings.groups')}</label>
                <div className="space-y-2 max-h-40 overflow-y-auto p-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg">
                  {groupsData.map(group => (
                    <label
                      key={group.id}
                      className="flex items-center gap-3 px-2 py-1.5 rounded hover:bg-bambu-dark-tertiary cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={userFormData.group_ids.includes(group.id)}
                        onChange={() => toggleUserGroup(group.id)}
                        className="accent-bambu-green w-4 h-4 rounded border-bambu-gray text-bambu-green focus:ring-bambu-green focus:ring-offset-0 bg-bambu-dark"
                      />
                      <span className="text-sm text-white">{getGroupName(group.name, t)}</span>
                      {group.is_system && (
                        <span className="text-xs text-yellow-700 dark:text-yellow-400">{t('settings.systemBadge')}</span>
                      )}
                    </label>
                  ))}
                  {groupsData.length === 0 && (
                    <p className="text-sm text-bambu-gray">{t('settings.noGroupsAvailable')}</p>
                  )}
                </div>
              </div>
            </div>
            {/* The password rules answer for themselves inside PasswordField;
                this covers the fields that are merely still empty. */}
            <SubmitBlockedHint
              missing={[
                ...(!userFormData.username ? [t('settings.username')] : []),
                ...(!userFormData.password ? [t('settings.password')] : []),
              ]}
            />
            <div className="mt-2 flex justify-end gap-3">
              <Button
                variant="secondary"
                onClick={() => {
                  setShowCreateUserModal(false);
                  setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
                }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={handleCreateUser}
                disabled={createUserMutation.isPending || !userFormData.username || !userFormData.password || userFormData.password !== userFormData.confirmPassword || !isPasswordValid(userFormData.password)}
              >
                {createUserMutation.isPending ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" />
                    {t('settings.creating')}
                  </>
                ) : (
                  <>
                    <Plus className="w-4 h-4" />
                    {t('settings.createUser')}
                  </>
                )}
              </Button>
            </div>
            </>
            )}
          </CardContent>
        </Modal>
      )}
      {showCreateUserModal && advancedAuthStatus?.advanced_auth_enabled && (
        <CreateUserAdvancedAuthModal
          formData={userFormData}
          setFormData={setUserFormData}
          groups={groupsData}
          onClose={() => {
            setShowCreateUserModal(false);
            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
          }}
          onCreate={handleCreateUser}
          isCreating={createUserMutation.isPending}
          isCreateButtonDisabled={createUserMutation.isPending || !userFormData.username || !userFormData.email}
          missingFields={[
            ...(!userFormData.username ? [t('users.form.username')] : []),
            ...(!userFormData.email ? [t('users.form.email') || 'Email'] : []),
          ]}
        />
      )}
      {showEditUserModal && editingUserId !== null && (
        <Modal
          onClose={() => {
            setShowEditUserModal(false);
            setEditingUserId(null);
            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
          }}
          title={t('settings.editUser')}
          icon={<Edit2 className="w-5 h-5 text-bambu-green" />}
          size="md"
        >
          <CardContent>
            <div className="space-y-4">
              {/* Username Field */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">
                  {t('settings.username')} {advancedAuthStatus?.advanced_auth_enabled && <span className="text-red-700 dark:text-red-400">*</span>}
                </label>
                <input
                  type="text"
                  value={userFormData.username}
                  onChange={(e) => setUserFormData({ ...userFormData, username: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('settings.enterUsername')}
                  autoComplete="username"
                />
              </div>

              {/* Email Field */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">
                  {t('users.form.email') || 'Email'} {advancedAuthStatus?.advanced_auth_enabled ? <span className="text-red-700 dark:text-red-400">*</span> : <span className="text-bambu-gray font-normal">({t('users.form.optional') || 'optional'})</span>}
                </label>
                <input
                  type="email"
                  value={userFormData.email}
                  onChange={(e) => setUserFormData({ ...userFormData, email: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('users.form.emailPlaceholder') || 'user@example.com'}
                  required={advancedAuthStatus?.advanced_auth_enabled}
                />
              </div>

              {/* Password Fields - only show when Advanced Auth is disabled */}
              {!advancedAuthStatus?.advanced_auth_enabled && (
                <>
                  {/* Blank means "keep the current password", so the rules
                      only speak once something has been typed — which is what
                      PasswordField does with an empty value. */}
                  <PasswordField
                    label={`${t('users.form.password') || 'Password'} (${t('users.form.leaveBlankToKeep') || 'leave blank to keep current'})`}
                    value={userFormData.password ?? ''}
                    onChange={(password) => setUserFormData({ ...userFormData, password, confirmPassword: '' })}
                    placeholder={t('settings.enterNewPassword')}
                    showRules
                  />
                  {userFormData.password && (
                    <PasswordField
                      label={t('settings.confirmPassword')}
                      value={userFormData.confirmPassword}
                      onChange={(confirmPassword) => setUserFormData({ ...userFormData, confirmPassword })}
                      placeholder={t('settings.confirmNewPassword')}
                      mustMatch={userFormData.password ?? ''}
                    />
                  )}
                </>
              )}

              {/* Info box about auto-generated password when Advanced Auth is enabled */}
              {advancedAuthStatus?.advanced_auth_enabled && (
                <div className="bg-bambu-dark-secondary/50 border border-bambu-green/20 rounded-lg p-3 space-y-3">
                  <p className="text-sm text-bambu-gray">
                    {t('users.form.passwordManagedByAdvancedAuth') || 'Password is managed by Advanced Authentication. Use "Reset Password" to send a new password to the user via email.'}
                  </p>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => editingUserId && resetPasswordMutation.mutate(editingUserId)}
                    disabled={resetPasswordMutation.isPending || !userFormData.email}
                    className="w-full"
                  >
                    {resetPasswordMutation.isPending ? (
                      <>
                        <Loader2 className="w-4 h-4 animate-spin" />
                        {t('users.form.resettingPassword') || 'Resetting Password...'}
                      </>
                    ) : (
                      <>
                        <RotateCcw className="w-4 h-4" />
                        {t('users.form.resetPassword') || 'Reset Password'}
                      </>
                    )}
                  </Button>
                </div>
              )}

              {/* Groups Field */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('users.form.groups') || 'Groups'}</label>
                <div className="space-y-2 max-h-40 overflow-y-auto p-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg">
                  {groupsData.map(group => (
                    <label
                      key={group.id}
                      className="flex items-center gap-3 px-2 py-1.5 rounded hover:bg-bambu-dark-tertiary cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={userFormData.group_ids.includes(group.id)}
                        onChange={() => toggleUserGroup(group.id)}
                        className="accent-bambu-green w-4 h-4 rounded border-bambu-gray text-bambu-green focus:ring-bambu-green focus:ring-offset-0 bg-bambu-dark"
                      />
                      <span className="text-sm text-white">{getGroupName(group.name, t)}</span>
                      {group.is_system && (
                        <span className="text-xs text-yellow-700 dark:text-yellow-400">({t('users.system') || 'System'})</span>
                      )}
                    </label>
                  ))}
                </div>
              </div>
            </div>
            <SubmitBlockedHint
              missing={[
                ...(!userFormData.username ? [t('users.form.username')] : []),
                ...(advancedAuthStatus?.advanced_auth_enabled && !userFormData.email
                  ? [t('users.form.email') || 'Email']
                  : []),
              ]}
            />
            <div className="mt-2 flex justify-end gap-3">
              <Button
                variant="secondary"
                onClick={() => {
                  setShowEditUserModal(false);
                  setEditingUserId(null);
                  setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
                }}
              >
                {t('users.modal.cancel') || 'Cancel'}
              </Button>
              <Button
                onClick={() => handleUpdateUser(editingUserId)}
                disabled={
                  updateUserMutation.isPending ||
                  !userFormData.username ||
                  (advancedAuthStatus?.advanced_auth_enabled && !userFormData.email) ||
                  Boolean(!advancedAuthStatus?.advanced_auth_enabled && userFormData.password && (userFormData.password !== userFormData.confirmPassword || !isPasswordValid(userFormData.password)))
                }
              >
                {updateUserMutation.isPending ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" />
                    {t('users.modal.saving') || 'Saving...'}
                  </>
                ) : (
                  <>
                    <Save className="w-4 h-4" />
                    {t('users.modal.saveChanges') || 'Save Changes'}
                  </>
                )}
              </Button>
            </div>
          </CardContent>
        </Modal>
      )}
      {deleteUserId !== null && (
        <Modal
          onClose={() => {
            setDeleteUserId(null);
            setDeleteUserItemCounts(null);
          }}
          hideClose
          ariaLabel={t('settings.deleteUserTitle')}
          size="md"
        >
          <CardHeader>
            <div className="flex items-center gap-2 text-red-700 dark:text-red-400">
              <Trash2 className="w-5 h-5" />
              <h3 className="text-lg font-semibold">{t('settings.deleteUserTitle')}</h3>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            {deleteUserLoading ? (
              <div className="flex items-center justify-center py-4">
                <div className="animate-spin rounded-full h-6 w-6 border-2 border-bambu-green border-t-transparent" />
              </div>
            ) : deleteUserItemCounts && (deleteUserItemCounts.archives + deleteUserItemCounts.queue_items + deleteUserItemCounts.library_files + deleteUserItemCounts.auto_queue_items > 0) ? (
              <>
                <p className="text-white">{t('settings.userHasCreated')}</p>
                <ul className="list-disc list-inside text-bambu-gray space-y-1">
                  {deleteUserItemCounts.archives > 0 && (
                    <li>{t('settings.userArchiveCount', { count: deleteUserItemCounts.archives })}</li>
                  )}
                  {deleteUserItemCounts.queue_items > 0 && (
                    <li>{t('settings.userQueueItemCount', { count: deleteUserItemCounts.queue_items })}</li>
                  )}
                  {deleteUserItemCounts.library_files > 0 && (
                    <li>{t('settings.userLibraryFileCount', { count: deleteUserItemCounts.library_files })}</li>
                  )}
                </ul>
                {deleteUserItemCounts.auto_queue_items > 0 && <p className="text-bambu-gray text-sm">{t('settings.userAutoQueueCount', { count: deleteUserItemCounts.auto_queue_items })}</p>}
                <p className="text-bambu-gray text-sm">{t('settings.userItemsQuestion')}</p>
                <div className="flex flex-col gap-2">
                  <Button
                    variant="danger"
                    onClick={() => deleteUserMutation.mutate({ id: deleteUserId, deleteItems: true })}
                    disabled={deleteUserMutation.isPending}
                    className="justify-center"
                  >
                    {t('settings.deleteUserAndItems')}
                  </Button>
                  <Button
                    variant="secondary"
                    onClick={() => deleteUserMutation.mutate({ id: deleteUserId, deleteItems: false })}
                    disabled={deleteUserMutation.isPending}
                    className="justify-center"
                  >
                    {t('settings.deleteUserKeepItems')}
                  </Button>
                  <Button
                    variant="ghost"
                    onClick={() => {
                      setDeleteUserId(null);
                      setDeleteUserItemCounts(null);
                    }}
                    disabled={deleteUserMutation.isPending}
                    className="justify-center"
                  >
                    {t('common.cancel')}
                  </Button>
                </div>
              </>
            ) : (
              <>
                <p className="text-white">{t('settings.deleteUserConfirm')}</p>
                <p className="text-bambu-gray text-sm">{t('settings.actionCannotBeUndone')}</p>
                <div className="flex gap-2 justify-end">
                  <Button
                    variant="ghost"
                    onClick={() => {
                      setDeleteUserId(null);
                      setDeleteUserItemCounts(null);
                    }}
                    disabled={deleteUserMutation.isPending}
                  >
                    {t('common.cancel')}
                  </Button>
                  <Button
                    variant="danger"
                    onClick={() => deleteUserMutation.mutate({ id: deleteUserId, deleteItems: false })}
                    disabled={deleteUserMutation.isPending}
                  >
                    {t('settings.deleteUserTitle')}
                  </Button>
                </div>
              </>
            )}
          </CardContent>
        </Modal>
      )}
      {deleteGroupId !== null && (
        <ConfirmModal
          title={t('settings.deleteGroupTitle')}
          message={t('settings.deleteGroupMessage')}
          confirmText={t('settings.deleteGroup')}
          variant="danger"
          onConfirm={() => {
            deleteGroupMutation.mutate(deleteGroupId);
            setDeleteGroupId(null);
          }}
          onCancel={() => setDeleteGroupId(null)}
        />
      )}
      {showChangePasswordModal && (
        <Modal
          onClose={() => {
            setShowChangePasswordModal(false);
            setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
          }}
          title={t('settings.changePassword')}
          icon={<Key className="w-5 h-5 text-bambu-green" />}
          size="md"
        >
          <CardContent>
            <div className="space-y-4">
              <PasswordField
                label={t('changePassword.currentPassword')}
                value={changePasswordData.currentPassword}
                onChange={(currentPassword) => setChangePasswordData({ ...changePasswordData, currentPassword })}
                placeholder={t('settings.enterCurrentPassword')}
                autoComplete="current-password"
              />
              <PasswordField
                label={t('changePassword.newPassword')}
                value={changePasswordData.newPassword}
                onChange={(newPassword) => setChangePasswordData({ ...changePasswordData, newPassword })}
                placeholder={t('settings.enterNewPassword')}
                showRules
              />
              <PasswordField
                label={t('changePassword.confirmPassword')}
                value={changePasswordData.confirmPassword}
                onChange={(confirmPassword) => setChangePasswordData({ ...changePasswordData, confirmPassword })}
                placeholder={t('settings.confirmNewPassword')}
                mustMatch={changePasswordData.newPassword}
              />
            </div>
            <div className="mt-4 flex justify-end gap-3">
              <Button
                variant="secondary"
                onClick={() => {
                  setShowChangePasswordModal(false);
                  setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
                }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={async () => {
                  if (changePasswordData.newPassword !== changePasswordData.confirmPassword) {
                    showToast(t('settings.toast.passwordsDoNotMatch'), 'error');
                    return;
                  }
                  const ruleKey = checkPasswordComplexity(changePasswordData.newPassword);
                  if (ruleKey) {
                    showToast(t(ruleKey), 'error');
                    return;
                  }
                  setChangePasswordLoading(true);
                  try {
                    await api.changePassword(changePasswordData.currentPassword, changePasswordData.newPassword);
                    showToast(t('settings.toast.passwordChanged'), 'success');
                    setShowChangePasswordModal(false);
                    setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
                  } catch (error: unknown) {
                    const message = error instanceof Error ? error.message : t('changePassword.failed');
                    showToast(message, 'error');
                  } finally {
                    setChangePasswordLoading(false);
                  }
                }}
                disabled={changePasswordLoading || !changePasswordData.currentPassword || !changePasswordData.newPassword || changePasswordData.newPassword !== changePasswordData.confirmPassword || !isPasswordValid(changePasswordData.newPassword)}
              >
                {changePasswordLoading ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" />
                    {t('settings.changing')}
                  </>
                ) : (
                  <>
                    <Key className="w-4 h-4" />
                    {t('settings.changePassword')}
                  </>
                )}
              </Button>
            </div>
          </CardContent>
        </Modal>
      )}
    </>
  );
}
