/**
 * The farm's causes: added, renamed, moved to another category, marked
 * planned, scoped to printer models or to Swap Mode printers, archived and
 * restored. A cause is never deleted — the records that name it keep it, and an
 * archived one is simply no longer offered. A scoped cause is offered only for
 * the printers it fits; the server decides which those are.
 */
import { useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Archive, ArchiveRestore, Plus } from 'lucide-react';
import { api, macrosApi, type DowntimeCause, type DowntimeCauseCategory } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { Card, CardContent } from '../Card';
import { Button } from '../Button';
import { Select } from '../Select';
import { PrinterModelsField } from '../PrinterModelsField';
import { CAUSE_CATEGORIES, DOWNTIME_FIELD, byCategory } from './causes';

const NAME_MAX = 120;

/** No model left is every model, as the server stores it. */
const modelsOrEvery = (models: string[]) => (models.length > 0 ? models : ['*']);

function CauseName({ cause, disabled, onSave }: { cause: DowntimeCause; disabled: boolean; onSave: (name: string) => void }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(cause.name);
  const [seen, setSeen] = useState(cause.name);
  if (seen !== cause.name) {
    setSeen(cause.name);
    setDraft(cause.name);
  }
  const commit = () => {
    const next = draft.trim();
    if (!next) {
      setDraft(cause.name);
      return;
    }
    if (next !== cause.name) onSave(next);
  };
  const onKey = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      commit();
    }
  };
  return (
    <input
      type="text"
      value={draft}
      maxLength={NAME_MAX}
      disabled={disabled}
      aria-label={t('downtime.causes.name')}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={onKey}
      className="min-w-0 flex-1 rounded border border-transparent bg-transparent px-1 py-0.5 text-sm text-white hover:border-bambu-dark-tertiary focus:border-bambu-green focus:outline-none disabled:opacity-60"
    />
  );
}

