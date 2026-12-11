/**
 * Parses a G-code file into the per-layer form the vendored libvgcode renderer
 * consumes (`src/lib/vendor/toolpathRenderer.js`).
 *
 * This is the piece that does not exist upstream. `three-slicer` renders its own
 * slicing kernel's output and ships no G-code parser at all, so a preview of a
 * *file* -- which is all BamDude ever has -- needs the toolpath reconstructed
 * from the text.
 *
 * The renderer's input is one entry per layer:
 *
 *     { z, paths: Float32Array (stride 8), widths: number[] }
 *
 * where each stride-8 record is `x0, y0, z0, type, x1, y1, z1, _` and `type` is
 * 0 for a travel move or a feature index otherwise. Layer height is derived by
 * the renderer from the gaps between consecutive `z` values, so layers must
 * arrive in print order.
 *
 * Deliberately hand-rolled rather than reusing `gcode-preview`'s parser: that
 * one models moves for a line renderer and keeps `;TYPE:` only as an opaque
 * comment string, so the feature classification below -- the thing that makes a
 * preview readable -- would have to be written here anyway.
 */

/**
 * Feature indices the renderer's palette is keyed on. Values are fixed by
 * `TYPE_COLOR` in the vendored module, which took them from libvgcode; changing
 * one silently recolours the preview.
 */
export const ToolpathType = {
  travel: 0,
  wall: 1,
  sparseInfill: 2,
  solidInfill: 3,
  skirt: 4,
  support: 5,
  raft: 6,
  gapFill: 7,
  thinWall: 8,
  bridge: 9,
  ironing: 10,
  primeTower: 11,
} as const;

/**
 * `;TYPE:` values as OrcaSlicer and BambuStudio emit them, lowercased.
 *
 * Both spell several of these differently across versions ("Overhang wall" vs
 * "Overhang perimeter"), and PrusaSlicer-lineage names turn up in third-party
 * files, so the table is deliberately generous. Anything unrecognised falls
 * back to `wall`, which is visually neutral -- better a mis-coloured segment
 * than a missing one, since an unknown type must never drop geometry.
 */
const FEATURE_BY_COMMENT: Record<string, number> = {
  'outer wall': ToolpathType.wall,
  'inner wall': ToolpathType.wall,
  perimeter: ToolpathType.wall,
  'external perimeter': ToolpathType.wall,
  'overhang wall': ToolpathType.bridge,
  'overhang perimeter': ToolpathType.bridge,
  'sparse infill': ToolpathType.sparseInfill,
  'internal infill': ToolpathType.sparseInfill,
  'solid infill': ToolpathType.solidInfill,
  'internal solid infill': ToolpathType.solidInfill,
  'top surface': ToolpathType.solidInfill,
  'top solid infill': ToolpathType.solidInfill,
  'bottom surface': ToolpathType.solidInfill,
  skirt: ToolpathType.skirt,
  'skirt/brim': ToolpathType.skirt,
  brim: ToolpathType.skirt,
  support: ToolpathType.support,
  'support material': ToolpathType.support,
  'support interface': ToolpathType.support,
  'support material interface': ToolpathType.support,
  'support transition': ToolpathType.support,
  raft: ToolpathType.raft,
  'gap fill': ToolpathType.gapFill,
  'gap infill': ToolpathType.gapFill,
  'thin wall': ToolpathType.thinWall,
  // Bambu-only names.
  'floating vertical shell': ToolpathType.solidInfill,
  'internal bridge': ToolpathType.bridge,
  'bottom shell': ToolpathType.solidInfill,
  bridge: ToolpathType.bridge,
  'bridge infill': ToolpathType.bridge,
  'internal bridge infill': ToolpathType.bridge,
  ironing: ToolpathType.ironing,
  'prime tower': ToolpathType.primeTower,
  'wipe tower': ToolpathType.primeTower,
  custom: ToolpathType.wall,
};

/** Segment flag: the feature came from an explicit, known feature comment (not the parser's default, not `Custom`). */
export const SEGMENT_TYPED = 1;
/** Segment flag: written after the first layer-change marker -- i.e. not start G-code. */
export const SEGMENT_AFTER_FIRST_LAYER = 2;

