/**
 * The viewer as the Slice dialog's editor of single objects (upstream #3971): every build item is an
 * instance of its own, turned and moved about its printed geometry, and one selected instance has the gizmo.
 *
 * Only what jsdom cannot provide is replaced: the WebGL renderer, OrbitControls and TransformControls.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, waitFor } from '@testing-library/react';
import * as THREE from 'three';
import JSZip from 'jszip';

const mocks = vi.hoisted(() => ({
  scene: null as THREE.Scene | null,
  lostContexts: 0,
  controlsInstances: [] as Array<{ object: THREE.Camera; domElement: HTMLElement; target: THREE.Vector3; minDistance: number; maxDistance: number; enabled: boolean }>,
  transformInstances: [] as Array<{
    attached: THREE.Object3D | null;
    emit: (type: string, event?: { value?: unknown }) => void;
  }>,
}));

vi.mock('three', async (importOriginal) => {
  const actual = await importOriginal<typeof import('three')>();
  class FakeWebGLRenderer {
    domElement = document.createElement('canvas');
    shadowMap = { enabled: false, type: 0 };
    toneMapping = 0;
    toneMappingExposure = 1;
    setSize(width: number, height: number) {
      this.domElement.style.width = `${width}px`;
      this.domElement.style.height = `${height}px`;
    }
    setPixelRatio() {}
    render(scene: THREE.Scene) { mocks.scene = scene; }
    dispose() {}
    forceContextLoss() { mocks.lostContexts += 1; }
  }
  return { ...actual, WebGLRenderer: FakeWebGLRenderer };
});

vi.mock('three/examples/jsm/controls/OrbitControls.js', () => ({
  OrbitControls: class {
    object: THREE.Camera;
    domElement: HTMLElement;
    target = new THREE.Vector3();
    enableDamping = false;
    enabled = true;
    dampingFactor = 0;
    minDistance = 0;
    maxDistance = Infinity;
    constructor(object: THREE.Camera, domElement: HTMLElement) {
      this.object = object;
      this.domElement = domElement;
      mocks.controlsInstances.push(this);
    }
    update() {}
    dispose() {}
  },
}));

vi.mock('three/examples/jsm/controls/TransformControls.js', () => ({
  TransformControls: class {
    attached: THREE.Object3D | null = null;
    get object() { return this.attached ?? undefined; }
    helper = new THREE.Group();
    listeners = new Map<string, Set<(event: { value?: unknown }) => void>>();
    constructor() { mocks.transformInstances.push(this); }
    setMode() {}
    setSpace() {}
    setRotationSnap() {}
    getHelper() { return this.helper; }
    attach(object: THREE.Object3D) { this.attached = object; }
    detach() { this.attached = null; }
    addEventListener(type: string, listener: (event: { value?: unknown }) => void) {
      const listeners = this.listeners.get(type) ?? new Set();
      listeners.add(listener);
      this.listeners.set(type, listeners);
    }
    removeEventListener(type: string, listener: (event: { value?: unknown }) => void) {
      this.listeners.get(type)?.delete(listener);
    }
    emit(type: string, event: { value?: unknown } = {}) {
      for (const listener of this.listeners.get(type) ?? []) listener(event);
    }
    dispose() {}
  },
}));

vi.mock('../../api/client', () => ({
  getAuthToken: () => null,
}));

import { ModelViewer } from '../../components/ModelViewer';
import { viewerQuaternion } from '../../utils/objectRotation';

// Binary STL of one triangle, enough for a bounding box.
function tinyStl(width = 20): ArrayBuffer {
  const buffer = new ArrayBuffer(84 + 50);
  const view = new DataView(buffer);
  view.setUint32(80, 1, true);
  const floats = [0, 0, 1, 0, 0, 0, width, 0, 0, 0, width, 10];
  floats.forEach((value, i) => view.setFloat32(84 + i * 4, value, true));
  return buffer;
}

async function assemblyWithAuxiliaryVolumes(
  includeAuxiliary: boolean,
  nestedAuxiliary = false,
  nonModelRoot = false,
): Promise<ArrayBuffer> {
  const zip = new JSZip();
  const meshObject = (id: number, vertices: number[][]) => `<model><resources><object id="${id}" type="model"><mesh><vertices>
    ${vertices.map(([x, y, z]) => `<vertex x="${x}" y="${y}" z="${z}"/>`).join('')}
    </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources></model>`;
  const component = (id: number, name: string, transform: string | null = null) =>
    `<component p:path="/3D/${name}.model" objectid="${id}"${transform ? ` transform="${transform}"` : ''}/>`;
  zip.file('3D/3dmodel.model', `<model xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">
    <resources><object id="10" type="${nonModelRoot ? 'other' : 'model'}"><components>
      ${component(11, 'printed')}
      ${includeAuxiliary ? `${component(20, 'modifier')}${component(21, 'negative')}` : ''}
    </components></object></resources><build><item objectid="10"/></build></model>`);
  if (nestedAuxiliary) {
    // The directly referenced printed object has its own nested negative-volume
    // component. Its object type, not the parent's printable flag, decides this.
    zip.file('3D/printed.model', `<model xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"><resources><object id="11" type="model"><components>
      ${component(30, 'printed-core', '1 0 0 0 1 0 0 0 1 7 11 13')}${component(50, 'nested-negative')}
      </components></object></resources></model>`);
    // Cancelling this translation must compose with the outer component and
    // its own placement, not be overwritten when the root mesh is assembled.
    zip.file('3D/printed-core.model', meshObject(30, [[-7, -11, -3], [13, -11, 17], [-7, -1, -3]]));
    zip.file('3D/nested-negative.model', `<model><resources><object id="50" type="other"><mesh><vertices>
      <vertex x="-100" y="0" z="-80"/><vertex x="-80" y="0" z="-60"/><vertex x="-100" y="10" z="-80"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources></model>`);
  } else {
    zip.file('3D/printed.model', meshObject(11, [[0, 0, 10], [20, 0, 30], [0, 10, 10]]));
  }
  zip.file('3D/modifier.model', meshObject(20, [[-100, 0, -80], [-80, 0, -60], [-100, 10, -80]]));
  zip.file('3D/negative.model', meshObject(21, [[100, 0, 100], [120, 0, 120], [100, 10, 100]]));
  zip.file('Metadata/model_settings.config', `<config><object id="10">
    <metadata key="name" value="Printed assembly"/>
    <part id="11" subtype="normal_part"/><part id="20" subtype="modifier_part"/>
    <part id="21" subtype="negative_part"/>
    </object></config>`);
  return zip.generateAsync({ type: 'arraybuffer' });
}

describe('ModelViewer object editing (upstream #3971)', () => {
  beforeEach(() => {
    mocks.scene = null;
    mocks.controlsInstances.length = 0;
    mocks.transformInstances.length = 0;
    // jsdom lays nothing out; give every element a panel-sized box so the
    // camera gets a real aspect ratio to frame against.
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 800 });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 600 });
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(tinyStl(), { status: 200 })),
    );
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth;
    delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight;
  });

  function previewMesh() {
    const group = mocks.scene!.children.find(child => child instanceof THREE.Group)!;
    group.updateMatrixWorld(true);
    return group.children[0] as THREE.Mesh<THREE.BufferGeometry>;
  }

  it('rejects exponential DAG expansion at the total component-placement budget', async () => {
    const depth = 30; // 2^30 leaf placements if the shared DAG is naively expanded.
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">
      <resources><object id="100" type="model"><components>
        <component p:path="/3D/level-${depth}.model" objectid="${depth}"/>
      </components></object></resources><build><item objectid="100"/></build></model>`);
    for (let level = 0; level <= depth; level++) {
      const contents = level === 0
        ? `<mesh><vertices>
            <vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/><vertex x="0" y="3" z="0"/>
            </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh>`
        : `<components>
            <component p:path="/3D/level-${level - 1}.model" objectid="${level - 1}"/>
            <component p:path="/3D/level-${level - 1}.model" objectid="${level - 1}"/>
          </components>`;
      zip.file(`3D/level-${level}.model`, `<model xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">
        <resources><object id="${level}" type="model">${contents}</object></resources></model>`);
    }
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    const parseXml = vi.spyOn(DOMParser.prototype, 'parseFromString');
    const getElements = vi.spyOn(Document.prototype, 'getElementsByTagName');
    try {
      // Fake time runs the bounded cooperative yields quickly and proves no
      // timer work remains. Stop the render loop so it cannot requeue itself.
      vi.useFakeTimers();
      vi.stubGlobal('requestAnimationFrame', vi.fn(() => 1));
      vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
      render(<ModelViewer url="/exponential-dag.3mf" fileType="3mf" />);
      await act(async () => {
        await vi.runAllTimersAsync();
      });

      expect(document.querySelector('.text-red-700')).toHaveTextContent(
        'This 3MF has more than 20,000 component placements, too many to show safely',
      );
      // Two object lookups per admitted visit (collector + mesh reader), plus
      // the main document. The rejected 20,001st visit throws before either.
      const objectLookups = getElements.mock.calls.filter(([tagName]) => tagName === 'object');
      expect(objectLookups).toHaveLength(2 * 20_000 + 1);
      // Read and parse each ZIP model once, regardless of DAG fan-out.
      expect(parseXml).toHaveBeenCalledTimes(depth + 2);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      getElements.mockRestore();
      parseXml.mockRestore();
      vi.useRealTimers();
    }
  });

  it('keeps source instances editable when automatic options lock both gizmos', async () => {
    const onObjects = vi.fn();
    render(
      <ModelViewer
        url="/model.stl"
        fileType="stl"
        geometryEditing
        objectPositions={{ 0: { x: 8, y: -3 } }}
        onEditableObjectsChange={onObjects}
      />,
    );
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    const model = mocks.scene!.children.find(
      child => child instanceof THREE.Group
        && child.children.some(instance => instance.userData.instanceIndex === 0),
    )!;
    const instance = model.children.find(child => child.userData.instanceIndex === 0) as THREE.Group;
    expect(onObjects).toHaveBeenCalledWith([{ instanceIndex: 0, name: null, plateId: null }]);
    expect(mocks.transformInstances).toHaveLength(0);
    const pivot = instance.userData.rotationPivot as THREE.Vector3;
    expect(instance.position.x - pivot.x).toBeCloseTo(8, 6);
    expect(pivot.z - instance.position.z).toBeCloseTo(-3, 6);
  });

  it('edits an STL through the same indexed instance group as 3MF', async () => {
    const onRotation = vi.fn();
    const { rerender } = render(
      <ModelViewer
        url="/model.stl"
        fileType="stl"
        rotationEditing
        objectRotations={{}}
        selectedInstanceIndex={0}
        onObjectRotationChange={onRotation}
      />,
    );
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    const model = mocks.scene!.children.find(
      child => child instanceof THREE.Group
        && child.children.some(instance => instance.userData.instanceIndex === 0),
    )!;
    const instance = model.children.find(child => child.userData.instanceIndex === 0) as THREE.Group;
    expect(instance).toBeDefined();
    expect(mocks.transformInstances[0].attached).toBe(instance);

    rerender(
      <ModelViewer
        url="/model.stl"
        fileType="stl"
        rotationEditing
        objectRotations={{ 0: { x: 90, y: 0, z: 0 } }}
        selectedInstanceIndex={0}
        onObjectRotationChange={onRotation}
      />,
    );
    await waitFor(() => expect(instance.quaternion.angleTo(new THREE.Quaternion())).toBeGreaterThan(0.1));
    mocks.scene!.updateMatrixWorld(true);
    expect(new THREE.Box3().setFromObject(instance).min.y).toBeCloseTo(0, 6);

    const transform = mocks.transformInstances[0];
    const orbit = mocks.controlsInstances[0];
    act(() => transform.emit('dragging-changed', { value: true }));
    expect(orbit.enabled).toBe(false);
    act(() => {
      instance.quaternion.copy(viewerQuaternion({ x: 0, y: 45, z: 0 }));
      transform.emit('objectChange');
    });
    expect(onRotation).toHaveBeenLastCalledWith(0, {
      x: expect.closeTo(0, 6),
      y: expect.closeTo(45, 6),
      z: expect.closeTo(0, 6),
    });
    act(() => transform.emit('dragging-changed', { value: false }));
    expect(orbit.enabled).toBe(true);

    // Moving does not mean "stop applying rotations": the other edit remains
    // visible and attached to the same independently selectable STL instance.
    rerender(
      <ModelViewer
        url="/model.stl"
        fileType="stl"
        positionEditing
        objectRotations={{ 0: { x: 90, y: 0, z: 0 } }}
        objectPositions={{ 0: { x: 8, y: -3 } }}
        selectedInstanceIndex={0}
      />,
    );
    await waitFor(() => {
      const current = mocks.scene!.children.find(
        child => child instanceof THREE.Group
          && child.children.some(instance => instance.userData.instanceIndex === 0),
      )!;
      const moved = current.children.find(child => child.userData.instanceIndex === 0) as THREE.Group;
      expect(moved.quaternion.angleTo(viewerQuaternion({ x: 90, y: 0, z: 0 }))).toBeCloseTo(0, 6);
      expect(moved.position.x - (moved.userData.rotationPivot as THREE.Vector3).x).toBeCloseTo(8, 6);
      expect(mocks.transformInstances.at(-1)!.attached).toBe(moved);
    });
  });

  it('ignores a stale model fetch that resolves after a newer model', async () => {
    const pending = new Map<string, { resolve: (response: Response) => void; signal?: AbortSignal }>();
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => (
      new Promise<Response>((resolve) => {
        pending.set(String(input), { resolve, signal: init?.signal ?? undefined });
      })
    )));
    const view = render(<ModelViewer url="/old.stl" fileType="stl" />);
    view.rerender(<ModelViewer url="/new.stl" fileType="stl" />);
    expect(pending.get('/old.stl')!.signal!.aborted).toBe(true);

    await act(async () => pending.get('/new.stl')!.resolve(new Response(tinyStl(20))));
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    await act(async () => pending.get('/old.stl')!.resolve(new Response(tinyStl(100))));
    const mesh = previewMesh();
    const bounds = new THREE.Box3().setFromObject(mesh);
    expect(bounds.max.x - bounds.min.x).toBeCloseTo(20, 6);
  });

  it('rotates only the selected build instance in the editable scene', async () => {
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model><resources><object id="1" name="Cube"><mesh><vertices>
      <vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/><vertex x="0" y="3" z="1"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources>
      <build><item objectid="1"/><item objectid="1" transform="1 0 0 0 1 0 0 0 1 20 0 0"/></build></model>`);
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
    const onObjects = vi.fn();
    const { rerender } = render(
      <ModelViewer
        url="/copies.3mf"
        fileType="3mf"
        rotationEditing
        objectRotations={{}}
        selectedInstanceIndex={1}
        onEditableObjectsChange={onObjects}
      />,
    );
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    const model = mocks.scene!.children.find(
      child => child instanceof THREE.Group
        && child.children.some(instance => instance.userData.instanceIndex != null),
    )!;
    let instances = model.children.filter(child => child instanceof THREE.Group) as THREE.Group[];
    expect(instances).toHaveLength(2);
    expect(onObjects).toHaveBeenCalledWith([
      { instanceIndex: 0, name: 'Cube', plateId: null },
      { instanceIndex: 1, name: 'Cube', plateId: null },
    ]);

    const rotations = { 1: { x: 90, y: 0, z: 0 } };
    rerender(
      <ModelViewer
        url="/copies.3mf"
        fileType="3mf"
        rotationEditing
        objectRotations={rotations}
        selectedInstanceIndex={1}
        onEditableObjectsChange={onObjects}
      />,
    );
    await waitFor(() => expect(instances[1].quaternion.angleTo(new THREE.Quaternion())).toBeGreaterThan(0.1));
    mocks.scene!.updateMatrixWorld(true);
    instances = model.children.filter(child => child instanceof THREE.Group) as THREE.Group[];
    expect(instances[0].quaternion.angleTo(new THREE.Quaternion())).toBe(0);
    expect(new THREE.Box3().setFromObject(instances[0]).min.y).toBeCloseTo(0, 6);
    expect(new THREE.Box3().setFromObject(instances[1]).min.y).toBeCloseTo(0, 6);
    expect(mocks.transformInstances[0].attached).toBe(instances[1]);

    // A plate selection rebuilds instance groups. The controlled angles are
    // re-applied to those groups, not forgotten on the geometry rebuild.
    rerender(
      <ModelViewer
        url="/copies.3mf"
        fileType="3mf"
        rotationEditing
        objectRotations={rotations}
        selectedInstanceIndex={1}
        selectedPlateId={1}
        onEditableObjectsChange={onObjects}
      />,
    );
    await waitFor(() => {
      const rebuilt = mocks.scene!.children.find(
        child => child instanceof THREE.Group
          && child.children.some(instance => instance.userData.instanceIndex != null),
      )!;
      const current = rebuilt.children.filter(child => child instanceof THREE.Group) as THREE.Group[];
      expect(current[1].quaternion.angleTo(new THREE.Quaternion())).toBeGreaterThan(0.1);
      expect(current[0].quaternion.angleTo(new THREE.Quaternion())).toBe(0);
    });
  });

  it.each([false, true])('uses only printed volumes for a 3MF rotation pivot and lift (nested=%s)', async (nestedAuxiliary) => {
    async function loadAssembly(includeAuxiliary: boolean) {
      const data = await assemblyWithAuxiliaryVolumes(includeAuxiliary, nestedAuxiliary);
      vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
      const view = render(
        <ModelViewer
          url={includeAuxiliary ? '/with-auxiliary.3mf' : '/printed-only.3mf'}
          fileType="3mf"
          rotationEditing
          objectRotations={{ 0: { x: 90, y: 0, z: 0 } }}
          selectedInstanceIndex={0}
        />,
      );
      await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
      const model = mocks.scene!.children.find(
        child => child instanceof THREE.Group
          && child.children.some(instance => instance.userData.instanceIndex === 0),
      ) as THREE.Group;
      const instance = model.children.find(child => child.userData.instanceIndex === 0) as THREE.Group;
      await waitFor(() => expect(instance.quaternion.angleTo(new THREE.Quaternion())).toBeGreaterThan(0.1));
      mocks.scene!.updateMatrixWorld(true);
      const printedMesh = instance.children.find(
        child => child instanceof THREE.Mesh && child.userData.printable !== false,
      ) as THREE.Mesh;
      const positions = printedMesh.geometry.getAttribute('position');
      const printedWorldVertices: number[][] = [];
      for (let index = 0; index < positions.count; index++) {
        printedWorldVertices.push(new THREE.Vector3().fromBufferAttribute(positions, index)
          .applyMatrix4(printedMesh.matrixWorld).toArray());
      }
      printedWorldVertices.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
      return {
        view,
        printedWorldVertices,
        pivot: (instance.userData.rotationPivot as THREE.Vector3).toArray(),
        originalMinY: instance.userData.originalMinY as number,
        position: instance.position.toArray(),
        modelY: model.position.y,
        printedMinY: new THREE.Box3().setFromObject(printedMesh).min.y,
        auxiliaryVertexCount: instance.children
          .filter(child => child instanceof THREE.Mesh && child.userData.printable === false)
          .reduce((count, child) => count + (child as THREE.Mesh).geometry.getAttribute('position').count, 0),
      };
    }

    const printedOnly = await loadAssembly(false);
    printedOnly.view.unmount();
    const withAuxiliary = await loadAssembly(true);
    expect(withAuxiliary.auxiliaryVertexCount).toBe(nestedAuxiliary ? 9 : 6);
    expect(withAuxiliary.pivot).toEqual(printedOnly.pivot);
    expect(withAuxiliary.originalMinY).toBe(printedOnly.originalMinY);
    expect(withAuxiliary.position).toEqual(printedOnly.position);
    // Negative-volume geometry extends far below the plate but cannot lift the
    // printed object; the rotated printed triangle matches the printed-only file.
    expect(withAuxiliary.modelY).toBe(printedOnly.modelY);
    expect(withAuxiliary.printedMinY).toBeCloseTo(printedOnly.printedMinY, 6);
    expect(withAuxiliary.printedMinY).toBeCloseTo(0, 6);
    expect(withAuxiliary.printedWorldVertices).toHaveLength(printedOnly.printedWorldVertices.length);
    withAuxiliary.printedWorldVertices.forEach((vertex, index) => {
      vertex.forEach((value, axis) => {
        expect(value).toBeCloseTo(printedOnly.printedWorldVertices[index][axis], 6);
      });
    });

    // The ordinary, merged viewer still draws all three volumes; filtering is
    // solely metadata for editable bounds, never visibility.
    withAuxiliary.view.rerender(<ModelViewer url="/with-auxiliary.3mf" fileType="3mf" />);
    await waitFor(() => {
      const ordinaryGroup = mocks.scene!.children.find(
        child => child instanceof THREE.Group && child.children.some(grandchild => grandchild instanceof THREE.Mesh),
      ) as THREE.Group;
      const vertices = ordinaryGroup.children
        .filter((child): child is THREE.Mesh => child instanceof THREE.Mesh)
        .reduce((count, mesh) => count + mesh.geometry.getAttribute('position').count, 0);
      expect(vertices).toBe(nestedAuxiliary ? 12 : 9);
    });
  });

  it('excludes nested printed children of a non-model root from editable bounds', async () => {
    const data = await assemblyWithAuxiliaryVolumes(false, true, true);
    vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
    render(<ModelViewer url="/non-model-root.3mf" fileType="3mf" rotationEditing />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());

    const model = mocks.scene!.children.find(
      child => child instanceof THREE.Group
        && child.children.some(instance => instance.userData.instanceIndex === 0),
    ) as THREE.Group;
    const instance = model.children.find(child => child.userData.instanceIndex === 0) as THREE.Group;
    const meshes = instance.children.filter((child): child is THREE.Mesh => child instanceof THREE.Mesh);
    expect(meshes.length).toBeGreaterThan(0);
    expect(meshes.every(mesh => mesh.userData.printable === false)).toBe(true);
    expect(meshes.reduce((count, mesh) => count + mesh.geometry.getAttribute('position').count, 0)).toBe(6);
  });

  it('moves one selected build instance in the bed plane and preserves bed contact', async () => {
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model><resources><object id="1" name="Cube"><mesh><vertices>
      <vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/><vertex x="0" y="3" z="1"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources>
      <build><item objectid="1"/><item objectid="1" transform="1 0 0 0 1 0 0 0 1 20 0 0"/></build></model>`);
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
    const onPosition = vi.fn();
    const props = {
      url: '/copies.3mf',
      fileType: '3mf',
      rotationEditing: false,
      positionEditing: true,
      selectedInstanceIndex: 1,
      onObjectPositionChange: onPosition,
    };
    const rotations = { 1: { x: 0, y: 0, z: 90 } };
    const { rerender } = render(<ModelViewer {...props} objectRotations={rotations} objectPositions={{}} />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    const model = mocks.scene!.children.find(
      child => child instanceof THREE.Group
        && child.children.some(instance => instance.userData.instanceIndex != null),
    )!;
    const instances = model.children.filter(child => child instanceof THREE.Group) as THREE.Group[];
    const original = instances.map(instance => instance.position.clone());

    rerender(<ModelViewer {...props} objectRotations={rotations} objectPositions={{ 1: { x: 5, y: -10 } }} />);
    await waitFor(() => {
      const moved = instances[1].position;
      expect(moved.x - original[1].x).toBeCloseTo(5, 6);
      expect(moved.z - original[1].z).toBeCloseTo(10, 6);
    });
    mocks.scene!.updateMatrixWorld(true);
    expect(instances[0].position.toArray()).toEqual(original[0].toArray());
    expect(new THREE.Box3().setFromObject(instances[1]).min.y).toBeCloseTo(0, 6);

    const transform = mocks.transformInstances[0];
    act(() => transform.emit('objectChange'));
    expect(onPosition).toHaveBeenCalledWith(1, { x: 5, y: -10 });
    expect(onPosition).toHaveBeenLastCalledWith(1, { x: 5, y: -10 });
  });

  it('maps duplicate mesh instances to separate plates by object occurrence', async () => {
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model><resources><object id="7" name="Shared"><mesh><vertices>
      <vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/><vertex x="0" y="3" z="1"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources>
      <build><item objectid="7"/><item objectid="7" transform="1 0 0 0 1 0 0 0 1 20 0 0"/></build></model>`);
    zip.file('Metadata/model_settings.config', `<config>
      <plate><metadata key="plater_id" value="1"/><model_instance>
        <metadata key="object_id" value="7"/><metadata key="instance_id" value="0"/>
      </model_instance></plate>
      <plate><metadata key="plater_id" value="2"/><model_instance>
        <metadata key="object_id" value="7"/><metadata key="instance_id" value="1"/>
      </model_instance></plate>
    </config>`);
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
    const onObjects = vi.fn();
    const props = {
      url: '/shared-plates.3mf',
      fileType: '3mf',
      rotationEditing: true,
      objectRotations: {},
      onEditableObjectsChange: onObjects,
    };
    const view = render(<ModelViewer {...props} selectedPlateId={1} />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    expect(onObjects).toHaveBeenCalledWith([
      { instanceIndex: 0, name: 'Shared', plateId: 1 },
      { instanceIndex: 1, name: 'Shared', plateId: 2 },
    ]);
    const visibleInstance = () => mocks.scene!.children
      .filter(child => child instanceof THREE.Group)
      .flatMap(group => group.children)
      .find(child => child.userData.instanceIndex != null);
    expect(visibleInstance()!.userData.instanceIndex).toBe(0);

    view.rerender(<ModelViewer {...props} selectedPlateId={2} />);
    await waitFor(() => expect(visibleInstance()!.userData.instanceIndex).toBe(1));
  });

  it('draws a plain 3MF, whose components name objects of the same file', async () => {
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model><resources>
      <object id="1"><mesh><vertices>
      <vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/><vertex x="0" y="3" z="0"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object>
      <object id="2"><components><component objectid="1"/><component objectid="1" transform="1 0 0 0 1 0 0 0 1 10 0 0"/></components></object>
      </resources><build><item objectid="2"/></build></model>`);
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
    render(<ModelViewer url="/plain.3mf" fileType="3mf" />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    const size = new THREE.Box3().setFromObject(previewMesh()).getSize(new THREE.Vector3());
    expect(size.x).toBe(12);
    expect(size.z).toBe(3);
  });

  it('tells nothing of the objects while another file loads, so a selection outlives a preview', async () => {
    const onObjects = vi.fn();
    const view = render(<ModelViewer url="/one.stl" fileType="stl" geometryEditing onEditableObjectsChange={onObjects} />);
    await waitFor(() => expect(onObjects).toHaveBeenCalledTimes(1));
    view.rerender(<ModelViewer url="/sliced.stl" fileType="stl" onEditableObjectsChange={onObjects} />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    view.rerender(<ModelViewer url="/one.stl" fileType="stl" geometryEditing onEditableObjectsChange={onObjects} />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    for (const [objects] of onObjects.mock.calls) expect(objects).toHaveLength(1);
  });

  it('draws a 3MF already in hand without asking for one', async () => {
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model><resources><object id="1"><mesh><vertices>
      <vertex x="0" y="0" z="0"/><vertex x="7" y="0" z="0"/><vertex x="0" y="3" z="0"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources>
      <build><item objectid="1"/></build></model>`);
    const fetched = vi.fn();
    vi.stubGlobal('fetch', fetched);
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    const content = Object.assign(new Blob([data]), { arrayBuffer: async () => data });
    render(<ModelViewer url="/source.stl" fileType="3mf" content={content} />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    expect(new THREE.Box3().setFromObject(previewMesh()).getSize(new THREE.Vector3()).x).toBe(7);
    expect(fetched).not.toHaveBeenCalled();
  });

  it('gives the graphics context back when a preview takes the place of the source', async () => {
    mocks.lostContexts = 0;
    const view = render(<ModelViewer url="/one.stl" fileType="stl" />);
    await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
    view.rerender(<ModelViewer url="/two.stl" fileType="stl" />);
    expect(mocks.lostContexts).toBe(1);
    view.unmount();
    expect(mocks.lostContexts).toBe(2);
  });

  describe('where a plate is shown in the editor', () => {
    const cube = (at: string) => `<item objectid="1" transform="1 0 0 0 1 0 0 0 1 ${at} 0"/>`;
    async function project(unit = 'millimeter', scale = 1) {
      const zip = new JSZip();
      const mm = (value: number) => value / scale;
      zip.file('3D/3dmodel.model', `<model unit="${unit}"><resources><object id="1"><mesh><vertices>
        <vertex x="0" y="0" z="0"/><vertex x="${mm(10)}" y="0" z="0"/><vertex x="0" y="${mm(20)}" z="0"/>
        </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources>
        <build>${[[5, 7], [310, 30], [40, -200]].map(([x, y]) => cube(`${mm(x)} ${mm(y)}`)).join('')}</build></model>`);
      zip.file('Metadata/model_settings.config', `<config>${[1, 2, 3].map((id) => `<plate><metadata key="plater_id" value="${id}"/>
        <model_instance><metadata key="object_id" value="1"/><metadata key="instance_id" value="${id - 1}"/></model_instance></plate>`).join('')}</config>`);
      zip.file('Metadata/project_settings.config', JSON.stringify({ printable_area: ['0x0', '200x0', '200x180', '0x180'] }));
      // the first layer's bounds, with the prime tower: no measure of the object
      zip.file('Metadata/plate_1.json', JSON.stringify({ bbox_all: [0, 0, 150, 150] }));
      return zip.generateAsync({ type: 'arraybuffer' });
    }
    function shown() {
      const group = mocks.scene!.children.find((child) => child instanceof THREE.Group && child.children.length > 0)!;
      group.updateMatrixWorld(true);
      const { min, max } = new THREE.Box3().setFromObject(group);
      return [min.x, max.x, min.z, max.z].map((value) => Math.round(value * 1000) / 1000);
    }

    it.each([
      // Plates stand a fifth of a bed apart, in rows of two: at 0, 0; 240, 0; and 0, −216. The bed is 180 deep.
      { plate: 1, at: [5, 15, 153, 173] },
      { plate: 2, at: [70, 80, 130, 150] },
      { plate: 3, at: [40, 50, 144, 164] },
    ])('plate $plate has its objects where the file has them', async ({ plate, at }) => {
      const data = await project();
      vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
      render(
        <ModelViewer url="/p.3mf" fileType="3mf" geometryEditing selectedPlateId={plate} buildVolume={{ x: 200, y: 180, z: 180 }} />,
      );
      await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
      expect(shown()).toEqual(at);
    });

    it('a project in inches is as large as it is', async () => {
      const data = await project('inch', 25.4);
      vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
      render(
        <ModelViewer url="/p.3mf" fileType="3mf" geometryEditing selectedPlateId={2} buildVolume={{ x: 200, y: 180, z: 180 }} />,
      );
      await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
      expect(shown()).toEqual([70, 80, 130, 150]);
    });
  });
});
