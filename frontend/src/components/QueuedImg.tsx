import { forwardRef, useCallback, useEffect, useRef, useState, type ImgHTMLAttributes } from 'react';
import { canWatchScreen, requestPictureTurn, watchNearScreen, type PictureTurn } from '../utils/imageQueue';

/**
 * An `<img>` of a picture from the server for a list or a grid — asked through the app's one picture
 * queue (`utils/imageQueue`): when it comes near the screen, a few at a time. Until its turn it has no
 * `src`; a new address keeps the old picture on screen until the new one's turn. A picture still loading
 * when its page closes is stopped, and its turn goes to the next. Where the browser cannot tell what is
 * on screen it is an ordinary `<img>`.
 *
 * The element stays the same one throughout, so the media-token recovery can retry into it.
 */
// No `loading`: the queue decides when the picture is asked, and a lazy failed picture could wait for ever.
type QueuedImgProps = Omit<ImgHTMLAttributes<HTMLImageElement>, 'loading'>;

export const QueuedImg = forwardRef<HTMLImageElement, QueuedImgProps>(function QueuedImg(
  { src, alt, onLoad, onError, ...rest },
  ref,
) {
  const queued = canWatchScreen();
  const element = useRef<HTMLImageElement | null>(null);
  // The last element, kept past React detaching the ref, for the unmount below.
  const lastElement = useRef<HTMLImageElement | null>(null);
  const turn = useRef<PictureTurn | null>(null);
  const [shown, setShown] = useState<string | undefined>(undefined);
  const shownRef = useRef<string | undefined>(undefined);

  const setRef = useCallback(
    (node: HTMLImageElement | null) => {
      element.current = node;
      if (node) lastElement.current = node;
      if (typeof ref === 'function') ref(node);
      else if (ref) ref.current = node;
    },
    [ref],
  );

  useEffect(() => {
    const el = element.current;
    if (!queued || !src || !el || src === shownRef.current) return;
    let pending: PictureTurn | null = null;
    let granted = false;
    let stopWatching: (() => void) | null = null;
    const stop = () => {
      stopWatching?.();
      stopWatching = null;
    };
    // The turn may come at once, even inside watchNearScreen: nothing here may assume it returned first.
    stopWatching = watchNearScreen(el, (near) => {
      if (near && pending === null) {
        pending = requestPictureTurn((mine) => {
          granted = true;
          stop();
          turn.current?.release(); // the previous address's load, replaced by this one
          turn.current = mine;
          shownRef.current = src;
          setShown(src);
        });
      } else if (!near && pending !== null && !granted) {
        pending.release();
        pending = null;
      }
    });
    if (granted) stop();
    return () => {
      stop();
      if (pending !== null && !granted) pending.release();
    };
  }, [queued, src]);

  useEffect(
    () => () => {
      // The page closed: a picture still loading is stopped, and its turn goes to the next one. Only when
      // the element really left the page — StrictMode's rehearsal of an unmount leaves it there, loading.
      const el = lastElement.current;
      if (turn.current === null || el === null || el.isConnected) return;
      turn.current.release();
      turn.current = null;
      el.removeAttribute('src');
    },
    [],
  );

  const settle = () => {
    turn.current?.release();
    turn.current = null;
  };

  const current = queued ? (src ? shown : undefined) : src;
  return (
    <img
      ref={setRef}
      {...rest}
      src={current}
      alt={current ? alt : ''}
      onLoad={(event) => {
        settle();
        onLoad?.(event);
      }}
      onError={(event) => {
        settle();
        onError?.(event);
      }}
    />
  );
});
