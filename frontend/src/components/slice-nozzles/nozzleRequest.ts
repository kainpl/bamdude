// What a slice request says about the printers' nozzles (G01·П1 §11). Pure: the dialog keeps
// the person's picks, this turns them into the request's two fields. Only what a person changed
// goes out – the plan fills every other entry itself, by its own rules (§6, §8), which the
// frontend does not have.
import type { NozzleFlowName, SliceRequest } from '../../api/client';
import { sidecarAtLeast } from '../../utils/sidecarVersion';

export type FilamentSide = 0 | 1 | 2;

/** The sidecar takes a flow list and a filament map from this version on. */
export const SIDECAR_MAP_FLOW_VERSION = '1.3.0';
/** From this version on the sidecar takes every Bambu Studio flow class, not only Standard and High Flow. */
export const SIDECAR_ALL_FLOWS_VERSION = '1.5.0';

const FIRST_FLOWS: readonly NozzleFlowName[] = ['Standard', 'High Flow'];

/** The classes a picker may offer: none below sidecar 1.3.0 or while its version is not known,
 * Standard and High Flow before 1.5.0, all of them from it. */
export function flowsOffered(
  classes: readonly NozzleFlowName[],
  sidecarVersion: string | null | undefined,
): NozzleFlowName[] {
  if (!sidecarAtLeast(sidecarVersion, SIDECAR_MAP_FLOW_VERSION)) return [];
  if (!sidecarAtLeast(sidecarVersion, SIDECAR_ALL_FLOWS_VERSION)) return classes.filter((c) => FIRST_FLOWS.includes(c));
  return [...classes];
}

/** The sides a set saved from the Slice dialog keeps (§10): none when every one is Auto. */
export function savedSides(sides: readonly FilamentSide[]): FilamentSide[] | null {
  return sides.some((side) => side !== 0) ? [...sides] : null;
}

export function nozzleRequestFields({
  changedFlow,
  sides,
  useEmbedded,
  sidecarVersion,
}: {
  /** One per slicer extruder: the class a person picked, null where they left it to the plan. */
  changedFlow: readonly (NozzleFlowName | null)[];
  /** One per filament, in `filament_presets` order. */
  sides: readonly FilamentSide[];
  useEmbedded: boolean;
  sidecarVersion: string | null | undefined;
}): Pick<SliceRequest, 'nozzle_volume_type' | 'filament_map'> {
  // A slice with the file's own settings takes the file's flow and map (§8).
  if (useEmbedded) return {};
  const out: Pick<SliceRequest, 'nozzle_volume_type' | 'filament_map'> = {};
  const flows = changedFlow.map((name) => (name && flowsOffered([name], sidecarVersion).length ? name : null));
  if (flows.some((name) => name !== null)) out.nozzle_volume_type = flows;
  // Sides go whatever the sidecar: one too old refuses them with the reason (§11), they are
  // never dropped in silence.
  if (sides.some((side) => side !== 0)) out.filament_map = [...sides];
  return out;
}
