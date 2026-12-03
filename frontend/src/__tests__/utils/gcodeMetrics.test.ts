import { describe, it, expect } from 'vitest';
import { parseGcodeToolpath, filterLayersByType, ToolpathType, type ToolpathMetric } from '../../lib/gcodeToolpath';
import { metricColors, metricLayers, detailedLayers } from '../../lib/gcodeMetricColors';
import { buildSegmentData } from '../../lib/vendor/toolpathRenderer.js';

const header = '; filament_diameter = 1.75\nM83\nG1 X0 Y0 Z0.2\n';
function values(text: string, key: ToolpathMetric) {
  const parsed = parseGcodeToolpath(text, { metrics: true });
  return parsed.layers.flatMap((layer) => Array.from(layer.metrics![key]).filter((_, i) => layer.paths[i * 8 + 3] !== 0));
}

describe('commanded G-code metrics', () => {
  it('retains feedrate, distinguishes target temperatures and Bambu fans, ignores inline comments', () => {
    const text = header + 'M104 S170\nM109 S245\nM140 S80\nM106 P1 S128\nM106 P2 S64\nM106 P3 S255\nG1 X10 E1 F1200 ; F9000 S0\nG1 X20 E1\n';
    expect(values(text, 'speed')).toEqual([20, 20]);
    expect(values(text, 'temp')).toEqual([245, 245]);
    expect(values(text, 'bed')).toEqual([80, 80]);
    expect(values(text, 'fan')[0]).toBeCloseTo(128 / 255 * 100);
    expect(values(text, 'auxFan')[0]).toBeCloseTo(64 / 255 * 100);
    expect(values(text, 'exhaustFan')[0]).toBe(100);
    expect(values(text, 'flow')[0]).toBeCloseTo(Math.PI * 1.75 ** 2 / 4 * 2);
  });
  it('keeps unknown metrics unknown and explicitly commanded fan off equal to zero', () => {
    const text = 'M83\nG1 X0 Y0\nG1 X10 E1\nM107\nG1 X20 E1 F600\n';
    expect(values(text, 'temp').every(Number.isNaN)).toBe(true);
    expect(values(text, 'flow').every(Number.isNaN)).toBe(true);
    expect(Number.isNaN(values(text, 'fan')[0])).toBe(true);
    expect(values(text, 'fan')[1]).toBe(0);
  });
  it('handles absolute extrusion, G92, retraction recovery, tools and overrides', () => {
    const text = header + 'M82\nG92 E0\nM104 T0 S220\nM104 T1 S240\nG1 X10 E1 F600\nG1 E0\nG1 E1\nM220 S50\nM221 S80\nG1 X20 E2\nT1\nG92 E0\nG1 X30 E1\nT0\nG1 X40 E3\n';
    expect(values(text, 'speed')).toEqual([10, 5, 5, 5]);
    expect(values(text, 'temp')).toEqual([220, 220, 240, 220]);
    const flow = values(text, 'flow');
    expect(flow[1]).toBeCloseTo(flow[0] * 0.4);
    expect(flow[3]).toBeCloseTo(flow[1]);
  });
  it('uses true arc length for flow and linear Z interpolation for helices', () => {
    const text = '; filament_diameter = 1.75\nM83\nG1 X1 Y0 Z0.2\n;LAYER_CHANGE\nG3 X0 Y1 Z0.4 I-1 J0 E1 F600\n';
    const flow = values(text, 'flow');
    expect(flow.length).toBeGreaterThan(1);
    expect(flow.every((v) => Math.abs(v - flow[0]) < 1e-6)).toBe(true);
    expect(flow[0]).toBeCloseTo(Math.PI * 1.75 ** 2 / 4 * 10 / Math.hypot(Math.PI / 2, 0.2));
    const layer = parseGcodeToolpath(text, { metrics: true }).layers[0];
    expect(layer.paths[layer.paths.length - 2]).toBeCloseTo(0.4);
  });
  it('does not present conditional temperature commands as definite targets', () => {
    const text = header + 'M104 S220\nM622 J1\nM104 S240\nM623\nG1 X10 E1 F600\nM104 S230\nG1 X20 E1\n';
    expect(Number.isNaN(values(text, 'temp')[0])).toBe(true);
    expect(values(text, 'temp')[1]).toBe(230);
  });
  it('preserves values through feature filters and splits colour boundaries between adjacent moves', () => {
    const text = header + ';TYPE:Outer wall\nG1 X10 E1 F600\n;TYPE:Sparse infill\nG1 X20 E1 F1200\n';
    const parsed = parseGcodeToolpath(text, { metrics: true });
    const filtered = filterLayersByType(parsed.layers, new Set([ToolpathType.sparseInfill]));
    expect(filtered[0].metrics!.speed.filter(Number.isFinite)).toContain(10);
    const data = buildSegmentData(metricLayers(parsed.layers), 0.42);
    expect(data.nV).toBe(parsed.segmentCount * 2);
    const result = metricColors(data, parsed.layers, 'speed', [0, 0]);
    expect(result.min).toBe(10); expect(result.max).toBe(20);
    expect(result.color[data.segIndex[0] * 4]).not.toBe(result.color[data.segIndex[4] * 4]);
  });
  it('classifies outer and inner walls and support interface separately', () => {
    const text = header + ';TYPE:Outer wall\nG1 X10 E1\n;TYPE:Inner wall\nG1 X20 E1\n;TYPE:Support interface\nG1 X30 E1';
    const layers = detailedLayers(parseGcodeToolpath(text, { metrics: true }).layers);
    const types = Array.from(layers[0].paths).filter((_, i) => i % 8 === 3 && layers[0].paths[i] > 0);
    expect(types).toEqual([1, 2, 9]);
  });
});
