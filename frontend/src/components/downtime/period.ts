/**
 * What the downtime lists share for a period filter: the date field's style and a local day's
 * bounds as the server's UTC instants.
 */

export const DATE_FIELD =
  'h-8 px-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

/** The start of a local day as the server's UTC instant. */
export function dayStart(day: string): string {
  return new Date(`${day}T00:00`).toISOString();
}

/** The start of the local day after, as the server's UTC instant. */
export function dayAfter(day: string): string {
  const next = new Date(`${day}T00:00`);
  next.setDate(next.getDate() + 1);
  return next.toISOString();
}