// BambuStudio GCode.cpp writes these around every object; OrcaSlicer's Bambu
// branch writes the same text. M624/M625 carry a bitmask of a *set* of objects
// and are deliberately not read (spec §5.1).
const OBJECT_START = /^; start printing object, unique label id: (\d+)$/;
const OBJECT_STOP = /^; stop printing object, unique label id: (\d+)$/;

export const METRICS = ['speed', 'flow', 'temp', 'bed', 'fan', 'auxFan', 'exhaustFan'] as const;

const DETAIL_BY_COMMENT: Record<string, number> = {
  'outer wall': 1, 'external perimeter': 1, 'inner wall': 2, perimeter: 2,
  'sparse infill': 3, 'internal infill': 3, 'internal solid infill': 4, 'solid infill': 4,
  'top surface': 5, 'top solid infill': 5, 'bottom surface': 6, 'bottom shell': 6,
  bridge: 7, 'bridge infill': 7, 'overhang wall': 7, 'overhang perimeter': 7,
  support: 8, 'support material': 8, 'support interface': 9, 'support material interface': 9,
  brim: 10, skirt: 10, 'skirt/brim': 10, raft: 11, 'gap fill': 12, ironing: 13,
  'prime tower': 14, 'wipe tower': 14,
};

export type ToolpathMetric = typeof METRICS[number];
export type MoveMetrics = Record<ToolpathMetric, number>;
export type LayerMetrics = Record<ToolpathMetric, Float32Array>;
const unknownMetrics = (): MoveMetrics => Object.fromEntries(METRICS.map((k) => [k, NaN])) as MoveMetrics;

/** One layer in the shape `buildSegmentData` expects. */
export interface ToolpathLayer {
  z: number;
  paths: Float32Array;
  widths: number[];
  /** Per record: owning object id from the slicer's object markers, -1 outside any object. */
  objectIds?: Int32Array;
  /** Per record: SEGMENT_TYPED | SEGMENT_AFTER_FIRST_LAYER. */
  flags?: Uint8Array;
  metrics?: LayerMetrics;
  details?: Uint8Array;
}

export interface ParsedToolpath {
  layers: ToolpathLayer[];
  /** Extruding segments, excluding travels. */
  segmentCount: number;
  travelCount: number;
  /** Nozzle/line width seen in the file, for the renderer's fallback. */
  defaultWidth: number;
  bounds: { min: [number, number, number]; max: [number, number, number] } | null;
}

const RECORD_STRIDE = 8;
const TAU = Math.PI * 2;
/** Chord flatness for arc interpolation, in mm. Below an extrusion width. */
const ARC_TOLERANCE_MM = 0.02;
/** Ceiling on chords per arc, so a huge radius cannot blow up the buffer. */
const ARC_MAX_CHORDS = 256;
/** Tool numbers above this are slicer sentinels, not filaments. */
const MAX_TOOL = 15;

/** Growable stride-8 record buffer; typed arrays cannot be pushed to. */
class PathBuffer {
  private data = new Float32Array(1024 * RECORD_STRIDE);
  private owners = new Int32Array(1024);
  private flagBytes = new Uint8Array(1024);
  private count = 0;
  readonly widths: number[] = [];
  private readonly metrics?: Record<ToolpathMetric, number[]>;
  private readonly details?: number[];

  constructor(withMetrics = false) {
    if (withMetrics) {
      this.metrics = Object.fromEntries(METRICS.map((k) => [k, [] as number[]])) as Record<ToolpathMetric, number[]>;
      this.details = [];
    }
  }

