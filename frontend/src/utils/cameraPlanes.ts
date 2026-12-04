/**
 * The 3D viewer's clipping planes for a framed model (step-3d-viewer-mesh, stage 0 decision 2).
 *
 * The viewer frames a model at a distance proportional to its largest side; fixed planes (0.1 … 10 000) put a
 * model of a few metres — a STEP assembly in millimetres — past `far`, and it vanished. The planes follow the
 * model instead: `far` leaves ten times the reach for zooming out, `near` comes close enough for a small part,
 * and the two never spread wider than a depth buffer resolves. A bed-sized model keeps the planes it had.
 */

const DEFAULT_NEAR = 0.1;
const DEFAULT_FAR = 10_000;
const MAX_RATIO = 5e5; // far / near stays well inside 1e6, rounding included

export function cameraPlanesFor(maxDim: number, distance: number): { near: number; far: number } {
  if (!(maxDim > 0) || !(distance > 0)) return { near: DEFAULT_NEAR, far: DEFAULT_FAR };
  const far = Math.max(DEFAULT_FAR, (distance + maxDim) * 10);
  const near = Math.max(far / MAX_RATIO, Math.min(DEFAULT_NEAR, distance / 100));
  return { near, far };
}

export interface Point3 {
  x: number;
  y: number;
  z: number;
}

/** The pose the viewer frames a model with — 1.8 × its largest side from its centre, the planes following it —
 *  and the one Reset returns to, so a model of any size stays in view after Reset too. */
export function framedPose(
  center: Point3,
  maxDim: number,
): { position: Point3; target: Point3; planes: { near: number; far: number } } {
  const distance = maxDim * 1.8;
  return {
    position: { x: center.x + distance * 0.7, y: center.y + distance * 0.5, z: center.z + distance * 0.7 },
    target: { x: center.x, y: center.y, z: center.z },
    planes: cameraPlanesFor(maxDim, distance),
  };
}
