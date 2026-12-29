import { describe, expect, it } from 'vitest';
import type { SystemHealthResult, SystemInfo, ZigbeeStatus } from '../../api/client';
import { attention, serviceStates, type AttentionInput, type Read } from '../../components/system-info/attention';
import { sectionFromAddress } from '../../components/system-info/sections';

/**
 * What the Information page calls a problem (vault `60-specs/info-page-tabs-spec` §3). Two failures are
 * guarded with equal weight: a line that burns on a healthy farm, and a real failure under the green line.
 */

const ready = { state: 'ready', reason: null };

function info(over: Record<string, unknown> = {}): SystemInfo {
  return {
    app: { version: '0.7.5', uptime_seconds: 86_400 },
    preview: { ...ready, error_type: null, runtime_dir: '/c', recovery_required: false },
    step_preview: { choice: 'none', bundle: 'installed', install_kind: 'docker' },
    worker_broker: { ...ready, blocked: [] },
    analysis_worker: ready,
    assembly_worker: ready,
    library_file_worker: ready,
    part_render_worker: { ...ready, runtime: null, bundle: null, queue: null, last: null },
    camera_worker: { ...ready, restart_count: 0, next_retry_at: null },
    storage: { disk_percent_used: 40 },
    memory: { percent_used: 40 },
    ...over,
  } as unknown as SystemInfo;
}

const health = (over: Partial<SystemHealthResult> = {}): SystemHealthResult => ({
  findings: [],
  scanned_entries: 10,
  log_available: true,
  summary: { total: 0, layer8: 0, environment: 0, bug: 0 },
  print_state: null,
  ...over,
});
const printState = (over = {}) => ({
  by_code: {}, printers: [], checked_at: null, error: null,
  coverage: { cycle_complete: true, truncated: false, checked: 1 }, ...over,
});

const read = <T,>(data: T): Read<T> => ({ data, failed: false });
const waiting = { data: undefined, failed: false };
const lost = { data: undefined, failed: true };

function input(over: Partial<AttentionInput> = {}): AttentionInput {
  return {
    info: read(info()),
    health: read(health()),
    zigbee: read({ state: 'up' } as ZigbeeStatus),
    settings: read({ use_slicer_api: true }),
    slicers: [read({ healthy: true }), read({ healthy: true })],
    database: read({}),
    printers: read([]),
    library: read({}),
    zigbeeDevices: read({}),
    ...over,
  };
}
const withInfo = (over: Record<string, unknown>) => attention(input({ info: read(info(over)) }));
const ids = (result: ReturnType<typeof attention>) => result.items.map((item) => item.id);

