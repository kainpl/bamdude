/**
 * Spare parts («Extended maintenance»); the route opens the page only while the
 * farm keeps the journal.
 *
 * «Stock» is what is on the shelf and what it is worth; «Acts» the journal of
 * every move of the stock; «Service life» how long the installable items' parts
 * last on a printer; «Catalog» is the groups
 * (kinds of part, with their characteristics) on one side and the items of the
 * chosen group — or of all — on the other. The server searches, sorts and counts.
 * The tab is in the URL (`?tab=`), so a link can open the one it means.
 */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { Boxes, ExternalLink, FileText, Hourglass, LibraryBig, PackagePlus, Pencil, Plus, Search, Warehouse } from 'lucide-react';
import { api, type SparePartGroup, type SparePartItem } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { Card, CardContent } from '../components/Card';
import { Button } from '../components/Button';
import { GroupEditor } from '../components/spare-parts/GroupEditor';
import { ItemForm } from '../components/spare-parts/ItemForm';
import { ActsJournal } from '../components/spare-parts/ActsJournal';
import { StockTable } from '../components/spare-parts/StockTable';
import { LifeTable } from '../components/spare-parts/LifeTable';

const DEBOUNCE_MS = 250;
const SEARCH_FIELD =
  'w-full h-8 pl-8 pr-3 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

