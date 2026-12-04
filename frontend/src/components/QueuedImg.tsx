import {
  forwardRef,
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ImgHTMLAttributes,
} from 'react';
import { getMediaToken, lacksMediaToken, subscribeMediaToken, withMediaToken } from '../api/client';
import { canWatchScreen, requestPictureTurn, watchNearScreen, type PictureTurn } from '../utils/imageQueue';

const noSubscription = () => () => {};
const mediaTokenKnown = () => getMediaToken() !== null;
const always = () => true;

/**
 * An `<img>` of a picture from the server for a list or a grid — asked through the app's one picture
 * queue (`utils/imageQueue`): when it comes near the screen, a few at a time. Until its turn it has no
 * `src`; a new address keeps the old picture on screen until the new one's turn. A picture still loading
 * when its page closes is stopped, and its turn goes to the next. Where the browser cannot tell what is
 * on screen it is an ordinary `<img>`.
 *
 * A picture whose page rendered it before the media token arrived waits for the token before it asks
 * for a turn, and is asked with it: asked bare it was refused (401), and asked again outside the queue
 * when the token came. Its address stays the one it was asked with — a page that wraps the same
 * address later, or a refreshed token, does not ask it again.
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
  // What the page gave for the picture on screen, and the address it was asked with.
  const shownRef = useRef<string | undefined>(undefined);
  const shownAddress = useRef<string | undefined>(undefined);
  // Whether the media token has arrived — asked only in the queue (a test's mocked client has no store).
  const tokenKnown = useSyncExternalStore(
    queued ? subscribeMediaToken : noSubscription,
    queued ? mediaTokenKnown : always,
  );
  const waitsForToken = queued && !!src && !tokenKnown && lacksMediaToken(src);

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
    if (!queued || !src || !el || waitsForToken || src === shownRef.current) return;
    const address = lacksMediaToken(src) ? withMediaToken(src) : src;
    if (address === shownAddress.current) {
      shownRef.current = src; // the page wraps the address the picture was asked with: nothing new
      return;
    }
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
          shownAddress.current = address;
          setShown(address);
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
  }, [queued, src, waitsForToken]);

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
