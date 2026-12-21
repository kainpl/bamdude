import type { Archive } from '../api/client';

export type ArchiveEnergyFields = Pick<
  Archive,
  'energy_kwh' | 'energy_cost' | 'energy_status' | 'energy_coverage' | 'energy_reason'
>;
