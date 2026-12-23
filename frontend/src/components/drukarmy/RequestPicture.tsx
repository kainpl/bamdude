import { useState } from 'react';
import { Box } from 'lucide-react';

import { api } from '../../api/client';

/** A picture through our own server; one that is missing or does not load is a neutral tile. */
export function RequestPicture({
  picture,
  readAt,
  className,
  alt = '',
}: {
  picture: string | null;
  /** When the answer that named the picture was read. */
  readAt: number;
  className: string;
  alt?: string;
}) {
  const src = picture && api.drukarmyPictureUrl(picture);
  // Broken is a fact about one address in one answer: the media token changes the address, and an
  // answer read anew gives the server a link that works again.
  const attempt = `${readAt} ${src}`;
  const [broken, setBroken] = useState<string | null>(null);
  if (!src || broken === attempt) {
    return (
      <div className={`${className} flex items-center justify-center bg-bambu-dark`} aria-hidden="true">
        <Box className="w-10 h-10 text-bambu-gray/50" />
      </div>
    );
  }
  return (
    <img src={src} alt={alt} loading="lazy" onError={() => setBroken(attempt)} className={`${className} bg-bambu-dark`} />
  );
}
