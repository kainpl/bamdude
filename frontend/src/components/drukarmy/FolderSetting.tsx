import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { api, type DrukArmyFolderSetting } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { FailureNote } from '../FailureNote';
import { FolderTreeSelect } from '../FolderTreeSelect';
import { Select } from '../Select';

type Kind = DrukArmyFolderSetting['kind'];

/** Where the files of the requests a person takes go in the library, and who sees them there. */
export function FolderSetting() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { hasPermission, hasAnyPermission } = useAuth();
  const queryKey = ['drukarmyFolder'];
  const { data: saved, error, isFetching, refetch } = useQuery({ queryKey, queryFn: api.drukarmyFolder });
  // «Another folder» is no choice until there is a folder.
  const [picking, setPicking] = useState(false);
  const choose = useMutation({
    mutationFn: api.drukarmyChooseFolder,
    onSuccess: (setting) => queryClient.setQueryData(queryKey, setting),
    onSettled: () => setPicking(false),
  });
  const kind: Kind | undefined = choose.isPending ? choose.variables.kind : picking ? 'picked' : saved?.kind;
  const folders = useQuery({
    queryKey: ['library-folders'],
    queryFn: api.getLibraryFolders,
    enabled: kind === 'picked' && hasAnyPermission('library:read_all', 'library:read_own'),
  });

  if (!saved || !kind) return error && !isFetching ? <FailureNote text={error.message} onRetry={() => void refetch()} /> : null;
  // Only who may take a request has files to put anywhere.
  if (!hasPermission('library:upload')) return null;

  const chosen = choose.isPending ? choose.variables.folder_id : saved.kind === 'picked' ? saved.folder_id : null;
  const hint = { own: t('drukarmy.folder.ownHint'), shared: t('drukarmy.folder.sharedHint'), picked: t('drukarmy.folder.pickedHint') }[kind];
  return (
    <div className="space-y-2 border-t border-bambu-dark-tertiary pt-3">
      <label htmlFor="drukarmy-folder" className="block text-sm text-bambu-gray-light">{t('drukarmy.folder.title')}</label>
      <div className="flex flex-wrap items-center gap-2">
        <Select
          id="drukarmy-folder"
          value={kind}
          disabled={choose.isPending}
          className="min-w-0"
          onChange={(event) => {
            const next = event.target.value as Kind;
            choose.reset();
            setPicking(next === 'picked');
            if (next !== 'picked') choose.mutate({ kind: next, folder_id: null });
          }}
        >
          <option value="own">{t('drukarmy.folder.own')}</option>
          <option value="shared">{t('drukarmy.folder.shared')}</option>
          <option value="picked">{t('drukarmy.folder.picked')}</option>
        </Select>
        {kind === 'picked' && (
          <FolderTreeSelect
            folders={folders.data}
            value={saved.path === null && !choose.isPending ? null : chosen}
            onChange={(folderId) => folderId !== null && choose.mutate({ kind: 'picked', folder_id: folderId })}
            rootLabel={t('drukarmy.folder.choose')}
            disabled={choose.isPending}
            buttonClassName="h-9 min-h-[44px] md:min-h-0 max-w-full px-3 text-sm rounded-lg border border-bambu-dark-tertiary bg-bambu-dark text-white"
          />
        )}
      </div>
      {saved.kind === 'picked' && saved.path === null && !picking && (
        <p className="text-sm text-amber-700 dark:text-amber-400">{t('drukarmy.folder.gone')}</p>
      )}
      {choose.error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{choose.error.message || t('drukarmy.folder.failed')}</p>}
      <p className="text-xs text-bambu-gray">{hint}</p>
      <p className="text-xs text-bambu-gray">{t('drukarmy.folder.note')}</p>
    </div>
  );
}
