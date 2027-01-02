import { useTranslation } from 'react-i18next';
import type { SlicerHealth } from '../api/client';

/**
 * What the service that runs a slicer says of itself: the version of its API beside the one this BamDude needs,
 * its Node.js and the commit it was built from – the slicer's own version is the card's. An image that names no
 * version is older than all of them; one built without its repository names no commit.
 */
export function SidecarIdentity({ health }: { health: SlicerHealth | undefined }) {
  const { t } = useTranslation();
  if (!health?.healthy) return null;
  const { sidecar_version: version, sidecar_required: required, sidecar_node_version: node, sidecar_commit: commit } = health;
  const api = version ? t('slicerHealth.api', { version }) : t('slicerHealth.apiUnknown');
  const said = [
    required ? `${api} ${t('slicerHealth.apiNeeds', { required })}` : api,
    node && t('slicerHealth.node', { version: node }),
    commit && t('slicerHealth.build', { commit: commit.slice(0, 7) }),
  ];
  return (
    <p className="text-xs text-bambu-gray [overflow-wrap:anywhere]" data-hint={commit ?? undefined}>
      {said.filter(Boolean).join(' · ')}
    </p>
  );
}
