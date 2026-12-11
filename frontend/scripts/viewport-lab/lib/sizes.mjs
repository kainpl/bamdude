// Sizes in CSS pixels: what the page sees, not what the panel's glass has.
// A desktop entry is its resolution at 100 % scaling; 1536×864 is a Full HD
// laptop at Windows' default 125 %.

export const PRESETS = [
  { id: 'phone', label: 'Phone', width: 390, height: 844 },
  { id: 'tablet', label: 'Tablet', width: 820, height: 1180 },
  { id: 'laptop', label: 'Laptop', width: 1366, height: 768 },
  { id: 'fullhd', label: 'Full HD', width: 1920, height: 1080 },
  { id: 'qhd', label: '2K', width: 2560, height: 1440 },
  { id: 'uhd', label: '4K', width: 3840, height: 2160 },
];

export const COMMON = [
  { group: 'Phones', label: 'Android, small', width: 360, height: 800 },
  { group: 'Phones', label: 'iPhone SE', width: 375, height: 667 },
  { group: 'Phones', label: 'iPhone 12–14', width: 390, height: 844 },
  { group: 'Phones', label: 'iPhone 15–16', width: 393, height: 852 },
  { group: 'Phones', label: 'Pixel / Galaxy', width: 412, height: 915 },
  { group: 'Phones', label: 'iPhone Pro Max', width: 430, height: 932 },
  { group: 'Tablets', label: 'iPad mini', width: 768, height: 1024 },
  { group: 'Tablets', label: 'Android tablet', width: 800, height: 1280 },
  { group: 'Tablets', label: 'iPad 9', width: 810, height: 1080 },
  { group: 'Tablets', label: 'iPad Air', width: 820, height: 1180 },
  { group: 'Tablets', label: 'iPad Pro 12.9', width: 1024, height: 1366 },
  { group: 'Laptops and desktops', label: 'HD', width: 1280, height: 720 },
  { group: 'Laptops and desktops', label: 'WXGA', width: 1280, height: 800 },
  { group: 'Laptops and desktops', label: 'Laptop', width: 1366, height: 768 },
  { group: 'Laptops and desktops', label: 'MacBook Air', width: 1440, height: 900 },
  { group: 'Laptops and desktops', label: 'Full HD at 125 %', width: 1536, height: 864 },
  { group: 'Laptops and desktops', label: 'HD+', width: 1600, height: 900 },
  { group: 'Laptops and desktops', label: 'WSXGA+', width: 1680, height: 1050 },
  { group: 'Laptops and desktops', label: 'Full HD', width: 1920, height: 1080 },
  { group: 'Laptops and desktops', label: 'WUXGA', width: 1920, height: 1200 },
  { group: 'Laptops and desktops', label: 'Ultrawide FHD', width: 2560, height: 1080 },
  { group: 'Laptops and desktops', label: '2K', width: 2560, height: 1440 },
  { group: 'Laptops and desktops', label: 'Ultrawide QHD', width: 3440, height: 1440 },
  { group: 'Laptops and desktops', label: '4K', width: 3840, height: 2160 },
];

/** The common size the frame is at, turned or not – the list shows it as chosen. */
export function commonEntryFor(width, height) {
  return (
    COMMON.find((size) => size.width === width && size.height === height) ??
    COMMON.find((size) => size.width === height && size.height === width) ??
    null
  );
}

// How big the panel draws the frame. The page inside keeps its size at any scale.
export const SCALES = [1, 0.75, 2 / 3, 0.5, 1 / 3, 0.25];

/** The saved scale: 'fit' or one of SCALES; an older save's `fit: false` was 100 %. */
export function savedScale(saved) {
  if (SCALES.includes(saved.scale)) return saved.scale;
  if (saved.scale === undefined && saved.fit === false) return 1;
  return 'fit';
}