  push(
    x0: number, y0: number, z0: number,
    type: number,
    x1: number, y1: number, z1: number,
    width: number,
    tool: number,
    objectId = -1,
    flags = 0,
    metrics?: MoveMetrics,
    detail = 15,
  ): void {
    if ((this.count + 1) * RECORD_STRIDE > this.data.length) {
      const grown = new Float32Array(this.data.length * 2);
      grown.set(this.data);
      this.data = grown;
      const owners = new Int32Array(this.owners.length * 2);
      owners.set(this.owners);
      this.owners = owners;
      const flagBytes = new Uint8Array(this.flagBytes.length * 2);
      flagBytes.set(this.flagBytes);
      this.flagBytes = flagBytes;
    }
    const o = this.count * RECORD_STRIDE;
    this.data[o] = x0;
    this.data[o + 1] = y0;
    this.data[o + 2] = z0;
    this.data[o + 3] = type;
    this.data[o + 4] = x1;
    this.data[o + 5] = y1;
    this.data[o + 6] = z1;
    // Slot 7 is unread by the renderer, so the active filament rides along in
    // it. That is what lets the viewer offer a filament-coloured view without
    // parsing the file twice: it swaps slot 3 for slot 7 and rebuilds.
    this.data[o + 7] = tool;
    this.owners[this.count] = objectId;
    this.flagBytes[this.count] = flags;
    this.count += 1;
    this.widths.push(width);
    if (metrics && this.metrics) {
      for (const k of METRICS) this.metrics[k].push(metrics[k]);
      this.details?.push(detail);
    }
  }

  get length(): number {
    return this.count;
  }

  /** Trimmed copy — the renderer walks the whole array, so slack would render. */
  toFloat32Array(): Float32Array {
    return this.data.slice(0, this.count * RECORD_STRIDE);
  }

  toObjectIds(): Int32Array {
    return this.owners.slice(0, this.count);
  }

  toFlags(): Uint8Array {
    return this.flagBytes.slice(0, this.count);
  }

  toLayer(z: number): ToolpathLayer {
    const layer = { z, paths: this.toFloat32Array(), widths: this.widths, objectIds: this.toObjectIds(), flags: this.toFlags() };
    const { metrics, details } = this;
    if (!metrics || !details) return layer;
    return {
      ...layer,
      metrics: Object.fromEntries(METRICS.map((k) => [k, Float32Array.from(metrics[k])])) as LayerMetrics,
      details: Uint8Array.from(details),
    };
  }
}

/** Most frequently seen key, or undefined when the tally is empty. */
function modeOf(tally: Map<number, number>): number | undefined {
  let best: number | undefined;
  let bestCount = 0;
  for (const [value, count] of tally) {
    if (count > bestCount) {
      best = value;
      bestCount = count;
    }
  }
  return best;
}

/** Reads a named axis out of a `G0`/`G1` line without allocating per token. */
function readAxis(line: string, axis: string): number | undefined {
  const at = line.indexOf(axis);
  if (at < 0) return undefined;
  // Guard against matching inside a comment or a word ("; X marks").
  const value = Number.parseFloat(line.slice(at + 1));
  return Number.isFinite(value) ? value : undefined;
}

/**
 * Parse G-code into per-layer toolpath records.
 *
 * Relative extrusion (`M83`) and absolute (`M82`) are both handled, because
 * Bambu writes relative and plenty of third-party files do not. Anything the
 * parser cannot make sense of is skipped rather than guessed at.
 */
