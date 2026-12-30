import { useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '../../../api/client';
import { useAuth } from '../../../contexts/AuthContext';
import { AssembleProjectModal, type TargetStart } from '../../library/AssembleProjectModal';
import type { OrderAssembly } from '../../library/orderAssembly';
import { SliceModal } from '../../SliceModal';
import { PrepareContext, type FileToSlice, type Prepare } from './prepareContext';
import { usePrintGroups } from './usePrintGroups';

/**
 * «Assemble project» and «Slice» of an order's page. They live here, above the plan and the DrukArmy block: the row
 * a window was opened from goes away as soon as its group has a plate, and the window must not go with it.
 */
export function PrepareProvider({ projectId, active, children }: { projectId: number; active: boolean; children: ReactNode }) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const preferences = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences, staleTime: 60_000 });
  const [opened, setOpened] = useState<OrderAssembly | null>(null);
  const [slicing, setSlicing] = useState<FileToSlice | null>(null);
  const [start, setStart] = useState<TargetStart>();
  const groups = usePrintGroups(projectId, { enabled: opened !== null });

  const canAssemble = hasPermission('library:upload');
  const canSlice = canAssemble && (preferences.data?.use_slicer_api ?? false);
  const prepare: Prepare = {
    canAssemble,
    canSlice,
    assemble: (line, group) => setOpened({ orderCode: groups.data?.order_code ?? '', line, group }),
    slice: setSlicing,
  };

  // What the server says of the opened group now; a group whose parameters changed is another one.
  const line = groups.data?.lines.find(({ line_id }) => line_id === opened?.line.line_id);
  const group = line?.groups.find(({ key }) => key === opened?.group.key);
  const from = opened && line && group ? { ...opened, line, group } : opened;

  return (
    <PrepareContext.Provider value={active ? prepare : null}>
      {children}
      {from && (
        <AssembleProjectModal
          mode={{ kind: 'order', from, start }}
          onClose={() => setOpened(null)}
          onStarted={setStart}
          onRefused={() => void queryClient.invalidateQueries({ queryKey: ['order-print-groups', projectId] })}
          // The same window over the summary, as in the Library: an assembly may have written several files.
          onSliceFile={canSlice ? (id, name) => setSlicing({ id, name, assembled: true }) : undefined}
        />
      )}
      {slicing && (
        <SliceModal
          source={{ kind: 'libraryFile', id: slicing.id, filename: slicing.name, assembled: slicing.assembled }}
          onClose={() => setSlicing(null)}
        />
      )}
    </PrepareContext.Provider>
  );
}
