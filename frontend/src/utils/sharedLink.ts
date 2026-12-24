/**
 * The query parameters a shared link arrives in (upstream #3517): `url` from a deep link, `text` and `title`
 * from a phone's share sheet, which often puts the link inside a sentence.
 */
export const SHARED_LINK_PARAMS = ['url', 'text', 'title'] as const;

const LINK = /https?:\/\/[^\s<>"']+/i;

/** The first http(s) link in what was shared, without the punctuation of the sentence around it. */
export function sharedLinkFrom(params: URLSearchParams): string | null {
  for (const name of SHARED_LINK_PARAMS) {
    const match = params.get(name)?.match(LINK);
    if (match) return match[0].replace(/[).,;:!?\]]+$/, '');
  }
  return null;
}
