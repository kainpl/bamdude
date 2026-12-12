import { useState, useMemo, useCallback } from 'react';
import { useParams, useNavigate } from 'react-router';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, Save, Loader2, Search, Check, Minus, Shield, AlertTriangle } from 'lucide-react';
import { api } from '../api/client';
import { ADMIN_ONLY_PERMISSIONS } from '../utils/adminOnlyPermissions';
import type { FilamentRule, FilamentRuleMode, GroupCreate, GroupUpdate, Permission, PermissionCategory } from '../api/client';
import { Button } from '../components/Button';
import { LoadingBlock } from '../components/LoadingBlock';
import { Card } from '../components/Card';
import { FilamentAccessCard } from '../components/FilamentAccessCard';
import { useToast } from '../contexts/ToastContext';
import { getPermissionCategoryName, getPermissionLabel } from '../utils/permissionI18n';

export function GroupEditPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const isEditing = Boolean(id);

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [permissions, setPermissions] = useState<Permission[]>([]);
  const [search, setSearch] = useState('');
  const [initialized, setInitialized] = useState(false);
  // N52: filament access. ``filamentRulesToSave`` is the list with a typed, not yet added rule.
  const [restrictFilaments, setRestrictFilaments] = useState(false);
  const [filamentMode, setFilamentMode] = useState<FilamentRuleMode>('block');
  const [filamentRules, setFilamentRules] = useState<FilamentRule[]>([]);
  const [filamentRulesToSave, setFilamentRulesToSave] = useState<FilamentRule[]>([]);
  const onPendingRulesChange = useCallback((rules: FilamentRule[]) => setFilamentRulesToSave(rules), []);

  const { data: groupData, isLoading: groupLoading } = useQuery({
    queryKey: ['group', id],
    queryFn: () => api.getGroup(Number(id)),
    enabled: isEditing,
  });

  const { data: permissionsData, isLoading: permissionsLoading } = useQuery({
    queryKey: ['permissions'],
    queryFn: () => api.getPermissions(),
  });

  // Initialize form from fetched group data (once)
  if (isEditing && groupData && !initialized) {
    setName(groupData.name);
    setDescription(groupData.description || '');
    setPermissions(groupData.permissions);
    setRestrictFilaments(groupData.restrict_filaments ?? false);
    setFilamentMode(groupData.filament_rule_mode ?? 'block');
    setFilamentRules(groupData.filament_rules ?? []);
    setFilamentRulesToSave(groupData.filament_rules ?? []);
    setInitialized(true);
  }

  const isAdministrators = isEditing && groupData?.name === 'Administrators';

  const createMutation = useMutation({
    mutationFn: (data: GroupCreate) => api.createGroup(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      queryClient.invalidateQueries({ queryKey: ['group'] });
      showToast(t('groups.toast.created'));
      navigate('/settings?tab=users');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const updateMutation = useMutation({
    mutationFn: (data: GroupUpdate) => api.updateGroup(Number(id), data),
    onSuccess: (updatedGroup) => {
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      // Prime the single-group detail cache with the PATCH response body so
      // reopening the editor within the 60s default staleTime shows the
      // newly-saved permissions instead of the stale pre-update snapshot
      // (#1083). `setQueryData` alone is enough — invalidating ['group', id]
      // here would trigger an immediate background refetch that could race
      // with / overwrite this primed value in test environments where the
      // GET handler is a static mock; in production the server's GET would
      // match this payload anyway.
      if (updatedGroup) {
        queryClient.setQueryData(['group', id], updatedGroup);
      }
      showToast(t('groups.toast.updated'));
      navigate('/settings?tab=users');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const isSaving = createMutation.isPending || updateMutation.isPending;

  const handleSave = () => {
    if (!name.trim()) {
      showToast(t('groups.toast.enterGroupName'), 'error');
      return;
    }
    // Administrators is never limited: its editor sends no filament access at all.
    const filamentAccess = isAdministrators
      ? {}
      : { restrict_filaments: restrictFilaments, filament_rule_mode: filamentMode, filament_rules: filamentRulesToSave };
    if (isEditing) {
      updateMutation.mutate({
        name: name !== groupData?.name ? name : undefined,
        description,
        permissions,
        ...filamentAccess,
      });
    } else {
      createMutation.mutate({
        name,
        description: description || undefined,
        permissions,
        ...filamentAccess,
      });
    }
  };

  const togglePermission = (perm: Permission) => {
    setPermissions((prev) =>
      prev.includes(perm) ? prev.filter((p) => p !== perm) : [...prev, perm]
    );
  };

  const toggleCategoryPermissions = (category: PermissionCategory, checked: boolean) => {
    const categoryPerms = category.permissions.map((p) => p.value);
    setPermissions((prev) => {
      const otherPerms = prev.filter((p) => !categoryPerms.includes(p));
      return checked ? [...otherPerms, ...categoryPerms] : otherPerms;
    });
  };

  const isCategoryFullySelected = (category: PermissionCategory) =>
    category.permissions.every((p) => permissions.includes(p.value));

  const isCategoryPartiallySelected = (category: PermissionCategory) => {
    const count = category.permissions.filter((p) => permissions.includes(p.value)).length;
    return count > 0 && count < category.permissions.length;
  };

  const selectAll = () => {
    if (permissionsData) {
      setPermissions(permissionsData.all_permissions);
    }
  };

  const clearAll = () => {
    setPermissions([]);
  };

  const searchLower = search.toLowerCase();

  const filteredCategories = useMemo(() => {
    if (!permissionsData) return [];
    if (!searchLower) return permissionsData.categories;
    return permissionsData.categories
      .map((cat) => ({
        ...cat,
        permissions: cat.permissions.filter((p) =>
          p.label.toLowerCase().includes(searchLower)
        ),
      }))
      .filter((cat) => cat.permissions.length > 0);
  }, [permissionsData, searchLower]);

  const totalPermissions = permissionsData?.all_permissions.length ?? 0;

  // ⚠️ Header first, and the back button with it. Waiting used to replace the
  // whole editor, so a slow permission list left no way out of the page but the
  // browser's own Back.
  const pageHeader = (
      <div className="flex items-center gap-3">
        <button
          onClick={() => navigate('/settings?tab=users')}
          className="p-2 rounded-lg hover:bg-bambu-dark-tertiary text-bambu-gray hover:text-white transition-colors"
        >
          <ArrowLeft className="w-5 h-5" />
        </button>
        <h1 className="text-xl font-bold text-white">
          {isEditing ? t('groups.editor.title') : t('groups.editor.createTitle')}
        </h1>
      </div>
  );

  if (groupLoading || permissionsLoading) {
    return (
      <div className="space-y-4 max-w-5xl mx-auto">
        {pageHeader}
        <LoadingBlock label={t('common.loading')} />
      </div>
    );
  }

  return (
    <div className="space-y-4 max-w-5xl mx-auto">
      {pageHeader}

      {/* System group warning */}
      {isEditing && groupData?.is_system && (
        <div className="flex items-center gap-3 px-4 py-3 rounded-lg bg-yellow-50 dark:bg-yellow-500/10 border border-yellow-300 dark:border-yellow-500/20 text-yellow-700 dark:text-yellow-400 text-sm">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          {t('groups.form.systemGroupWarning')}
        </div>
      )}

      {/* Name + Description */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label className="block text-sm font-medium text-white mb-2">{t('groups.form.groupName')}</label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            disabled={isEditing && groupData?.is_system}
            className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors disabled:opacity-50"
            placeholder={t('groups.form.groupNamePlaceholder')}
          />
        </div>
        <div>
          <label className="block text-sm font-medium text-white mb-2">{t('groups.form.description')}</label>
          <input
            type="text"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
            placeholder={t('groups.form.descriptionPlaceholder')}
          />
        </div>
      </div>

      {/* N52: filament access */}
      <FilamentAccessCard
        enabled={restrictFilaments}
        mode={filamentMode}
        rules={filamentRules}
        disabled={isAdministrators}
        onChange={({ enabled, mode, rules }) => {
          setRestrictFilaments(enabled);
          setFilamentMode(mode);
          setFilamentRules(rules);
        }}
        onPendingRulesChange={onPendingRulesChange}
      />

      {/* Toolbar */}
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div className="flex items-center gap-3">
          <span className="text-sm text-bambu-gray">
            {t('groups.editor.permissionsSelected', { count: permissions.length })} / {totalPermissions}
          </span>
          <Button size="sm" variant="ghost" onClick={selectAll}>
            {t('groups.editor.selectAll')}
          </Button>
          <Button size="sm" variant="ghost" onClick={clearAll}>
            {t('groups.editor.clearAll')}
          </Button>
        </div>
        <div className="relative">
          <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={t('groups.editor.search')}
            className="pl-9 pr-4 py-2 text-sm bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors w-64"
          />
        </div>
      </div>

      {/* Permission grid */}
      {filteredCategories.length === 0 ? (
        <div className="text-center py-12 text-bambu-gray">
          {t('groups.editor.noResults')}
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {filteredCategories.map((category) => {
            // Use the full (unfiltered) category for selection logic
            const fullCategory = permissionsData!.categories.find((c) => c.name === category.name)!;
            const selectedCount = fullCategory.permissions.filter((p) => permissions.includes(p.value)).length;
            const totalCount = fullCategory.permissions.length;
            const fullySelected = isCategoryFullySelected(fullCategory);
            const partiallySelected = isCategoryPartiallySelected(fullCategory);

            return (
              <Card key={category.name}>
                <div className="sticky top-(--app-top) z-10 flex items-center justify-between px-4 py-3 bg-bambu-dark-secondary border-b border-bambu-dark-tertiary rounded-t-xl">
                  <div className="flex items-center gap-3">
                    <button
                      type="button"
                      onClick={() => toggleCategoryPermissions(fullCategory, !fullySelected)}
                      className={`w-5 h-5 rounded border flex items-center justify-center transition-colors shrink-0 ${
                        fullySelected
                          ? 'bg-bambu-green border-bambu-green'
                          : partiallySelected
                          ? 'bg-bambu-green/50 border-bambu-green'
                          : 'border-bambu-gray hover:border-white'
                      }`}
                    >
                      {fullySelected && <Check className="w-3 h-3 text-black" strokeWidth={3} />}
                      {partiallySelected && !fullySelected && <Minus className="w-3 h-3 text-white" />}
                    </button>
                    <Shield className="w-4 h-4 text-bambu-gray shrink-0" />
                    <span className="text-white font-medium text-sm">{getPermissionCategoryName(category.name, t)}</span>
                  </div>
                  <span className="text-xs text-bambu-gray tabular-nums">
                    {selectedCount}/{totalCount}
                  </span>
                </div>
                <div className="p-3 space-y-1">
                  {category.permissions.map((perm) => (
                    <label
                      key={perm.value}
                      className="flex items-center gap-3 px-2 py-1.5 rounded hover:bg-bambu-dark-secondary cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={permissions.includes(perm.value)}
                        onChange={() => togglePermission(perm.value)}
                        className="accent-bambu-green w-4 h-4 shrink-0 rounded border-bambu-gray text-bambu-green focus:ring-bambu-green focus:ring-offset-0 bg-bambu-dark-secondary"
                      />
                      <span className="flex flex-col">
                        <span className="text-sm text-bambu-gray">{getPermissionLabel(perm.label, t)}</span>
                        {perm.value === 'websocket:connect' && (
                          <span className="text-xs text-bambu-gray/60">
                            {t('groups.editor.websocketHint')}
                          </span>
                        )}
                        {ADMIN_ONLY_PERMISSIONS.has(perm.value) && (
                          <span className="text-xs text-bambu-gray/60">
                            {t('groups.editor.adminOnlyHint')}
                          </span>
                        )}
                      </span>
                    </label>
                  ))}
                </div>
              </Card>
            );
          })}
        </div>
      )}

      {/* Spacer for fixed bottom bar */}
      <div className="h-16" />

      {/* Fixed bottom bar */}
      <div className="fixed bottom-0 left-0 right-0 z-20 px-4 py-3 bg-bambu-dark-secondary border-t border-bambu-dark-tertiary flex items-center justify-center gap-3">
        <Button variant="secondary" onClick={() => navigate('/settings?tab=users')}>
          {t('common.cancel')}
        </Button>
        <Button onClick={handleSave} disabled={isSaving || !name.trim()}>
          {isSaving ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              {t('common.saving')}
            </>
          ) : (
            <>
              <Save className="w-4 h-4" />
              {t('common.save')}
            </>
          )}
        </Button>
      </div>
    </div>
  );
}
