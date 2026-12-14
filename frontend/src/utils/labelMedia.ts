/**
 * The name of a network label printer's medium (upstream #3612), from its code in the
 * server's media catalogue: "62" is continuous tape that wide, "62x29" die-cut labels.
 */
type Translate = (key: string, options?: Record<string, unknown>) => string;

export function labelMediaName(media: string | null | undefined, t: Translate): string {
  if (!media) return '';
  const [width, length] = media.split('x');
  return length
    ? t('labelDevices.media.dieCut', { width, length })
    : t('labelDevices.media.continuous', { width });
}
