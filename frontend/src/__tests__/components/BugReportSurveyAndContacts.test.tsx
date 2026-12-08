/**
 * The bug-report form's environment survey, private contacts and the support-pack choice.
 *
 * The survey describes the install (saved with it, prefilled next time); contacts go only to the
 * relay's closed admin, never into the public issue; the pack is uploaded privately after the
 * report, and "My reports" shows how that went and offers a retry while the relay's key is valid.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';

import { render, getByHint } from '../utils';
import { server } from '../mocks/server';
import { BugReportBubble } from '../../components/BugReportBubble';

vi.mock('../../components/ConnectionDiagnostic', () => ({ DiagnosticChecklist: () => null }));
vi.mock('../../components/SystemHealthPanel', () => ({ SystemHealthPanel: () => null }));
vi.mock('../../components/Collapsible', () => ({ Collapsible: () => null }));

const SESSION_KEY = 'bamdude-bug-report-session';

const disc = () => getByHint(/report a bug|bug report recording/i);

type Survey = Record<string, string>;
const environment = (databaseMode: string, survey: Survey | null = null) =>
  http.get('*/bug-report/environment', () =>
    HttpResponse.json({
      database_mode: databaseMode,
      container: { in_container: true, runtime: 'docker' },
      os: { platform: 'Linux', release: '6.1', architecture: 'x86_64' },
      survey,
    }),
  );

beforeEach(() => {
  localStorage.removeItem(SESSION_KEY);
  server.use(
    http.get('*/printers/', () => HttpResponse.json([])),
    http.get('*/system/health', () => HttpResponse.json({ findings: [] })),
    environment('sqlite'),
  );
});
afterEach(() => localStorage.removeItem(SESSION_KEY));

async function openPanel(user: ReturnType<typeof userEvent.setup>) {
  render(<BugReportBubble />);
  await user.click(disc());
}

async function recordAndSend(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: 'Start Debug Logging' }));
  await waitFor(() => expect(screen.getByText('Reproduce the issue now')).toBeInTheDocument());
  await user.click(screen.getByRole('button', { name: 'Stop Logging' }));
  await waitFor(() => expect(screen.getByText('Nothing has been sent yet')).toBeInTheDocument());
  await user.click(screen.getByRole('button', { name: 'Send report' }));
}

function captureSubmit() {
  const sent: Array<Record<string, unknown>> = [];
  server.use(
    http.post('*/bug-report/start-logging', () => HttpResponse.json({ started: true, was_debug: false })),
    http.post('*/bug-report/stop-logging', () => HttpResponse.json({ logs: 'line' })),
    http.post('*/bug-report/submit', async ({ request }) => {
      sent.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ success: true, message: 'ok', issue_number: 5, report_id: 1, pack_status: 'pending' });
    }),
  );
  return sent;
}

describe('the environment survey', () => {
  it('prefills the survey from the saved answers', async () => {
    const user = userEvent.setup();
    server.use(environment('sqlite', { install_method: 'compose', host: 'nas', front: 'reverse_proxy' }));

    await openPanel(user);

    await waitFor(() => expect(screen.getByLabelText('How BamDude was installed')).toHaveValue('compose'));
    expect(screen.getByLabelText('Where it runs')).toHaveValue('nas');
    expect(screen.getByLabelText('In front of BamDude')).toHaveValue('reverse_proxy');
    // What the install detects is shown as a fact, not asked.
    expect(screen.getByText(/SQLite/)).toBeInTheDocument();
  });

  it('shows database location only for an external PostgreSQL', async () => {
    const user = userEvent.setup();
    const { unmount } = render(<BugReportBubble />);
    await user.click(disc());
    await waitFor(() => expect(screen.getByText(/SQLite/)).toBeInTheDocument());
    expect(screen.queryByLabelText('Where the database runs')).not.toBeInTheDocument();
    unmount();

    server.use(environment('external_postgres'));
    await openPanel(user);
    await waitFor(() => expect(screen.getByLabelText('Where the database runs')).toBeInTheDocument());
  });

  it('asks for the operator’s own words when "Other" is picked', async () => {
    const user = userEvent.setup();
    await openPanel(user);
    await waitFor(() => expect(screen.getByLabelText('Where it runs')).toBeInTheDocument());

    expect(screen.queryByLabelText('Your own answer: Where it runs')).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Where it runs'), 'other');
    expect(screen.getByLabelText('Your own answer: Where it runs')).toBeInTheDocument();
  });
});

