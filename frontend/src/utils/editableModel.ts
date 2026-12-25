import * as THREE from 'three';
import { instanceBounds, viewerQuaternion, type ObjectPosition, type RotationAngles } from './objectRotation';

/**
 * The scene graph of the Slice dialog's object editor (upstream #3971): one group per build item, turned
 * and moved about the centre of its printed geometry, as the backend's `model_orientation.py` does it.
 *
 * Modifiers, negative volumes and support helpers are drawn, but move neither the pivot nor the height an
 * object is put down at.
 */

/** One object of the file as the editor lists it. */
export interface EditableModelObject {
  /** The build item's place in the file, from 0: what the slice names it by. */
  instanceIndex: number;
  name: string | null;
  plateId: number | null;
}

/** The printed bounds of an instance; of an instance with nothing printed, everything it draws. */
function pivotBounds(instance: THREE.Group): THREE.Box3 {
  const printed = instanceBounds(instance, true);
  return printed.isEmpty() ? instanceBounds(instance) : printed;
}

/** The editable instances of a model group, by the build item's index. */
export function editableInstances(root: THREE.Group): Map<number, THREE.Group> {
  const found = new Map<number, THREE.Group>();
  for (const child of root.children) {
    if (child instanceof THREE.Group && typeof child.userData.instanceIndex === 'number') {
      found.set(child.userData.instanceIndex, child);
    }
  }
  return found;
}

/** Give each instance, whose vertices hold its place, a local frame about its centre. */
export function prepareEditableInstances(root: THREE.Group): void {
  for (const instance of editableInstances(root).values()) {
    const box = pivotBounds(instance);
    const centre = box.getCenter(new THREE.Vector3());
    instance.traverse((mesh) => {
      if (mesh instanceof THREE.Mesh) mesh.geometry.translate(-centre.x, -centre.y, -centre.z);
    });
    instance.position.copy(centre);
    instance.userData.rotationPivot = centre.clone();
    instance.userData.originalMinY = box.min.y;
  }
}

/** What stands on the plate: the printed bounds of an editable model, everything else as drawn. */
export function printedModelBounds(root: THREE.Group): THREE.Box3 {
  const printed = new THREE.Box3();
  for (const instance of editableInstances(root).values()) {
    const bounds = instanceBounds(instance, true);
    if (!bounds.isEmpty()) printed.union(bounds);
  }
  return printed.isEmpty() ? new THREE.Box3().setFromObject(root) : printed;
}

/** Put a turned instance back at the height it had in the file. */
export function keepHeight(instance: THREE.Group): void {
  instance.position.y += (instance.userData.originalMinY as number) - pivotBounds(instance).min.y;
}

/** Turn and move an instance from its place in the file. */
export function applyManualTransforms(instance: THREE.Group, rotation: RotationAngles, position: ObjectPosition): void {
  const pivot = instance.userData.rotationPivot as THREE.Vector3;
  // printer +Y runs along the viewer's -Z
  instance.position.set(pivot.x + position.x, pivot.y, pivot.z - position.y);
  instance.quaternion.copy(viewerQuaternion(rotation));
  keepHeight(instance);
}

/** How far a dragged instance is from its place in the file, in printer axes and tenths of a millimetre. */
export function manualPosition(instance: THREE.Group): ObjectPosition {
  const pivot = instance.userData.rotationPivot as THREE.Vector3;
  const tenths = (value: number) => Math.round(value * 10) / 10 || 0;
  return { x: tenths(instance.position.x - pivot.x), y: tenths(pivot.z - instance.position.z) };
}
