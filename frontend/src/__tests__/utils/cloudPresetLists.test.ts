// What the server could not move after a Bambu Cloud edit (upstream #3930) is said per place,
// and a lost preset's next step is the door's own: the editor's Create moves its references,
// a push saves a new copy next time.
import { describe, expect, it } from 'vitest';
import { referencesLeftBehindWarnings } from '../../utils/cloudPresetLists';

const t = (key: string) => key.replace('profiles.presets.toast.', '');

describe('referencesLeftBehindWarnings', () => {
  it('says nothing when everything moved', () => {
    expect(referencesLeftBehindWarnings(t, [], 'editor')).toEqual([]);
    expect(referencesLeftBehindWarnings(t, undefined, 'push')).toEqual([]);
  });

  it('a move that failed is the same for both doors', () => {
    for (const door of ['editor', 'push'] as const) {
      expect(referencesLeftBehindWarnings(t, ['database', 'spoolman'], door)).toEqual(['leftInDatabase', 'leftInSpoolman']);
    }
  });

  it('a lost preset is moved by the editor\'s Create', () => {
    expect(referencesLeftBehindWarnings(t, ['database_lost', 'spoolman_lost'], 'editor')).toEqual([
      'lostInDatabase',
      'lostInSpoolman',
    ]);
  });

  it('a lost copy waits for the next push', () => {
    expect(referencesLeftBehindWarnings(t, ['database_lost', 'spoolman_lost'], 'push')).toEqual([
      'lostCopyInDatabase',
      'lostCopyInSpoolman',
    ]);
  });

  it('a create that could not prove its loss says nothing moved', () => {
    expect(referencesLeftBehindWarnings(t, ['not_moved'], 'editor')).toEqual(['notMoved']);
  });
});