export function parseGcodeToolpath(gcode: string, { metrics = false }: { metrics?: boolean } = {}): ParsedToolpath {
  const layers: ToolpathLayer[] = [];

  let x = 0;
  let y = 0;
  let z = 0;
  let e = 0;
  let relativeExtrusion = false;
  let feature: number = ToolpathType.wall;
  let detail = 15;
  let feed = NaN;
  let speedFactor = 1;
  const analysis = metrics ? {
    flowFactors: new Map<number, number>(),
    temperatures: new Map<number, number>(),
    fans: new Map<number, number>(),
    toolE: new Map<number, number>(),
    debt: new Map<number, number>(),
    diameters: (/^;\s*filament_diameter\s*=\s*([^\r\n]+)/m.exec(gcode)?.[1] ?? '').split(/[;,]/).map(Number),
    move: unknownMetrics(),
  } : undefined;
  let bed = NaN;
  let conditional = 0;
  let relativePosition = false;
  let millimetres = true;
  let volumetric = false;
  let width = 0;
  // Tally of observed widths. The *typical* one is wanted, not the largest: a
  // file's widths range from a 0.09 gap fill to a 1.0 purge line, and taking
  // the max made the fallback wildly too fat.
  const widthTally = new Map<number, number>();
  let segmentCount = 0;
  let travelCount = 0;

  let current = new PathBuffer(metrics);
  let currentZ = 0;
  // A file with explicit layer markers is trusted; without them, layers are
  // inferred from the Z at which material is *laid down*.
  let sawLayerMarker = false;
  let pendingZ: number | null = null;
  // Travels share the layer buffer, so "the buffer is empty" is not the same
  // question as "this layer has laid anything down yet" -- and it is the first
  // *extrusion* that fixes a layer's height.
  let layerHasExtrusion = false;
  // Active filament. BambuStudio also emits sentinel tool numbers
  // (T65535 / T65279) around its own bookkeeping; those are not filaments.
  let tool = 0;
  // Owning object from the slicer's markers; -1 between objects.
  let objectId = -1;
  // Whether `feature` came from an explicit, known comment. The parser starts
  // every file as `wall`, so without this the purge line of the start G-code is
  // indistinguishable from a model wall (spec §5.3, consilium C5).
  let featureExplicit = false;
  // Suppresses a phantom segment from the origin: the machine's position is
  // unknown until the first move sets it, and drawing from (0,0,0) put a stray
  // line across the bed.
  let hasPosition = false;

  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;

  const flushLayer = () => {
    if (current.length === 0) return;
    layers.push(current.toLayer(currentZ));
    current = new PathBuffer(metrics);
    layerHasExtrusion = false;
    if (pendingZ !== null) {
      currentZ = pendingZ;
      pendingZ = null;
    }
  };

  /**
   * Record one straight run from the current position, updating bounds. Shared
   * by linear moves and by each chord an arc is flattened into.
   */
  const emit = (nx: number, ny: number, nz: number, extruding: boolean) => {
    if (extruding) {
      if (!sawLayerMarker && layerHasExtrusion && nz !== currentZ) flushLayer();
      if (!layerHasExtrusion) {
        currentZ = nz;
        pendingZ = null;
      }
      layerHasExtrusion = true;

      if (!hasPosition) {
        hasPosition = true;
        x = nx; y = ny; z = nz;
        return;
      }

      const flags = (featureExplicit ? SEGMENT_TYPED : 0) | (sawLayerMarker ? SEGMENT_AFTER_FIRST_LAYER : 0);
      current.push(x, y, z, feature, nx, ny, nz, width, tool, objectId, flags, analysis?.move, detail);
      segmentCount += 1;
      if (nx < minX) minX = nx;
      if (ny < minY) minY = ny;
      if (nz < minZ) minZ = nz;
      if (nx > maxX) maxX = nx;
      if (ny > maxY) maxY = ny;
      if (nz > maxZ) maxZ = nz;
    } else if (hasPosition) {
      current.push(x, y, z, ToolpathType.travel, nx, ny, nz, 0, tool, objectId, 0);
      travelCount += 1;
    }
    x = nx; y = ny; z = nz;
    hasPosition = true;
  };

  for (const rawLine of gcode.split('\n')) {
    let line = rawLine.trim();
    if (line.length === 0) continue;

    if (line.charCodeAt(0) === 59 /* ; */) {
      const start = OBJECT_START.exec(line);
      if (start) {
        objectId = Number(start[1]);
        continue;
      }
      const stop = OBJECT_STOP.exec(line);
      if (stop) {
        // A stop for another id is not the end of the open object.
        if (Number(stop[1]) === objectId) objectId = -1;
        continue;
      }
      // Slicer annotations, in either dialect. BambuStudio writes
      // "; FEATURE: Outer wall" and "; CHANGE_LAYER"; OrcaSlicer and the
      // PrusaSlicer lineage write ";TYPE:Outer wall" and ";LAYER_CHANGE".
      // Reading only one of them is why an earlier version of this parser
      // rendered a Bambu file as a single undifferentiated colour.
      const body = line.slice(1).trimStart();
      const colon = body.indexOf(':');
      const key = (colon >= 0 ? body.slice(0, colon) : body).trim().toUpperCase();
      const value = colon >= 0 ? body.slice(colon + 1).trim() : '';

      if (key === 'FEATURE' || key === 'TYPE') {
        const name = value.toLowerCase();
        const known = FEATURE_BY_COMMENT[name];
        feature = known ?? ToolpathType.wall;
        if (metrics) detail = DETAIL_BY_COMMENT[name] ?? 15;
        featureExplicit = known !== undefined && name !== 'custom';
      } else if (key === 'LINE_WIDTH' || key === 'WIDTH') {
        const parsed = Number.parseFloat(value);
        if (Number.isFinite(parsed) && parsed > 0) {
          width = parsed;
          widthTally.set(parsed, (widthTally.get(parsed) ?? 0) + 1);
        }
      } else if (key === 'CHANGE_LAYER' || key === 'LAYER_CHANGE') {
        // An explicit marker is authoritative: it is the only thing that
        // distinguishes a real layer change from a travel Z-hop.
        sawLayerMarker = true;
        flushLayer();
      } else if (key === 'Z_HEIGHT' || key === 'Z') {
        const parsed = Number.parseFloat(value);
        if (Number.isFinite(parsed)) pendingZ = parsed;
      }
      continue;
    }

    if (analysis) {
      // Inline comments must never supply an axis or a setting value.
      line = line.split(';', 1)[0].trim().toUpperCase();
      const command = /^(?:N\d+\s+)?([GMT]\d+)(?=\s|$)/.exec(line)?.[1];
      if (!command) continue;
      if (command === 'M622') { conditional += 1; continue; }
      if (command === 'M623') { conditional = Math.max(0, conditional - 1); continue; }
      if (command === 'G20' || command === 'G21') { millimetres = command === 'G21'; continue; }
      if (command === 'G90' || command === 'G91') { relativePosition = command === 'G91'; continue; }
      if (command === 'M220') {
        const s = readAxis(line, 'S');
        if (s !== undefined) speedFactor = conditional ? NaN : s / 100;
        continue;
      }
      if (command === 'M221') {
        const s = readAxis(line, 'S');
        if (s !== undefined) analysis.flowFactors.set(readAxis(line, 'T') ?? tool, conditional ? NaN : s / 100);
        continue;
      }
      if (command === 'M200') {
        const d = readAxis(line, 'D');
        if (d !== undefined) { volumetric = d > 0; if (d > 0) analysis.diameters[tool] = d; }
        continue;
      }
      if (command === 'M104' || command === 'M109') {
        const s = readAxis(line, 'S') ?? (command === 'M109' ? readAxis(line, 'R') : undefined);
        if (s !== undefined) analysis.temperatures.set(readAxis(line, 'T') ?? tool, conditional ? NaN : s);
        continue;
      }
      if (command === 'M140' || command === 'M190') {
        const s = readAxis(line, 'S') ?? (command === 'M190' ? readAxis(line, 'R') : undefined);
        if (s !== undefined) bed = conditional ? NaN : s;
        continue;
      }
      if (command === 'M106' || command === 'M107') {
        const channel = readAxis(line, 'P') ?? 0;
        const s = command === 'M107' ? 0 : (readAxis(line, 'S') ?? 255);
        analysis.fans.set(channel, conditional ? NaN : Math.max(0, Math.min(100, s / 255 * 100)));
        continue;
      }
    }
    if (line.startsWith('M83')) {
      relativeExtrusion = true;
      continue;
    }
    if (line.startsWith('M82')) {
      relativeExtrusion = false;
      continue;
    }
    if (line.startsWith('G92')) {
      const resetE = readAxis(line, 'E');
      if (resetE !== undefined) e = resetE;
      continue;
    }
    if (line.charCodeAt(0) === 84 /* T */) {
      // Filament change. Values above the sensible tool range are BambuStudio
      // sentinels around its own bookkeeping (T65535 / T65279), not filaments.
      const picked = Number.parseInt(line.slice(1), 10);
      if (Number.isFinite(picked) && picked >= 0 && picked <= MAX_TOOL) {
        if (analysis) {
          analysis.toolE.set(tool, e);
          e = analysis.toolE.get(picked) ?? 0;
        }
        tool = picked;
      }
      continue;
    }

    const isArc = line.startsWith('G2 ') || line.startsWith('G3 ') || line.startsWith('G2') || line.startsWith('G3');
    const isLinear = line.startsWith('G1') || line.startsWith('G0');
    if (!isLinear && !isArc) continue;
    // G20/G21/G28 etc. share the G-prefix; only the four move codes above are
    // handled, and `startsWith('G2')` would otherwise swallow G20/G28.
    if (isArc && !/^G[23](\s|$)/.test(line)) continue;
    if (isLinear && !/^G[01](\s|$)/.test(line)) continue;

    const xAxis = readAxis(line, 'X');
    const nx = relativePosition ? x + (xAxis ?? 0) : (xAxis ?? x);
    const yAxis = readAxis(line, 'Y');
    const ny = relativePosition ? y + (yAxis ?? 0) : (yAxis ?? y);
    const zAxis = readAxis(line, 'Z');
    const nz = relativePosition ? z + (zAxis ?? 0) : (zAxis ?? z);
    const rawE = readAxis(line, 'E');

    let extruded = 0;
    if (rawE !== undefined) {
      extruded = relativeExtrusion ? rawE : rawE - e;
      e = rawE;
    }
    let extruding = extruded > 0;
    let volume = NaN;
    if (analysis) {
      const f = readAxis(line, 'F');
      if (f !== undefined) feed = conditional || !millimetres ? NaN : f / 60;
      const recovery = analysis.debt.get(tool) ?? 0;
      const deposited = extruded > 0 ? Math.max(0, extruded - recovery) : 0;
      analysis.debt.set(tool, Math.max(0, recovery - extruded));
      extruding = deposited > 0;
      const diameter = analysis.diameters[tool] ?? (analysis.diameters.length === 1 ? analysis.diameters[0] : NaN);
      if (millimetres && (volumetric || diameter > 0)) {
        volume = deposited * (volumetric ? 1 : Math.PI * diameter * diameter / 4) * (analysis.flowFactors.get(tool) ?? 1);
      }
      const move = analysis.move;
      move.speed = feed * speedFactor;
      const distance = Math.hypot(nx - x, ny - y, nz - z);
      move.flow = distance > 0 ? volume * move.speed / distance : NaN;
      move.temp = analysis.temperatures.get(tool) ?? NaN;
      move.bed = bed;
      move.fan = analysis.fans.get(1) ?? analysis.fans.get(0) ?? NaN;
      move.auxFan = analysis.fans.get(2) ?? NaN;
      move.exhaustFan = analysis.fans.get(3) ?? NaN;
    }

    if (isArc) {
      // Arc move in the XY plane (every file seen uses G17, and I/J rather
      // than R). Ignoring these dropped 706 extruding moves out of ~8500 in a
      // single plate -- concentrated on curved walls and tree supports, which
      // is precisely where the preview came out full of holes.
      const i = readAxis(line, 'I') ?? 0;
      const j = readAxis(line, 'J') ?? 0;
      const cx = x + i;
      const cy = y + j;
      const radius = Math.hypot(i, j);

      if (radius > 0) {
        const startAngle = Math.atan2(y - cy, x - cx);
        const endAngle = Math.atan2(ny - cy, nx - cx);
        const clockwise = line.charCodeAt(1) === 50; /* G2 */

        let sweep = endAngle - startAngle;
        if (clockwise) {
          while (sweep >= 0) sweep -= TAU;
          while (sweep < -TAU) sweep += TAU;
        } else {
          while (sweep <= 0) sweep += TAU;
          while (sweep > TAU) sweep -= TAU;
        }
        // A move with no X/Y is a full turn -- BambuStudio's helical travel
        // lift -- and `P` says how many.
        if (nx === x && ny === y) {
          const turns = Math.max(1, Math.round(readAxis(line, 'P') ?? 1));
          sweep = (clockwise ? -TAU : TAU) * turns;
        }

        // Chord count from a flatness tolerance rather than a fixed step, so a
        // 40mm arc is not drawn with the same four chords as a 1mm one.
        const maxStep = 2 * Math.acos(Math.max(-1, Math.min(1, 1 - ARC_TOLERANCE_MM / radius)));
        const steps = Math.max(1, Math.min(ARC_MAX_CHORDS, Math.ceil(Math.abs(sweep) / Math.max(maxStep, 1e-3))));

        const startZ = z;
        if (analysis) analysis.move.flow = volume * analysis.move.speed / Math.hypot(radius * sweep, nz - startZ);
        for (let step = 1; step <= steps; step += 1) {
          const fraction = step / steps;
          const angle = startAngle + sweep * fraction;
          emit(
            cx + radius * Math.cos(angle),
            cy + radius * Math.sin(angle),
            analysis ? startZ + (nz - startZ) * fraction : z + (nz - z) * fraction,
            extruding,
          );
        }
        continue;
      }
      // Degenerate arc (no radius): fall through and treat it as a straight
      // move rather than dropping the geometry.
    }

    if (nx !== x || ny !== y || nz !== z) emit(nx, ny, nz, extruding);
    else if (analysis && (xAxis !== undefined || yAxis !== undefined)) hasPosition = true;
  }

  flushLayer();

  return {
    layers,
    segmentCount,
    travelCount,
    defaultWidth: modeOf(widthTally) ?? 0.42,
    bounds: segmentCount > 0 ? { min: [minX, minY, minZ], max: [maxX, maxY, maxZ] } : null,
  };
}

