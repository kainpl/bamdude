import type { AssemblyJobResult } from '../api/client';

const REASONS = ['no_right', 'gone', 'failed'] as const;

/** Why projects assembled for an order did not join its product: each reason once, however many files were written. */
export function notJoined(result: AssemblyJobResult | undefined) {
  const said = new Set(result?.printers.flatMap((row) => row.files.map((file) => file.product)));
  return REASONS.filter((reason) => said.has(reason));
}
