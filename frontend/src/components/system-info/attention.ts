import type { SlicerHealth, StepPreviewState, SystemHealthResult, SystemInfo, ZigbeeStatus } from '../../api/client';
import { isPassing } from '../../utils/installedSlicer';
import type { InfoSection } from './sections';

/**
 * What one source of the page answered. `failed` is about the LAST read: React Query keeps the old data
 * after a failed refetch, and old data must not read as a healthy farm. `null` – the person has no right to
 * the source, so nothing is said about it, not even that it could not be checked.
 */
export type Read<T> = { data: T | undefined; failed: boolean } | null;

export interface AttentionInput {
  info: Read<SystemInfo>;
  health: Read<SystemHealthResult>;
  zigbee: Read<ZigbeeStatus>;
  settings: Read<{ use_slicer_api?: boolean }>;
  slicers: Read<Pick<SlicerHealth, 'healthy' | 'state'>>[] | null;
  database: Read<unknown>;
  printers: Read<unknown>;
  library: Read<unknown>;
  zigbeeDevices: Read<unknown>;
}

export type ServiceId = 'preview' | 'camera' | 'broker' | 'analysis' | 'assembly' | 'libraryFile' | 'partRender';

/** Everything on the shared broker; the camera worker is not. Keys are the worker group's own names. */
const ON_BROKER: Record<string, ServiceId> = {
  preview: 'preview',
  analysis: 'analysis',
  assembly: 'assembly',
  library_file: 'libraryFile',
  part_render: 'partRender',
};

/** The page's service of a worker group member's name, if it has one. */
export function serviceOfMember(member: string): ServiceId | undefined {
  return ON_BROKER[member];
}

/** The services that stop with the broker. */
export const BROKER_SERVICES = Object.values(ON_BROKER);

/** A service may take this long to start with BamDude; after that «starting» is a failure like any other. */
export const STARTUP_GRACE_SECONDS = 300;
const STARTING = ['starting', 'not_started'];
const FULL_PERCENT = 90;

export type AttentionSource = 'system' | 'health' | 'printState' | 'step' | 'slicers' | 'zigbee' | 'database' | 'printers' | 'library';

export type AttentionItem = { tab: InfoSection; count: number } & (
  | { id: Exclude<ServiceId, 'broker'>; state: string }
  /** `members` – what stands still with the broker: the group's own names. */
  | { id: 'broker'; state: string; members: string[] }
  | { id: 'step'; bundle: string }
  | { id: 'slicers' }
  | { id: 'zigbee'; reason: string | null }
  | { id: 'printState' }
  | { id: 'findings'; lastSeen: string }
  | { id: 'disk'; percent: number; free: string }
  | { id: 'memory'; percent: number }
);

export interface Attention {
  items: AttentionItem[];
  /** Sources whose last read failed: the page never calls them healthy. */
  unchecked: AttentionSource[];
  /** Something has not answered yet, so «all is well» cannot be said. */
  pending: boolean;
  counts: Record<InfoSection, number>;
}

/**
 * Each background service's state and whether it is a problem of its own. The rows of the services tab and
 * the overview both ask here, so a row opened as broken is always one the overview counts.
 */
export function serviceStates(info: SystemInfo): Record<ServiceId, { state: string; problem: boolean }> {
  const uptime = info.app.uptime_seconds;
  const inGrace = uptime != null && uptime < STARTUP_GRACE_SECONDS;
  const read = (health: { state: string; reason: string | null } | undefined) => {
    const state = health?.state ?? 'unavailable';
    const starting = state === 'starting' || STARTING.includes(health?.reason ?? '');
    return { state, problem: state !== 'ready' && !(starting && inGrace) };
  };

  const blocked = info.worker_broker?.blocked ?? [];
  const broker = read(info.worker_broker);
  const states = {
    preview: read(info.preview),
    camera: read(info.camera_worker),
    broker: { ...broker, problem: broker.problem || blocked.length > 0 },
    analysis: read(info.analysis_worker),
    assembly: read(info.assembly_worker),
    libraryFile: read(info.library_file_worker),
    partRender: read(info.part_render_worker),
  };
  // A machine Node.js is not built for, and Node.js being installed: neither asks anything of a person.
  if (states.partRender.state === 'degraded' || info.part_render_worker?.reason === 'runtime_provisioning') {
    states.partRender.problem = false;
  }
  // One cause is one problem: what stands on a broker that is down, or was blocked with it, is the broker's
  // to report – whatever reason the service itself gives.
  for (const [member, id] of Object.entries(ON_BROKER)) {
    if (broker.state !== 'ready' || blocked.includes(member)) states[id].problem = false;
  }
  return states;
}

