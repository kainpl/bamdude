// @vitest-environment node
/**
 * The feasibility verdict itself, away from the dialog that renders it.
 *
 * `PrintModalFeasibility.test.tsx` pins what the operator SEES; this pins the
 * decision behind it, where the two counter-examples that made the first design
 * wrong live: a channel's status word is not the verdict, and a counter of zero
 * is not a proof.
 *
 * Specific targets carry the full resolver verdict and its own refusal sentence;
 * this adapter must not reconstruct either from the channel display status.
 */

import { describe, it, expect } from 'vitest';
import {
  FEASIBLE,
  UNKNOWN,
  autoFeasibility,
  targetFeasibility,
  worstVerdict,
  type FeasibilityVerdict,
} from '../../../components/PrintModal/feasibility';
import type { RoutingPreview } from '../../../api/client';


describe('worstVerdict', () => {
  const blockedNow: FeasibilityVerdict = { state: 'blocked_now' };
  const blockedTarget: FeasibilityVerdict = { state: 'blocked_target' };

  it('ranks a wrong target above a plate that cannot print now', () => {
    expect(worstVerdict(blockedNow, blockedTarget)).toBe(blockedTarget);
    expect(worstVerdict(blockedTarget, blockedNow)).toBe(blockedTarget);
  });

  it('⚠️ does not let an unknown rescue a proven refusal', () => {
    // A submission writes one row per (plate, printer): one pair that cannot
    // print is a row that will sit there, whatever the machine beside it says.
    expect(worstVerdict(UNKNOWN, blockedNow)).toBe(blockedNow);
    expect(worstVerdict(blockedNow, UNKNOWN)).toBe(blockedNow);
  });

  it('counts not knowing as worse than fine', () => {
    expect(worstVerdict(FEASIBLE, UNKNOWN)).toBe(UNKNOWN);
    expect(worstVerdict(UNKNOWN, FEASIBLE)).toBe(UNKNOWN);
  });

  it('keeps the first argument when the two are equal', () => {
    expect(worstVerdict(FEASIBLE, FEASIBLE)).toBe(FEASIBLE);
  });

  it('ranks a filament the author may not use above every other answer', () => {
    const notAllowed: FeasibilityVerdict = { state: 'not_allowed' };
    expect(worstVerdict(blockedTarget, notAllowed)).toBe(notAllowed);
    expect(worstVerdict(notAllowed, blockedTarget)).toBe(notAllowed);
    expect(worstVerdict(notAllowed, UNKNOWN)).toBe(notAllowed);
  });
});

describe('targetFeasibility uses the backend verdict', () => {
  it('does not turn a populated mapping into permission', () => {
    expect(targetFeasibility({ printer_id: 1, plate_id: 1, status: 'incompatible', mapping: [0],
      reason: { code: 'variant_mismatch', message: 'Profile differs' } }))
      .toEqual({ state: 'blocked_now', reason: { code: 'variant_mismatch', message: 'Profile differs' } });
  });
  it('unknown is not evidence of incompatibility', () => {
    expect(targetFeasibility(undefined)).toBe(UNKNOWN);
    expect(targetFeasibility({ printer_id: 1, plate_id: 1, status: 'unknown', mapping: null, reason: null })).toBe(UNKNOWN);
  });
  it('model refusal has no override', () => {
    expect(targetFeasibility({ printer_id: 1, plate_id: 1, status: 'incompatible', mapping: null,
      reason: { code: 'model_mismatch', message: 'Wrong model' } }).state).toBe('blocked_target');
  });
  it('⚠️ a filament the author may not use refuses even an offline printer – no spool changes it', () => {
    const refusal = { code: 'filament_not_allowed', message: 'Not allowed: ABS.', params: { filament: 'ABS' } };
    for (const status of ['unknown', 'compatible', 'incompatible'] as const) {
      expect(targetFeasibility({ printer_id: 1, plate_id: 1, status, mapping: status === 'compatible' ? [0] : null,
        reason: status === 'unknown' ? { code: 'printer_offline', message: 'Offline' } : null, filament_refusal: refusal }))
        .toEqual({ state: 'not_allowed', reason: { code: 'filament_not_allowed', message: 'Not allowed: ABS.' } });
    }
  });
  it('a spool the author may not use is the feed\'s answer, not a refusal of the file', () => {
    expect(targetFeasibility({ printer_id: 1, plate_id: 1, status: 'incompatible', mapping: null,
      reason: { code: 'source_not_allowed', message: 'That spool is not allowed.' }, filament_refusal: null, blocked_sources: [0] }))
      .toEqual({ state: 'blocked_now', reason: { code: 'source_not_allowed', message: 'That spool is not allowed.' } });
  });
  it('preserves a partial profile refusal without upgrading unknown to incompatible', () => {
    expect(targetFeasibility({ printer_id: 1, plate_id: 1, status: 'unknown', mapping: null,
      reason: { code: 'variant_mismatch', message: 'PETG P8e36324 differs from PETG GFG99.' } }))
      .toEqual({ state: 'unknown', reason: { code: 'variant_mismatch', message: 'PETG P8e36324 differs from PETG GFG99.' } });
  });
});

