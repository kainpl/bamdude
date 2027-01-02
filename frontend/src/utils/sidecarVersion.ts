// A page can be newer than its server, which said a whole number until it was restarted.
const parts = (version: string) => String(version).split('.').map(Number);

/** Whether a slicer service of this version (`x.y.z`) is `needed` or a later one. One that names none is not. */
export function sidecarAtLeast(version: string | null | undefined, needed: string): boolean {
  if (!version) return false;
  const [is, asked] = [parts(version), parts(needed)];
  const at = asked.findIndex((part, i) => part !== is[i]);
  return at < 0 || is[at] > asked[at];
}
