import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { TransformControls } from 'three/examples/jsm/controls/TransformControls.js';
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js';
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js';
import { loadBoundedStl, ViewMeshLoadError } from '../utils/boundedStl';
import { framedPose, type Point3 } from '../utils/cameraPlanes';
import { OBJLoader } from 'three/examples/jsm/loaders/OBJLoader.js';
import JSZip from 'jszip';
import { Loader2, RotateCcw, ZoomIn, ZoomOut, Box, Grid3x3, Download } from 'lucide-react';
import { Button } from './Button';
import { getAuthToken } from '../api/client';
import { bedOfPrinterValues, type BedVolume } from '../utils/printerBed';
import {
  applyManualTransforms,
  editableInstances,
  keepHeight,
  manualPosition,
  prepareEditableInstances,
  printedModelBounds,
  type EditableModelObject,
} from '../utils/editableModel';
import {
  anglesFromViewerQuaternion,
  ZERO_POSITION,
  ZERO_ROTATION,
  type ObjectPosition,
  type ObjectPositionMap,
  type ObjectRotationMap,
  type RotationAngles,
} from '../utils/objectRotation';

interface BuildVolume {
  x: number;
  y: number;
  z: number;
}

interface ModelViewerProps {
  url: string;
  /** A 3MF already in hand, drawn instead of `url`. Never pass it as a `blob:` address: the page's own CSP
   *  (`connect-src 'self'`) lets nothing fetch one. */
  content?: Blob | null;
  fileType?: string;
  buildVolume?: BuildVolume;
  filamentColors?: string[];
  selectedPlateId?: number | null;
  /** SPA theme — drives scene background + grid contrast so the bed
   *  doesn't look misplaced inside a light-mode modal. */
  theme?: 'light' | 'dark';
  /** Optional filename stem used by the Export PNG button. Falls back
   *  to "model-preview" when caller didn't pass anything meaningful. */
  exportFilename?: string;
  className?: string;
  /** Read an STL body under this bound (`readBoundedStl`), aborted when the file changes or the viewer goes —
   *  a STEP file's view mesh. Without it an STL is read as it always was. */
  maxTriangles?: number;
  /** Told why the STL did not load: a refused response with its closed code (`{detail: {error}}`), or a body
   *  the bound refused (status 200, code `too_large` / `malformed`). */
  onLoadFailure?: (failure: { status: number; code: string | null }) => void;
  /** The Slice dialog's editor of single objects (upstream #3971). Keeps each build item an object of its
   *  own and draws the edits below, with or without a gizmo. */
  geometryEditing?: boolean;
  /** The selected object has a gizmo that turns it. */
  rotationEditing?: boolean;
  /** The selected object has a gizmo that moves it over the bed. */
  positionEditing?: boolean;
  /** The edits, by the build item's index in the file, in printer axes. */
  objectRotations?: ObjectRotationMap;
  objectPositions?: ObjectPositionMap;
  selectedInstanceIndex?: number | null;
  onSelectInstance?: (index: number) => void;
  onObjectRotationChange?: (index: number, rotation: RotationAngles) => void;
  onObjectPositionChange?: (index: number, position: ObjectPosition) => void;
  /** Told the file's objects once it is read. */
  onEditableObjectsChange?: (objects: EditableModelObject[]) => void;
}

// One identity, so an edit effect does not run on every render of a viewer without edits.
const NO_ROTATIONS: ObjectRotationMap = Object.freeze({});
const NO_POSITIONS: ObjectPositionMap = Object.freeze({});

interface MeshData {
  vertices: number[];
  triangles: number[];
  // A component's own placement inside its object, applied with the build item's (upstream #3674).
  componentTransform?: THREE.Matrix4;
  extruder: number; // Per-mesh extruder index for coloring
  /** False for auxiliary volumes: visible, but absent from slicing bounds. */
  printable?: boolean;
}

// Keep in step with model_orientation.py's printed-placement filter. An
// explicit normal/custom part type wins over the 3MF object type; an unconfigured
// component uses the core 3MF default of type="model".
const NON_PRINTED_PART_TYPES = new Set(['modifier_part', 'negative_part', 'support_enforcer', 'support_blocker']);
const MAX_COMPONENT_DEPTH = 64;
// Keep in step with model_orientation.py's total expanded-placement budget.
const MAX_COMPONENT_PLACEMENTS = 20_000;
const YIELD_EVERY_N_COMPONENT_PLACEMENTS = 64;
// Thrown past MAX_COMPONENT_PLACEMENTS; the viewer shows it translated.
class ComponentLimitError extends Error {
  constructor() {
    super(`The 3MF exceeds the ${MAX_COMPONENT_PLACEMENTS.toLocaleString('en-US')}-component placement safety limit`);
    this.name = 'ComponentLimitError';
  }
}
function isPrintablePart(partType: string | null, objectType: string | null): boolean {
  return partType != null ? !NON_PRINTED_PART_TYPES.has(partType) : (objectType ?? 'model') === 'model';
}

interface ObjectData {
  id: string;
  meshes: MeshData[];
  defaultExtruder: number; // Default extruder for object (used if mesh doesn't have specific one)
  plateId?: number | null;
}

interface BuildItem {
  // Raw zero-based <build><item> position, including shared-object copies.
  instanceIndex: number;
  objectId: string;
  name: string | null;
  transform: THREE.Matrix4;
  extruder?: number; // Can override object's extruder
  plateId?: number | null;
}

interface Parsed3MFData {
  objects: Map<string, ObjectData>;
  buildItems: BuildItem[];
  plateBounds: Map<number, { minX: number; minY: number; maxX: number; maxY: number }>;
  plateOffsets: Map<number, { offsetX: number; offsetY: number }>;
  /** The bed the project was laid out on, and how many plates it has: together, where each plate begins. */
  bed: BedVolume | null;
  plateCount: number;
}

/** 3MF units in millimetres; a document that names none is in millimetres. */
const MM_PER_UNIT: Record<string, number> = {
  micron: 0.001,
  millimeter: 1,
  centimeter: 10,
  inch: 25.4,
  foot: 304.8,
  meter: 1000,
};
function mmPerUnit(doc: Document): number {
  return MM_PER_UNIT[doc.documentElement?.getAttribute('unit') ?? 'millimeter'] ?? 1;
}

/** Bambu Studio and OrcaSlicer lay the plates out in rows, a fifth of a bed apart. */
function plateOrigin({ bed, plateCount }: Parsed3MFData, plateId: number): { x: number; y: number } | null {
  if (plateId === 1) return { x: 0, y: 0 };
  if (!bed || plateId < 1 || plateId > plateCount) return null;
  const columns = Math.ceil(Math.sqrt(plateCount));
  return {
    x: ((plateId - 1) % columns) * 1.2 * bed.x,
    y: -Math.floor((plateId - 1) / columns) * 1.2 * bed.y,
  };
}

