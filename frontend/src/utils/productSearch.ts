/**
 * Searching a list of products the page already holds: the one rule of every picker that does it.
 * A product answers by its name, its `PR-` code or any of its SKUs, a combination's included,
 * as the server's own search does (`product_skus.matches`).
 */
export interface SearchableProduct {
  id: number;
  name: string;
  code?: string;
  sku?: string | null;
  combination_skus?: string[];
}

/** `term` is lower-cased already. */
const has = (text: string | null | undefined, term: string) => Boolean(text?.toLowerCase().includes(term));

const answersItself = (product: SearchableProduct, term: string) =>
  has(product.name, term) || has(product.code ?? `#${product.id}`, term) || has(product.sku, term);

/** Whether the product answers every one of the lower-cased `terms`. */
export function productMatches(product: SearchableProduct, terms: readonly string[]): boolean {
  return terms.every((term) => answersItself(product, term) || product.combination_skus?.some((sku) => has(sku, term)));
}

/** The SKU to show beside the product: its own, unless only a combination's SKU answers the search. */
export function shownSku(product: SearchableProduct, terms: readonly string[]): string | null {
  const unanswered = terms.filter((term) => !answersItself(product, term));
  return product.combination_skus?.find((sku) => unanswered.some((term) => has(sku, term))) ?? product.sku ?? null;
}
