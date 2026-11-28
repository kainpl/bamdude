import type { KProfile } from '../api/client';

/**
 * A direct rack's (H3C / P3C) K-profile row: the PrintTool whose hotend measured it —
 * Bambu Studio's `nozzle_pos` 0x10 + dock (0 / 1 are a toolhead's own nozzle, -1 unknown).
 *
 * Provenance only: Studio selects a slot's K by filament, nozzle diameter and flow, so a
 * K saved on one PrintTool serves every hotend of that spec (vault: inv-kprofile-table-per-nozzle).
 */
export function rackPrintTool(profile: Pick<KProfile, 'nozzle_pos'>): number | null {
  const pos = profile.nozzle_pos ?? -1;
  return pos >= 0x10 ? pos - 0x10 + 1 : null;
}

/** Studio's "Nozzle ID" cell (`nozzle_id_code_to_string`): R for the toolhead's code 0, the PrintTool, else N/A. */
export function nozzleIdLabel(profile: Pick<KProfile, 'nozzle_pos'>): string {
  const pos = profile.nozzle_pos ?? -1;
  if (pos === 0) return 'R';
  return pos >= 0x10 ? String(pos - 0x10 + 1) : 'N/A';
}

/**
 * The prefix of a rack slot's K option (`AMSMaterialsSetting.cpp`, "%d | %s"): R / L for a
 * toolhead's code 0 / 1, the PrintTool for a dock, else N/A.
 */
export function slotKOptionPrefix(profile: Pick<KProfile, 'nozzle_pos'>): string {
  const pos = profile.nozzle_pos ?? -1;
  if (pos === 0) return 'R';
  if (pos === 1) return 'L';
  return pos >= 0x10 ? String((pos & 0x0f) + 1) : 'N/A';
}

/** The hotend fields a delete of the row carries, as Studio sends them — only when the row names one. */
export function rackHotendOf(profile: Pick<KProfile, 'nozzle_pos' | 'nozzle_sn'>): {
  nozzle_pos?: number;
  nozzle_sn?: string;
} {
  const pos = profile.nozzle_pos ?? -1;
  return pos >= 0 ? { nozzle_pos: pos, nozzle_sn: profile.nozzle_sn ?? '' } : {};
}
