import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2, Tag } from 'lucide-react';
import { api, ApiError } from '../api/client';
import type { InventorySpool, SpoolAssignment } from '../api/client';
import { Button } from './Button';
import { Modal } from './Modal';
import { SpoolLinkPicker } from './SpoolLinkPicker';
import { useToast } from '../contexts/ToastContext';
import { useLinkableSpools } from '../hooks/useLinkableSpools';
import { formatSlotLabel, isAmsHtUnit } from '../utils/amsHelpers';
import { linkChoices, movedTagBody, rfidLinkBody, tagLinkError, type RfidTag } from '../utils/rfidTagLink';

export interface LinkTagTarget {
  /** The tag the AMS read in the slot. Omitted when moving a spool's own tag from the spool dialog. */
  tag?: RfidTag | null;
  /** The spool that carries the tag now. Set to move the tag away from it. */
  holder?: InventorySpool | null;
  /** The slot the tag is in; the chosen spool is assigned there. */
  slot?: { printerId: number; amsId: number; trayId: number } | null;
  /** "X1C • AMS A • Slot 1", for the message. */
  location?: string | null;
  /** The holder's slots when the spool editor opened the chooser: the move takes one of them. */
  assignments?: SpoolAssignment[];
  material?: string | null;
  colorHex?: string | null;
}

interface LinkTagModalProps {
  target: LinkTagTarget | null;
  onClose: () => void;
  /** Called after the tag was linked, before onClose. */
  onLinked?: () => void;
}

function assignmentLabel(row: SpoolAssignment): string {
  const slot = formatSlotLabel(row.ams_id, row.tray_id, isAmsHtUnit(row.ams_id), row.ams_id === 255);
  return `${row.printer_name ?? `#${row.printer_id}`} · ${slot}`;
}

/**
 * Link an RFID tag to a spool the person picks, or move it there from the
 * spool that has it (upstream #3658). One call does it: link-tag links the
 * tag, takes it from the holder (``move``), and assigns the slot the way an
 * RFID match does.
 */
export function LinkTagModal({ target, onClose, onLinked }: LinkTagModalProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [assignmentId, setAssignmentId] = useState<number | null>(null);
  const assignments = target?.assignments;
  const assignment = assignments?.length === 1 ? assignments[0] : assignments?.find((row) => row.id === assignmentId);
  const slotChosen = !assignments?.length || !!assignment;
  const isOpen = target !== null;
  const holder = target?.holder ?? null;

  // A new pick each time it opens. Keyed on opening rather than on the target,
  // which a caller may rebuild on every render.
  useEffect(() => {
    if (!isOpen) {
      setSelectedId(null);
      setAssignmentId(null);
    }
  }, [isOpen]);

  const { data: spools, isLoading, isError, refetch } = useLinkableSpools(isOpen);

  const material = target?.material ?? holder?.material ?? null;
  const choices = useMemo(
    () =>
      linkChoices(spools, {
        material,
        colorHex: target?.colorHex ?? holder?.rgba ?? null,
        excludeId: holder?.id ?? null,
      }),
    [spools, material, target?.colorHex, holder],
  );

  const linkMutation = useMutation({
    mutationFn: (spoolId: number) => {
      const body = target?.tag ? rfidLinkBody(target.tag) : movedTagBody(holder!);
      const slot = assignment
        ? { printerId: assignment.printer_id, amsId: assignment.ams_id, trayId: assignment.tray_id }
        : target?.slot;
      return api.linkTagToSpool(spoolId, {
        ...body,
        move: holder ? true : undefined,
        source_spool_id: holder?.id,
        ...(slot ? { printer_id: slot.printerId, ams_id: slot.amsId, tray_id: slot.trayId } : {}),
      });
    },
    onSuccess: (_spool, spoolId) => {
      queryClient.invalidateQueries({ queryKey: ['inventory-spools'] });
      queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
      showToast(
        holder
          ? t('inventory.rfidLink.moved', { from: holder.id, to: spoolId })
          : t('inventory.rfidLink.linked', { id: spoolId }),
        'success',
      );
      onLinked?.();
      onClose();
    },
    onError: (error: Error) => {
      showToast(
        tagLinkError(error, t, holder ? t('inventory.rfidLink.moveFailed') : t('inventory.rfidLink.linkFailed')),
        'error',
      );
      if (error instanceof ApiError && error.status === 409) {
        queryClient.invalidateQueries({ queryKey: ['inventory-spools'] });
        queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
        onClose();
      }
    },
  });

  const chosen = !isError && choices.some(({ spool }) => spool.id === selectedId) ? selectedId : null;

  if (!target) return null;

  const pending = linkMutation.isPending;
  const title = holder ? t('inventory.rfidLink.moveTitle') : t('inventory.rfidLink.linkTitle');
  const message = holder
    ? t('inventory.rfidLink.moveMessage', { id: holder.id })
    : target.location
      ? t('inventory.rfidLink.linkMessageAt', { location: target.location })
      : t('inventory.rfidLink.linkMessage');
  const confirmText = chosen
    ? holder
      ? t('inventory.rfidLink.moveTo', { id: chosen })
      : t('inventory.rfidLink.linkTo', { id: chosen })
    : holder
      ? t('inventory.rfidLink.moveTag')
      : t('inventory.rfidLink.link');

  return (
    <Modal
      onClose={onClose}
      closeDisabled={pending}
      size="lg"
      title={title}
      icon={<Tag className="w-5 h-5 text-bambu-green" />}
      footer={
        <div className="flex gap-2">
          <Button variant="secondary" onClick={onClose} disabled={pending} className="flex-1">
            {t('common.cancel')}
          </Button>
          <Button
            onClick={() => chosen && slotChosen && linkMutation.mutate(chosen)}
            disabled={!chosen || !slotChosen || pending}
            className="flex-1"
          >
            {pending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Tag className="w-4 h-4" />}
            {confirmText}
          </Button>
        </div>
      }
    >
      <div className="p-4 space-y-3">
        <p className="text-sm text-bambu-gray whitespace-pre-line">{message}</p>
        {holder && (
          <p className="text-xs text-amber-400 whitespace-pre-line">{t('inventory.rfidLink.usageStays', { id: holder.id })}</p>
        )}
        {assignments && assignments.length > 1 && (
          <label className="block text-sm text-white">
            {t('inventory.rfidLink.selectSlot')}
            <select
              className="mt-1 w-full rounded border border-bambu-dark-tertiary bg-bambu-dark p-2"
              value={assignmentId ?? ''}
              disabled={pending}
              onChange={(event) => setAssignmentId(Number(event.target.value))}
            >
              <option value="" disabled>
                {t('inventory.rfidLink.selectSlot')}
              </option>
              {assignments.map((row) => (
                <option key={row.id} value={row.id}>
                  {assignmentLabel(row)}
                </option>
              ))}
            </select>
          </label>
        )}
        <SpoolLinkPicker
          choices={choices}
          selectedId={selectedId}
          onSelect={setSelectedId}
          material={material}
          isLoading={isLoading}
          onRetry={isError ? () => { void refetch(); } : undefined}
          disabled={pending}
        />
      </div>
    </Modal>
  );
}
