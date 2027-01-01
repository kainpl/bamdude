/** A print request, a take of it and its order, as the server answers. */
import type {
  DrukArmyAsk,
  DrukArmyCheck,
  DrukArmyOrder,
  DrukArmyPhoto,
  DrukArmyRequest,
  DrukArmySample,
  DrukArmyShipment,
  DrukArmyShipping,
  DrukArmyUnorderedTake,
} from '../../api/client';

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
  can_order: true,
  can_refuse: true,
  shipments: [],
};

const file = { error: null, newer: false, updating: false, params: null, parts: null, contents: null, same_as: null, left: false };

export const ORDER: DrukArmyOrder = {
  request_id: 48213,
  url: 'https://app.drukarmy.org.ua/print-tasks/48213',
  options,
  taken_by: 'ira',
  mine: true,
  line_id: 10,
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
    no_answer: false,
    trouble: null,
    cancels_on: null,
    connected: true,
    can_refuse: true,
    restore: null,
  },
  files: [
    { ...file, id: 1, name: 'case.stl', qty: 1, state: 'ready', library_file_id: 71 },
    { ...file, id: 2, name: 'bush.stl', qty: 4, state: 'ready', library_file_id: null },
  ],
  notes: [],
  changes: null,
  can_retry: false,
  can_update: false,
  sync_held: false,
  take_url: 'https://app.drukarmy.org.ua/my-tasks/details/900',
  shipments: [],
  photos: [],
  shipping: null,
  check: null,
};

/** For who may issue the goods of the order: the product of the take is number 70. */
export const SHIPPING: DrukArmyShipping = {
  why_not: null,
  cancelled: false,
  method: 'np',
  product_id: 70,
  product_code: 'W12345',
};

export const photo = (id: number, over: Partial<DrukArmyPhoto> = {}): DrukArmyPhoto => ({
  id,
  name: `batch ${id}.jpg`,
  width: 1200,
  height: 900,
  report_id: null,
  sample_id: null,
  arrived: false,
  removable: true,
  video: null,
  created_at: '2026-12-02T10:00:00',
  ...over,
});

/** A video of the kit, 42 seconds long and ready to go. */
export const video = (id: number, state: Partial<NonNullable<DrukArmyPhoto['video']>> = {}, over: Partial<DrukArmyPhoto> = {}) =>
  photo(id, { name: `kit ${id}.mov`, video: { state: 'ready', seconds: 42, percent: null, failure: null, ...state }, ...over });

/** Nothing of the kit was handed in yet. */
export const CHECK: DrukArmyCheck = {
  state: 'needed',
  photos_there: 0,
  videos_there: 0,
  reasons: [],
  words: null,
  passed: false,
  has_video: false,
  at_least: 2,
  sample: null,
  earlier: [],
  videos: 'yes',
  actions: ['send'],
};

/** A test print on its way: the first of its photos. */
export const SAMPLE: DrukArmySample = {
  id: 3,
  state: 'waiting',
  created_at: '2026-12-27T10:00:00',
  created_by: 'ira',
  minutes: 95,
  comment: 'Printer: Bambu Lab P1S',
  files: [],
  going: 'photo',
  number: 1,
  of: 3,
  waits_for_video: false,
  reason: null,
  verdict: null,
  reasons: [],
  words: null,
  answered_at: null,
  actions: ['change', 'drop'],
};

/** Dispatch note DN-0041 for 8, reported and there. */
export const SHIPMENT: DrukArmyShipment = {
  report_id: 6,
  issue_id: 41,
  issue_code: 'DN-0041',
  quantity: 8,
  quantity_there: null,
  code: 'DA5006',
  method: 'np',
  comment: null,
  waybill: '20450012345678',
  waybill_there: null,
  parcel: null,
  quality: null,
  rejected: 0,
  state: 'there',
  reason: null,
  asks: null,
  photos: [],
  may_be: [],
  actions: [],
};

/** Both sides changed: the order asks for 20 and DrukArmy for 16. */
export const ASK: DrukArmyAsk = { why: 'both', theirs: 16, keep: true, adopt: 16, stays_closed: false, close: null };