describe('autoFeasibility reads the preview three-valued', () => {
  const group = (over: Partial<RoutingPreview['plates'][number]['groups'][number]> = {}) => ({
    key: 'X1C/1/present',
    model: 'X1C',
    nozzles: 1,
    ams: 'present' as const,
    total: 1,
    compatible: 0,
    unknown: 0,
    incompatible: 0,
    ready: 0,
    reasons: [],
    ...over,
  });

  const preview = (
    groups: ReturnType<typeof group>[],
    over: { advisoryUnavailable?: boolean; status?: 'ok' | 'unavailable' } = {},
  ): RoutingPreview => ({
    advisory_unavailable: over.advisoryUnavailable ?? false,
    plates: [
      {
        requested_plate_id: 1,
        plate_id: 1,
        status: over.status ?? 'ok',
        reason: null,
        model: 'X1C',
        filaments: [],
        groups,
      },
    ],
  });

  const refused = [
    { code: 'material_mismatch', message: 'No compatible filament source is available.', count: 1 },
  ];

  it('answers unknown with no preview in hand', () => {
    expect(autoFeasibility(undefined)).toBe(UNKNOWN);
  });

  it('blocks only on all four conjuncts: incompatible, nothing compatible, nothing unknown, nothing skipped', () => {
    const verdict = autoFeasibility(preview([group({ incompatible: 1, reasons: refused })]));
    expect(verdict.state).toBe('blocked_now');
    expect(verdict.reason?.message).toBe('No compatible filament source is available.');
  });

  it('⚠️ does not block when a printer was skipped entirely (advisory_unavailable)', () => {
    // Counters that look complete while the evaluation is not: without the
    // fourth conjunct one incompatible beside one skipped printer would block.
    const verdict = autoFeasibility(
      preview([group({ incompatible: 1, reasons: refused })], { advisoryUnavailable: true }),
    );
    expect(verdict.state).toBe('unknown');
  });

  it('⚠️ does not block when something is merely unknown – zero compatible is not proof', () => {
    const verdict = autoFeasibility(
      preview([group({ incompatible: 1, unknown: 1, total: 2, reasons: refused })]),
    );
    expect(verdict.state).toBe('unknown');
  });

  it('is fine with a farm that is compatible but busy', () => {
    // Zero READY with something compatible is an ordinary busy farm: the job
    // waits, which is what a queue is for.
    expect(autoFeasibility(preview([group({ compatible: 2, total: 2, ready: 0 })])).state).toBe('ok');
  });

  it('a confirmed candidate is enough even if another printer is unknown or skipped', () => {
    expect(autoFeasibility(preview([group({ compatible: 1, unknown: 1, total: 2 })],
      { advisoryUnavailable: true })).state).toBe('ok');
  });

  it('distinguishes an absent model from failed telemetry', () => {
    expect(autoFeasibility(preview([]))).toEqual({ state: 'no_target', model: 'X1C' });
    expect(autoFeasibility(preview([], { advisoryUnavailable: true })).state).toBe('unknown');
    const selected = preview([]);
    selected.plates[0].target_model = 'P1S';
    expect(autoFeasibility(selected)).toEqual({ state: 'no_target', model: 'P1S' });
  });

  it('checks every plate: a missing target is not rescued by another compatible plate', () => {
    const ready = preview([group({ compatible: 1 })]);
    ready.plates.push({ ...preview([]).plates[0], requested_plate_id: 2, plate_id: 2, model: 'P2S' });
    expect(autoFeasibility(ready)).toEqual({ state: 'no_target', model: 'P2S' });
  });

  it('keeps the partial reason when all known PETG profiles differ but telemetry is incomplete', () => {
    expect(autoFeasibility(preview([group({ unknown: 1,
      reasons: [{ code: 'variant_mismatch', message: 'Different PETG profiles.', count: 1 }] })])))
      .toEqual({ state: 'unknown', reason: { code: 'variant_mismatch', message: 'Different PETG profiles.' } });
  });

  it('⚠️ answers unknown, not ok, when no plate could be evaluated', () => {
    // An accumulator seeded `FEASIBLE` reported "everything is fine" for a
    // preview in which nothing at all had been judged.
    expect(
      autoFeasibility(preview([group({ compatible: 1 })], { status: 'unavailable' })).state,
    ).toBe('unknown');
    expect(autoFeasibility({ advisory_unavailable: false, plates: [] }).state).toBe('unknown');
  });

  it('⚠️ a plate whose filament the author may not use is refused whatever the farm shows', () => {
    const offline = preview([group({ unknown: 2, total: 2 })], { advisoryUnavailable: true });
    offline.plates[0].filament_refusal = { code: 'filament_not_allowed', message: 'Not allowed: ABS.' };
    expect(autoFeasibility(offline)).toEqual({
      state: 'not_allowed', reason: { code: 'filament_not_allowed', message: 'Not allowed: ABS.' },
    });
    // And one plate is enough: a second, compatible plate does not rescue it.
    const fine = preview([group({ compatible: 1 })]);
    offline.plates.push({ ...fine.plates[0], requested_plate_id: 2, plate_id: 2 });
    expect(autoFeasibility(offline).state).toBe('not_allowed');
  });

  it('takes the refusal the most printers agreed on', () => {
    const verdict = autoFeasibility(
      preview([
        group({
          incompatible: 3,
          reasons: [
            { code: 'material_mismatch', message: 'No compatible filament source is available.', count: 1 },
            { code: 'color_mismatch', message: 'The required color is not loaded.', count: 2 },
          ],
        }),
      ]),
    );
    expect(verdict.reason?.message).toBe('The required color is not loaded.');
  });
});
