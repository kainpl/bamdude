// @vitest-environment node
/**
 * A deleted printer's slot assignments are read again (upstream 847baa347, adapted).
 *
 * Deleting a printer drops its slot assignments in both inventory modes; a page
 * that kept the old answer showed its spools as still loaded. Every door that
 * deletes a printer calls `invalidateDeletedPrinterAssignments`.
 */
import { describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { invalidateDeletedPrinterAssignments } from '../../utils/printerFleetInvalidation';

const sources = import.meta.glob(['../../**/*.{ts,tsx}', '!../../__tests__/**'], {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>;

describe('a deleted printer', () => {
  it('reads both kinds of slot assignment again', () => {
    const qc = new QueryClient();
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
    invalidateDeletedPrinterAssignments(qc);
    const keys = invalidate.mock.calls.map(([filters]) => (filters as { queryKey: unknown[] }).queryKey);
    expect(keys).toEqual([['spool-assignments'], ['spoolman-slot-assignments']]);
  });

  it('is followed by that read at every door that deletes it', () => {
    const doors = Object.entries(sources).filter(([path, source]) => !path.endsWith('api/client.ts') && source.includes('api.deletePrinter('));
    expect(doors.length).toBeGreaterThan(0);
    const missing = doors
      .filter(([, source]) => !source.includes('invalidateDeletedPrinterAssignments('))
      .map(([path]) => path.replace('../../', ''));
    expect(missing).toEqual([]);
  });
});
