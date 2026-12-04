// @vitest-environment node
/**
 * The 3D viewer's clipping planes follow the framed model (step-3d-viewer-mesh, stage 0 decision 2): a STEP
 * model of any size stays between near and far once the camera has framed it, and a bed-sized model keeps
 * the planes it always had.
 */
import { describe, expect, it } from 'vitest';

import { cameraPlanesFor, framedPose } from '../../utils/cameraPlanes';

// The viewer frames a model at 1.8 × its largest side; its bounding sphere reaches √3/2 of that side.
function framed(maxDim: number) {
  const distance = maxDim * 1.8;
  return { distance, radius: (maxDim * Math.sqrt(3)) / 2, planes: cameraPlanesFor(maxDim, distance) };
}

describe('cameraPlanesFor', () => {
  it('keeps the planes a bed-sized model always had', () => {
    expect(cameraPlanesFor(200, 360)).toEqual({ near: 0.1, far: 10000 });
  });

  it.each([0.5, 5, 200, 2_000, 20_000, 200_000])('keeps a %s mm model between near and far', (maxDim) => {
    const { distance, radius, planes } = framed(maxDim);
    expect(planes.near).toBeGreaterThan(0);
    expect(planes.near).toBeLessThan(distance - radius);
    expect(planes.far).toBeGreaterThan(distance + radius);
  });

  it('never spreads the planes beyond what the depth buffer resolves', () => {
    for (const maxDim of [0.01, 0.5, 200, 200_000, 5_000_000]) {
      const { planes } = framed(maxDim);
      expect(planes.far / planes.near).toBeLessThanOrEqual(1e6);
    }
  });

  it('an empty model gets the default planes', () => {
    expect(cameraPlanesFor(0, 0)).toEqual({ near: 0.1, far: 10000 });
  });
});

describe('framedPose', () => {
  it('is the pose the viewer frames a model with, and the one Reset returns to', () => {
    const pose = framedPose({ x: 1000, y: 2000, z: 3000 }, 5000);
    const distance = 5000 * 1.8;
    expect(pose.target).toEqual({ x: 1000, y: 2000, z: 3000 });
    expect(pose.position).toEqual({ x: 1000 + distance * 0.7, y: 2000 + distance * 0.5, z: 3000 + distance * 0.7 });
    expect(pose.planes).toEqual(cameraPlanesFor(5000, distance));
  });
});
