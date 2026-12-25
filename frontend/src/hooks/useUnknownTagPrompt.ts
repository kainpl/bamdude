import { useCallback, useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { Printer } from '../api/client';
import { api, ApiError } from '../api/client';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import { useTranslation } from 'react-i18next';
import { getAmsLabel } from '../utils/amsHelpers';
import { isDirectRackModel } from '../utils/printerCapabilities';
import { EXTERNAL_AMS_ID, externalLabel, externalTrayId } from '../utils/trayIds';
import { hasRfidTag, rfidLinkBody, tagLinkError } from '../utils/rfidTagLink';

export interface UnknownTagDetail {
  printer_id: number;
  ams_id: number;
  tray_id: number;
  tag_uid?: string;
  tray_uuid?: string;
  tray_info_idx?: string | null;
  // Backend-provided so the modal doesn't need to look up stale cached
  // `printerStatus` data — the React Query cache often lags the WS event by
  // several seconds while the new MQTT push is being applied.
  tray_type?: string | null;
  tray_color?: string | null;
  tray_sub_brands?: string | null;
  tray_count?: number | null;
  // Untagged spools that match the tag but differ, so the matcher left the
  // choice to the person (upstream #3658). Oldest first.
  candidate_spool_ids?: number[];
}

export interface UnknownSpoolPrompt {
  printer_id: number;
  ams_id: number;
  tray_id: number;
  printer_name: string;
  ams_label: string;
  /** Empty for the one external holder of most printers: it has no slot to name. */
  slot_label: string;
  material: string | null;
  color_hex: string | null;
  brand: string | null;
  tag_uid: string | null;
  tray_uuid: string | null;
  tray_info_idx?: string | null;
  candidate_spool_ids: number[];
}

function slotKey(printer_id: number, ams_id: number, tray_id: number): string {
  return `${printer_id}|${ams_id}|${tray_id}`;
}

export function useUnknownTagPrompt() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { user, authEnabled, hasPermission } = useAuth();
  const [queue, setQueue] = useState<UnknownSpoolPrompt[]>([]);

  const isAuthed = !authEnabled || !!user;
  const current = queue[0] ?? null;

  // The Spoolman status, not the settings cache: every user who may add a
  // spool can read it, and "no settings loaded" is not the built-in
  // inventory. A status that cannot be read adds nowhere.
  const { data: spoolmanStatus, isError: statusUnread } = useQuery({
    queryKey: ['spoolman-status'],
    queryFn: api.getSpoolmanStatus,
    staleTime: 60 * 1000,
    enabled: isAuthed && current !== null,
  });
  const spoolmanMode = spoolmanStatus?.enabled;

  const buildPrompt = useCallback(
    (detail: UnknownTagDetail): UnknownSpoolPrompt | null => {
      // The backend only broadcasts unknown_tag for slots with real tray data,
      // and includes the relevant fields in the payload — no need to fall
      // back to the (often stale) cached printerStatus query for these.
      if (!detail.tray_type) return null;
      const printers = queryClient.getQueryData<Printer[]>(['printers']);
      const printer = printers?.find(p => p.id === detail.printer_id);
      const trayCount = detail.tray_count ?? 4;
      // A tag read on an external input (an H3C hotend's bypass inlet, upstream #3992): the
      // input goes by the printer's own name. Indexes 0 and 1 are every printer's holders, so there
      // the model says whether they are a rack's inputs.
      const external = detail.ams_id === EXTERNAL_AMS_ID;
      const onRack = detail.tray_id >= 2 || isDirectRackModel(printer?.model);
      const rackInput = onRack ? externalLabel(externalTrayId(detail.tray_id)) : '';
      return {
        printer_id: detail.printer_id,
        ams_id: detail.ams_id,
        tray_id: detail.tray_id,
        printer_name: printer?.name ?? `Printer ${detail.printer_id}`,
        ams_label: external ? t('printers.expectedSlot.external') : getAmsLabel(detail.ams_id, trayCount),
        slot_label: external ? rackInput : `${t('inventory.unknownSpoolSlot', 'Slot')} ${detail.tray_id + 1}`,
        material: detail.tray_type ?? null,
        color_hex: detail.tray_color ?? null,
        brand: detail.tray_sub_brands ?? null,
        tag_uid: detail.tag_uid ?? null,
        tray_uuid: detail.tray_uuid ?? null,
        tray_info_idx: detail.tray_info_idx,
        candidate_spool_ids: detail.candidate_spool_ids ?? [],
      };
    },
    [queryClient, t],
  );

  useEffect(() => {
    if (!isAuthed) return;
    const handler = (e: Event) => {
      const ce = e as CustomEvent<UnknownTagDetail>;
      const detail = ce.detail;
      if (!detail) return;
      const prompt = buildPrompt(detail);
      if (!prompt) return;
      setQueue(prev => {
        // One prompt per slot. A new tag or a new set of candidates in the
        // same slot replaces the question; a repeat of it changes nothing —
        // the backend dedupes per (slot, tag), so a repeat here means the
        // person is still looking at the same modal.
        const key = slotKey(prompt.printer_id, prompt.ams_id, prompt.tray_id);
        const index = prev.findIndex(p => slotKey(p.printer_id, p.ams_id, p.tray_id) === key);
        if (index >= 0) {
          const old = prev[index];
          if (old.tag_uid === prompt.tag_uid && old.tray_uuid === prompt.tray_uuid &&
              old.candidate_spool_ids.join() === prompt.candidate_spool_ids.join()) return prev;
          return prev.map((item, i) => (i === index ? prompt : item));
        }
        return [...prev, prompt];
      });
    };
    window.addEventListener('unknown-tag', handler);
    return () => window.removeEventListener('unknown-tag', handler);
  }, [isAuthed, buildPrompt]);

  const dismiss = useCallback((prompt: UnknownSpoolPrompt) => {
    setQueue(prev => prev.filter(item => item !== prompt));
  }, []);

  const refresh = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ['inventory-spools'] });
    queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
  }, [queryClient]);

  const addMutation = useMutation({
    mutationFn: async (prompt: UnknownSpoolPrompt) => {
      const status = await queryClient.fetchQuery({
        queryKey: ['spoolman-status'],
        queryFn: api.getSpoolmanStatus,
        staleTime: 60 * 1000,
      });
      if (status.enabled) {
        await api.createSpoolmanSpoolFromSlot({
          printer_id: prompt.printer_id,
          ams_id: prompt.ams_id,
          tray_id: prompt.tray_id,
        });
      } else {
        // The tag the person was shown: another one in the slot now is refused, never made a spool.
        await api.createSpoolFromSlot({
          printer_id: prompt.printer_id,
          ams_id: prompt.ams_id,
          tray_id: prompt.tray_id,
          tag_uid: prompt.tag_uid ?? undefined,
          tray_uuid: prompt.tray_uuid ?? undefined,
        });
      }
    },
    onSuccess: (_, prompt) => {
      showToast(t('inventory.addToInventorySuccess'), 'success');
      refresh();
      queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-spools'] });
      queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments'] });
      queryClient.invalidateQueries({ queryKey: ['linked-spools'] });
      dismiss(prompt);
    },
    onError: (error: Error, prompt) => {
      const refusal = error instanceof ApiError ? error : null;
      if (refusal?.code === 'spool_created_not_bound') {
        // Created in Spoolman, not bound: a concurrent delete took the number first (C047 S37).
        queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-spools'] });
        showToast(t('inventory.spoolCreatedNotBound', { id: refusal.spoolId ?? '' }), 'warning');
        return;
      }
      showToast(tagLinkError(error, t, error.message || t('inventory.addToInventoryFailed')), 'error');
      // The slot is no longer what the question was about: ask nothing stale.
      if (refusal?.status === 409 && refusal.code !== 'spoolman_mode') {
        refresh();
        dismiss(prompt);
      }
    },
  });

  // Built-in inventory only: link the tag to a spool the person picked and
  // assign the slot, in one call (upstream #3658). Spoolman mode has its own link.
  const linkMutation = useMutation({
    mutationFn: async ({ prompt, spoolId }: { prompt: UnknownSpoolPrompt; spoolId: number }) =>
      api.linkTagToSpool(spoolId, {
        ...rfidLinkBody(prompt),
        printer_id: prompt.printer_id,
        ams_id: prompt.ams_id,
        tray_id: prompt.tray_id,
      }),
    onSuccess: (_spool, { spoolId, prompt }) => {
      showToast(t('inventory.rfidLink.linked', { id: spoolId }), 'success');
      refresh();
      dismiss(prompt);
    },
    onError: (error: Error, { prompt }) => {
      showToast(tagLinkError(error, t, t('inventory.rfidLink.linkFailed')), 'error');
      if (error instanceof ApiError && error.status === 409) {
        refresh();
        dismiss(prompt);
      }
    },
  });

  const isPending = addMutation.isPending || linkMutation.isPending;
  // The built-in add makes a spool of the tag in the slot, so it needs one. A
  // status that could not be read leaves Add on: the add reads it again and
  // says why it cannot, where a dead button would not.
  const canAdd = spoolmanMode === true ||
    (spoolmanMode === false && hasPermission('inventory:update') && hasRfidTag(current)) ||
    (spoolmanMode === undefined && statusUnread);
  const canLink = spoolmanMode === false && canAdd && hasPermission('inventory:read');

  const confirm = useCallback(() => {
    if (!current || isPending || !canAdd) return;
    addMutation.mutate(current);
  }, [current, isPending, canAdd, addMutation]);

  const link = useCallback(
    (spoolId: number) => {
      if (!current || isPending || !canLink) return;
      linkMutation.mutate({ prompt: current, spoolId });
    },
    [current, isPending, canLink, linkMutation],
  );

  const cancel = useCallback(() => {
    if (!current) return;
    dismiss(current);
  }, [current, dismiss]);

  return useMemo(
    () => ({
      prompt: current,
      isPending,
      canLink,
      canAdd,
      adding: addMutation.isPending,
      confirm,
      link,
      cancel,
    }),
    [current, isPending, canLink, canAdd, addMutation.isPending, confirm, link, cancel],
  );
}
