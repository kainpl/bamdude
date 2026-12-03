/**
 * BamDude's licence and the installation's third-party notices, as the
 * distribution ships them (the Windows installer at its install root, the
 * Docker image in /app). The backend reads the files; an installation that
 * has none (a copy run from the source code) answers `notices_not_shipped`.
 */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { FileText, Loader2 } from 'lucide-react';
import { api, ApiError } from '../api/client';
import { Modal } from './Modal';

type Kind = 'third-party' | 'license';

export function LicencesModal({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const [kind, setKind] = useState<Kind>('third-party');
  const query = useQuery({
    queryKey: ['about-licence', kind],
    queryFn: () => api.getLicenceText(kind),
    staleTime: Infinity,
    retry: false,
  });

  const tab = (value: Kind, label: string) => (
    <button
      type="button"
      onClick={() => setKind(value)}
      aria-pressed={kind === value}
      className={`px-3 py-1.5 rounded-lg text-sm transition-colors ${
        kind === value ? 'bg-bambu-green text-white' : 'text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary'
      }`}
    >
      {label}
    </button>
  );

  return (
    <Modal
      onClose={onClose}
      title={t('settings.licences.title')}
      icon={<FileText className="w-5 h-5 text-bambu-green" />}
      size="4xl"
      subheader={
        <div className="flex gap-2 px-4 py-2">
          {tab('third-party', t('settings.licences.thirdParty'))}
          {tab('license', t('settings.licences.bamdude'))}
        </div>
      }
    >
      <div className="overflow-y-auto flex-1 p-4 max-h-[70vh]">
        {query.isLoading ? (
          <div className="flex justify-center py-8">
            <Loader2 className="w-6 h-6 animate-spin text-bambu-gray" />
          </div>
        ) : query.isError ? (
          <p className="text-sm text-bambu-gray" data-testid="licences-error">
            {query.error instanceof ApiError && query.error.code === 'notices_not_shipped'
              ? t('settings.licences.notShipped')
              : t('settings.licences.loadFailed')}
          </p>
        ) : (
          <pre className="text-xs text-bambu-gray whitespace-pre-wrap break-words font-mono">{query.data?.text}</pre>
        )}
      </div>
    </Modal>
  );
}