/**
 * Whether the STEP component is broken. Docker and the Windows installer ship it, so there anything but
 * «installed» is; on a native install only when the administrator switched it on.
 */
export function stepIsProblem(step: StepPreviewState): boolean {
  if (step.bundle === 'installed' || step.bundle === 'unknown') return false;
  if (step.install_kind === 'native') return step.choice === 'enabled';
  return step.bundle !== 'unsupported';
}

export function attention(input: AttentionInput): Attention {
  const items: AttentionItem[] = [];
  const unchecked: AttentionSource[] = [];
  let pending = false;
  const answered = <T,>(source: AttentionSource, read: Read<T>): T | undefined => {
    if (read === null) return undefined;
    if (read.failed) unchecked.push(source);
    else if (read.data === undefined) pending = true;
    return read.data;
  };

  const info = answered('system', input.info);
  if (info) {
    const states = serviceStates(info);
    for (const id of ['preview', 'camera', 'analysis', 'assembly', 'libraryFile', 'partRender'] as const) {
      if (states[id].problem) items.push({ id, tab: 'services', count: 1, state: states[id].state });
    }
    if (states.broker.problem) {
      const down = states.broker.state !== 'ready';
      items.push({
        id: 'broker', tab: 'services', count: 1, state: states.broker.state,
        members: down ? Object.keys(ON_BROKER) : (info.worker_broker?.blocked ?? []),
      });
    }
    if (info.step_preview) {
      if (info.step_preview.bundle === 'unknown') unchecked.push('step');
      else if (stepIsProblem(info.step_preview)) {
        items.push({ id: 'step', tab: 'services', count: 1, bundle: info.step_preview.bundle });
      }
    }
    if (info.storage.disk_percent_used > FULL_PERCENT) {
      items.push({
        id: 'disk', tab: 'data', count: 1, percent: info.storage.disk_percent_used, free: info.storage.disk_free_formatted,
      });
    }
    if (info.memory.percent_used > FULL_PERCENT) {
      items.push({ id: 'memory', tab: 'overview', count: 1, percent: info.memory.percent_used });
    }
  }

  const health = answered('health', input.health);
  if (health) {
    if (health.print_state?.error) unchecked.push('printState');
    else if (health.print_state) {
      const count = Object.values(health.print_state.by_code).reduce((sum, n) => sum + n, 0);
      if (count > 0) items.push({ id: 'printState', tab: 'printers', count });
    }
    if (health.findings.length > 0) {
      const lastSeen = health.findings.map((finding) => finding.last_seen).sort().at(-1) ?? '';
      items.push({ id: 'findings', tab: 'support', count: health.findings.length, lastSeen });
    }
  }

  if (input.slicers !== null) {
    const settings = answered('slicers', input.settings);
    if (settings?.use_slicer_api) {
      const reads = input.slicers.filter((read) => read !== null);
      // One that answers is enough: slicing works, and many farms never installed the other.
      if (!reads.some((read) => !read.failed && read.data?.healthy)) {
        if (reads.some((read) => !read.failed && (!read.data || isPassing(read.data.state)))) pending = true;
        else if (reads.some((read) => read.failed)) unchecked.push('slicers');
        else items.push({ id: 'slicers', tab: 'services', count: 1 });
      }
    }
  }

  const zigbee = answered('zigbee', input.zigbee);
  if (zigbee?.state === 'error') items.push({ id: 'zigbee', tab: 'services', count: 1, reason: zigbee.reason });

  answered('database', input.database);
  answered('printers', input.printers);
  answered('library', input.library);
  answered('zigbee', input.zigbeeDevices);

  const counts: Record<InfoSection, number> = { overview: 0, services: 0, printers: 0, data: 0, support: 0 };
  for (const item of items) counts[item.tab] += item.count;
  return { items, unchecked: [...new Set(unchecked)], pending, counts };
}
