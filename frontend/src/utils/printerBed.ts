/** The bed as the 3D viewer draws it, in millimetres. */
export interface BedVolume {
  x: number;
  y: number;
  z: number;
}

/**
 * The bed of a printer profile's flattened values (`printable_area`, `printable_height`), or null when they
 * do not say: a list of `"XxY"` corners, or the same joined by commas.
 */
export function bedOfPrinterValues(values: Record<string, unknown> | null | undefined): BedVolume | null {
  const area = values?.printable_area;
  if (area == null) return null;
  const corners = (Array.isArray(area) ? area.map(String) : String(area).split(','))
    .map((corner) => corner.trim().split('x').map(Number))
    .filter((corner) => corner.length === 2 && corner.every(Number.isFinite));
  if (corners.length < 3) return null;
  const size = (axis: 0 | 1) => {
    const along = corners.map((corner) => corner[axis]);
    return Math.max(...along) - Math.min(...along);
  };
  const height = Number(Array.isArray(values?.printable_height) ? values.printable_height[0] : values?.printable_height);
  const bed = { x: size(0), y: size(1), z: Number.isFinite(height) && height > 0 ? height : 256 };
  return bed.x > 0 && bed.y > 0 ? bed : null;
}
