/** A print request, a take of it and its order, as the server answers. */
import type { DrukArmyAsk, DrukArmyOrder, DrukArmyRequest, DrukArmyUnorderedTake } from '../../api/client';

export const text = (uk: string | null, en: string | null = null) => ({ uk, en });

const options = [
  { name: text('Розмір', 'Size'), value: text('600') },
  { name: text('Колір', 'Colour'), value: text('чорний', 'black') },
];

export const REQUEST: DrukArmyRequest = {
  id: 48213,
  code: 'W12345',
  name: text('Корпус', 'Case'),
  category: null,
  picture: null,
  options,
  priority: 'medium',
  highlight: null,
  difficulty: 'easy',
  for_experienced: false,
  optimized: false,
  has_check_video: false,
  post_processing: false,
  plastic_return: false,
  quantity: 40,
  minimum: 4,
  reserved: 4,
  printed: 0,
  shipped: 0,
  deadline: null,
  created_at: '2026-12-01T10:00:00Z',
  region: null,
  locality: null,
  country: 'ua',
  weight: null,
  width: null,
  length: null,
  height: null,
  colors: ['black'],
  nozzles: [],
  materials: ['PLA', 'PETG'],
  supports: null,
  note: text(null),
};

export const TAKE: DrukArmyUnorderedTake = {
  take_id: 900,
  request_id: 48213,
  code: 'W12345',
  name: text('Корпус', 'Case'),
  options,
  reserved: 20,
  shipped: 5,
  minimum: 4,
  deadline: null,
  materials: ['PLA', 'PETG'],
};

const file = { error: null, newer: false, updating: false, params: null };

export const ORDER: DrukArmyOrder = {
  request_id: 48213,
  url: 'https://app.drukarmy.org.ua/print-tasks/48213',
  options,
  taken_by: 'ira',
  mine: true,
  take: {
    take_id: 900,
    state: 'accepted',
    reserved: 20,
    printed: 7,
    shipped: 5,
    read_at: '2026-12-01T10:00:00',
    ours: 20,
    correction: 0,
    ask: null,
    sending: null,
    trouble: null,
    cancels_on: null,
    connected: true,
    can_refuse: true,
  },
  files: [
    { ...file, name: 'case.stl', qty: 1, state: 'ready', library_file_id: 71 },
    { ...file, name: 'bush.stl', qty: 4, state: 'ready', library_file_id: null },
  ],
  notes: [],
  can_retry: false,
  can_update: false,
  sync_held: false,
};

/** Both sides changed: the order asks for 20 and DrukArmy for 16. */
export const ASK: DrukArmyAsk = { why: 'both', theirs: 16, keep: true, adopt: 16, stays_closed: false };
