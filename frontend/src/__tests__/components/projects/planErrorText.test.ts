import { describe, expect, it } from 'vitest';
import type { TFunction } from 'i18next';
import { ApiError } from '../../../api/client';
import { planErrorText } from '../../../components/projects/planErrorText';

const t = ((key: string) => key) as unknown as TFunction;

describe('planErrorText – a filament limit (N52)', () => {
  it('shows the server sentence of a refused submission, which names the filament', () => {
    const refused = new ApiError("The job's author is not allowed to print with this filament. Filament: PETG.", 403, 'filament_not_allowed');
    expect(planErrorText(refused, t)).toBe("The job's author is not allowed to print with this filament. Filament: PETG.");
  });

  it('falls back to the generic text when the refusal carries no sentence', () => {
    expect(planErrorText(new ApiError('', 403, 'source_not_allowed'), t)).toBe('workingPlan.errors.publication_failed');
  });

  it('keeps the generic text for a submission state that names only the code', () => {
    expect(planErrorText('filament_not_allowed', t)).toBe('workingPlan.errors.publication_failed');
  });
});
