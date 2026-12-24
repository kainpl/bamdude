/**
 * Props for a field that is not a BamDude account's own: an API token, a service's password, and the
 * address or user name beside one (upstream #3991).
 *
 * A password manager takes such a pair for a login and fills in the BamDude user name and password when
 * the page opens; the next save stores them. `autocomplete="off"` alone does not stop it, so 1Password's,
 * Bitwarden's, LastPass's and Dashlane's own markers are set too.
 */
export const NO_AUTOFILL = {
  autoComplete: 'off',
  'data-1p-ignore': 'true',
  'data-bwignore': 'true',
  'data-lpignore': 'true',
  'data-form-type': 'other',
} as const;

/** `NO_AUTOFILL` for a password box: Chrome fills a saved login into one that says `off`, but not into a
 *  `new-password` one. */
export const NO_AUTOFILL_SECRET = { ...NO_AUTOFILL, autoComplete: 'new-password' } as const;
