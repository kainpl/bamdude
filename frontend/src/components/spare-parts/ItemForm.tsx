/**
 * A catalog item: found or added, then edited.
 *
 * An item IS its group, manufacturer and characteristic values — so a new one
 * is never simply inserted: the server finds the item that spelling already
 * names («0,4» is «0.4») and the form opens that one, saying so, or adds a new
 * one and opens it. Everything else (the models it fits, part number, link,
 * shelf, minimum, note, archive) is edited on the item; an edit that would
 * turn it into another existing item is refused and offers that item. In a
 * group that counts a life, the item has its life in that basis and may be
 * depreciated separately.
 */
import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Archive, ArchiveRestore, PackagePlus, Plus, X } from 'lucide-react';
import { api, ApiError, type SparePartGroup, type SparePartItem, type SparePartItemUpdate } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { Modal } from '../Modal';
import { Button } from '../Button';
import { Select } from '../Select';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { ValueInput } from './ValueInput';

const LABEL = 'block text-sm text-bambu-gray';

function ModelsField({ models, onChange, disabled }: { models: string[]; onChange: (models: string[]) => void; disabled?: boolean }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState('');
  const { data: printers } = useQuery({ queryKey: ['printers'], queryFn: api.getPrinters });
  const known = [...new Set((printers ?? []).map((p) => p.model).filter((m): m is string => !!m))].sort();
  const add = () => {
    const model = draft.trim();
    if (model && !models.some((m) => m.toLowerCase() === model.toLowerCase())) onChange([...models, model]);
    setDraft('');
  };
  return (
    <div className="space-y-2">
      <span className={LABEL}>{t('spareParts.item.models')}</span>
      {models.length > 0 && (
        <ul className="flex flex-wrap gap-1.5">
          {models.map((model) => (
            <li key={model} className="inline-flex items-center gap-1 rounded-full bg-bambu-dark-tertiary px-2.5 py-0.5 text-xs text-white">
              {model}
              {!disabled && (
                <button
                  type="button"
                  onClick={() => onChange(models.filter((m) => m !== model))}
                  aria-label={t('spareParts.item.removeModel', { model })}
                  data-hint={t('spareParts.item.removeModel', { model })}
                  className="text-bambu-gray hover:text-white"
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {!disabled && (
        <div className="flex gap-2">
          <input
            type="text"
            value={draft}
            maxLength={64}
            list="spare-part-known-models"
            aria-label={t('spareParts.item.model')}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                add();
              }
            }}
            className={DOWNTIME_FIELD}
          />
          <datalist id="spare-part-known-models">
            {known.map((model) => (
              <option key={model} value={model} />
            ))}
          </datalist>
          <Button type="button" variant="secondary" size="sm" onClick={add} disabled={!draft.trim()}>
            <Plus className="w-4 h-4" />
            {t('spareParts.item.addModel')}
          </Button>
        </div>
      )}
      <p className="text-xs text-bambu-gray">{t('spareParts.item.modelsHint')}</p>
    </div>
  );
}

function ValueFields({
  group,
  manufacturer,
  onManufacturer,
  values,
  onValue,
  disabled,
}: {
  group: SparePartGroup;
  manufacturer: string;
  onManufacturer: (value: string) => void;
  values: Record<number, string>;
  onValue: (id: number, value: string) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <div className="space-y-1">
        <label htmlFor="spare-part-manufacturer" className={LABEL}>{t('spareParts.item.manufacturer')}</label>
        <ValueInput
          id="spare-part-manufacturer"
          value={manufacturer}
          onChange={onManufacturer}
          suggestKey={['manufacturers', group.id]}
          suggest={(q) => api.getSparePartManufacturerSuggestions(group.id, q)}
          maxLength={80}
          disabled={disabled}
        />
      </div>
      {group.characteristics.map((characteristic) => (
        <div key={characteristic.id} className="space-y-1">
          <label htmlFor={`spare-part-value-${characteristic.id}`} className={LABEL}>{characteristic.name}</label>
          <ValueInput
            id={`spare-part-value-${characteristic.id}`}
            value={values[characteristic.id] ?? ''}
            onChange={(value) => onValue(characteristic.id, value)}
            suggestKey={['values', characteristic.id]}
            suggest={(q) => api.getSparePartValueSuggestions(characteristic.id, q)}
            maxLength={60}
            disabled={disabled}
          />
        </div>
      ))}
    </div>
  );
}

function CreateFields({ groups, initialGroupId, onFound }: { groups: SparePartGroup[]; initialGroupId: number | null; onFound: (item: SparePartItem, created: boolean) => void }) {
  const { t } = useTranslation();
  const usable = groups.filter((g) => !g.is_archived);
  const [groupId, setGroupId] = useState(initialGroupId && usable.some((g) => g.id === initialGroupId) ? String(initialGroupId) : '');
  const [manufacturer, setManufacturer] = useState('');
  const [values, setValues] = useState<Record<number, string>>({});
  const [models, setModels] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const group = usable.find((g) => String(g.id) === groupId) ?? null;

  const find = useMutation({
    mutationFn: () => {
      const sent: Record<number, string> = {};
      for (const characteristic of group!.characteristics) {
        const value = values[characteristic.id];
        if (value && value.trim()) sent[characteristic.id] = value;
      }
      return api.findOrCreateSparePart({ group_id: group!.id, manufacturer, values: sent, models });
    },
    onSuccess: (result) => onFound(result.item, result.created),
    onError: (e: Error) => setError(e.message),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!group) return;
    setError(null);
    find.mutate();
  };

  return (
    <form className="space-y-4" onSubmit={submit}>
      <div className="space-y-1">
        <label htmlFor="spare-part-group" className={LABEL}>{t('spareParts.item.group')}</label>
        <Select
          id="spare-part-group"
          size="md"
          className="w-full"
          value={groupId}
          onChange={(e) => {
            setGroupId(e.target.value);
            setValues({});
          }}
        >
          <option value="">{t('spareParts.item.chooseGroup')}</option>
          {usable.map((g) => (
            <option key={g.id} value={g.id}>{g.name}</option>
          ))}
        </Select>
      </div>
      {group && (
        <>
          <ValueFields
            group={group}
            manufacturer={manufacturer}
            onManufacturer={setManufacturer}
            values={values}
            onValue={(id, value) => setValues((current) => ({ ...current, [id]: value }))}
          />
          <ModelsField models={models} onChange={setModels} />
        </>
      )}
      {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}
      <div className="flex justify-end">
        <Button type="submit" disabled={!group || find.isPending}>
          <PackagePlus className="w-4 h-4" />
          {t('spareParts.item.findOrAdd')}
        </Button>
      </div>
    </form>
  );
}

function EditFields({ item, group, onReplaced }: { item: SparePartItem; group: SparePartGroup | null; onReplaced: (item: SparePartItem) => void }) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canManage = hasPermission('spare_parts:manage');
  const initialValues = Object.fromEntries(item.values.map((v) => [v.characteristic_id, v.value])) as Record<number, string>;
  const [manufacturer, setManufacturer] = useState(item.manufacturer);
  const [values, setValues] = useState<Record<number, string>>(initialValues);
  const [models, setModels] = useState(item.models);
  const [partNumber, setPartNumber] = useState(item.part_number ?? '');
  const [purchaseUrl, setPurchaseUrl] = useState(item.purchase_url ?? '');
  const [shelf, setShelf] = useState(item.shelf_location ?? '');
  const [min, setMin] = useState(item.min_quantity == null ? '' : String(item.min_quantity));
  const [note, setNote] = useState(item.note ?? '');
  const [life, setLife] = useState(item.life_units == null ? '' : String(item.life_units));
  const [separately, setSeparately] = useState(item.depreciate_separately);
  const [error, setError] = useState<string | null>(null);
  const [otherId, setOtherId] = useState<number | null>(null);
  const basis = group?.wear_basis ?? null;

  const changes: SparePartItemUpdate = {};
  if (manufacturer !== item.manufacturer) changes.manufacturer = manufacturer;
  const changedValues: Record<number, string> = {};
  for (const characteristic of group?.characteristics ?? []) {
    const now = values[characteristic.id] ?? '';
    if (now !== (initialValues[characteristic.id] ?? '')) changedValues[characteristic.id] = now;
  }
  if (Object.keys(changedValues).length > 0) changes.values = changedValues;
  if (models.join('\n') !== item.models.join('\n')) changes.models = models;
  if ((partNumber.trim() || null) !== item.part_number) changes.part_number = partNumber.trim() || null;
  if ((purchaseUrl.trim() || null) !== item.purchase_url) changes.purchase_url = purchaseUrl.trim() || null;
  if ((shelf.trim() || null) !== item.shelf_location) changes.shelf_location = shelf.trim() || null;
  const minValue = min.trim() === '' ? null : Number(min);
  if (minValue !== item.min_quantity) changes.min_quantity = minValue;
  if ((note.trim() || null) !== item.note) changes.note = note.trim() || null;
  const lifeValue = life.trim() === '' ? null : Number(life);
  if (basis !== null && lifeValue !== item.life_units) changes.life_units = lifeValue;
  if (basis !== null && separately !== item.depreciate_separately) changes.depreciate_separately = separately;
  const changed = Object.keys(changes).length > 0;

  const save = useMutation({
    mutationFn: (data: SparePartItemUpdate) => api.updateSparePart(item.id, data),
    onSuccess: (next) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      showToast(t('spareParts.item.saved'), 'success');
      setError(null);
      setOtherId(null);
      onReplaced(next);
    },
    onError: (e: Error) => {
      setError(e.message);
      setOtherId(e instanceof ApiError && e.code === 'item_identity_taken' && e.itemId ? e.itemId : null);
    },
  });
  const openOther = async () => {
    if (otherId === null) return;
    const list = await api.getSparePartItems({ group_id: item.group_id, include_archived: true });
    const other = list.find((candidate) => candidate.id === otherId);
    if (other) onReplaced(other);
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (minValue !== null && (!Number.isFinite(minValue) || minValue < 0)) return;
    if (lifeValue !== null && (!Number.isFinite(lifeValue) || lifeValue <= 0)) return;
    save.mutate(changes);
  };

  return (
    <form className="space-y-4" onSubmit={submit}>
      {group && (
        <ValueFields
          group={group}
          manufacturer={manufacturer}
          onManufacturer={setManufacturer}
          values={values}
          onValue={(id, value) => setValues((current) => ({ ...current, [id]: value }))}
          disabled={!canManage}
        />
      )}
      <ModelsField models={models} onChange={setModels} disabled={!canManage} />
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <label htmlFor="spare-part-number" className={LABEL}>{t('spareParts.item.partNumber')}</label>
          <input id="spare-part-number" type="text" value={partNumber} maxLength={120} disabled={!canManage} onChange={(e) => setPartNumber(e.target.value)} className={DOWNTIME_FIELD} />
        </div>
        <div className="space-y-1">
          <label htmlFor="spare-part-shelf" className={LABEL}>{t('spareParts.item.shelf')}</label>
          <input id="spare-part-shelf" type="text" value={shelf} maxLength={64} disabled={!canManage} onChange={(e) => setShelf(e.target.value)} className={DOWNTIME_FIELD} />
        </div>
        <div className="space-y-1 sm:col-span-2">
          <label htmlFor="spare-part-url" className={LABEL}>{t('spareParts.item.purchaseUrl')}</label>
          <input id="spare-part-url" type="url" value={purchaseUrl} maxLength={1000} disabled={!canManage} onChange={(e) => setPurchaseUrl(e.target.value)} className={DOWNTIME_FIELD} />
        </div>
        <div className="space-y-1">
          <label htmlFor="spare-part-min" className={LABEL}>{t('spareParts.item.min')}</label>
          <input id="spare-part-min" type="number" min={0} step="any" value={min} disabled={!canManage} onChange={(e) => setMin(e.target.value)} className={DOWNTIME_FIELD} />
        </div>
        {basis !== null && (
          <div className="space-y-1">
            <label htmlFor="spare-part-life" className={LABEL}>
              {t('spareParts.item.life', { unit: t(`spareParts.valuation.units.${basis}`) })}
            </label>
            <input
              id="spare-part-life"
              type="number"
              min={0}
              step="any"
              value={life}
              disabled={!canManage}
              aria-describedby="spare-part-life-hint"
              onChange={(e) => setLife(e.target.value)}
              className={DOWNTIME_FIELD}
            />
            <p id="spare-part-life-hint" className="text-xs text-bambu-gray">{t('spareParts.item.lifeHint')}</p>
          </div>
        )}
      </div>
      {basis !== null && (
        <div className="space-y-0.5">
          <label className="flex items-start gap-2 text-sm text-white">
            <input
              type="checkbox"
              checked={separately}
              disabled={!canManage}
              aria-describedby="spare-part-separately-hint"
              onChange={(e) => setSeparately(e.target.checked)}
              className="mt-0.5 accent-bambu-green"
            />
            {t('spareParts.item.separately')}
          </label>
          <p id="spare-part-separately-hint" className="pl-6 text-xs text-bambu-gray">{t('spareParts.item.separatelyHint')}</p>
        </div>
      )}
      <div className="space-y-1">
        <label htmlFor="spare-part-note" className={LABEL}>{t('spareParts.item.note')}</label>
        <textarea id="spare-part-note" rows={2} maxLength={4000} value={note} disabled={!canManage} onChange={(e) => setNote(e.target.value)} className={DOWNTIME_FIELD} />
      </div>
      {error && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-red-700 dark:text-red-400">
          {error}
          {otherId !== null && (
            <Button type="button" size="sm" variant="secondary" onClick={() => void openOther()}>
              {t('spareParts.item.openOther')}
            </Button>
          )}
        </div>
      )}
      {canManage && (
        <div className="flex flex-wrap justify-between gap-2">
          <Button type="button" variant="ghost" size="sm" onClick={() => save.mutate({ is_archived: !item.is_archived })} disabled={save.isPending}>
            {item.is_archived ? <ArchiveRestore className="w-4 h-4" /> : <Archive className="w-4 h-4" />}
            {item.is_archived ? t('spareParts.item.unarchive') : t('spareParts.item.archive')}
          </Button>
          <Button type="submit" disabled={!changed || save.isPending}>
            {t('spareParts.item.save')}
          </Button>
        </div>
      )}
    </form>
  );
}

interface Props {
  groups: SparePartGroup[];
  /** Opened on an item: edit it. Without one: find or add. */
  item?: SparePartItem | null;
  initialGroupId?: number | null;
  onClose: () => void;
  /** Opened from a form that needs an item (a receipt row): the item found or added is taken
   *  there and this form closes — unless it is archived, which the form says and offers to restore. */
  onFound?: (item: SparePartItem) => void;
}

export function ItemForm({ groups, item = null, initialGroupId = null, onClose, onFound }: Props) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [current, setCurrent] = useState<SparePartItem | null>(item);
  // Each answer of the server is a fresh form: it may have tidied what was typed.
  const [revision, setRevision] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);

  const found = (next: SparePartItem, created: boolean) => {
    void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
    if (created) {
      showToast(t('spareParts.item.created'), 'success');
      setNotice(null);
    }
    if (onFound && !next.is_archived) {
      onFound(next);
      onClose();
      return;
    }
    if (!created) {
      setNotice(t(next.is_archived ? 'spareParts.item.existsArchived' : 'spareParts.item.exists', { name: next.name }));
    }
    setCurrent(next);
    setRevision((r) => r + 1);
  };

  return (
    <Modal bodyClassName="p-4"
      title={current ? t('spareParts.item.titleEdit') : t('spareParts.item.titleNew')}
      icon={<PackagePlus className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      size="2xl"
    >
      <div className="space-y-4">
        {notice && (
          <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-700 dark:text-amber-300">
            {notice}
          </p>
        )}
        {current ? (
          <>
            <p className="text-base font-medium text-white">{current.name}</p>
            <EditFields
              key={`${current.id}-${revision}`}
              item={current}
              group={groups.find((g) => g.id === current.group_id) ?? null}
              onReplaced={(next) => {
                if (next.id !== current.id) setNotice(null);
                setCurrent(next);
                setRevision((r) => r + 1);
              }}
            />
          </>
        ) : (
          <CreateFields groups={groups} initialGroupId={initialGroupId} onFound={found} />
        )}
      </div>
    </Modal>
  );
}
