import { useState } from 'react';
import { Box } from 'lucide-react';

import { api } from '../../api/client';

/** A picture through our own server; one that is missing or does not load is a neutral tile. */
export function RequestPicture({ picture, className, alt = '' }: { picture: string | null; className: string; alt?: string }) {
  const src = picture && api.drukarmyPictureUrl(picture);
  // Broken is a fact about one address: when the media token arrives the address changes.
  const [brokenSrc, setBrokenSrc] = useState<string | null>(null);
  if (!src || brokenSrc === src) {
    return (
      <div className={`${className} flex items-center justify-center bg-bambu-dark`} aria-hidden="true">
        <Box className="w-10 h-10 text-bambu-gray/50" />
      </div>
    );
  }
  return (
    <img src={src} alt={alt} loading="lazy" onError={() => setBrokenSrc(src)} className={`${className} bg-bambu-dark`} />
  );
}