describe('contacts', () => {
  it('adds at most three contacts', async () => {
    const user = userEvent.setup();
    await openPanel(user);

    expect(screen.getAllByLabelText('Contact')).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: 'Add a contact' }));
    await user.click(screen.getByRole('button', { name: 'Add a contact' }));
    expect(screen.getAllByLabelText('Contact')).toHaveLength(3);
    expect(screen.queryByRole('button', { name: 'Add a contact' })).not.toBeInTheDocument();

    await user.click(screen.getAllByRole('button', { name: 'Remove contact' })[0]);
    expect(screen.getAllByLabelText('Contact')).toHaveLength(2);
  });

  it('checks the format only for an e-mail contact', async () => {
    const user = userEvent.setup();
    await openPanel(user);
    await user.type(screen.getByPlaceholderText(/what went wrong/i), 'Broken');

    await user.selectOptions(screen.getByLabelText('Channel'), 'email');
    await user.type(screen.getByLabelText('Contact'), 'not-an-address');
    expect(screen.getByText('This does not look like an e-mail address')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start Debug Logging' })).toBeDisabled();

    await user.selectOptions(screen.getByLabelText('Channel'), 'telegram');
    expect(screen.queryByText('This does not look like an e-mail address')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start Debug Logging' })).toBeEnabled();
  });

  it('privacy sentence is shown next to contacts', async () => {
    const user = userEvent.setup();
    await openPanel(user);

    const block = screen.getByRole('group', { name: 'How to reach you' });
    expect(
      within(block).getByText(
        'Only the BamDude maintainer sees your contacts, in a closed admin page. They never reach the public GitHub issue and are erased 30 days after the issue is closed.',
      ),
    ).toBeInTheDocument();
    // The old single e-mail field is gone.
    expect(screen.queryByPlaceholderText(/your@email/i)).not.toBeInTheDocument();
  });
});

