import type { BugReportEnvironment, Contact, EnvironmentSurvey } from '../../api/client';

export const MAX_CONTACTS = 3;
// The same shape the backend checks (schemas/bug_report.Contact): only the e-mail channel has a format.
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

export type SurveyChoiceField = 'install_method' | 'host' | 'front' | 'database_location';

export const emptyContact = (): Contact => ({ channel: 'email', value: '' });

/** A row that would be refused: an e-mail contact that does not look like an address. */
export function contactInvalid(contact: Contact): boolean {
  const value = contact.value.trim();
  return contact.channel === 'email' && value !== '' && !EMAIL.test(value);
}

/** The rows the report carries: filled ones, trimmed. */
export function contactsToSend(contacts: Contact[]): Contact[] {
  return contacts
    .map((c) => ({ channel: c.channel, value: c.value.trim() }))
    .filter((c) => c.value !== '');
}

/**
 * The survey the report carries: what the install cannot see from inside. Only answers that mean
 * something go out — an "other" text without "other" picked, or a database location on a database
 * that is not an external PostgreSQL, is dropped.
 */
export function surveyToSend(
  survey: EnvironmentSurvey,
  detected: BugReportEnvironment | undefined,
): EnvironmentSurvey {
  const out: Record<string, string> = {};
  const fields: SurveyChoiceField[] = ['install_method', 'host', 'front'];
  if (detected?.database_mode === 'external_postgres') fields.push('database_location');
  for (const field of fields) {
    const choice = survey[field];
    if (!choice) continue;
    out[field] = choice;
    const other = survey[`${field}_other` as keyof EnvironmentSurvey]?.trim();
    if (choice === 'other' && other) out[`${field}_other`] = other;
  }
  const notes = survey.notes?.trim();
  if (notes) out.notes = notes;
  // Always an object, empty when nothing is answered: the server replaces what it kept,
  // so clearing every answer clears the saved survey too.
  return out as EnvironmentSurvey;
}
