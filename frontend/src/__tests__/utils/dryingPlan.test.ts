/** The drying popover's row helpers (upstream #3892). */
import { describe, it, expect } from 'vitest';
import { RECENTLY_DRIED_DAYS, formatDryingDetails, formatDryingMinutes, isDriedRecently } from '../../utils/dryingPlan';

const DAY = 24 * 60 * 60 * 1000;
const now = new Date('2026-12-14T12:00:00Z');

describe('isDriedRecently', () => {
  it('is a drying inside the last week', () => {
    expect(isDriedRecently(new Date(now.getTime() - 2 * DAY).toISOString(), now)).toBe(true);
    expect(isDriedRecently(new Date(now.getTime() - (RECENTLY_DRIED_DAYS + 1) * DAY).toISOString(), now)).toBe(false);
  });

  it('is never a spool with no drying', () => {
    expect(isDriedRecently(null, now)).toBe(false);
    expect(isDriedRecently(undefined, now)).toBe(false);
  });
});

describe('formatDryingDetails', () => {
  it('names what is known', () => {
    expect(formatDryingDetails(65, 12)).toBe('65°C · 12h');
    expect(formatDryingDetails(null, 4.25)).toBe('4.3h');
    expect(formatDryingDetails(55, null)).toBe('55°C');
    expect(formatDryingDetails(null, null)).toBe('');
  });
});

describe('formatDryingMinutes', () => {
  it("reads as the card's drying bar", () => {
    expect(formatDryingMinutes(666)).toBe('11h 6m');
    expect(formatDryingMinutes(45)).toBe('45m');
  });
});
