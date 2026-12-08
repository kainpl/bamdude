/**
 * The file row's and card's mark for jobs still on the previous version (spec library-file-new-version r3, §5):
 * it opens the wizard; nothing while no job waits or the lag is unknown.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { LibraryFileMarks } from '../../components/LibraryFileMarks';

describe('LibraryFileMarks – version lag', () => {
  it('opens the wizard', async () => {
    const onVersionLag = vi.fn();
    const user = userEvent.setup();
    render(
      <LibraryFileMarks
        file={{ version_lag: { pending_on_previous: 4, prints_current_file: 0 } }}
        variant="inline"
        onVersionLag={onVersionLag}
      />,
    );

    await user.click(screen.getByRole('button', { name: '4 jobs on the previous version' }));

    expect(onVersionLag).toHaveBeenCalledTimes(1);
  });

  it('shows nothing while no job waits on the previous version', () => {
    const { container } = render(
      <LibraryFileMarks file={{ version_lag: { pending_on_previous: 0, prints_current_file: 3 } }} variant="overlay" />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