describe('attention', () => {
  it('a healthy farm has nothing to say, and says it knows', () => {
    expect(attention(input())).toEqual({
      items: [], unchecked: [], pending: false,
      counts: { overview: 0, services: 0, printers: 0, data: 0, support: 0 },
    });
  });

  it('the library figures and the Zigbee devices are read too, or the green line is not said', () => {
    expect(attention(input({ library: lost })).unchecked).toEqual(['library']);
    expect(attention(input({ zigbeeDevices: lost })).unchecked).toEqual(['zigbee']);
    expect(attention(input({ library: waiting })).pending).toBe(true);
    expect(attention(input({ library: null, zigbeeDevices: null }))).toMatchObject({ unchecked: [], pending: false });
  });

  it('a service that is not available is a problem of the services tab', () => {
    const result = withInfo({ camera_worker: { state: 'recovering', reason: 'X', restart_count: 1, next_retry_at: null } });
    expect(ids(result)).toEqual(['camera']);
    expect(result.counts.services).toBe(1);
  });

  describe('starting', () => {
    // Four of the workers have no «starting» state: while they start they answer `unavailable` with a reason.
    const starting = {
      preview: { state: 'starting', reason: 'starting', recovery_required: false },
      worker_broker: { state: 'unavailable', reason: 'not_started' },
      analysis_worker: { state: 'unavailable', reason: 'starting' },
      library_file_worker: { state: 'unavailable', reason: 'not_started' },
      part_render_worker: { state: 'unavailable', reason: 'starting' },
      camera_worker: { state: 'starting', reason: null, restart_count: 0, next_retry_at: null },
    };

    it('is no problem in the first five minutes', () => {
      expect(ids(withInfo({ ...starting, app: { uptime_seconds: 299 } }))).toEqual([]);
    });

    it('is one once it has lasted: the broker speaks for the services on it, the camera for itself', () => {
      expect(ids(withInfo({ ...starting, app: { uptime_seconds: 301 } }))).toEqual(['camera', 'broker']);
    });

    it('excuses only starting: a failure in the first minute is a failure', () => {
      expect(ids(withInfo({ app: { uptime_seconds: 60 }, analysis_worker: { state: 'unavailable', reason: 'startup_failed' } })))
        .toEqual(['analysis']);
    });
  });

  it('a lost broker is one problem, whatever reason each service on it gives', () => {
    const result = withInfo({
      worker_broker: { state: 'unavailable', reason: 'recovery_required', blocked: [] },
      preview: { state: 'unavailable', reason: 'startup_failed', recovery_required: false },
      analysis_worker: { state: 'unavailable', reason: 'broker_unavailable' },
      assembly_worker: { state: 'unavailable', reason: 'broker_restarting' },
      library_file_worker: { state: 'unavailable', reason: 'broker_unavailable' },
      part_render_worker: { state: 'unavailable', reason: 'startup_failed' },
    });
    expect(ids(result)).toEqual(['broker']);
    expect(result.counts.services).toBe(1);
  });

  it('a camera failure is counted beside a lost broker: the camera is not on it', () => {
    expect(ids(withInfo({
      worker_broker: { state: 'unavailable', reason: 'restarting' },
      camera_worker: { state: 'unavailable', reason: 'X', restart_count: 3, next_retry_at: null },
    }))).toEqual(['camera', 'broker']);
  });

  it('a service blocked until restart is a problem even while the broker and that service read ready', () => {
    // `library_preview_jobs` has no health of its own: only the broker's list names it.
    expect(ids(withInfo({ worker_broker: { ...ready, blocked: ['library_preview_jobs'] } }))).toEqual(['broker']);
  });

  it('a blocked service is named by the broker once, not a second time by itself', () => {
    expect(ids(withInfo({
      worker_broker: { ...ready, blocked: ['assembly'] },
      assembly_worker: { state: 'unavailable', reason: 'broker_restart_blocked' },
    }))).toEqual(['broker']);
  });

  it.each([
    [{ state: 'degraded', reason: 'no_runtime' }, []],
    [{ state: 'unavailable', reason: 'runtime_provisioning' }, []],
    [{ state: 'unavailable', reason: 'runtime_failed' }, ['partRender']],
  ])('part thumbnails %j', (worker, expected) => {
    expect(ids(withInfo({ part_render_worker: worker }))).toEqual(expected);
  });

  it.each([
    ['docker', 'none', 'installed', []],
    ['docker', 'none', 'missing', ['step']],
    ['docker', 'none', 'unsupported', []],
    ['windows_installer', 'none', 'receipt_mismatch', ['step']],
    ['native', 'none', 'missing', []],
    ['native', 'disabled', 'missing', []],
    ['native', 'enabled', 'missing', ['step']],
    ['native', 'enabled', 'unsupported', ['step']],
    ['native', 'enabled', 'installed', []],
  ])('STEP on %s, chosen %s, bundle %s', (install_kind, choice, bundle, expected) => {
    expect(ids(withInfo({ step_preview: { install_kind, choice, bundle } }))).toEqual(expected);
  });

  it('a STEP state nobody knows is «could not check», not healthy', () => {
    const result = withInfo({ step_preview: { install_kind: 'docker', choice: 'none', bundle: 'unknown' } });
    expect(result.items).toEqual([]);
    expect(result.unchecked).toEqual(['step']);
  });

  describe('slicers', () => {
    const slicers = (a: Read<{ healthy: boolean }>, b: Read<{ healthy: boolean }>) => attention(input({ slicers: [a, b] }));

    it('one that answers is enough: many farms have only one', () => {
      expect(ids(slicers(read({ healthy: true }), read({ healthy: false })))).toEqual([]);
    });
    it('none that answers is a problem', () => {
      expect(ids(slicers(read({ healthy: false }), read({ healthy: false })))).toEqual(['slicers']);
    });
    it('one that is starting is not a problem yet', () => {
      const starting: Read<{ healthy: boolean; state?: 'starting' }> = read({ healthy: false, state: 'starting' });
      expect(slicers(starting, read({ healthy: false }))).toMatchObject({ items: [], pending: true });
    });
    it('is silent while slicing on the server is off', () => {
      expect(ids(attention(input({ settings: read({ use_slicer_api: false }), slicers: [read({ healthy: false }), read({ healthy: false })] })))).toEqual([]);
    });
    it('could not be asked: named, not guessed', () => {
      expect(slicers(lost, read({ healthy: false })).unchecked).toEqual(['slicers']);
      expect(slicers(lost, read({ healthy: true })).unchecked).toEqual([]);
    });
  });

  it.each([['error', ['zigbee']], ['starting', []], ['disabled', []], ['up', []]])('Zigbee %s', (state, expected) => {
    expect(ids(attention(input({ zigbee: read({ state } as ZigbeeStatus) })))).toEqual(expected);
  });

  it.each([[90, []], [90.1, ['disk']]])('a disk at %d%%', (percent, expected) => {
    expect(ids(withInfo({ storage: { disk_percent_used: percent } }))).toEqual(expected);
  });
  it.each([[89, []], [95, ['memory']]])('memory at %d%%', (percent, expected) => {
    expect(ids(withInfo({ memory: { percent_used: percent } }))).toEqual(expected);
  });

  it('counts print-state problems on the printers tab and findings on the support tab', () => {
    const finding = (last_seen: string) => ({ signature_id: last_seen, last_seen }) as SystemHealthResult['findings'][number];
    const result = attention(input({ health: read(health({
      print_state: printState({ by_code: { a: 2, b: 1 } }),
      findings: [finding('2026-12-22 10:00:00,000'), finding('2026-12-23 09:00:00,000')],
    })) }));
    expect(result.counts).toMatchObject({ printers: 3, support: 2 });
    expect(result.items.find((item) => item.id === 'findings')).toMatchObject({ lastSeen: '2026-12-23 09:00:00,000' });
  });

  it('a print-state check that failed is named; one that has not finished its round is not a problem', () => {
    expect(attention(input({ health: read(health({ print_state: printState({ error: 'unavailable' }) })) })).unchecked).toEqual(['printState']);
    expect(attention(input({ health: read(health({ print_state: printState({ coverage: { cycle_complete: false, truncated: false, checked: 0 } }) })) })))
      .toMatchObject({ items: [], unchecked: [], pending: false });
  });

  it('file logging switched off is a choice, not a problem and not a failed check', () => {
    expect(attention(input({ health: read(health({ log_available: false })) }))).toMatchObject({ items: [], unchecked: [] });
  });

  it('a failed refetch over old data is never green, and the old problems stay', () => {
    const result = attention(input({ info: { data: info({ storage: { disk_percent_used: 95 } }), failed: true } }));
    expect(ids(result)).toEqual(['disk']);
    expect(result.unchecked).toEqual(['system']);
  });

  it('names every source that could not be read', () => {
    expect(attention({ info: lost, health: lost, zigbee: lost, settings: lost, slicers: [lost, lost], database: lost, printers: lost,
      library: lost, zigbeeDevices: lost }).unchecked)
      .toEqual(['system', 'health', 'slicers', 'zigbee', 'database', 'printers', 'library']);
  });

  it('says nothing of a source the person has no right to', () => {
    expect(attention(input({ zigbee: null, slicers: null, printers: null })))
      .toMatchObject({ items: [], unchecked: [], pending: false });
  });

  it.each(['info', 'health', 'zigbee', 'settings', 'database', 'printers', 'library', 'zigbeeDevices'] as const)('waits for %s before it calls anything healthy', (source) => {
    expect(attention(input({ [source]: waiting })).pending).toBe(true);
  });

  it('gives a row and the block one answer', () => {
    const states = serviceStates(info({ analysis_worker: { state: 'unavailable', reason: 'worker_restarting' } }));
    expect(states.analysis).toEqual({ state: 'unavailable', problem: true });
    expect(states.assembly).toEqual({ state: 'ready', problem: false });
  });
});

describe('sectionFromAddress', () => {
  it.each([
    ['', '', 'overview'],
    ['?tab=services', '', 'services'],
    ['?tab=nonsense', '', 'overview'],
    ['?printer_id=3', '#print-state', 'printers'],
    ['?printer_id=3&kind=header&target_id=7', '#print-state-3-header-7', 'printers'],
    ['', '#queue-leftovers', 'printers'],
    ['?tab=support', '#print-state', 'printers'],
    ['?tab=data', '#something-else', 'data'],
  ])('%s%s opens %s', (search, hash, section) => {
    expect(sectionFromAddress(search, hash)).toBe(section);
  });
});
