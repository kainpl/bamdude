import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { page, reloadClosedFarm, reloadIfAnotherPage } from '../../utils/remoteReload';

const reload = vi.fn();
const tags: HTMLElement[] = [];

function add(tag: 'script' | 'link', address: string) {
  const element = document.createElement(tag);
  // `data-` type: jsdom is not to fetch it.
  if (element instanceof HTMLScriptElement) element.type = 'text/plain';
  element.setAttribute(element instanceof HTMLScriptElement ? 'src' : 'href', address);
  document.head.append(element);
  tags.push(element);
}

beforeEach(() => {
  sessionStorage.clear();
  vi.spyOn(page, 'reload').mockImplementation(reload);
  add('script', '/assets/index-one.js');
  add('link', '/assets/index-one.css');
});
afterEach(() => {
  tags.splice(0).forEach((tag) => tag.remove());
  reload.mockReset();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('the farm’s own page stays', () => {
  reloadIfAnotherPage(['/assets/index-one.js', '/assets/index-one.css']);
  expect(reload).not.toHaveBeenCalled();
});

it('another version’s page is loaded once more, and once only', () => {
  const entry = ['/assets/index-two.js', '/assets/index-one.css'];
  reloadIfAnotherPage(entry);
  reloadIfAnotherPage(entry);
  expect(reload).toHaveBeenCalledTimes(1);
  // The farm was updated again while the page stood open.
  reloadIfAnotherPage(['/assets/index-three.js']);
  expect(reload).toHaveBeenCalledTimes(2);
});

it('where nothing can be kept nothing is reloaded: it would go round', () => {
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new DOMException('no room', 'QuotaExceededError');
  });
  reloadIfAnotherPage(['/assets/index-two.js']);
  reloadClosedFarm();
  expect(reload).not.toHaveBeenCalled();
});

it('a closed farm reloads at most once a minute', () => {
  vi.useFakeTimers();
  reloadClosedFarm();
  vi.advanceTimersByTime(59_000);
  reloadClosedFarm();
  expect(reload).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(2_000);
  reloadClosedFarm();
  expect(reload).toHaveBeenCalledTimes(2);
});
