import type { PrinterRoutingChannel, PrinterRoutingPreview, RoutingPreview } from '../../api/client';

/**
 * Backend assignment verdict, shared by the button and silent submission.
 * `not_allowed`: the job asks for a filament its author may not print with — no
 * spool changes that, so, like `blocked_target`, it has no override (N52).
 */
export type FeasibilityState = 'unknown' | 'no_target' | 'blocked_now' | 'blocked_target' | 'not_allowed' | 'ok';

/**
 * Local fallback vocabulary, checked against the backend by a drift guard.
 * Both preview paths normally supply their own localised refusal sentence.
 */
export type FeasibilityCode =
  | 'material_mismatch'
  | 'variant_mismatch'
  | 'color_mismatch'
  | 'nozzle_mismatch'
  | 'distinct_sources_required'
  | 'model_mismatch'
  | 'filament_not_allowed'
  | 'source_not_allowed'
  | 'unlisted_source_not_allowed';

export interface FeasibilityReason {
  code: FeasibilityCode;
  /** The used channel this is about; absent for a whole-target refusal. */
  slot?: number;
  wanted?: string;
  /** The trays, as a sentence. `''` means "known to be empty", absent means "not asked". */
  loaded?: string;
  /**
   * The backend's own already-localised sentence, when the verdict came from
   * the routing preview. Rendered as is — re-deriving it here would be a third
   * vocabulary.
   */
  message?: string;
}

export interface FeasibilityVerdict {
  state: FeasibilityState;
  reason?: FeasibilityReason;
  model?: string | null;
}

export const FEASIBLE: FeasibilityVerdict = { state: 'ok' };
/** Not a refusal, but not permission to print either. Queuing requires explicit consent. */
export const UNKNOWN: FeasibilityVerdict = { state: 'unknown' };

export function checkedSlotStatus(channel: PrinterRoutingChannel) {
  const selected = channel.sources.find(source => source.source_id === channel.selected_source_id);
  if (selected?.status === 'compatible') return selected.color_matches ? 'match' : 'type_only';
  if (selected?.status === 'incompatible') return 'mismatch';
  return !selected && channel.status === 'incompatible' ? 'mismatch' : 'unverified';
}

/** The full backend assignment is authoritative; a populated UI array is not. */
export function targetFeasibility(target: PrinterRoutingPreview['targets'][number] | undefined): FeasibilityVerdict {
  if (!target) return UNKNOWN;
  // Before the feed: an offline or unknown printer does not soften it.
  if (target.filament_refusal) return notAllowed(target.filament_refusal);
  const reason = target.reason ? { code: target.reason.code as FeasibilityCode, message: target.reason.message } : undefined;
  if (target.status === 'unknown') return reason ? { state: 'unknown', reason } : UNKNOWN;
  if (target.status === 'compatible') return FEASIBLE;
  return {
    state: target.reason?.code === 'model_mismatch' ? 'blocked_target' : 'blocked_now',
    reason,
  };
}

/**
 * Worst wins: a filament not allowed > wrong target > absent target > cannot
 * print now > unknown > fine.
 * A submission writes one row per (plate, printer),
 * so one pair that cannot print is a row that will sit there — and an unknown
 * beside a proven refusal does not rescue it.
 */
const SEVERITY: Record<FeasibilityState, number> = {
  ok: 0, unknown: 1, blocked_now: 2, no_target: 3, blocked_target: 4, not_allowed: 5,
};

function notAllowed(refusal: { code: string; message: string }): FeasibilityVerdict {
  return { state: 'not_allowed', reason: { code: refusal.code as FeasibilityCode, message: refusal.message } };
}

export function worstVerdict(a: FeasibilityVerdict, b: FeasibilityVerdict): FeasibilityVerdict {
  return SEVERITY[b.state] > SEVERITY[a.state] ? b : a;
}


