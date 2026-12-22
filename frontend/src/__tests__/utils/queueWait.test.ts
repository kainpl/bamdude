import { afterEach, describe, expect, it } from 'vitest';
import i18n from '../../i18n';
import type { StaggerGroup, StaggerState } from '../../api/client';
import { queueWaitText, staggerWaitText } from '../../utils/queueWait';

const heats = (printer_id: number, printer_name: string, load = 1) => ({
  printer_id, printer_name, load, started_at: 1, temp_reached_at: null, state: 'heating' as const, seconds_to_free: 90, interval_seconds: 300, wildcard: false,
});
const waits = (printer_id: number, printer_name: string, order: number, load = 1) => ({ printer_id, printer_name, order, load });
const group = (label: string | null, over: Partial<StaggerGroup> = {}): StaggerGroup => ({
  tag_id: null, location_id: null, label, color: null, cap: 2, occupied: 0, free_slots: 0, next_free_in_seconds: null, slots: [], waiting: [], ...over,
});
const state = (...groups: StaggerGroup[]): StaggerState => ({
  enabled: true, concurrent: 2, interval_minutes: 5, wait_for_bed: true, split: { by_tags: true, by_location: false }, loads_uneven: true, groups,
});
const say = (s: StaggerState | undefined, printerId = 5) => staggerWaitText(s, printerId, i18n.t);

afterEach(async () => { await i18n.changeLanguage('en'); });

describe('why a job waits for its staggered start', () => {
  const full = state(group('Phase 1', { occupied: 2, slots: [heats(1, 'P1S-04'), heats(2, 'A1-2')], waiting: [waits(5, 'X1C-1', 3)] }));
  const held = state(group('Phase 1', { cap: 6, occupied: 3, slots: [heats(1, 'P1S-04', 3)], waiting: [waits(4, 'H2D-1', 1, 4), waits(5, 'X1C-1', 3)] }));

  it.each([
    ['en', 'Staggered start, Phase 1: heating – P1S-04, A1-2', 'Staggered start, Phase 1: heating – P1S-04; goes first – H2D-1'],
    ['uk', 'Поетапний запуск, Phase 1: гріються – P1S-04, A1-2', 'Поетапний запуск, Phase 1: гріються – P1S-04; першими йдуть – H2D-1'],
  ])('names who heats and who goes first (%s)', async (language, inFull, whenHeld) => {
    await i18n.changeLanguage(language);
    expect(say(full)).toBe(inFull);
    expect(say(held)).toBe(whenHeld);
  });

  it('names only the group for a reader who sees neither printer', () => {
    expect(say(state(group('Phase 1', { occupied: 2, waiting: [waits(5, 'X1C-1', 3)] })))).toBe('Staggered start, Phase 1: waiting for room');
  });

  it('speaks of the farm when nothing is split', () => {
    expect(say(state(group(null, { occupied: 2, slots: [heats(1, 'P1S-04')], waiting: [waits(5, 'X1C-1', 3)] })))).toBe('Staggered start: heating – P1S-04');
  });

  it('leaves out the groups that have room, and who came later', () => {
    const own = waits(5, 'X1C-1', 3);
    expect(say(state(
      group('Phase 1', { occupied: 0, waiting: [own] }),
      group('Phase 2', { occupied: 2, slots: [heats(1, 'P1S-04')], waiting: [own, waits(9, 'Later', 8)] }),
    ))).toBe('Staggered start, Phase 2: heating – P1S-04');
  });

  it('shortens a long list', () => {
    const slots = [1, 2, 3, 4, 6].map((id) => heats(id, `P${id}`));
    expect(say(state(group(null, { cap: 5, occupied: 5, slots, waiting: [waits(5, 'X', 1)] })))).toBe('Staggered start: heating – P1, P2, P3 +2');
  });

  it('has nothing to say without a state or without a place in the line', () => {
    expect(say(undefined)).toBeNull();
    expect(say(state(group('Phase 1', { waiting: [waits(9, 'Other', 1)] })))).toBeNull();
  });

  it('is the text of the wait code, with the general sentence until the state is there', () => {
    const item = { waiting_reason: 'SERVER ENGLISH', waiting_reason_code: 'stagger', printer_id: 5 };
    expect(queueWaitText(item, i18n.t, full)).toBe('Staggered start, Phase 1: heating – P1S-04, A1-2');
    expect(queueWaitText(item, i18n.t)).toBe('Waiting for a start slot');
  });
});