function GroupCard({
  group,
  selected,
  canManage,
  onSelect,
  onEdit,
}: {
  group: SparePartGroup;
  selected: boolean;
  canManage: boolean;
  onSelect: () => void;
  onEdit: () => void;
}) {
  const { t } = useTranslation();
  return (
    <li
      data-testid={`spare-part-group-${group.id}`}
      className={`space-y-2 rounded-lg border p-3 transition-colors ${
        selected ? 'border-bambu-green bg-bambu-green/5' : 'border-bambu-dark-tertiary'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <button type="button" onClick={onSelect} aria-pressed={selected} className="text-left font-medium text-white hover:text-bambu-green">
          {group.name}
        </button>
        {canManage && (
          <button
            type="button"
            onClick={onEdit}
            aria-label={t('spareParts.editGroup', { name: group.name })}
            data-hint={t('spareParts.editGroup', { name: group.name })}
            className="rounded p-1 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white"
          >
            <Pencil className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
      <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-bambu-gray">
        <span>{group.unit}</span>
        <span>{t('spareParts.itemCount', { count: group.item_count })}</span>
        {group.installable && <span className="text-bambu-green">{t('spareParts.installable')}</span>}
        {group.is_archived && <span>{t('spareParts.archived')}</span>}
      </p>
      {group.characteristics.length > 0 && (
        <ul className="flex flex-wrap gap-1.5">
          {group.characteristics.map((characteristic) => (
            <li key={characteristic.id} className="inline-flex items-center gap-1 rounded bg-bambu-dark-tertiary px-1.5 py-0.5 text-xs text-white">
              <span>{characteristic.name}</span>
              {characteristic.numeric && <span className="text-bambu-gray">{t('spareParts.numeric')}</span>}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

type Tab = 'stock' | 'acts' | 'life' | 'catalog';
const TABS: readonly Tab[] = ['stock', 'acts', 'life', 'catalog'];

function CatalogTab({ groups, groupsLoading, showArchived, onShowArchived }: {
  groups: SparePartGroup[];
  groupsLoading: boolean;
  showArchived: boolean;
  onShowArchived: (value: boolean) => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canManage = hasPermission('spare_parts:manage');
  const canAdd = hasPermission('spare_parts:update');
  const [groupId, setGroupId] = useState<number | null>(null);
  const [search, setSearch] = useState('');
  const [term, setTerm] = useState('');
  const [editingGroup, setEditingGroup] = useState<number | 'new' | null>(null);
  const [itemForm, setItemForm] = useState<{ item: SparePartItem | null } | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setTerm(search.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search]);

  const query = { group_id: groupId ?? undefined, q: term || undefined, include_archived: showArchived || undefined };
  const { data: items, isLoading: itemsLoading } = useQuery({
    queryKey: ['spare-parts', 'items', query],
    queryFn: () => api.getSparePartItems(query),
    placeholderData: (previous) => previous,
  });

  const allGroups = groups;
  const groupBeingEdited = typeof editingGroup === 'number' ? allGroups.find((g) => g.id === editingGroup) ?? null : null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-end gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative w-64 max-w-full">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-bambu-gray" />
            <input
              type="search"
              value={search}
              aria-label={t('spareParts.search')}
              placeholder={t('spareParts.searchPlaceholder')}
              onChange={(e) => setSearch(e.target.value)}
              className={SEARCH_FIELD}
            />
          </div>
          <label className="flex items-center gap-2 text-sm text-bambu-gray">
            <input type="checkbox" checked={showArchived} onChange={(e) => onShowArchived(e.target.checked)} className="accent-bambu-green" />
            {t('spareParts.showArchived')}
          </label>
          {canManage && (
            <Button size="sm" variant="secondary" onClick={() => setEditingGroup('new')}>
              <Plus className="w-4 h-4" />
              {t('spareParts.newGroup')}
            </Button>
          )}
          {canAdd && (
            <Button size="sm" onClick={() => setItemForm({ item: null })}>
              <PackagePlus className="w-4 h-4" />
              {t('spareParts.newItem')}
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[18rem_1fr] items-start">
        <Card>
          <CardContent className="space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium uppercase tracking-wide text-bambu-gray">{t('spareParts.groups')}</h2>
              <button
                type="button"
                onClick={() => setGroupId(null)}
                aria-pressed={groupId === null}
                className={`text-xs ${groupId === null ? 'text-bambu-green' : 'text-bambu-gray hover:text-white'}`}
              >
                {t('spareParts.allGroups')}
              </button>
            </div>
            {groupsLoading ? (
              <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
            ) : allGroups.length === 0 ? (
              <p className="text-sm text-bambu-gray">{t('spareParts.noGroups')}</p>
            ) : (
              <ul className="space-y-2">
                {allGroups.map((group) => (
                  <GroupCard
                    key={group.id}
                    group={group}
                    selected={groupId === group.id}
                    canManage={canManage}
                    onSelect={() => setGroupId(groupId === group.id ? null : group.id)}
                    onEdit={() => setEditingGroup(group.id)}
                  />
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-0">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                    <th className="px-4 py-3 font-medium">{t('spareParts.items.name')}</th>
                    <th className="px-4 py-3 font-medium">{t('spareParts.items.models')}</th>
                    <th className="px-4 py-3 font-medium">{t('spareParts.items.partNumber')}</th>
                    <th className="px-4 py-3 font-medium">{t('spareParts.items.shelf')}</th>
                    <th className="px-4 py-3 font-medium">{t('spareParts.items.min')}</th>
                    <th className="px-4 py-3" aria-label={t('common.actions')} />
                  </tr>
                </thead>
                <tbody>
                  {(items ?? []).map((item) => (
                    <tr key={item.id} data-testid={`spare-part-item-${item.id}`} className="border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30">
                      <td className="px-4 py-3">
                        <button
                          type="button"
                          onClick={() => setItemForm({ item })}
                          className="text-left text-white hover:text-bambu-green"
                        >
                          {item.name}
                        </button>
                        {item.is_archived && <span className="ml-2 text-xs text-bambu-gray">{t('spareParts.archived')}</span>}
                      </td>
                      <td className="px-4 py-3 text-bambu-gray">
                        {item.universal ? <span className="text-bambu-green">{t('spareParts.items.universal')}</span> : item.models.join(', ')}
                      </td>
                      <td className="px-4 py-3 text-bambu-gray">{item.part_number ?? '–'}</td>
                      <td className="px-4 py-3 text-bambu-gray">{item.shelf_location ?? '–'}</td>
                      <td className="px-4 py-3 text-bambu-gray tabular-nums">{item.min_quantity ?? '–'}</td>
                      <td className="px-4 py-3 text-right">
                        {item.purchase_url && (
                          <a
                            href={item.purchase_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            aria-label={t('spareParts.items.openLink')}
                            data-hint={t('spareParts.items.openLink')}
                            className="inline-flex rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white"
                          >
                            <ExternalLink className="w-4 h-4" />
                          </a>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {itemsLoading && <p className="py-12 text-center text-bambu-gray">{t('common.loading')}</p>}
              {!itemsLoading && (items ?? []).length === 0 && <p className="py-12 text-center text-bambu-gray">{t('spareParts.items.empty')}</p>}
            </div>
          </CardContent>
        </Card>
      </div>

      {editingGroup !== null && (editingGroup === 'new' || groupBeingEdited) && (
        <GroupEditor key={String(editingGroup)} group={groupBeingEdited} onClose={() => setEditingGroup(null)} />
      )}
      {itemForm && (
        <ItemForm groups={allGroups} item={itemForm.item} initialGroupId={groupId} onClose={() => setItemForm(null)} />
      )}
    </div>
  );
}

export function SparePartsPage() {
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const requested = searchParams.get('tab') as Tab | null;
  const tab: Tab = requested && TABS.includes(requested) ? requested : 'stock';
  const [showArchived, setShowArchived] = useState(false);
  const { data: groups, isLoading: groupsLoading } = useQuery({
    queryKey: ['spare-parts', 'groups', showArchived],
    queryFn: () => api.getSparePartGroups(showArchived),
  });
  const tabs: { id: Tab; label: string; icon: typeof Warehouse }[] = [
    { id: 'stock', label: t('spareParts.tabs.stock'), icon: Warehouse },
    { id: 'acts', label: t('spareParts.tabs.acts'), icon: FileText },
    { id: 'life', label: t('spareParts.tabs.life'), icon: Hourglass },
    { id: 'catalog', label: t('spareParts.tabs.catalog'), icon: LibraryBig },
  ];
  const openTab = (id: Tab) =>
    setSearchParams(
      (params) => {
        const next = new URLSearchParams(params);
        next.set('tab', id);
        return next;
      },
      { replace: true },
    );

  return (
    <div className="p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="flex items-center gap-3 text-2xl font-bold text-white">
          <Boxes className="w-6 h-6 text-bambu-green" />
          {t('spareParts.title')}
        </h1>
        <div role="tablist" className="flex h-8 items-center rounded-lg border border-bambu-dark-tertiary bg-bambu-dark">
          {tabs.map(({ id, label, icon: Icon }, index) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              onClick={() => openTab(id)}
              className={`flex h-full items-center gap-1.5 px-3 text-xs font-medium transition-colors ${
                index === 0 ? 'rounded-l-lg' : ''
              } ${index === tabs.length - 1 ? 'rounded-r-lg' : ''} ${
                tab === id ? 'bg-bambu-green text-white' : 'text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white'
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'stock' ? (
        <StockTable groups={groups ?? []} />
      ) : tab === 'acts' ? (
        <ActsJournal />
      ) : tab === 'life' ? (
        <LifeTable groups={groups ?? []} />
      ) : (
        <CatalogTab groups={groups ?? []} groupsLoading={groupsLoading} showArchived={showArchived} onShowArchived={setShowArchived} />
      )}
    </div>
  );
}