/**
 * Re-key a parsed toolpath so each record's *type* is its filament rather than
 * its feature, for a filament-coloured view.
 *
 * Cheaper than parsing twice, and it has to be a copy rather than an in-place
 * edit: the renderer merges adjacent vertices only when their type matches, so
 * the two colourings genuinely produce different vertex streams and cannot
 * share one built mesh.
 *
 * Travels keep type 0 so they stay travels.
 */
export function layersByFilament(layers: ToolpathLayer[]): ToolpathLayer[] {
  return layers.map((layer) => {
    const paths = layer.paths.slice();
    for (let i = 0; i < paths.length; i += RECORD_STRIDE) {
      if (paths[i + 3] !== ToolpathType.travel) {
        // +1 so filament 0 does not collide with the travel index. The tool is
        // already within MAX_TOOL when parsed, so the 16th filament is type 16:
        // capping here too drew it in the 15th's colour and hid it with it.
        paths[i + 3] = paths[i + 7] + 1;
      }
    }
    return { ...layer, paths };
  });
}

/**
 * Drop records whose type is hidden, so they never reach the renderer.
 *
 * Hiding has to happen here rather than by recolouring: the shader packs
 * colour into a single float with no alpha channel, so there is no
 * "transparent" to set. Removing the records is also what makes hiding
 * useful -- a hidden support genuinely stops occluding the model behind it.
 */