// Yield to the browser event loop so the main thread can repaint, process
// user input (especially the modal's close button), and avoid the "page
// unresponsive" dialog while we crunch through large 3MFs in straight-line
// JS. setTimeout(_, 0) is enough — we just need to surrender control so
// queued tasks run (#1412).
function nextTick(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

// Yield once per N iterations of a hot loop — ~5-10 ms of work per batch on a
// typical desktop: fine-grained enough to keep frames flowing, coarse enough
// not to drown the loop in setTimeout dispatch overhead.
const YIELD_EVERY_N_VERTICES = 20000;
const YIELD_EVERY_N_TRIANGLES = 20000;

// Parse 3MF transform - keep in 3MF coordinate space (Z-up)
// and in millimetres: ``scale`` is the document's unit.
function parseTransform3MF(transformStr: string | null, scale: number): THREE.Matrix4 {
  const matrix = new THREE.Matrix4();
  if (!transformStr) {
    return matrix; // Identity matrix
  }

  // 3MF stores an affine transform for row vectors ("m00 m01 m02 m10 m11 m12 m20 m21
  // m22 m30 m31 m32", the translation last). Transpose its linear part for Three.js
  // column vectors and put the translation in column four (upstream #3674).
  const values = transformStr.trim().split(/\s+/).map(parseFloat);
  if (values.length >= 12) {
    matrix.set(
      values[0], values[3], values[6], values[9] * scale,
      values[1], values[4], values[7], values[10] * scale,
      values[2], values[5], values[8], values[11] * scale,
      0, 0, 0, 1
    );
  }
  return matrix;
}

async function parseMeshFromDoc(
  doc: Document,
  defaultExtruder = 0,
  printable = true,
  objectId?: string,
): Promise<MeshData[]> {
  const meshes: MeshData[] = [];
  const scale = mmPerUnit(doc);
  const owner = objectId === undefined
    ? doc
    : Array.from(doc.getElementsByTagName('object'))
      .find(object => object.getAttribute('id') === objectId);
  const meshElements = owner === undefined
    ? []
    : objectId === undefined
      ? Array.from(owner.getElementsByTagName('mesh'))
      : Array.from(owner.children).filter(child => child.localName === 'mesh');

  for (let j = 0; j < meshElements.length; j++) {
    const meshEl = meshElements[j];
    const vertices: number[] = [];
    const triangles: number[] = [];

    const vertexElements = meshEl.getElementsByTagName('vertex');
    for (let k = 0; k < vertexElements.length; k++) {
      const v = vertexElements[k];
      vertices.push(
        parseFloat(v.getAttribute('x') || '0') * scale,
        parseFloat(v.getAttribute('y') || '0') * scale,
        parseFloat(v.getAttribute('z') || '0') * scale
      );
      if (k > 0 && k % YIELD_EVERY_N_VERTICES === 0) {
        await nextTick();
      }
    }

    const triangleElements = meshEl.getElementsByTagName('triangle');
    for (let k = 0; k < triangleElements.length; k++) {
      const t = triangleElements[k];
      triangles.push(
        parseInt(t.getAttribute('v1') || '0'),
        parseInt(t.getAttribute('v2') || '0'),
        parseInt(t.getAttribute('v3') || '0')
      );
      if (k > 0 && k % YIELD_EVERY_N_TRIANGLES === 0) {
        await nextTick();
      }
    }

    if (vertices.length > 0 && triangles.length > 0) {
      meshes.push({ vertices, triangles, extruder: defaultExtruder, printable });
    }
  }
  return meshes;
}

function parsePlateIdFromAttributes(element: Element): number | null {
  const plateAttribute = Array.from(element.attributes).find((attr) => {
    const name = attr.name.toLowerCase();
    return (
      name === 'plate_id' ||
      name === 'plater_id' ||
      name === 'plateid' ||
      name === 'platerid' ||
      name.endsWith(':plate_id') ||
      name.endsWith(':plater_id')
    );
  });

  if (!plateAttribute?.value) return null;
  const parsed = Number.parseInt(plateAttribute.value, 10);
  return Number.isFinite(parsed) ? parsed : null;
}

async function parse3MF(arrayBuffer: ArrayBuffer): Promise<Parsed3MFData> {
  let zip: JSZip;
  try {
    zip = await JSZip.loadAsync(arrayBuffer);
  } catch {
    throw new Error('Unsupported file format');
  }
  const objects = new Map<string, ObjectData>();
  const buildItems: BuildItem[] = [];
  const plateBounds = new Map<number, { minX: number; minY: number; maxX: number; maxY: number }>();
  const plateOffsets = new Map<number, { offsetX: number; offsetY: number }>();
  let bed: BedVolume | null = null;
  let plateCount = 0;
  const parser = new DOMParser();
  const modelFiles = new Map<string, Promise<Document | null>>();

  // Cache immutable document reads, including in-flight reads, for this parse
  // only. Visitors retain their own transforms, flags and cloned ancestry sets.
  function loadModelFile(path: string): Promise<Document | null> {
    // Normalize path (remove leading slash)
    const normalizedPath = path.startsWith('/') ? path.slice(1) : path;
    let modelFile = modelFiles.get(normalizedPath);
    if (!modelFile) {
      modelFile = (async () => {
        const file = zip.files[normalizedPath];
        if (!file) return null;
        const content = await file.async('string');
        return parser.parseFromString(content, 'application/xml');
      })();
      modelFiles.set(normalizedPath, modelFile);
    }
    return modelFile;
  }

  // Parse model_settings.config to get extruder assignments
  // Maps: object ID -> default extruder, and (object ID, part ID) -> part-specific extruder
  const extruderMapById = new Map<string, number>();
  const partExtruderMap = new Map<string, number>(); // Key: "objectId:partId"
  const partTypeMap = new Map<string, string>(); // Same root-object/direct-component key
  const objectNameById = new Map<string, string>();
  const plateAssignmentsByObjectId = new Map<string, Set<number>>();
  const plateAssignmentsByInstance = new Map<string, number>();
  const modelSettingsFile = zip.files['Metadata/model_settings.config'];
  if (modelSettingsFile) {
    try {
      const content = await modelSettingsFile.async('string');
      const doc = parser.parseFromString(content, 'application/xml');
      const objectElements = doc.getElementsByTagName('object');
      for (let i = 0; i < objectElements.length; i++) {
        const objEl = objectElements[i];
        const objectId = objEl.getAttribute('id');
        if (!objectId) continue;

        // Find object-level extruder + name
        const directMetadata = Array.from(objEl.children).filter(
          (el) => el.tagName === 'metadata' && el.getAttribute('key') === 'extruder'
        );
        if (directMetadata.length > 0) {
          const extruderVal = directMetadata[0].getAttribute('value');
          if (extruderVal) {
            extruderMapById.set(objectId, Math.max(0, parseInt(extruderVal, 10) - 1));
          }
        }

        const nameMetadata = Array.from(objEl.children).find(
          (el) => el.tagName === 'metadata' && el.getAttribute('key') === 'name'
        );
        const objectName = nameMetadata?.getAttribute('value');
        if (objectName) {
          objectNameById.set(objectId, objectName);
        }

        // Find part-level extruders
        const partElements = objEl.getElementsByTagName('part');
        for (let j = 0; j < partElements.length; j++) {
          const partEl = partElements[j];
          const partId = partEl.getAttribute('id');
          if (!partId) continue;
          // Bambu defaults a declared part without a subtype to a printed one.
          partTypeMap.set(`${objectId}:${partId}`, partEl.getAttribute('subtype') || 'normal_part');

          // Look for extruder in part's direct children
          const partMetadata = Array.from(partEl.children).filter(
            (el) => el.tagName === 'metadata' && el.getAttribute('key') === 'extruder'
          );
          if (partMetadata.length > 0) {
            const extruderVal = partMetadata[0].getAttribute('value');
            if (extruderVal) {
              partExtruderMap.set(`${objectId}:${partId}`, Math.max(0, parseInt(extruderVal, 10) - 1));
            }
          }
        }
      }

      // Parse plate -> object assignments
      const plateElements = doc.getElementsByTagName('plate');
      plateCount = plateElements.length;
      for (let i = 0; i < plateElements.length; i++) {
        const plateEl = plateElements[i];
        let plateId: number | null = null;
        const metadataElements = plateEl.getElementsByTagName('metadata');
        let plateOffsetX = 0;
        let plateOffsetY = 0;
        for (let j = 0; j < metadataElements.length; j++) {
          const metaEl = metadataElements[j];
          const key = metaEl.getAttribute('key');
          if (key === 'plater_id' || key === 'plate_id') {
            const value = metaEl.getAttribute('value');
            if (value) {
              const parsed = Number.parseInt(value, 10);
              if (Number.isFinite(parsed)) {
                plateId = parsed;
              }
            }
          } else if (key === 'pos_x') {
            const value = metaEl.getAttribute('value');
            const parsed = value ? Number.parseFloat(value) : Number.NaN;
            if (Number.isFinite(parsed)) {
              plateOffsetX = parsed;
            }
          } else if (key === 'pos_y') {
            const value = metaEl.getAttribute('value');
            const parsed = value ? Number.parseFloat(value) : Number.NaN;
            if (Number.isFinite(parsed)) {
              plateOffsetY = parsed;
            }
          }
        }
        if (plateId == null) continue;
        if (plateOffsetX !== 0 || plateOffsetY !== 0) {
          plateOffsets.set(plateId, { offsetX: plateOffsetX, offsetY: plateOffsetY });
        }

        const modelInstances = plateEl.getElementsByTagName('model_instance');
        for (let j = 0; j < modelInstances.length; j++) {
          const values = new Map<string, string>();
          for (const metaEl of Array.from(modelInstances[j].children)) {
            if (metaEl.tagName !== 'metadata') continue;
            const key = metaEl.getAttribute('key');
            const value = metaEl.getAttribute('value');
            if (key && value != null) values.set(key, value);
          }
          const objectId = values.get('object_id');
          if (!objectId) continue;
          const legacyPlates = plateAssignmentsByObjectId.get(objectId) ?? new Set<number>();
          legacyPlates.add(plateId);
          plateAssignmentsByObjectId.set(objectId, legacyPlates);
          const instanceId = Number.parseInt(values.get('instance_id') ?? '', 10);
          if (Number.isFinite(instanceId)) {
            // instance_id is the zero-based occurrence of this object ID in
            // the raw build list, not the build item's global index.
            plateAssignmentsByInstance.set(`${objectId}:${instanceId}`, plateId);
          }
        }
      }
    } catch {
      // Silently ignore model_settings.config parsing errors
    }
  }

  try {
    const settings = await zip.files['Metadata/project_settings.config']?.async('string');
    if (settings) bed = bedOfPrinterValues(JSON.parse(settings) as Record<string, unknown>);
  } catch {
    // The bed is then not known.
  }

  // Parse plate_*.json for plate assignments by object name (source-only / unsliced files)
  const plateAssignmentsByName = new Map<string, number | null>();
  const plateJsonNames = Object.keys(zip.files).filter(
    (name) => name.startsWith('Metadata/plate_') && name.endsWith('.json')
  );
  for (const name of plateJsonNames) {
    const match = name.match(/^Metadata\/plate_(\d+)\.json$/);
    if (!match) continue;
    const plateIndex = Number.parseInt(match[1], 10);
    if (!Number.isFinite(plateIndex)) continue;
    try {
      const payload = await zip.files[name].async('string');
      const json = JSON.parse(payload) as { bbox_objects?: Array<{ name?: string }>; bbox_all?: number[] };
      const objectsList = json.bbox_objects ?? [];
      for (const entry of objectsList) {
        if (entry?.name) {
          const previous = plateAssignmentsByName.get(entry.name);
          // A repeated object name can refer to more than one build item.
          // Equal assignments are safe; differing plates are ambiguous.
          plateAssignmentsByName.set(
            entry.name,
            previous === undefined || previous === plateIndex ? plateIndex : null,
          );
        }
      }
      if (Array.isArray(json.bbox_all) && json.bbox_all.length >= 4) {
        const [minX, minY, maxX, maxY] = json.bbox_all;
        if ([minX, minY, maxX, maxY].every((value) => Number.isFinite(value))) {
          plateBounds.set(plateIndex, { minX, minY, maxX, maxY });
        }
      }
    } catch {
      // Ignore plate json parsing errors
    }
  }

  // Find the main 3D model file
  const mainModelPath = Object.keys(zip.files).find(
    (name) => name === '3D/3dmodel.model' || name.endsWith('/3dmodel.model')
  );

  if (!mainModelPath) {
    // Fallback: try to find any .model file
    const anyModelPath = Object.keys(zip.files).find((name) => name.endsWith('.model'));
    if (anyModelPath) {
      const doc = await loadModelFile(anyModelPath);
      if (doc) {
        const meshes = await parseMeshFromDoc(doc, 0);
        if (meshes.length > 0) {
          objects.set('1', { id: '1', meshes, defaultExtruder: 0 });
        }
      }
    }
    return { objects, buildItems, plateBounds, plateOffsets, bed, plateCount };
  }

  const mainDoc = await loadModelFile(mainModelPath);
  if (!mainDoc) return { objects, buildItems, plateBounds, plateOffsets, bed, plateCount };
  const mainScale = mmPerUnit(mainDoc);

  // Per-parse state shared by direct and recursive references. Shared objects
  // must be expanded once per placement, so depth alone cannot bound DAG fan-out.
  let componentPlacementsSeen = 0;

  // A component's Bambu subtype applies only at that direct reference. Nested
  // generic components use their own object type, exactly as the backend's
  // recursive placement traversal does. Auxiliary meshes stay visible with
  // printable=false; they just cannot move the manual editor's printed bounds.
  async function collectExternalObject(
    doc: Document,
    objectId: string,
    extruder: number,
    partType: string | null,
    inheritedPrintable: boolean,
    ancestry: Set<Element>,
  ): Promise<MeshData[]> {
    componentPlacementsSeen += 1;
    if (componentPlacementsSeen > MAX_COMPONENT_PLACEMENTS) {
      throw new ComponentLimitError();
    }
    // Bound timer overhead as well as total work. Direct and nested placements
    // share this batching counter, so high fan-out still yields to the browser.
    if (componentPlacementsSeen % YIELD_EVERY_N_COMPONENT_PLACEMENTS === 0) {
      await nextTick();
    }
    const objectElement = Array.from(doc.getElementsByTagName('object'))
      .find(object => object.getAttribute('id') === objectId);
    if (!objectElement || ancestry.has(objectElement) || ancestry.size >= MAX_COMPONENT_DEPTH) return [];
    const printable = inheritedPrintable && isPrintablePart(partType, objectElement.getAttribute('type'));
    const meshes = await parseMeshFromDoc(doc, extruder, printable, objectId);
    const nextAncestry = new Set(ancestry).add(objectElement);

    for (const component of Array.from(objectElement.getElementsByTagName('component'))) {
      const childId = component.getAttribute('objectid');
      if (!childId) continue;
      const extPath = component.getAttribute('p:path')
        || component.getAttributeNS('http://schemas.microsoft.com/3dmanufacturing/production/2015/06', 'path');
      const childDoc = extPath ? await loadModelFile(extPath) : doc;
      if (!childDoc) continue;
      const children = await collectExternalObject(
        childDoc,
        childId,
        extruder,
        null,
        printable,
        nextAncestry,
      );
      const placement = parseTransform3MF(component.getAttribute('transform'), mmPerUnit(doc));
      for (const child of children) {
        const componentTransform = placement.clone();
        if (child.componentTransform) componentTransform.multiply(child.componentTransform);
        meshes.push({ ...child, componentTransform });
      }
    }
    return meshes;
  }

  // Parse objects - Bambu Studio uses components to reference external files
  const objectElements = mainDoc.getElementsByTagName('object');
  for (let i = 0; i < objectElements.length; i++) {
    // Yield once per top-level object so the modal stays interactive
    // throughout the parse (#1412). Inner vertex/triangle/component
    // loops yield on their own. See nextTick() comment near the top.
    if (i > 0) {
      await nextTick();
    }
    const objEl = objectElements[i];
    const objectId = objEl.getAttribute('id');
    if (!objectId) continue;
    if (!objectNameById.has(objectId) && objEl.getAttribute('name')) {
      objectNameById.set(objectId, objEl.getAttribute('name')!);
    }

    const objectPlateId = parsePlateIdFromAttributes(objEl);

    // Get default extruder from model_settings.config map, falling back to attribute or default
    let defaultExtruder = extruderMapById.get(objectId) ?? -1;
    if (defaultExtruder < 0) {
      const extruderAttr = objEl.getAttribute('p:extruder') || objEl.getAttributeNS('http://schemas.microsoft.com/3dmanufacturing/production/2015/06', 'extruder') || '1';
      defaultExtruder = Math.max(0, parseInt(extruderAttr, 10) - 1);
    }

    const meshes: MeshData[] = [];

    // Check for direct mesh in this object
    const objMeshElements = objEl.getElementsByTagName('mesh');
    for (let j = 0; j < objMeshElements.length; j++) {
      const meshEl = objMeshElements[j];
      const vertices: number[] = [];
      const triangles: number[] = [];

      const vertexElements = meshEl.getElementsByTagName('vertex');
      for (let k = 0; k < vertexElements.length; k++) {
        const v = vertexElements[k];
        vertices.push(
          parseFloat(v.getAttribute('x') || '0') * mainScale,
          parseFloat(v.getAttribute('y') || '0') * mainScale,
          parseFloat(v.getAttribute('z') || '0') * mainScale
        );
        if (k > 0 && k % YIELD_EVERY_N_VERTICES === 0) {
          await nextTick();
        }
      }

      const triangleElements = meshEl.getElementsByTagName('triangle');
      for (let k = 0; k < triangleElements.length; k++) {
        const t = triangleElements[k];
        triangles.push(
          parseInt(t.getAttribute('v1') || '0'),
          parseInt(t.getAttribute('v2') || '0'),
          parseInt(t.getAttribute('v3') || '0')
        );
        if (k > 0 && k % YIELD_EVERY_N_TRIANGLES === 0) {
          await nextTick();
        }
      }

      if (vertices.length > 0 && triangles.length > 0) {
        meshes.push({
          vertices,
          triangles,
          extruder: defaultExtruder,
          printable: isPrintablePart(null, objEl.getAttribute('type')),
        });
      }
    }

    // Check for component references (Bambu Studio style)
    const componentElements = objEl.getElementsByTagName('component');
    for (let j = 0; j < componentElements.length; j++) {
      // collectExternalObject yields in bounded batches of admitted placements.
      const compEl = componentElements[j];
      // p:path attribute contains the external file reference
      const extPath = compEl.getAttribute('p:path') || compEl.getAttributeNS('http://schemas.microsoft.com/3dmanufacturing/production/2015/06', 'path');
      // objectid in component corresponds to part id in model_settings
      const compObjectId = compEl.getAttribute('objectid');

      // Without a path the component is an object of this very file (a plain 3MF).
      const componentDoc = extPath ? await loadModelFile(extPath) : mainDoc;
      if (!componentDoc || !compObjectId) continue;

      // The part's own extruder, falling back to the object's default
      const partKey = `${objectId}:${compObjectId}`;
      const componentMeshes = await collectExternalObject(
        componentDoc,
        compObjectId,
        partExtruderMap.get(partKey) ?? defaultExtruder,
        partTypeMap.get(partKey) ?? null,
        isPrintablePart(null, objEl.getAttribute('type')),
        new Set(),
      );
      const placement = parseTransform3MF(compEl.getAttribute('transform'), mainScale);
      for (const mesh of componentMeshes) {
        const componentTransform = placement.clone();
        if (mesh.componentTransform) componentTransform.multiply(mesh.componentTransform);
        meshes.push({ ...mesh, componentTransform });
      }
    }

    if (meshes.length > 0) {
      objects.set(objectId, { id: objectId, meshes, defaultExtruder, plateId: objectPlateId });
    }
  }

  // Parse build items (placement on build plate)
  const buildElements = mainDoc.getElementsByTagName('build');
  if (buildElements.length > 0) {
    const itemElements = buildElements[0].getElementsByTagName('item');
    const occurrencesByObjectId = new Map<string, number>();
    const totalOccurrences = new Map<string, number>();
    for (const itemEl of Array.from(itemElements)) {
      const objectId = itemEl.getAttribute('objectid');
      if (objectId) totalOccurrences.set(objectId, (totalOccurrences.get(objectId) ?? 0) + 1);
    }
    for (let i = 0; i < itemElements.length; i++) {
      const itemEl = itemElements[i];
      const objectId = itemEl.getAttribute('objectid');
      if (!objectId) continue;

      const instanceId = occurrencesByObjectId.get(objectId) ?? 0;
      occurrencesByObjectId.set(objectId, instanceId + 1);
      const transform = parseTransform3MF(itemEl.getAttribute('transform'), mainScale);
      const itemPlateId = parsePlateIdFromAttributes(itemEl);
      const objectPlateId = objects.get(objectId)?.plateId ?? null;
      const legacyPlates = plateAssignmentsByObjectId.get(objectId);
      const unambiguousObjectPlateId = totalOccurrences.get(objectId) === 1 && legacyPlates?.size === 1
        ? [...legacyPlates][0]
        : null;
      const settingsPlateId = plateAssignmentsByInstance.get(`${objectId}:${instanceId}`)
        ?? unambiguousObjectPlateId
        ?? null;
      const objectName = objectNameById.get(objectId);
      const namePlateId = objectName ? plateAssignmentsByName.get(objectName) ?? null : null;
      buildItems.push({
        instanceIndex: i,
        objectId,
        name: objectName ?? null,
        transform,
        plateId: itemPlateId ?? settingsPlateId ?? objectPlateId ?? namePlateId ?? null,
      });
    }
  }

  return { objects, buildItems, plateBounds, plateOffsets, bed, plateCount };
}

function createGeometryFromMesh(mesh: MeshData, buildTransform?: THREE.Matrix4): THREE.BufferGeometry {
  const geometry = new THREE.BufferGeometry();
  // The build item's transform, then the component's, in 3MF space (upstream #3674).
  const transform = new THREE.Matrix4();
  if (buildTransform) transform.copy(buildTransform);
  if (mesh.componentTransform) transform.multiply(mesh.componentTransform);

  const positions = new Float32Array(mesh.vertices.length);
  const vertex = new THREE.Vector3();
  for (let i = 0; i < mesh.vertices.length; i += 3) {
    vertex.fromArray(mesh.vertices, i).applyMatrix4(transform);
    // Rotate -90° about X: printer +Z is up and printer +Y points away. A swap of
    // Y and Z instead is a mirror, which turned every model inside out.
    positions[i] = vertex.x;
    positions[i + 1] = vertex.z;
    positions[i + 2] = -vertex.y;
  }

  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setIndex(mesh.triangles);
  // The instance transform is baked into the vertices, so Three.js cannot
  // switch front-face winding itself for a mirrored build item or component.
  if (transform.determinant() < 0) {
    const index = geometry.getIndex()!;
    for (let i = 0; i < index.count; i += 3) {
      const second = index.getX(i + 1);
      index.setX(i + 1, index.getX(i + 2));
      index.setX(i + 2, second);
    }
  }

  // Compute normals
  geometry.computeVertexNormals();

  return geometry;
}

function disposeGroup(group: THREE.Group) {
  group.traverse((child) => {
    if (child instanceof THREE.Mesh) {
      child.geometry.dispose();
      if (Array.isArray(child.material)) {
        for (const material of child.material) {
          material.dispose();
        }
      } else {
        child.material.dispose();
      }
    }
  });
}

/** The build items of the plate; all of them when the file assigns none to it. */
function activeBuildItems({ buildItems }: Parsed3MFData, selectedPlateId: number | null): BuildItem[] {
  if (selectedPlateId == null) return buildItems;
  const onPlate = buildItems.filter((item) => item.plateId === selectedPlateId);
  return onPlate.length > 0 ? onPlate : buildItems;
}

function buildModelGroup(
  parsedData: Parsed3MFData,
  selectedPlateId: number | null,
  filamentColors?: string[],
): THREE.Group {
  const { objects } = parsedData;
  const group = new THREE.Group();

  // Create materials for each extruder color
  const getMaterial = (extruder: number): THREE.MeshPhongMaterial => {
    const defaultColor = '#00ae42';
    const colorStr = filamentColors?.[extruder] || defaultColor;
    // Convert hex color string to THREE.js color
    const color = new THREE.Color(colorStr);
    return new THREE.MeshPhongMaterial({
      color,
      shininess: 30,
      flatShading: false,
    });
  };

  // Group geometries by extruder index (using per-mesh extruder)
  const geometriesByExtruder = new Map<number, THREE.BufferGeometry[]>();

  const items = activeBuildItems(parsedData, selectedPlateId);

  // If we have build items, use them for positioning
  if (items.length > 0) {
    for (const item of items) {
      const objectData = objects.get(item.objectId);
      if (!objectData) continue;

      for (const meshData of objectData.meshes) {
        // Use mesh's extruder, or item override, or object default
        const extruder = item.extruder ?? meshData.extruder;

        const geometry = createGeometryFromMesh(meshData, item.transform);

        if (!geometriesByExtruder.has(extruder)) {
          geometriesByExtruder.set(extruder, []);
        }
        geometriesByExtruder.get(extruder)!.push(geometry);
      }
    }
  } else {
    // Fallback: just add all objects without transforms
    for (const objectData of objects.values()) {
      for (const meshData of objectData.meshes) {
        // Use per-mesh extruder
        const extruder = meshData.extruder;
        const geometry = createGeometryFromMesh(meshData);
        if (!geometriesByExtruder.has(extruder)) {
          geometriesByExtruder.set(extruder, []);
        }
        geometriesByExtruder.get(extruder)!.push(geometry);
      }
    }
  }

  // Create meshes for each extruder group
  for (const [extruder, geometries] of geometriesByExtruder) {
    if (geometries.length === 0) continue;

    const mergedGeometry = geometries.length === 1
      ? geometries[0]
      : mergeGeometries(geometries, false);

    if (mergedGeometry) {
      const material = getMaterial(extruder);
      const mesh = new THREE.Mesh(mergedGeometry, material);
      group.add(mesh);
    }

    // Dispose individual geometries if merged
    if (geometries.length > 1) {
      for (const geom of geometries) {
        geom.dispose();
      }
    }
  }

  return group;
}

/** A group per build item, to be selected, turned and moved on its own. */
function buildEditableModelGroup(
  parsedData: Parsed3MFData,
  selectedPlateId: number | null,
  filamentColors?: string[],
): THREE.Group {
  const root = new THREE.Group();
  for (const item of activeBuildItems(parsedData, selectedPlateId)) {
    const objectData = parsedData.objects.get(item.objectId);
    if (!objectData) continue;
    const instance = new THREE.Group();
    instance.userData.instanceIndex = item.instanceIndex;
    for (const meshData of objectData.meshes) {
      const extruder = item.extruder ?? meshData.extruder;
      const mesh = new THREE.Mesh(
        createGeometryFromMesh(meshData, item.transform),
        new THREE.MeshPhongMaterial({ color: new THREE.Color(filamentColors?.[extruder] || '#00ae42'), shininess: 30 }),
      );
      mesh.userData.printable = meshData.printable !== false;
      instance.add(mesh);
    }
    root.add(instance);
  }
  return root;
}

const WIREFRAME_KEY = 'bd-model-wireframe';

function bgColorForTheme(theme: 'light' | 'dark'): number {
  return theme === 'light' ? 0xf5f5f5 : 0x1a1a1a;
}

function gridColorsForTheme(theme: 'light' | 'dark'): { major: number; minor: number } {
  return theme === 'light'
    ? { major: 0xb0b0b0, minor: 0xd5d5d5 }
    : { major: 0x444444, minor: 0x333333 };
}

export function ModelViewer({
  url,
  content = null,
  fileType,
  buildVolume = { x: 256, y: 256, z: 256 },
  filamentColors,
  selectedPlateId = null,
  theme = 'dark',
  exportFilename,
  className = '',
  maxTriangles,
  onLoadFailure,
  geometryEditing = false,
  rotationEditing = false,
  positionEditing = false,
  objectRotations = NO_ROTATIONS,
  objectPositions = NO_POSITIONS,
  selectedInstanceIndex = null,
  onSelectInstance,
  onObjectRotationChange,
  onObjectPositionChange,
  onEditableObjectsChange,
}: ModelViewerProps) {
  const { t, i18n } = useTranslation();
  const editable = geometryEditing || rotationEditing || positionEditing;
  const editorRef = useRef({ selectedInstanceIndex, onSelectInstance, onObjectRotationChange, onObjectPositionChange, onEditableObjectsChange });
  useEffect(() => {
    editorRef.current = { selectedInstanceIndex, onSelectInstance, onObjectRotationChange, onObjectPositionChange, onEditableObjectsChange };
  });
  const instancesRef = useRef(new Map<number, THREE.Group>());
  const gizmoRef = useRef<TransformControls | null>(null);
  const draggingRef = useRef(false);
  const onLoadFailureRef = useRef(onLoadFailure);
  useEffect(() => {
    onLoadFailureRef.current = onLoadFailure;
  }, [onLoadFailure]);
  const containerRef = useRef<HTMLDivElement>(null);
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const sceneRef = useRef<THREE.Scene | null>(null);
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const controlsRef = useRef<OrbitControls | null>(null);
  // the pose the model was framed with — Reset returns to it (a STEP assembly of metres included)
  const fittedPoseRef = useRef<{ position: Point3; target: Point3 } | null>(null);
  const modelGroupRef = useRef<THREE.Group | null>(null);
  const plateRef = useRef<THREE.Mesh | null>(null);
  const gridRef = useRef<THREE.GridHelper | null>(null);
  const volumeBoxRef = useRef<THREE.Box3Helper | null>(null);
  // A stable bed: the default prop is a new object on every render, and the
  // bed may arrive after the model (upstream #3813). The scene is built with the
  // bed of the moment and the bed effect below resizes it in place.
  const volumeKey = `${buildVolume.x}x${buildVolume.y}x${buildVolume.z}`;
  const volume = useMemo(
    () => ({ x: buildVolume.x, y: buildVolume.y, z: buildVolume.z }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [volumeKey],
  );
  const builtVolumeRef = useRef<BuildVolume | null>(null);
  // The theme of the moment, for a grid the bed effect draws anew.
  const themeRef = useRef(theme);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // The browser could not create a WebGL context (upstream #3998): the preview says
  // so instead of the renderer's throw taking the whole page down.
  const [webglFailed, setWebglFailed] = useState(false);
  const [parsedData, setParsedData] = useState<Parsed3MFData | null>(null);
  const [stlGeometry, setStlGeometry] = useState<THREE.BufferGeometry | null>(null);
  // OBJ uses its own loader path that returns a fully-built Group (with
  // its own materials), so we keep it separate from the geometry-only
  // shape the STL + 3MF paths produce.
  const [objGroup, setObjGroup] = useState<THREE.Group | null>(null);
  // Wireframe toggle — flips ``material.wireframe`` on every mesh in
  // the scene. Persists across modal opens so the operator's pick
  // sticks.
  const [wireframe, setWireframe] = useState(() => {
    try { return localStorage.getItem(WIREFRAME_KEY) === 'true'; } catch { return false; }
  });

  useEffect(() => {
    if (!containerRef.current) return;

    const container = containerRef.current;
    const width = container.clientWidth;
    const height = container.clientHeight;

    // Scene
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(bgColorForTheme(theme));
    sceneRef.current = scene;

    // Camera
    const camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 10000);
    camera.position.set(150, 150, 150);
    cameraRef.current = camera;

    // Renderer. ``preserveDrawingBuffer: true`` keeps the WebGL framebuffer
    // populated between frames so the Export PNG button can read it via
    // ``canvas.toDataURL()`` reliably — without it the buffer is cleared
    // post-swap and the export comes back blank on most GPUs. The perf
    // cost is negligible for a viewer that's not doing heavy animation.
    // Throws when the browser cannot create a WebGL2 context: hardware acceleration
    // off, too many live contexts (upstream #3998).
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    } catch (err) {
      console.error('3D preview: WebGL is unavailable', err);
      setWebglFailed(true);
      return;
    }
    setWebglFailed(false);
    renderer.setSize(width, height);
    renderer.setPixelRatio(window.devicePixelRatio);
    container.appendChild(renderer.domElement);
    rendererRef.current = renderer;

    // Controls
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.05;
    controlsRef.current = controls;

    // Lights
    const ambientLight = new THREE.AmbientLight(0xffffff, 0.6);
    scene.add(ambientLight);

    const directionalLight = new THREE.DirectionalLight(0xffffff, 0.8);
    directionalLight.position.set(100, 100, 100);
    scene.add(directionalLight);

    const directionalLight2 = new THREE.DirectionalLight(0xffffff, 0.4);
    directionalLight2.position.set(-100, 50, -100);
    scene.add(directionalLight2);

    builtVolumeRef.current = volume;
    // Grid - use the larger dimension for the grid size
    const gridSize = Math.max(volume.x, volume.y);
    const gridDivisions = Math.ceil(gridSize / 16);
    const gridColors = gridColorsForTheme(theme);
    const gridHelper = new THREE.GridHelper(gridSize, gridDivisions, gridColors.major, gridColors.minor);
    scene.add(gridHelper);
    gridRef.current = gridHelper;

    // Build plate indicator
    const plateGeometry = new THREE.PlaneGeometry(volume.x, volume.y);
    const plateMaterial = new THREE.MeshBasicMaterial({
      color: 0x00ae42,
      transparent: true,
      opacity: 0.15,
      side: THREE.DoubleSide,
    });
    const plate = new THREE.Mesh(plateGeometry, plateMaterial);
    plate.rotation.x = -Math.PI / 2;
    plate.position.y = -0.5; // Slightly below Y=0 so models sit on top
    scene.add(plate);
    plateRef.current = plate;

    // Build-volume wireframe — mirrors what gcode-preview draws around
    // the print volume, so 3D-model and G-code previews use the same
    // visual cue for "this is the printable cuboid". Box3Helper drives
    // its own transform from ``box.center`` every frame (overriding any
    // ``.position`` the caller sets), so we have to encode the world
    // coordinates directly into the Box3: (0, 0, 0) to (bedX, bedZ,
    // bedY) places the cuboid corner at world origin, matching the
    // plate + grid that get translated to the same corner-at-origin
    // layout in the post-load positioning block.
    const volumeBox = new THREE.Box3(
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(volume.x, volume.z, volume.y),
    );
    const volumeBoxHelper = new THREE.Box3Helper(volumeBox, 0x666666);
    (volumeBoxHelper.material as THREE.LineBasicMaterial).transparent = true;
    (volumeBoxHelper.material as THREE.LineBasicMaterial).opacity = 0.55;
    scene.add(volumeBoxHelper);
    volumeBoxRef.current = volumeBoxHelper;

    // Animation loop - keep it simple for reliability
    let animationId: number;
    const animate = () => {
      animationId = requestAnimationFrame(animate);
      controls.update();
      renderer.render(scene, camera);
    };
    animate();

    setLoading(true);
    setError(null);
    setParsedData(null);
    setStlGeometry(null);
    setObjGroup(null);

    const normalizedType = (fileType || url.split('?')[0].split('.').pop() || '').toLowerCase();

    // Build auth headers for fetch
    const headers: HeadersInit = {};
    const token = getAuthToken();
    if (token) {
      headers['Authorization'] = `Bearer ${token}`;
    }

    // A read belongs to its file: closing the viewer or changing the file aborts it, and a late result is
    // never applied (spec step-3d-viewer-mesh §8; upstream #3971).
    const reading = new AbortController();
    const signal = reading.signal;

    if (normalizedType === 'stl' && maxTriangles != null) {
      loadBoundedStl(url, headers, maxTriangles, signal)
        .then((buffer) => {
          if (signal.aborted) return;
          const geometry = new STLLoader().parse(buffer);
          geometry.computeVertexNormals();
          geometry.rotateX(-Math.PI / 2);
          setStlGeometry(geometry);
        })
        .catch((err) => {
          if (signal.aborted) return;
          // every failure — a refusal, the bound, no answer, a broken stream, the parser — is told with its
          // status, so the caller explains it in its own words (never a raw browser message)
          const failure = err instanceof ViewMeshLoadError ? err : new ViewMeshLoadError(0, null);
          onLoadFailureRef.current?.({ status: failure.status, code: failure.code });
          setError(t('modelViewer.errors.failedToLoad'));
          setLoading(false);
        });
    } else if (normalizedType === 'stl') {
      fetch(url, { headers, signal })
        .then((res) => {
          if (!res.ok) throw new Error(t('modelViewer.errors.failedToLoad'));
          return res.arrayBuffer();
        })
        .then((buffer) => {
          if (signal.aborted) return;
          const loader = new STLLoader();
          const geometry = loader.parse(buffer);
          geometry.computeVertexNormals();
          geometry.rotateX(-Math.PI / 2);
          setStlGeometry(geometry);
        })
        .catch((err) => {
          if (signal.aborted) return;
          setError(err.message);
          setLoading(false);
        });
    } else if (normalizedType === '3mf') {
      const reads = content
        ? content.arrayBuffer()
        : fetch(url, { headers, signal }).then((res) => {
            if (!res.ok) throw new Error(t('modelViewer.errors.failedToLoad'));
            return res.arrayBuffer();
          });
      reads
        .then(parse3MF)
        .then((parsed) => {
          if (signal.aborted) return;
          if (parsed.objects.size === 0) {
            throw new Error(t('modelViewer.errors.noMeshes'));
          }
          setParsedData(parsed);
        })
        .catch((err) => {
          if (signal.aborted) return;
          setError(
            err instanceof ComponentLimitError
              ? t('modelViewer.errors.tooManyComponents', { limit: MAX_COMPONENT_PLACEMENTS.toLocaleString(i18n.language) })
              : err.message,
          );
          setLoading(false);
        });
    } else if (normalizedType === 'obj') {
      // OBJ goes through Three's stock loader — it parses + builds a
      // ready-to-mount Group. We re-orient X/Z like the STL path
      // (90° around X) so the model lands on the bed instead of
      // standing on its side.
      fetch(url, { headers, signal })
        .then((res) => {
          if (!res.ok) throw new Error(t('modelViewer.errors.failedToLoad'));
          return res.text();
        })
        .then((text) => {
          if (signal.aborted) return;
          const loader = new OBJLoader();
          const group = loader.parse(text);
          group.rotation.x = -Math.PI / 2;
          group.updateMatrixWorld(true);
          setObjGroup(group);
        })
        .catch((err) => {
          if (signal.aborted) return;
          setError(err.message);
          setLoading(false);
        });
    } else {
      setError(t('modelViewer.errors.unsupportedFormat'));
      setLoading(false);
    }

    // Handle resize (window + container)
    const handleResize = () => {
      if (!container) return;
      const w = container.clientWidth;
      const h = container.clientHeight;
      if (w === 0 || h === 0) return;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    };
    window.addEventListener('resize', handleResize);
    const resizeObserver = new ResizeObserver(() => {
      handleResize();
    });
    resizeObserver.observe(container);

    return () => {
      reading.abort();
      window.removeEventListener('resize', handleResize);
      resizeObserver.disconnect();
      cancelAnimationFrame(animationId);
      controls.dispose();
      renderer.dispose();
      // A browser keeps only so many WebGL contexts, and one let go of is counted until it is collected.
      renderer.forceContextLoss();
      container.removeChild(renderer.domElement);
      modelGroupRef.current = null;
      plateRef.current = null;
      gridRef.current = null;
      volumeBoxRef.current = null;
    };
    // `theme` is read here for the INITIAL background and grid only; the "Live
    // theme sync" effect below keeps both current without rebuilding. Listing it
    // would dispose and recreate the whole renderer on a theme toggle, and reset
    // the camera with it. The bed likewise: read when the scene is built and kept
    // up to date by the effect below, so a bed that arrives later (upstream #3813)
    // does not reload the model.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, content, fileType, maxTriangles, t, i18n]);

  // --- The bed follows the build volume without reloading the model (upstream #3813) --
  // Declared before the placement effect, which moves the new grid and plate to
  // the plate centre in the same commit.
  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene || builtVolumeRef.current === volume) return;
    builtVolumeRef.current = volume;
    const size = Math.max(volume.x, volume.y);
    const old = gridRef.current;
    const colors = gridColorsForTheme(themeRef.current);
    const grid = new THREE.GridHelper(size, Math.ceil(size / 16), colors.major, colors.minor);
    if (old) {
      grid.position.copy(old.position);
      scene.remove(old);
      old.geometry.dispose();
      (old.material as THREE.Material).dispose();
    }
    scene.add(grid);
    gridRef.current = grid;
    const plate = plateRef.current;
    if (plate) {
      plate.geometry.dispose();
      plate.geometry = new THREE.PlaneGeometry(volume.x, volume.y);
    }
    // Box3Helper draws its box every frame: setting the box is enough.
    volumeBoxRef.current?.box.set(new THREE.Vector3(0, 0, 0), new THREE.Vector3(volume.x, volume.z, volume.y));
  }, [volume]);

  useEffect(() => {
    if (!sceneRef.current || !cameraRef.current || !controlsRef.current) return;
    if (!parsedData && !stlGeometry && !objGroup) return;

    if (modelGroupRef.current) {
      gizmoRef.current?.detach();
      sceneRef.current.remove(modelGroupRef.current);
      disposeGroup(modelGroupRef.current);
    }

    const isStlModel = !!stlGeometry;
    const isObjModel = !!objGroup;
    let group: THREE.Group;
    if (isStlModel) {
      const materialColor = filamentColors?.[0] || '#00ae42';
      const material = new THREE.MeshPhongMaterial({ color: new THREE.Color(materialColor), shininess: 30, wireframe });
      const mesh = new THREE.Mesh(stlGeometry!, material);
      group = new THREE.Group();
      if (editable) {
        // An STL is its one build item, number 0.
        const instance = new THREE.Group();
        instance.userData.instanceIndex = 0;
        instance.add(mesh);
        group.add(instance);
      } else {
        group.add(mesh);
      }
    } else if (isObjModel) {
      // OBJLoader returns a Group with default Phong materials. Tint
      // every mesh with the primary filament colour so the OBJ blends
      // in with how STL + 3MF look. Apply wireframe at material-build
      // time so the first frame already reflects the toggle state.
      group = objGroup!;
      const materialColor = filamentColors?.[0] || '#00ae42';
      group.traverse((child) => {
        if (child instanceof THREE.Mesh) {
          child.material = new THREE.MeshPhongMaterial({
            color: new THREE.Color(materialColor),
            shininess: 30,
            wireframe,
          });
        }
      });
    } else {
      const build = editable ? buildEditableModelGroup : buildModelGroup;
      group = build(parsedData!, selectedPlateId ?? null, filamentColors);
    }
    if (editable) prepareEditableInstances(group);
    instancesRef.current = editable ? editableInstances(group) : new Map();
    modelGroupRef.current = group;
    sceneRef.current.add(group);

    // Apply wireframe state to whatever just got mounted — STL + OBJ
    // already set it at material-build time; 3MF's buildModelGroup
    // builds fresh MeshPhongMaterial instances per extruder without
    // knowing about the toggle, so we sweep the group here for it.
    if (!isStlModel && !isObjModel) {
      group.traverse((child) => {
        if (child instanceof THREE.Mesh) {
          if (Array.isArray(child.material)) {
            for (const m of child.material) (m as THREE.MeshPhongMaterial).wireframe = wireframe;
          } else {
            (child.material as THREE.MeshPhongMaterial).wireframe = wireframe;
          }
        }
      });
    }

    // Get bounding box to position model
    const box = new THREE.Box3().setFromObject(group);
    const center = box.getCenter(new THREE.Vector3());

    // Always place models on the build plate (Y=0): what is printed of them, where that is known.
    group.position.y = -(editable ? printedModelBounds(group) : box).min.y;

    // Plate-bound positioning only applies when we have a parsed 3MF
    // with build items + offsets. STL and OBJ don't carry plate info so
    // they just centre on the bed.
    const isMeshOnly = isStlModel || isObjModel;
    const selectedPlateBounds = (!isMeshOnly && selectedPlateId != null && parsedData!.buildItems.length > 0)
      ? parsedData!.plateBounds.get(selectedPlateId)
      : undefined;
    const selectedPlateOffset = (!isMeshOnly && selectedPlateId != null)
      ? parsedData!.plateOffsets.get(selectedPlateId)
      : undefined;
    // The editor shows an object where the file has it: its shifts are from there, and a plate put in the
    // middle would hide that one of them stands at the edge. The bounds in plate_N.json are of the first
    // layer, the prime tower's among them, so they are no measure of the objects.
    const editedPlate = (!isMeshOnly && editable && selectedPlateId != null && parsedData!.buildItems.length > 0)
      ? plateOrigin(parsedData!, selectedPlateId)
      : null;
    const plateCenterX = volume.x / 2;
    const plateCenterZ = volume.y / 2;

    // The model is in printer space turned -90° about X (printer +Y runs along viewer -Z).
    if (editedPlate) {
      group.position.x = -editedPlate.x;
      group.position.z = volume.y + editedPlate.y;
    } else if (selectedPlateBounds) {
      // Printer minimum Y is the front edge: maximum Z in the viewer.
      group.position.x = selectedPlateBounds.minX - box.min.x;
      group.position.z = volume.y - selectedPlateBounds.minY - box.max.z;
    } else if (selectedPlateOffset && parsedData && parsedData.buildItems.length > 0) {
      group.position.x = plateCenterX - selectedPlateOffset.offsetX;
      group.position.z = plateCenterZ + selectedPlateOffset.offsetY;
    } else if (isMeshOnly || !parsedData || parsedData.buildItems.length === 0 || selectedPlateId != null) {
      group.position.x = plateCenterX - center.x;
      group.position.z = plateCenterZ - center.z;
    } else {
      // The printer origin is the front-left corner of the displayed bed.
      group.position.z = volume.y;
    }

    if (plateRef.current) {
      plateRef.current.position.x = plateCenterX;
      plateRef.current.position.z = plateCenterZ;
    }

    if (gridRef.current) {
      gridRef.current.position.x = plateCenterX;
      gridRef.current.position.z = plateCenterZ;
    }

    // volumeBoxRef intentionally not repositioned here — Box3Helper
    // overwrites ``.position`` from ``box.center`` on every frame, so
    // the world coordinates are encoded directly into the Box3 at
    // construction (corner at origin, same layout as the centred plate
    // + grid above).

    // Recalculate bounding box after positioning
    const finalBox = new THREE.Box3().setFromObject(group);
    const finalCenter = finalBox.getCenter(new THREE.Vector3());
    const finalSize = finalBox.getSize(new THREE.Vector3());

    // Adjust camera to fit model
    const maxDim = Math.max(finalSize.x, finalSize.y, finalSize.z);
    // the planes follow the model, so a STEP assembly of a few metres is not cut off by `far`
    const pose = framedPose(finalCenter, maxDim);
    cameraRef.current.position.set(pose.position.x, pose.position.y, pose.position.z);
    cameraRef.current.near = pose.planes.near;
    cameraRef.current.far = pose.planes.far;
    cameraRef.current.updateProjectionMatrix();
    controlsRef.current.target.copy(finalCenter);
    controlsRef.current.update();
    fittedPoseRef.current = { position: pose.position, target: pose.target };

    setLoading(false);
    // ``wireframe`` is intentionally NOT a dep — flipping it rebuilds the
    // group + resets the camera (jolts the user's orbit view). The live
    // wireframe-sync effect below sweeps materials instead. Mount-time
    // materials still pick up the current ``wireframe`` value via closure
    // so the first render is already correct.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [parsedData, stlGeometry, objGroup, selectedPlateId, filamentColors, volume, editable]);

  // The file's objects, for the editor's list. Nothing is told while a file loads: the list and the
  // selection stay as they are when the viewer goes back to a file it has shown.
  useEffect(() => {
    if (!editable) return;
    if (parsedData) {
      editorRef.current.onEditableObjectsChange?.(
        parsedData.buildItems.map(({ instanceIndex, name, plateId }) => ({ instanceIndex, name, plateId: plateId ?? null })),
      );
    } else if (stlGeometry) {
      editorRef.current.onEditableObjectsChange?.([{ instanceIndex: 0, name: null, plateId: null }]);
    }
  }, [editable, parsedData, stlGeometry]);

  // The edits move the groups: nothing is read or built again for an angle.
  useEffect(() => {
    if (!editable || draggingRef.current) return;
    for (const [index, instance] of instancesRef.current) {
      applyManualTransforms(instance, objectRotations[index] ?? ZERO_ROTATION, objectPositions[index] ?? ZERO_POSITION);
      instance.traverse((child) => {
        if (child instanceof THREE.Mesh && child.material instanceof THREE.MeshPhongMaterial) {
          child.material.emissive.set(index === selectedInstanceIndex ? '#17452b' : '#000000');
        }
      });
    }
    const selected = selectedInstanceIndex == null ? undefined : instancesRef.current.get(selectedInstanceIndex);
    if (selected) gizmoRef.current?.attach(selected);
    else gizmoRef.current?.detach();
  }, [
    editable,
    objectRotations,
    objectPositions,
    selectedInstanceIndex,
    // every one of these builds the groups anew
    parsedData,
    stlGeometry,
    selectedPlateId,
    filamentColors,
    volume,
  ]);

  // The gizmo of the selected object, and a click on the model that selects another one.
  const gizmoMode = positionEditing ? 'translate' : rotationEditing ? 'rotate' : null;
  useEffect(() => {
    const scene = sceneRef.current;
    const camera = cameraRef.current;
    const renderer = rendererRef.current;
    const orbit = controlsRef.current;
    if (!gizmoMode || !scene || !camera || !renderer || !orbit) return;

    const canvas = renderer.domElement;
    const gizmo = new TransformControls(camera, canvas);
    gizmo.setMode(gizmoMode);
    gizmo.setSpace('world');
    gizmo.setRotationSnap(THREE.MathUtils.degToRad(1));
    // An object is moved over the bed, never off it: the viewer's Y is the printer's Z.
    if (gizmoMode === 'translate') gizmo.showY = false;
    const helper = gizmo.getHelper();
    scene.add(helper);
    gizmoRef.current = gizmo;
    const index = editorRef.current.selectedInstanceIndex;
    let attached = index == null ? undefined : instancesRef.current.get(index);
    if (attached) gizmo.attach(attached);

    const report = () => {
      attached = gizmo.object instanceof THREE.Group ? gizmo.object : undefined;
      const instanceIndex = attached?.userData.instanceIndex;
      if (!attached || typeof instanceIndex !== 'number') return;
      keepHeight(attached);
      if (gizmoMode === 'translate') {
        editorRef.current.onObjectPositionChange?.(instanceIndex, manualPosition(attached));
      } else {
        editorRef.current.onObjectRotationChange?.(instanceIndex, anglesFromViewerQuaternion(attached.quaternion));
      }
    };
    const onDragging = (event: { value: unknown }) => {
      draggingRef.current = Boolean(event.value);
      orbit.enabled = !draggingRef.current;
      if (!draggingRef.current) report();
    };
    gizmo.addEventListener('dragging-changed', onDragging);
    gizmo.addEventListener('objectChange', report);

    const raycaster = new THREE.Raycaster();
    const onPointerDown = (event: PointerEvent) => {
      // a pointer on one of the gizmo's own axes starts a drag
      if (event.button !== 0 || draggingRef.current || gizmo.axis) return;
      const root = modelGroupRef.current;
      const rect = canvas.getBoundingClientRect();
      if (!root || rect.width === 0 || rect.height === 0) return;
      raycaster.setFromCamera(
        new THREE.Vector2(
          ((event.clientX - rect.left) / rect.width) * 2 - 1,
          -((event.clientY - rect.top) / rect.height) * 2 + 1,
        ),
        camera,
      );
      const hit = raycaster.intersectObject(root, true)[0]?.object.parent?.userData.instanceIndex;
      if (typeof hit === 'number') editorRef.current.onSelectInstance?.(hit);
    };
    canvas.addEventListener('pointerdown', onPointerDown);

    return () => {
      canvas.removeEventListener('pointerdown', onPointerDown);
      gizmo.removeEventListener('dragging-changed', onDragging);
      gizmo.removeEventListener('objectChange', report);
      gizmo.detach();
      scene.remove(helper);
      gizmo.dispose();
      gizmoRef.current = null;
      draggingRef.current = false;
      orbit.enabled = true;
    };
    // the scene, the camera and the canvas are made anew with the file
  }, [gizmoMode, url, content, fileType, maxTriangles, t]);

  // Live theme sync — flip scene background + grid colours without
  // recreating the renderer so the user's camera position is preserved.
  useEffect(() => {
    themeRef.current = theme;
    if (!sceneRef.current) return;
    sceneRef.current.background = new THREE.Color(bgColorForTheme(theme));
    if (gridRef.current) {
      const colors = gridColorsForTheme(theme);
      const material = gridRef.current.material;
      const apply = (m: THREE.Material) => {
        // GridHelper uses LineBasicMaterial; setting both child line
        // colours to the major shade keeps the bed legible without
        // having to dispose + rebuild the helper.
        if ((m as THREE.LineBasicMaterial).color) {
          (m as THREE.LineBasicMaterial).color = new THREE.Color(colors.major);
        }
      };
      if (Array.isArray(material)) material.forEach(apply); else apply(material);
    }
  }, [theme]);

  // Live wireframe sync — sweeps every mounted mesh and flips the
  // material's wireframe flag. Avoids a full model rebuild on toggle.
  useEffect(() => {
    if (!modelGroupRef.current) return;
    modelGroupRef.current.traverse((child) => {
      if (child instanceof THREE.Mesh) {
        if (Array.isArray(child.material)) {
          for (const m of child.material) {
            if ('wireframe' in m) (m as THREE.MeshPhongMaterial).wireframe = wireframe;
          }
        } else if ('wireframe' in child.material) {
          (child.material as THREE.MeshPhongMaterial).wireframe = wireframe;
        }
      }
    });
    try { localStorage.setItem(WIREFRAME_KEY, wireframe.toString()); } catch { /* storage unavailable */ }
  }, [wireframe]);

  const resetView = () => {
    if (cameraRef.current && controlsRef.current) {
      const fitted = fittedPoseRef.current;
      if (fitted) {
        cameraRef.current.position.set(fitted.position.x, fitted.position.y, fitted.position.z);
        controlsRef.current.target.set(fitted.target.x, fitted.target.y, fitted.target.z);
      } else {
        cameraRef.current.position.set(150, 150, 150);
        controlsRef.current.target.set(0, 50, 0);
      }
      controlsRef.current.update();
    }
  };

  const zoom = (factor: number) => {
    if (cameraRef.current) {
      cameraRef.current.position.multiplyScalar(factor);
    }
  };

  const handleExportPng = () => {
    const renderer = rendererRef.current;
    const scene = sceneRef.current;
    const camera = cameraRef.current;
    if (!renderer || !scene || !camera) return;
    // Force a sync render right before the read so the PNG matches what
    // the operator currently sees on screen — orbit position, wireframe
    // toggle, plate selection, theme background, all settled. The
    // animate loop renders every frame anyway, but ``toDataURL`` is
    // sync so reading inside the same JS task as the explicit render
    // guarantees the buffer hasn't been swapped between them.
    renderer.render(scene, camera);
    const dataUrl = renderer.domElement.toDataURL('image/png');
    const stem = (exportFilename || 'model-preview').replace(/[^A-Za-z0-9._-]+/g, '_').slice(0, 80);
    const a = document.createElement('a');
    a.href = dataUrl;
    a.download = `${stem}.png`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  };

  return (
    <div className={`relative ${className}`}>
      <div ref={containerRef} className="w-full h-full min-h-[400px]" />

      {loading && !webglFailed && (
        <div className="absolute inset-0 flex items-center justify-center bg-bambu-dark/80">
          <Loader2 className="w-8 h-8 text-bambu-green animate-spin" />
        </div>
      )}

      {webglFailed ? (
        <div className="absolute inset-0 flex items-center justify-center bg-bambu-dark/80 px-6 text-center">
          <p role="alert" className="text-red-700 dark:text-red-400">{t('modelViewer.webglUnavailable')}</p>
        </div>
      ) : error && (
        <div className="absolute inset-0 flex items-center justify-center bg-bambu-dark/80">
          <p className="text-red-700 dark:text-red-400">{error}</p>
        </div>
      )}

      {!loading && !error && !webglFailed && (
        <div className="absolute bottom-4 right-4 flex gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setWireframe((v) => !v)}
            aria-label={t('modelViewer.wireframeTitle', { defaultValue: 'Toggle wireframe / X-ray view' })} data-hint={t('modelViewer.wireframeTitle', { defaultValue: 'Toggle wireframe / X-ray view' })}
            className={wireframe ? 'text-bambu-green' : undefined}
          >
            {wireframe ? <Grid3x3 className="w-4 h-4" /> : <Box className="w-4 h-4" />}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={handleExportPng}
            aria-label={t('modelViewer.exportPngTitle', { defaultValue: 'Save current view as PNG' })} data-hint={t('modelViewer.exportPngTitle', { defaultValue: 'Save current view as PNG' })}
          >
            <Download className="w-4 h-4" />
          </Button>
          <Button variant="secondary" size="sm" onClick={() => zoom(0.8)}>
            <ZoomIn className="w-4 h-4" />
          </Button>
          <Button variant="secondary" size="sm" onClick={() => zoom(1.25)}>
            <ZoomOut className="w-4 h-4" />
          </Button>
          <Button variant="secondary" size="sm" onClick={resetView}>
            <RotateCcw className="w-4 h-4" />
          </Button>
        </div>
      )}
    </div>
  );
}
