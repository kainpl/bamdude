// The bed a G-code file states (upstream #3813). Kept apart from gcodeToolpath.ts, which
// the part renderer runs: reading the bed is the viewers' concern and no render input.

/** The bed a G-code file states, in mm: its size and front-left corner. */
export interface GcodeBed {
  x: number;
  y: number;
  z: number;
  minX: number;
  minY: number;
}

/**
 * The bed from the slicer's own config comments, or null.
 *
 * Bambu Studio and OrcaSlicer write their settings into the G-code as
 * `; printable_area = 0x0,350x0,350x320,0x320` and `; printable_height = 325`,
 * in a plain `.gcode` file as in the plate G-code of a `.gcode.3mf`. The area
 * may start elsewhere than 0,0, so its size and corner are both kept. A
 * missing height is 256, the viewer's default.
 */
export function bedFromGcode(gcode: string): GcodeBed | null {
  const area = /^;\s*printable_area\s*=\s*(.+)$/m.exec(gcode);
  if (!area) return null;
  const corners = area[1]
    .split(',')
    .map((corner) => corner.trim().split('x').map(Number))
    .filter((pair) => pair.length === 2 && pair.every(Number.isFinite));
  if (corners.length < 3) return null;
  const xs = corners.map(([x]) => x);
  const ys = corners.map(([, y]) => y);
  const minX = Math.min(...xs);
  const minY = Math.min(...ys);
  const x = Math.max(...xs) - minX;
  const y = Math.max(...ys) - minY;
  if (!(x > 0 && y > 0)) return null;
  const height = /^;\s*printable_height\s*=\s*([\d.]+)/m.exec(gcode);
  const z = height ? Number(height[1]) : NaN;
  return { x, y, z: Number.isFinite(z) && z > 0 ? z : 256, minX, minY };
}