export function filterLayersByType(layers: ToolpathLayer[], hidden: ReadonlySet<number>): ToolpathLayer[] {
  if (hidden.size === 0) return layers;

  const out: ToolpathLayer[] = [];
  for (const layer of layers) {
    const metrics = layer.metrics ? unknownMetrics() : undefined;
    const kept = new PathBuffer(Boolean(metrics));
    for (let i = 0; i < layer.paths.length; i += RECORD_STRIDE) {
      const type = layer.paths[i + 3];
      if (hidden.has(type)) continue;
      const k = i / RECORD_STRIDE;
      if (metrics && layer.metrics) {
        for (const m of METRICS) metrics[m] = layer.metrics[m][k];
      }
      kept.push(
        layer.paths[i], layer.paths[i + 1], layer.paths[i + 2], type,
        layer.paths[i + 4], layer.paths[i + 5], layer.paths[i + 6],
        layer.widths[k] ?? 0,
        layer.paths[i + 7],
        layer.objectIds?.[k] ?? -1,
        layer.flags?.[k] ?? 0,
        metrics,
        layer.details?.[k] ?? 15,
      );
    }
    // A layer emptied by the filter is still a layer: dropping it would
    // renumber every layer above it and make the range slider lie.
    out.push(kept.toLayer(layer.z));
  }
  return out;
}
