/**
 * A spare-part group: its name, unit, «installed in a printer», its kind (a
 * part, an accessory, an AMS), the basis its life is counted in (none = no
 * life) and its characteristics, in order. A new group is sent whole; an existing one is
 * changed field by field — a characteristic renamed, made numeric, added, or
 * removed while no item has a value for it (the server refuses otherwise).
 * A group that was used is archived, never deleted.
 */
import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Archive, ArchiveRestore, Boxes, Plus, Trash2 } from 'lucide-react';
import {
  api,
  type SparePartCharacteristic,
  type SparePartGroup,
  type SparePartKind,
  type WearBasis,
} from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Modal } from '../Modal';
import { Button } from '../Button';
import { Select } from '../Select';
import { DOWNTIME_FIELD } from '../downtime/causes';

const LABEL = 'block text-sm text-bambu-gray';
const MAX_CHARACTERISTICS = 10;
const UNIT_KEYS = ['pcs', 'm', 'g', 'ml'] as const;
const KINDS: SparePartKind[] = ['part', 'accessory', 'ams'];
const BASES: WearBasis[] = ['hours', 'prints', 'grams'];

interface Draft {
  name: string;
  numeric: boolean;
}

function UnitField({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-1">
      <label htmlFor="spare-group-unit" className={LABEL}>{t('spareParts.group.unit')}</label>
      <input
        id="spare-group-unit"
        type="text"
        value={value}
        maxLength={16}
        list="spare-group-units"
        placeholder={t('spareParts.group.unitHint')}
        onChange={(e) => onChange(e.target.value)}
        className={DOWNTIME_FIELD}
      />
      <datalist id="spare-group-units">
        {UNIT_KEYS.map((key) => (
          <option key={key} value={t(`spareParts.group.units.${key}`)} />
        ))}
      </datalist>
    </div>
  );
}

function ExistingCharacteristic({ characteristic, onError }: { characteristic: SparePartCharacteristic; onError: (message: string) => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [name, setName] = useState(characteristic.name);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
  const update = useMutation({
    mutationFn: (data: { name?: string; numeric?: boolean }) => api.updateSparePartCharacteristic(characteristic.id, data),
    onSuccess: refresh,
    onError: (e: Error) => {
      setName(characteristic.name);
      onError(e.message);
    },
  });
  const remove = useMutation({
    mutationFn: () => api.removeSparePartCharacteristic(characteristic.id),
    onSuccess: refresh,
    onError: (e: Error) => onError(e.message),
  });
  const commit = () => {
    const next = name.trim();
    if (!next) setName(characteristic.name);
    else if (next !== characteristic.name) update.mutate({ name: next });
  };
  return (
    <li className="flex items-center gap-2">
      <input
        type="text"
        value={name}
        maxLength={80}
        aria-label={t('spareParts.group.characteristic', { n: characteristic.position + 1 })}
        onChange={(e) => setName(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            commit();
          }
        }}
        className={DOWNTIME_FIELD}
      />
      <label className="flex shrink-0 items-center gap-1.5 text-xs text-bambu-gray" data-hint={t('spareParts.group.numericHint')}>
        <input
          type="checkbox"
          checked={characteristic.numeric}
          disabled={update.isPending}
          onChange={(e) => update.mutate({ numeric: e.target.checked })}
          className="accent-bambu-green"
        />
        {t('spareParts.group.numeric')}
      </label>
      <button
        type="button"
        onClick={() => remove.mutate()}
        disabled={remove.isPending}
        aria-label={t('spareParts.group.removeCharacteristic', { name: characteristic.name })}
        data-hint={t('spareParts.group.removeCharacteristic', { name: characteristic.name })}
        className="shrink-0 rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-red-400 disabled:opacity-50"
      >
        <Trash2 className="w-4 h-4" />
      </button>
    </li>
  );
}

interface Props {
  /** The group to edit; none for a new one. */
  group?: SparePartGroup | null;
  onClose: () => void;
}

