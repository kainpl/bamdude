export function compareLocales(locales: Record<string, Map<string, string>>): {
  failed: boolean;
  reports: Array<{ label: string; items: string[] }>;
};
export function findHardcodedStrings(sources: Array<{ file: string; text: string }>, allowed?: Set<string>): string[];
