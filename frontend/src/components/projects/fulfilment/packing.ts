import type { BoxGroup } from '../../../api/client';

export function validPacking(boxes: BoxGroup[], units: number) {
  return boxes.length <= 100 && boxes.reduce((sum, g) => sum + g.count, 0) <= 1000 &&
    boxes.every(g => g.name.trim() && g.count > 0 && g.gross_g > g.tare_g &&
      g.length_mm > 0 && g.width_mm > 0 && g.height_mm > 0) &&
    (boxes.every(g => g.units === null) || (boxes.every(g => g.units && g.units > 0) &&
      boxes.reduce((sum, g) => sum + g.count * (g.units ?? 0), 0) === units));
}

export function splitLast(boxes: BoxGroup[], index: number): BoxGroup[] {
  return boxes.flatMap((g, i) => i === index && g.count > 1
    ? [{ ...g, count: g.count - 1 }, { ...g, count: 1, remember: false }] : [g]);
}
