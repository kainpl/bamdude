import { describe, expect, it } from 'vitest';
import type { PreheatNote, QueuePreheat } from '../../api/client';
import {
  formatCountdown,
  preheatNoteText,
  preheatProgress,
  preheatStageLabel,
  preheatTimedOutText,
} from '../../utils/queuePreheat';

// A queue job heating its printer before it starts (upstream #3839, G02 N10).
const t = (key: string, options?: Record<string, unknown>) => (options ? `${key} ${JSON.stringify(options)}` : key);

function stage(overrides: Partial<QueuePreheat> = {}): QueuePreheat {
  return {
    queue_item_id: 3,
    created_by_id: null,
    stage: 'preheat',
    bed_target: 60,
    chamber_target: 45,
    chamber_measured: true,
    started_at: '2026-12-14T09:00:00Z',
    wait_ends_at: '2026-12-14T09:15:00Z',
    soak_seconds: 300,
    soak_ends_at: null,
    timed_out: false,
    bed_reached: null,
    chamber_reached: null,
    ...overrides,
  };
}

describe('the preheat stage', () => {
  it('counts down in minutes, and in hours past one', () => {
    expect(formatCountdown(0)).toBe('0:00');
    expect(formatCountdown(125)).toBe('2:05');
    expect(formatCountdown(3725)).toBe('1:02:05');
  });

  it('names the heating and the soak', () => {
    expect(preheatStageLabel(stage(), t)).toBe('printers.status.preheating');
    expect(preheatStageLabel(stage({ stage: 'soak' }), t)).toBe('printers.status.heatSoak');
  });

  it('measures the heating by the chamber where it has a sensor, else by the bed', () => {
    expect(preheatProgress(stage(), { bed: 60, chamber: 9 }, null)).toBe(20);
    expect(preheatProgress(stage({ chamber_measured: false }), { bed: 30, chamber: 45 }, null)).toBe(50);
    expect(preheatProgress(stage({ chamber_target: 0 }), { bed: 90, chamber: 45 }, null)).toBe(100);
    expect(preheatProgress(stage(), null, null)).toBe(0);
  });

  it('measures the soak by its time', () => {
    expect(preheatProgress(stage({ stage: 'soak' }), null, 75)).toBe(75);
    expect(preheatProgress(stage({ stage: 'soak', soak_seconds: 0 }), null, null)).toBe(100);
  });

  it('says what fell short once the wait ran out: the chamber, else the bed', () => {
    expect(preheatTimedOutText(stage(), t)).toBeNull();
    expect(preheatTimedOutText(stage({ timed_out: true, chamber_reached: 40.6, bed_reached: 60 }), t)).toBe(
      'printers.queuePreheat.timedOut {"reached":41,"target":45}',
    );
    expect(preheatTimedOutText(stage({ timed_out: true, chamber_reached: 44, bed_reached: 52 }), t)).toBe(
      'printers.queuePreheat.timedOutBed {"reached":52,"target":60}',
    );
    expect(preheatTimedOutText(stage({ timed_out: true, chamber_reached: null, bed_reached: 52 }), t)).toBe(
      'printers.queuePreheat.timedOutBed {"reached":52,"target":60}',
    );
  });
});

describe('the note a print keeps', () => {
  const note = (overrides: Partial<PreheatNote> = {}): PreheatNote => ({
    kind: 'max_wait', waited_seconds: 900, bed: 60, bed_target: 60, chamber: 41, chamber_target: 45, ...overrides,
  });

  it('is none without a note or for a kind it does not know', () => {
    expect(preheatNoteText(null, t)).toBeNull();
    expect(preheatNoteText(undefined, t)).toBeNull();
    expect(preheatNoteText({ ...note(), kind: 'other' } as unknown as PreheatNote, t)).toBeNull();
  });

  it('names the chamber that fell short, else the bed', () => {
    expect(preheatNoteText(note(), t)).toBe('printers.queuePreheat.noteMaxWait {"minutes":15,"reached":41,"target":45}');
    expect(preheatNoteText(note({ chamber: null, bed: 48 }), t)).toBe(
      'printers.queuePreheat.noteMaxWaitBed {"minutes":15,"reached":48,"target":60}',
    );
  });
});