export function CausesEditor() {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canEdit = hasPermission('maintenance:update');
  const canCreate = hasPermission('maintenance:create');
  const [showArchived, setShowArchived] = useState(false);
  const [name, setName] = useState('');
  const [category, setCategory] = useState<DowntimeCauseCategory>('other');
  const [planned, setPlanned] = useState(false);
  const [models, setModels] = useState<string[]>(['*']);
  const [swapOnly, setSwapOnly] = useState(false);

  const { data: macroMeta } = useQuery({ queryKey: ['macroMeta'], queryFn: macrosApi.getMacroMeta });
  const modelNames = macroMeta?.printer_models;

  const { data: causes, isLoading } = useQuery({
    queryKey: ['downtime', 'causes', 'all'],
    queryFn: () => api.getDowntimeCauses(true),
  });

  const refresh = () => void queryClient.invalidateQueries({ queryKey: ['downtime', 'causes'] });

  const create = useMutation({
    mutationFn: () =>
      api.createDowntimeCause({ name: name.trim(), category, planned, printer_models: models, swap_mode_only: swapOnly }),
    onSuccess: () => {
      setName('');
      setPlanned(false);
      setModels(['*']);
      setSwapOnly(false);
      refresh();
      showToast(t('downtime.causes.created'), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });
  const update = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Parameters<typeof api.updateDowntimeCause>[1] }) =>
      api.updateDowntimeCause(id, data),
    onSuccess: refresh,
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const all = causes ?? [];
  const groups = byCategory(showArchived ? all : all.filter((cause) => !cause.is_archived));

  return (
    <Card>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-semibold text-white">{t('downtime.causes.title')}</h2>
          <label className="flex items-center gap-2 text-sm text-bambu-gray">
            <input
              type="checkbox"
              checked={showArchived}
              onChange={(e) => setShowArchived(e.target.checked)}
              className="accent-bambu-green"
            />
            {t('downtime.causes.showArchived')}
          </label>
        </div>
        <p className="text-sm text-bambu-gray">{t('downtime.causes.intro')}</p>

        {canCreate && (
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (name.trim()) create.mutate();
            }}
          >
            <div className="min-w-[12rem] flex-1 space-y-1">
              <label htmlFor="downtime-cause-name" className="block text-xs text-bambu-gray">{t('downtime.causes.newName')}</label>
              <input
                id="downtime-cause-name"
                type="text"
                value={name}
                maxLength={NAME_MAX}
                onChange={(e) => setName(e.target.value)}
                className={DOWNTIME_FIELD}
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="downtime-cause-category" className="block text-xs text-bambu-gray">{t('downtime.causes.category')}</label>
              <Select
                id="downtime-cause-category"
                size="md"
                value={category}
                onChange={(e) => setCategory(e.target.value as DowntimeCauseCategory)}
              >
                {CAUSE_CATEGORIES.map((c) => (
                  <option key={c} value={c}>{t(`downtime.categories.${c}`)}</option>
                ))}
              </Select>
            </div>
            <label className="flex h-9 items-center gap-2 text-sm text-bambu-gray" data-hint={t('downtime.causes.plannedHint')}>
              <input type="checkbox" checked={planned} onChange={(e) => setPlanned(e.target.checked)} className="accent-bambu-green" />
              {t('downtime.causes.planned')}
            </label>
            <Button type="submit" disabled={!name.trim() || create.isPending}>
              <Plus className="w-4 h-4" />
              {t('downtime.causes.add')}
            </Button>
            <div className="flex w-full flex-wrap items-start gap-3">
              <div className="min-w-[12rem] flex-1 space-y-1">
                <label htmlFor="downtime-cause-models" className="block text-xs text-bambu-gray">{t('maintenance.printerModels')}</label>
                <PrinterModelsField
                  id="downtime-cause-models"
                  value={models}
                  onChange={(next) => setModels(modelsOrEvery(next))}
                  models={modelNames}
                />
              </div>
              <label className="mt-5 flex items-center gap-2 text-sm text-bambu-gray" data-hint={t('downtime.causes.swapOnlyHint')}>
                <input type="checkbox" checked={swapOnly} onChange={(e) => setSwapOnly(e.target.checked)} className="accent-bambu-green" />
                {t('downtime.causes.swapOnly')}
              </label>
            </div>
          </form>
        )}

        {isLoading ? (
          <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
        ) : groups.length === 0 ? (
          <p className="text-sm text-bambu-gray">{t('downtime.causes.empty')}</p>
        ) : (
          <div className="space-y-4">
            {groups.map((group) => (
              <section key={group.category} className="space-y-1">
                <h3 className="text-xs font-medium uppercase tracking-wide text-bambu-gray">
                  {t(`downtime.categories.${group.category}`)}
                </h3>
                <ul className="divide-y divide-bambu-dark-tertiary/50 rounded-lg border border-bambu-dark-tertiary">
                  {group.causes.map((cause) => (
                    <li key={cause.id} data-testid={`downtime-cause-${cause.id}`} className="flex flex-wrap items-center gap-2 px-3 py-2">
                      <CauseName
                        cause={cause}
                        disabled={!canEdit || update.isPending}
                        onSave={(value) => update.mutate({ id: cause.id, data: { name: value } })}
                      />
                      {cause.is_archived && <span className="text-xs text-bambu-gray">{t('downtime.causes.archived')}</span>}
                      <Select
                        size="sm"
                        aria-label={t('downtime.causes.category')}
                        value={cause.category}
                        disabled={!canEdit || update.isPending}
                        onChange={(e) => update.mutate({ id: cause.id, data: { category: e.target.value as DowntimeCauseCategory } })}
                      >
                        {CAUSE_CATEGORIES.map((c) => (
                          <option key={c} value={c}>{t(`downtime.categories.${c}`)}</option>
                        ))}
                      </Select>
                      <label className="flex items-center gap-1.5 text-xs text-bambu-gray" data-hint={t('downtime.causes.plannedHint')}>
                        <input
                          type="checkbox"
                          checked={cause.planned}
                          disabled={!canEdit || update.isPending}
                          onChange={(e) => update.mutate({ id: cause.id, data: { planned: e.target.checked } })}
                          className="accent-bambu-green"
                        />
                        {t('downtime.causes.planned')}
                      </label>
                      <label className="flex items-center gap-1.5 text-xs text-bambu-gray" data-hint={t('downtime.causes.swapOnlyHint')}>
                        <input
                          type="checkbox"
                          checked={cause.swap_mode_only}
                          disabled={!canEdit || update.isPending}
                          onChange={(e) => update.mutate({ id: cause.id, data: { swap_mode_only: e.target.checked } })}
                          className="accent-bambu-green"
                        />
                        {t('downtime.causes.swapOnly')}
                      </label>
                      {canEdit && (
                        <button
                          type="button"
                          disabled={update.isPending}
                          onClick={() => update.mutate({ id: cause.id, data: { is_archived: !cause.is_archived } })}
                          aria-label={cause.is_archived ? t('downtime.causes.unarchive') : t('downtime.causes.archive')}
                          data-hint={cause.is_archived ? t('downtime.causes.unarchive') : t('downtime.causes.archive')}
                          className="rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-50"
                        >
                          {cause.is_archived ? <ArchiveRestore className="w-4 h-4" /> : <Archive className="w-4 h-4" />}
                        </button>
                      )}
                      <div className="w-full">
                        <PrinterModelsField
                          size="sm"
                          value={cause.printer_models}
                          onChange={(next) => update.mutate({ id: cause.id, data: { printer_models: modelsOrEvery(next) } })}
                          models={modelNames}
                          disabled={!canEdit || update.isPending}
                          ariaLabel={t('downtime.causes.modelsOf', { name: cause.name })}
                        />
                      </div>
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