export function GroupEditor({ group = null, onClose }: Props) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [name, setName] = useState(group?.name ?? '');
  const [unit, setUnit] = useState(group?.unit ?? t('spareParts.group.units.pcs'));
  const [installable, setInstallable] = useState(group?.installable ?? false);
  const [kind, setKind] = useState<SparePartKind>(group?.kind ?? 'part');
  const [basis, setBasis] = useState<WearBasis | null>(group?.wear_basis ?? null);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [error, setError] = useState<string | null>(null);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });

  const create = useMutation({
    mutationFn: () =>
      api.createSparePartGroup({
        name: name.trim(),
        unit: unit.trim() || undefined,
        installable,
        kind,
        wear_basis: basis,
        characteristics: drafts.filter((d) => d.name.trim()).map((d) => ({ name: d.name.trim(), numeric: d.numeric })),
      }),
    onSuccess: () => {
      refresh();
      showToast(t('spareParts.group.created'), 'success');
      onClose();
    },
    onError: (e: Error) => setError(e.message),
  });
  const save = useMutation({
    mutationFn: (data: Parameters<typeof api.updateSparePartGroup>[1]) => api.updateSparePartGroup(group!.id, data),
    onSuccess: () => {
      refresh();
      showToast(t('spareParts.group.saved'), 'success');
    },
    onError: (e: Error) => setError(e.message),
  });
  const addCharacteristic = useMutation({
    mutationFn: (draft: Draft) => api.addSparePartCharacteristic(group!.id, { name: draft.name.trim(), numeric: draft.numeric }),
    onSuccess: () => {
      setDrafts([]);
      refresh();
    },
    onError: (e: Error) => setError(e.message),
  });

  const existing = group?.characteristics ?? [];
  const room = MAX_CHARACTERISTICS - existing.length - drafts.length;
  const headerChanged =
    group !== null &&
    (name.trim() !== group.name ||
      unit.trim() !== group.unit ||
      installable !== group.installable ||
      kind !== group.kind ||
      basis !== group.wear_basis);
  const busy = create.isPending || save.isPending || addCharacteristic.isPending;

  const setDraft = (index: number, patch: Partial<Draft>) =>
    setDrafts((list) => list.map((d, i) => (i === index ? { ...d, ...patch } : d)));

  return (
    <Modal bodyClassName="p-4"
      title={group ? t('spareParts.group.titleEdit') : t('spareParts.group.titleNew')}
      icon={<Boxes className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      closeDisabled={busy}
      size="lg"
      footer={
        <>
          {group && (
            <Button variant="ghost" onClick={() => save.mutate({ is_archived: !group.is_archived })} disabled={busy}>
              {group.is_archived ? <ArchiveRestore className="w-4 h-4" /> : <Archive className="w-4 h-4" />}
              {group.is_archived ? t('spareParts.group.unarchive') : t('spareParts.group.archive')}
            </Button>
          )}
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            {t('common.close')}
          </Button>
          {group ? (
            <Button
              onClick={() =>
                save.mutate({
                  name: name.trim(),
                  unit: unit.trim(),
                  installable,
                  ...(kind !== group.kind ? { kind } : {}),
                  // Only a changed basis is sent: null takes the life away.
                  ...(basis !== group.wear_basis ? { wear_basis: basis } : {}),
                })
              }
              disabled={!headerChanged || !name.trim() || busy}
            >
              {t('spareParts.group.save')}
            </Button>
          ) : (
            <Button onClick={() => create.mutate()} disabled={!name.trim() || busy}>
              {t('spareParts.group.create')}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="space-y-1 sm:col-span-2">
            <label htmlFor="spare-group-name" className={LABEL}>{t('spareParts.group.name')}</label>
            <input id="spare-group-name" type="text" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
          <UnitField value={unit} onChange={setUnit} />
        </div>
        <label className="flex items-start gap-2 text-sm text-white">
          <input type="checkbox" checked={installable} onChange={(e) => setInstallable(e.target.checked)} className="mt-0.5 accent-bambu-green" />
          <span>
            {t('spareParts.group.installable')}
            <span className="block text-xs text-bambu-gray">{t('spareParts.group.installableHint')}</span>
          </span>
        </label>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor="spare-group-kind" className={LABEL}>{t('spareParts.group.kind')}</label>
            <Select
              id="spare-group-kind"
              value={kind}
              aria-describedby="spare-group-kind-hint"
              onChange={(e) => setKind(e.target.value as SparePartKind)}
            >
              {KINDS.map((option) => (
                <option key={option} value={option}>
                  {t(`spareParts.kind.${option}`)}
                </option>
              ))}
            </Select>
            <p id="spare-group-kind-hint" className="text-xs text-bambu-gray">{t('spareParts.group.kindHint')}</p>
          </div>
          <div className="space-y-1">
            <label htmlFor="spare-group-basis" className={LABEL}>{t('spareParts.group.basis')}</label>
            <Select
              id="spare-group-basis"
              value={basis ?? ''}
              aria-describedby="spare-group-basis-hint"
              onChange={(e) => setBasis(e.target.value ? (e.target.value as WearBasis) : null)}
            >
              <option value="">{t('spareParts.group.basisNone')}</option>
              {BASES.map((option) => (
                <option key={option} value={option}>
                  {t(`spareParts.basis.${option}`)}
                </option>
              ))}
            </Select>
            <p id="spare-group-basis-hint" className="text-xs text-bambu-gray">{t('spareParts.group.basisHint')}</p>
          </div>
        </div>

        <div className="space-y-2">
          <h3 className="text-sm font-medium text-white">{t('spareParts.group.characteristics')}</h3>
          <p className="text-xs text-bambu-gray">{t('spareParts.group.characteristicsHint')}</p>
          <ul className="space-y-2">
            {existing.map((characteristic) => (
              <ExistingCharacteristic key={characteristic.id} characteristic={characteristic} onError={setError} />
            ))}
            {drafts.map((draft, index) => (
              <li key={`draft-${index}`} className="flex items-center gap-2">
                <input
                  type="text"
                  value={draft.name}
                  maxLength={80}
                  aria-label={t('spareParts.group.characteristic', { n: existing.length + index + 1 })}
                  onChange={(e) => setDraft(index, { name: e.target.value })}
                  className={DOWNTIME_FIELD}
                />
                <label className="flex shrink-0 items-center gap-1.5 text-xs text-bambu-gray" data-hint={t('spareParts.group.numericHint')}>
                  <input
                    type="checkbox"
                    checked={draft.numeric}
                    onChange={(e) => setDraft(index, { numeric: e.target.checked })}
                    className="accent-bambu-green"
                  />
                  {t('spareParts.group.numeric')}
                </label>
                <button
                  type="button"
                  onClick={() => setDrafts((list) => list.filter((_, i) => i !== index))}
                  aria-label={t('spareParts.group.removeCharacteristic', { name: draft.name || index + 1 })}
                  data-hint={t('spareParts.group.removeCharacteristic', { name: draft.name || index + 1 })}
                  className="shrink-0 rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-red-400"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap gap-2">
            {room > 0 && (group === null || drafts.length === 0) && (
              <Button variant="secondary" size="sm" onClick={() => setDrafts((list) => [...list, { name: '', numeric: false }])} disabled={busy}>
                <Plus className="w-4 h-4" />
                {t('spareParts.group.addCharacteristic')}
              </Button>
            )}
            {group && drafts.length > 0 && (
              <Button size="sm" onClick={() => addCharacteristic.mutate(drafts[0])} disabled={!drafts[0].name.trim() || busy}>
                {t('spareParts.group.save')}
              </Button>
            )}
          </div>
        </div>
        {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}
      </div>
    </Modal>
  );
}
