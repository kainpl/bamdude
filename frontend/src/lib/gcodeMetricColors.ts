import type { ToolpathLayer, ToolpathMetric } from './gcodeToolpath';
import { DEFAULT_RANGES_COLORS, type SegmentData } from './vendor/toolpathRenderer.js';

// Synthetic alternating types keep libvgcode from sharing vertices between
// adjacent strokes that may have different scalar colors. Feature modes use the original types.
export function metricLayers(layers: ToolpathLayer[]): ToolpathLayer[] {
  let ordinal = 0;
  return layers.map((layer) => {
    const paths = layer.paths.slice();
    for (let i = 0; i < paths.length; i += 8) if (paths[i + 3] !== 0) paths[i + 3] = 1 + ordinal++ % 2;
    return { ...layer, paths };
  });
}

export function metricColors(data: SegmentData, layers: ToolpathLayer[], metric: ToolpathMetric, range: [number, number]) {
  let min = Infinity, max = -Infinity, missing = 0;
  for (let l = range[0]; l <= range[1]; l++) {
    const layer = layers[l];
    if (!layer) continue;
    for (let i = 0; i < layer.paths.length / 8; i++) {
      if (layer.paths[i * 8 + 3] === 0) continue;
      const value = layer.metrics?.[metric][i] ?? NaN;
      if (Number.isFinite(value)) { min = Math.min(min, value); max = Math.max(max, value); } else missing++;
    }
  }
  const hasData = min !== Infinity;
  const color = new Float32Array(data.nV * 4);
  let segment = 0;
  for (const layer of layers) for (let i = 0; i < layer.paths.length / 8; i++) {
    if (layer.paths[i * 8 + 3] === 0) continue;
    const value = layer.metrics?.[metric][i] ?? NaN;
    let packed = 0x777777;
    if (Number.isFinite(value) && hasData) {
      const ramp = DEFAULT_RANGES_COLORS;
      const f = max > min ? Math.max(0, Math.min(1, (value - min) / (max - min))) * (ramp.length - 1) : 0;
      const lo = Math.floor(f), hi = Math.min(ramp.length - 1, lo + 1), fraction = f - lo;
      const rgb = ramp[lo].map((v, k) => Math.round((v + (ramp[hi][k] - v) * fraction) * 255));
      packed = rgb[0] << 16 | rgb[1] << 8 | rgb[2];
    }
    const start = data.segIndex[segment++ * 4];
    color[start * 4] = packed; color[(start + 1) * 4] = packed;
  }
  const unit = metric === 'speed' ? 'mm/s' : metric === 'flow' ? 'mm³/s' : metric === 'temp' || metric === 'bed' ? '°C' : '%';
  return { color, min: hasData ? min : NaN, max: hasData ? max : NaN, hasData, missing, unit, cont: true };
}


export const DETAIL_COLORS = [0x777777, 0xffd166, 0xf78c6b, 0x06d6a0, 0x118ab2, 0xef476f, 0x9b5de5, 0x00bbf9, 0x43aa8b, 0xb9fbc0, 0xf9c74f, 0xf8961e, 0x90be6d, 0xf15bb5, 0x577590, 0x777777];
export const DETAIL_NAMES = ['unknown', 'outer', 'inner', 'infill', 'solid', 'top', 'bottom', 'bridge', 'support', 'interface', 'brim', 'raft', 'gap', 'ironing', 'prime', 'other'];

export function detailedLayers(layers: ToolpathLayer[]): ToolpathLayer[] {
  return layers.map((layer) => {
    const paths = layer.paths.slice();
    for (let i = 0; i < paths.length; i += 8) if (paths[i + 3] !== 0) paths[i + 3] = layer.details?.[i / 8] ?? 15;
    return { ...layer, paths };
  });
}

export function detailedColors(data: SegmentData) {
  const color = new Float32Array(data.nV * 4);
  for (let v = 0; v < data.nV; v++) color[v * 4] = DETAIL_COLORS[data.meta.vType[v]] ?? DETAIL_COLORS[0];
  return { color, min: 0, max: 0, unit: '', cont: false };
}