describe('sending', () => {
  it('sends contacts, survey and include_pack', async () => {
    const user = userEvent.setup();
    const sent = captureSubmit();
    server.use(environment('sqlite', { install_method: 'compose' }));

    await openPanel(user);
    await waitFor(() => expect(screen.getByLabelText('How BamDude was installed')).toHaveValue('compose'));
    await user.type(screen.getByPlaceholderText(/what went wrong/i), 'Queue stalls');
    await user.selectOptions(screen.getByLabelText('Channel'), 'telegram');
    await user.type(screen.getByLabelText('Contact'), '@farmer');
    await user.selectOptions(screen.getByLabelText('Where it runs'), 'other');
    await user.type(screen.getByLabelText('Your own answer: Where it runs'), 'VM on a NUC');
    expect(
      screen.getByRole('checkbox', {
        name: 'Send the support pack (24 hours of log, sanitized) privately to the maintainers',
      }),
    ).toBeChecked();

    await recordAndSend(user);
    await waitFor(() => expect(sent).toHaveLength(1));

    expect(sent[0].contacts).toEqual([{ channel: 'telegram', value: '@farmer' }]);
    expect(sent[0].environment_survey).toEqual({ install_method: 'compose', host: 'other', host_other: 'VM on a NUC' });
    expect(sent[0].include_pack).toBe(true);
    expect(sent[0]).not.toHaveProperty('email');
  });

  it('sends no pack when the box is cleared, and no empty contact row', async () => {
    const user = userEvent.setup();
    const sent = captureSubmit();

    await openPanel(user);
    await user.type(screen.getByPlaceholderText(/what went wrong/i), 'Queue stalls');
    await user.click(
      screen.getByRole('checkbox', {
        name: 'Send the support pack (24 hours of log, sanitized) privately to the maintainers',
      }),
    );

    await recordAndSend(user);
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].include_pack).toBe(false);
    expect(sent[0].contacts).toEqual([]);
  });

  it('clearing every answer clears the saved survey', async () => {
    const user = userEvent.setup();
    const sent = captureSubmit();
    server.use(environment('sqlite', { install_method: 'compose' }));

    await openPanel(user);
    await waitFor(() => expect(screen.getByLabelText('How BamDude was installed')).toHaveValue('compose'));
    await user.type(screen.getByPlaceholderText(/what went wrong/i), 'Queue stalls');
    await user.selectOptions(screen.getByLabelText('How BamDude was installed'), '');

    await recordAndSend(user);
    await waitFor(() => expect(sent).toHaveLength(1));
    // An empty survey, not a missing one: the server replaces what it kept.
    expect(sent[0].environment_survey).toEqual({});
  });

  it('restores an old draft email as an email contact', async () => {
    const user = userEvent.setup();
    const sent = captureSubmit();
    const startedAt = Date.now() - 20_000;
    localStorage.setItem(
      SESSION_KEY,
      JSON.stringify({ description: 'Old draft', email: 'me@example.com', wasDebug: false, startedAt }),
    );
    server.use(
      http.get('*/support/debug-logging', () =>
        HttpResponse.json({ enabled: true, enabled_at: new Date(startedAt).toISOString(), duration_seconds: 20 }),
      ),
    );

    render(<BugReportBubble />);
    await waitFor(() => expect(disc().className).toContain('bg-amber-500'));
    await user.click(disc());
    await user.click(screen.getByRole('button', { name: 'Stop Logging' }));
    await waitFor(() => expect(screen.getByText('Nothing has been sent yet')).toBeInTheDocument());
    await user.click(screen.getByRole('button', { name: 'Send report' }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].contacts).toEqual([{ channel: 'email', value: 'me@example.com' }]);
  });
});

describe('my reports', () => {
  it('shows pack state and retries a failed pack', async () => {
    const user = userEvent.setup();
    let retried = 0;
    const report = (id: number, extra: Record<string, unknown>) => ({
      id,
      description: `Report ${id}`,
      status: 'open',
      github_issue_number: id,
      github_issue_url: `https://github.com/x/y/issues/${id}`,
      created_at: '2026-12-05T10:00:00Z',
      pack_status: 'none',
      pack_error: null,
      pack_bytes: null,
      pack_retry_available: false,
      ...extra,
    });
    server.use(
      http.get('*/bug-report/reports', () =>
        HttpResponse.json({
          synced: true,
          reports: [
            report(1, retried
              ? { pack_status: 'uploading' }
              : { pack_status: 'failed', pack_error: 'network', pack_retry_available: true }),
            report(2, { pack_status: 'uploaded', pack_bytes: 2048 }),
            report(3, { pack_status: 'unsupported' }),
          ],
        }),
      ),
      http.post('*/bug-report/reports/1/pack/retry', () => {
        retried += 1;
        return HttpResponse.json({ pack_status: 'pending' });
      }),
    );

    await openPanel(user);
    await user.click(screen.getByText('My reports'));

    await waitFor(() => expect(screen.getByText(/Support pack: not sent – the connection broke/)).toBeInTheDocument());
    expect(screen.getByText(/Support pack: received \(2(\.0)? KB\)/)).toBeInTheDocument();
    expect(screen.getByText(/Support pack: the relay does not take packs/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Send the pack again' }));
    expect(retried).toBe(1);
    await waitFor(() => expect(screen.getByText(/Support pack: uploading/)).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'Send the pack again' })).not.toBeInTheDocument();
  });
});
