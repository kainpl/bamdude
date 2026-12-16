/**
 * The default G-code view draws the bed the file was sliced for (upstream #3813).
 *
 * The classic viewer (gcode-preview) read its bed once, when it opened, and never
 * from the G-code: a plain .gcode file sliced for an H2D was drawn on a 256 mm bed,
 * and a printer file's bed, which comes with its plates answer, was never applied
 * when it arrived after the viewer opened. Now the G-code's own bed is taken, and a
 * bed passed in later replaces the drawn one in place.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render } from '../utils';

type Volume = { x: number; y: number; z: number };

const made = vi.hoisted(() => ({
  previews: [] as { buildVolume: Volume; events: string[] }[],
}));

vi.mock('gcode-preview', () => {
  class WebGLPreview {
    buildVolume: Volume;
    events: string[] = [];
    layers: unknown[] = [];
    backgroundColor = 0;
    renderTravel = false;
    startLayer = 1;
    endLayer = 0;
    extrusionColor: unknown;
    constructor(options: { buildVolume: Volume }) {
      this.buildVolume = { ...options.buildVolume };
      made.previews.push(this);
    }
    processGCode() {
      this.events.push(`process@${this.buildVolume.x}x${this.buildVolume.y}`);
      this.layers = [{}, {}];
    }
    render() {
      this.events.push(`render@${this.buildVolume.x}x${this.buildVolume.y}`);
    }
    resize() {}
    dispose() {}
  }
  return { WebGLPreview };
});

import { GcodeViewer } from '../../components/GcodeViewer';

const H2D: Volume = { x: 350, y: 320, z: 325 };
const URL_ = '/api/v1/printers/1/files/gcode?path=/cache/part.gcode';
const stating = (x: number, y: number, z: number) =>
  `; printable_area = 0x0,${x}x0,${x}x${y},0x${y}\n; printable_height = ${z}\nG28\nG1 X10 Y10 Z0.2 E1\n`;

describe('the classic G-code view and its bed (upstream #3813)', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    made.previews = [];
    // Held pending unless a test answers: the bed is what is under test.
    fetchMock = vi.fn(() => new Promise(() => {}));
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('draws a plain G-code file on the bed it states', async () => {
    fetchMock.mockImplementation(() => Promise.resolve(new Response(stating(350, 320, 325), { status: 200 })));
    render(<GcodeViewer gcodeUrl={URL_} />);

    await vi.waitFor(() => expect(made.previews[0]?.events).toContain('render@350x320'));
    const [preview] = made.previews;
    // The bed is set before the toolpath is laid out on it.
    expect(preview.events.find((e) => e.startsWith('process@'))).toBe('process@350x320');
    expect(preview.buildVolume).toEqual(H2D);
    expect(made.previews).toHaveLength(1);
  });

  it('replaces the drawn bed in place when one arrives later', () => {
    const { rerender } = render(<GcodeViewer gcodeUrl={URL_} />);
    const [preview] = made.previews;
    expect(preview.buildVolume).toEqual({ x: 256, y: 256, z: 256 });
    preview.events.length = 0; // the theme and travel syncs draw once on opening

    rerender(<GcodeViewer gcodeUrl={URL_} buildVolume={H2D} />);

    expect(preview.buildVolume).toEqual(H2D);
    expect(preview.events).toEqual(['render@350x320']);
    expect(made.previews).toHaveLength(1);
    // The G-code is not loaded again (the test wrapper's providers make requests of their own).
    expect(fetchMock.mock.calls.filter(([url]) => url === URL_)).toHaveLength(1);
  });

  it("keeps the G-code's own bed over one passed in, before and after", async () => {
    fetchMock.mockImplementation(() => Promise.resolve(new Response(stating(300, 300, 300), { status: 200 })));
    const { rerender } = render(<GcodeViewer gcodeUrl={URL_} buildVolume={{ x: 180, y: 180, z: 180 }} />);
    await vi.waitFor(() => expect(made.previews[0]?.events).toContain('render@300x300'));
    const [preview] = made.previews;

    rerender(<GcodeViewer gcodeUrl={URL_} buildVolume={H2D} />);

    expect(preview.buildVolume).toEqual({ x: 300, y: 300, z: 300 });
    expect(preview.events).not.toContain('render@350x320');
  });

  it("starts a new file without the previous file's bed", async () => {
    const OTHER = '/api/v1/printers/1/files/gcode?path=/cache/other.gcode';
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(new Response(url === URL_ ? stating(300, 300, 300) : 'G28\nG1 X10 Y10 Z0.2 E1\n', { status: 200 })),
    );
    const { rerender } = render(<GcodeViewer gcodeUrl={URL_} />);
    await vi.waitFor(() => expect(made.previews[0]?.events).toContain('render@300x300'));

    // The next file states no bed: a bed passed in later is the one drawn.
    rerender(<GcodeViewer gcodeUrl={OTHER} />);
    await vi.waitFor(() => expect(made.previews[1]?.events.some((e) => e.startsWith('process@'))).toBe(true));
    const next = made.previews[1];
    next.events.length = 0;
    rerender(<GcodeViewer gcodeUrl={OTHER} buildVolume={H2D} />);

    expect(next.buildVolume).toEqual(H2D);
    expect(next.events).toEqual(['render@350x320']);
  });

  it('draws nothing again for an unchanged bed of a new identity', () => {
    const { rerender } = render(<GcodeViewer gcodeUrl={URL_} buildVolume={{ ...H2D }} />);
    const [preview] = made.previews;
    preview.events.length = 0; // the theme and travel syncs draw once on opening

    rerender(<GcodeViewer gcodeUrl={URL_} buildVolume={{ ...H2D }} />);

    expect(preview.buildVolume).toEqual(H2D);
    expect(preview.events).toEqual([]);
  });
});
