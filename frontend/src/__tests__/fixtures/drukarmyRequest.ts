/** A PrintArmy request as our server answers with it: in the list, and with its details. */

export const text = (uk: string | null, en: string | null = null) => ({ uk, en });

export const REQUEST = {
  id: 61719,
  code: 'W02453',
  name: text('Корпус', 'Case'),
  category: null,
  picture: 'a'.repeat(64),
  options: [
    { name: text('Колір', 'Colour'), value: text('Чорний', 'Black') },
    { name: text('Кришка', 'Lid'), value: text('true') },
  ],
  priority: 'urgent',
  highlight: 'orange',
  difficulty: 'easy',
  for_experienced: true,
  optimized: true,
  has_check_video: false,
  post_processing: false,
  plastic_return: false,
  quantity: 390,
  minimum: 130,
  reserved: 130,
  printed: 85,
  shipped: 0,
  deadline: '2020-01-05',
  created_at: '2026-12-01T10:00:00Z',
  region: 'Донецька область',
  locality: 'Билбасівка',
  country: 'ua',
  weight: 99,
  width: 78,
  length: 75,
  height: 146,
  colors: ['any'],
  nozzles: ['0.4', '0.6'],
  materials: ['PLA', 'PETG'],
  supports: false,
  note: text('УФ 1800'),
};

export const DETAIL = {
  ...REQUEST,
  pictures: [
    { small: 'b'.repeat(64), large: 'a'.repeat(64) },
    { small: 'c'.repeat(64), large: 'd'.repeat(64) },
  ],
  files: [{ name: 'how.pdf', size: 1200, url: 'https://api.drukarmy.org.ua/rails/how.pdf' }],
  description_html: text(
    '<p onclick="window.__probe=1">Kept <strong>bold</strong></p><script>window.__probe=1</script>' +
      '<img src="https://elsewhere.test/x.png" onerror="window.__probe=1"><a href="https://elsewhere.test/a">guide</a>' +
      '<a href="javascript:alert(1)">bad</a>',
  ),
  product_html: text('<div class="trix-content">\n  \n</div>'),
  contribution_html: text(null),
  post_processing_html: text(null),
  variant_html: text(null),
  supports_weight: null,
  infill: '20',
  infill_type: text('Гіроїд', 'Gyroid'),
  layer_height: '0.2',
  walls: '4',
  top_layers: null,
  bottom_layers: null,
};
