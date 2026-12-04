/**
 * «N jobs on the previous version» (spec library-file-new-version r3, §5): opens the wizard; the jobs without a copy
 * of their own are a separate, plain mark; nothing at all when nothing waits.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { OnPreviousVersionMark, VersionLagBadge } from '../../components/library/VersionLagBadge';

describe('VersionLagBadge', () => {
  it('lag_badge_opens_wizard', async () => {
    const onOpen = vi.fn();
    const user = userEvent.setup();
    render(<VersionLagBadge lag={{ pending_on_previous: 3, prints_current_file: 1 }} onOpen={onOpen} />);

    await user.click(screen.getByRole('button', { name: '3 jobs on the previous version' }));

    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.getByText('1 job prints the current file')).toBeInTheDocument();
  });

  it('shows nothing when nothing waits or the lag is unknown', () => {
    const { container, rerender } = render(<VersionLagBadge lag={{ pending_on_previous: 0, prints_current_file: 0 }} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<VersionLagBadge lag={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('OnPreviousVersionMark', () => {
  it('marks a queue job still on the previous version', () => {
    render(<OnPreviousVersionMark item={{ on_previous_version: true }} />);
    expect(screen.getByText('On the previous version')).toBeInTheDocument();
  });

  it('marks nothing for a job on the current bytes or an older server', () => {
    const { container, rerender } = render(<OnPreviousVersionMark item={{ on_previous_version: false }} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<OnPreviousVersionMark item={{}} />);
    expect(container).toBeEmptyDOMElement();
  });
});