/** Most frequent reported reason, optionally including incomplete evaluations. */
function previewReason(groups: RoutingPreview['plates'][number]['groups'], includeUnknown = false): FeasibilityReason | undefined {
  const tally = new Map<string, { message: string; count: number }>();
  for (const group of groups) {
    if (group.incompatible <= 0 && !(includeUnknown && group.unknown > 0)) continue;
    for (const reason of group.reasons) {
      const seen = tally.get(reason.code);
      if (seen) seen.count += reason.count;
      else tally.set(reason.code, { message: reason.message, count: reason.count });
    }
  }
  let best: { code: string; message: string; count: number } | undefined;
  for (const [code, entry] of tally) {
    if (!best || entry.count > best.count) best = { code, ...entry };
  }
  if (!best) return undefined;
  // The code vocabulary is the backend's and is wider than ours; the sentence
  // it already localised is what gets rendered, so an unmapped code is harmless.
  return { code: best.code as FeasibilityCode, message: best.message };
}

/**
 * Auto mode, from the routing preview. Preserve uncertainty separately from
 * proven refusal and from the absence of any active target.
 *
 * ⚠️ **Zero compatible is not proof of incompatibility.** With every printer
 * offline the compatible counter is zero too, and the honest answer is "we do
 * not know". Worse, the counters can look complete when the evaluation is not:
 * a printer whose snapshot failed is SKIPPED rather than counted as unknown,
 * and the response says so once, at the top, with `advisory_unavailable`.
 * Hence the fourth conjunct — without it, one incompatible printer beside one
 * skipped printer would be falsely classified as a proven refusal. Both states
 * require explicit consent to queue, but their explanations must differ.
 */
export function autoFeasibility(preview: RoutingPreview | undefined): FeasibilityVerdict {
  if (!preview) return UNKNOWN;
  const advisoryUnavailable = preview.advisory_unavailable === true;
  // ⚠️ The accumulator starts EMPTY, not at `FEASIBLE`: a preview whose every
  // plate was skipped evaluated nothing, and "nothing was evaluated" is not
  // "everything is fine" — it is `unknown`, which is what an unevaluated farm
  // has always been told to answer. Seeding `UNKNOWN` instead would be wrong
  // the other way: `unknown` is WORSE than `ok` under `SEVERITY`, so it would
  // swallow every genuine `ok` and the function could never return one.
  let worst: FeasibilityVerdict | undefined;
  for (const plate of preview.plates) {
    // A plate that could not be read at all is already what `routingSourceReady`
    // holds the button on; it is not a compatibility answer.
    if (plate.status !== 'ok') continue;
    // The plate's own filaments against the asker's access: whatever the farm shows.
    const verdict = plate.filament_refusal
      ? notAllowed(plate.filament_refusal)
      : platePreviewVerdict(plate, advisoryUnavailable);
    worst = worst ? worstVerdict(worst, verdict) : verdict;
  }
  return worst ?? UNKNOWN;
}

function platePreviewVerdict(
  plate: RoutingPreview['plates'][number],
  advisoryUnavailable: boolean,
): FeasibilityVerdict {
  const total = (key: 'compatible' | 'unknown' | 'incompatible') =>
    plate.groups.reduce((sum, group) => sum + (group[key] ?? 0), 0);
  const incompatible = total('incompatible');
  const compatible = total('compatible');
  const unknown = total('unknown');

  if (incompatible > 0 && compatible === 0 && unknown === 0 && !advisoryUnavailable) {
    return { state: 'blocked_now', reason: previewReason(plate.groups) };
  }
  // Zero READY with something compatible is an ordinary busy farm — the job
  // waits, which is what a queue is for. Other unevaluated printers do not
  // invalidate an already confirmed assignment for this plate.
  if (compatible > 0) return FEASIBLE;
  if (advisoryUnavailable || unknown > 0) {
    return { state: 'unknown', reason: previewReason(plate.groups, true) };
  }
  // With a complete preview, no groups means no active target in the chosen
  // model/location scope — not missing telemetry from an existing target.
  if (plate.groups.length === 0) return { state: 'no_target', model: plate.target_model ?? plate.model };
  return UNKNOWN;
}
