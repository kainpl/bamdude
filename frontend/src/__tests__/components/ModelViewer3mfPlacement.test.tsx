/**
 * A source 3MF is drawn the right way out, where the slicer placed it (upstream #3674).
 *
 * The viewer turned printer space into the viewer's by swapping Y and Z — a
 * mirror, so every 3MF model was drawn inside out — read the 3MF matrix
 * untransposed, and placed a selected plate by the old mirrored axis. Now the
 * turn is a rotation, the matrix is transposed for Three.js, a component's own
 * transform goes with its build item's, a mirrored instance keeps its faces
 * outward, and a plate lands where its bounds (or its offset) say.
 *
 * Only what jsdom cannot provide is replaced: the WebGL renderer and
 * OrbitControls. The 3MF parser, the geometry and the placement are real.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, waitFor } from '@testing-library/react';
import * as THREE from 'three';
import JSZip from 'jszip';

const mocks = vi.hoisted(() => ({
  scene: null as import('three').Scene | null,
  controls: [] as Array<{ target: import('three').Vector3 }>,
}));

vi.mock('three', async (importOriginal) => {
  const actual = await importOriginal<typeof import('three')>();
  class FakeWebGLRenderer {
    domElement = document.createElement('canvas');
    shadowMap = { enabled: false, type: 0 };
    outputColorSpace = '';
    toneMapping = 0;
    toneMappingExposure = 1;
    setSize() {}
    setPixelRatio() {}
    render() {}
    dispose() {}
    forceContextLoss() {}
  }
  class RecordingScene extends actual.Scene {
    constructor() {
      super();
      mocks.scene = this;
    }
  }
  return { ...actual, WebGLRenderer: FakeWebGLRenderer, Scene: RecordingScene };
});

vi.mock('three/examples/jsm/controls/OrbitControls.js', async () => {
  const { Vector3 } = await vi.importActual<typeof import('three')>('three');
  return {
    OrbitControls: class {
      target = new Vector3();
      enableDamping = false;
      dampingFactor = 0;
      minDistance = 0;
      maxDistance = Infinity;
      constructor() {
        mocks.controls.push(this);
      }
      update() {}
      dispose() {}
      addEventListener() {}
      removeEventListener() {}
    },
  };
});

vi.mock('../../api/client', () => ({
  getAuthToken: () => null,
}));

import { ModelViewer } from '../../components/ModelViewer';

function previewMesh() {
  const group = mocks.scene!.children.find((child) => child instanceof THREE.Group && child.children.length > 0)!;
  group.updateMatrixWorld(true);
  return group.children[0] as THREE.Mesh<THREE.BufferGeometry>;
}

async function loaded() {
  // Loaded once the zoom / reset buttons replace the spinner.
  await waitFor(() => expect(document.querySelector('.lucide-zoom-in')).not.toBeNull());
}

describe('ModelViewer 3MF placement (upstream #3674)', () => {
  beforeEach(() => {
    mocks.scene = null;
    mocks.controls.length = 0;
    // jsdom lays nothing out; give every element a panel-sized box.
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 800 });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 600 });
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
    vi.unstubAllGlobals();
    delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth;
    delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight;
  });

  it.each([
    { componentX: 1, buildY: 1 },
    { componentX: -1, buildY: 1 },
    { componentX: 1, buildY: -1 },
    { componentX: -1, buildY: -1 },
  ])('keeps 3MF placement and outward faces ($componentX, $buildY)', async ({ componentX, buildY }) => {
    // A scalene, upward-facing facet. Turned +90 degrees about printer Z,
    // its component and/or its placed instance optionally mirrored.
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">
      <resources><object id="1"><components><component p:path="/3D/part.model" objectid="2"
        transform="${componentX} 0 0 0 1 0 0 0 1 0 0 0"/></components></object></resources>
      <build><item objectid="1" transform="0 ${buildY} 0 -1 0 0 0 0 1 10 20 0"/></build></model>`);
    zip.file('3D/part.model', `<model><resources><object id="2"><mesh><vertices>
      <vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/><vertex x="0" y="3" z="0"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources></model>`);
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
    render(<ModelViewer url="/model.3mf" fileType="3mf" />);
    await loaded();

    const mesh = previewMesh();
    const pos = mesh.geometry.getAttribute('position');
    const point = (i: number) => mesh.localToWorld(new THREE.Vector3().fromBufferAttribute(pos, i)).toArray();
    // The printer origin is the bed's front-left corner; printer +Y runs away from the viewer.
    expect(point(0)).toEqual([10, 0, 236]);
    expect(point(1)).toEqual([10, 0, 236 - 2 * componentX * buildY]);
    expect(point(2)).toEqual([7, 0, 236]);
    expect(mesh.geometry.getAttribute('normal').getY(0)).toBe(1);
  });

  it('places and frames each selected 3MF plate using its bounds or offset', async () => {
    const zip = new JSZip();
    zip.file('3D/3dmodel.model', `<model><resources><object id="1"><mesh><vertices>
      <vertex x="0" y="0" z="0"/><vertex x="6" y="0" z="0"/><vertex x="0" y="8" z="2"/>
      </vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources>
      <build><item objectid="1" plate_id="1" transform="1 0 0 0 1 0 0 0 1 30 50 0"/>
      <item objectid="1" plate_id="2" transform="-2 0 0 0 1 0 0 0 1 445 -185 0"/></build></model>`);
    zip.file('Metadata/plate_1.json', JSON.stringify({ bbox_all: [30, 50, 36, 58] }));
    zip.file('Metadata/model_settings.config', `<config><plate><metadata key="plater_id" value="2"/>
      <metadata key="pos_x" value="400"/><metadata key="pos_y" value="-160"/></plate></config>`);
    const data = await zip.generateAsync({ type: 'arraybuffer' });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(data)));
    const buildVolume = { x: 200, y: 160, z: 200 };
    const props = { url: '/plates.3mf', fileType: '3mf', buildVolume };
    const view = render(<ModelViewer {...props} selectedPlateId={1} />);
    await loaded();

    function expectPlate(min: number[], max: number[]) {
      const mesh = previewMesh();
      expect(mesh.geometry.getAttribute('position').count).toBe(3);
      const bounds = new THREE.Box3().setFromObject(mesh);
      expect(bounds.min.toArray()).toEqual(min);
      expect(bounds.max.toArray()).toEqual(max);
      expect(mocks.controls[0].target).toEqual(bounds.getCenter(new THREE.Vector3()));
    }
    // Plate 1 by its bounds: printer X 30..36, Y 50..58 on a 160 mm deep bed.
    expectPlate([30, 0, 102], [36, 2, 110]);
    // Plate 2 by its offset, its instance mirrored and doubled along X.
    view.rerender(<ModelViewer {...props} selectedPlateId={2} />);
    await waitFor(() => expectPlate([133, 0, 97], [145, 2, 105]));
  });
});
